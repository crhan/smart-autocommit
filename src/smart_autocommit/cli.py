"""``sac`` command-line entry point.

Hand-rolled argv dispatch (proxyctl house style — no argparse/click, zero deps).
Three modes (BRIEF §3):

  * in-place (default): ``sac`` in any git repo — zero registration.
  * managed:  ``sac --all`` / ``sac --repo <name>`` over a central config.
  * CI/script: same commands, semantic exit code + ``--json`` output.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import _io, gitcmd, state
from . import __version__
from ._io import EXIT_FAILURE, EXIT_LOCKED, EXIT_OK, EXIT_USAGE, SacError
from .config import REPO_LOCAL_FILENAME, Config
from .engine import RepoResult, process_repo_locked

USAGE = """\
sac — smart git auto-commit

USAGE
  sac [--dry-run] [--json]            in-place: smart-commit the repo at the cwd
  sac init [--force]                 write a .smart-autocommit.json into this repo
  sac --all [--dry-run] [--json]     managed: process every enabled repo in the config
  sac --repo <name> [--dry-run]      managed: process one repo from the config

OPTIONS
  --config <path>   config file (default: $SMART_AUTOCOMMIT_STATE or ~/.config/smart-autocommit/config.json)
  --dry-run         compute gates + message only; never commit or push
  --json            emit the per-repo result as JSON on stdout (for CI/scripts)
  --quiet           suppress info logs (warnings/errors still shown)
  --no-push         commit but do not push this run
  --version, -v     print version
  --help, -h        this help

EXIT CODES
  0 all repos ok   1 a repo failed a gate/commit   2 usage/config error
"""


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return _dispatch(argv)
    except SacError as exc:
        _io.fail(str(exc), code=exc.code, hint=exc.hint)  # raises SystemExit
        return exc.code  # unreachable; satisfies type checkers


def _dispatch(argv: list[str]) -> int:
    if _has(argv, "--help", "-h"):
        sys.stdout.write(USAGE)
        return EXIT_OK
    if _has(argv, "--version", "-v"):
        sys.stdout.write(f"sac {__version__}\n")
        return EXIT_OK

    flags = _parse_flags(argv)
    if flags["quiet"]:
        _io.set_quiet(True)

    if flags["subcommand"] == "init":
        return cmd_init(force=flags["force"])
    if flags["subcommand"] is not None:
        raise SacError(f"unknown command: {flags['subcommand']}", code=EXIT_USAGE)

    return cmd_run(flags)


def cmd_run(flags: dict) -> int:
    config_path = flags["config"] or str(state.default_config_path())
    managed = flags["all"] or flags["repo"] is not None
    results = (
        _run_managed(config_path, flags) if managed else _run_in_place(config_path, flags)
    )

    if flags["json"]:
        _io.emit_json([r.as_dict() for r in results])

    ok = all(r.ok for r in results)
    _io.log(f"done: {sum(r.committed for r in results)} committed, "
            f"{sum(1 for r in results if not r.ok)} failed, {len(results)} total")
    if not ok:
        return EXIT_FAILURE
    # A single repo skipped because its lock was busy is a machine-actionable
    # "retry later" — distinct from a clean success — for --repo / in-place callers.
    if len(results) == 1 and (results[0].note or "").startswith("locked"):
        return EXIT_LOCKED
    return EXIT_OK


def _run_managed(config_path: str, flags: dict) -> list[RepoResult]:
    cfg = Config.load(config_path)
    if flags["repo"] is not None:
        entry = cfg.find_repo(flags["repo"])
        if entry is None:
            raise SacError(
                f"no repo named '{flags['repo']}' in {config_path}",
                code=EXIT_USAGE,
                hint=f"known repos: {', '.join(cfg.repo_names()) or '(none)'}",
            )
        entries = [entry]
    else:  # --all
        entries = [e for e in cfg.repos if e.get("enabled", True) is not False]
        if not entries:
            _io.log("no enabled repos in config", "warn")

    results: list[RepoResult] = []
    for entry in entries:
        path = entry.get("path")
        if not path:
            results.append(RepoResult(entry.get("name", "?"), ok=False, note="missing 'path'"))
            continue
        settings = cfg.resolve(entry, path)
        if flags["no_push"]:
            settings = _with_no_push(settings)
        results.append(process_repo_locked(settings, dry_run=flags["dry_run"]))
    return results


def _run_in_place(config_path: str, flags: dict) -> list[RepoResult]:
    cwd = os.getcwd()
    if not gitcmd.is_git_repo(cwd):
        raise SacError(
            f"not inside a git repository: {cwd}",
            code=EXIT_USAGE,
            hint="cd into a git repo, or use --all/--repo for managed mode",
        )
    root = gitcmd.repo_root(cwd)
    # Central config is optional in-place: load it if present to inherit global
    # defaults + providers, otherwise built-in defaults only.
    cfg = Config.load(config_path) if Path(config_path).expanduser().exists() else Config.empty()
    # If this exact repo is registered centrally, honour its entry; else ad-hoc.
    entry = next((e for e in cfg.repos if _same_path(e.get("path"), root)), {"path": root})
    entry = {**entry, "path": root}
    settings = cfg.resolve(entry, root)
    if flags["no_push"]:
        settings = _with_no_push(settings)
    return [process_repo_locked(settings, dry_run=flags["dry_run"])]


def cmd_init(*, force: bool) -> int:
    cwd = os.getcwd()
    if not gitcmd.is_git_repo(cwd):
        raise SacError(f"not inside a git repository: {cwd}", code=EXIT_USAGE)
    root = gitcmd.repo_root(cwd)
    target = Path(root) / REPO_LOCAL_FILENAME
    if target.exists() and not force:
        raise SacError(
            f"{target} already exists",
            code=EXIT_USAGE,
            hint="pass --force to overwrite",
        )
    template = {
        "push": False,
        "message": {"enabled": True, "language": "en"},
        "research": {"enabled": False},
        "gates": {"max_dir_size_mb": 5, "max_dir_files": 200, "max_deletes": 20, "denylist": []},
    }
    target.write_text(json.dumps(template, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _io.log(f"wrote {target}")
    _io.log("edit it to set a provider, then run `sac` here", "info")
    return EXIT_OK


# ── flag parsing (position-independent, proxyctl style) ───────────────────────
def _parse_flags(argv: list[str]) -> dict:
    flags = {
        "config": None,
        "repo": None,
        "all": False,
        "dry_run": False,
        "json": False,
        "quiet": False,
        "no_push": False,
        "force": False,
        "subcommand": None,
    }
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--config":
            flags["config"] = _value(argv, i)
            i += 2
        elif arg == "--repo":
            flags["repo"] = _value(argv, i)
            i += 2
        elif arg == "--all":
            flags["all"] = True
            i += 1
        elif arg == "--dry-run":
            flags["dry_run"] = True
            i += 1
        elif arg == "--json":
            flags["json"] = True
            i += 1
        elif arg == "--quiet":
            flags["quiet"] = True
            i += 1
        elif arg == "--no-push":
            flags["no_push"] = True
            i += 1
        elif arg == "--force":
            flags["force"] = True
            i += 1
        elif arg.startswith("-"):
            raise SacError(f"unknown option: {arg}", code=EXIT_USAGE, hint="see `sac --help`")
        else:
            if flags["subcommand"] is not None:
                raise SacError(f"unexpected argument: {arg}", code=EXIT_USAGE)
            flags["subcommand"] = arg
            i += 1
    return flags


def _value(argv: list[str], i: int) -> str:
    if i + 1 >= len(argv):
        raise SacError(f"{argv[i]} needs a value", code=EXIT_USAGE)
    return argv[i + 1]


def _has(argv: list[str], *names: str) -> bool:
    return any(a in names for a in argv)


def _same_path(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.realpath(Path(a).expanduser()) == os.path.realpath(Path(b).expanduser())


def _with_no_push(settings):
    from dataclasses import replace

    return replace(settings, push=False)


if __name__ == "__main__":
    sys.exit(main())
