# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Commit provenance** so an autocommit is distinguishable from a human commit:
  `message.prefix` (default `auto(sac): `, lands on the subject — visible in
  `git log --oneline`) and `message.trailer` (default on — appends an
  `Auto-committed-by: smart-autocommit v<version> (<host>)` line).
- **Push allowlist** `push_allowed_hosts`: if set, sac refuses to push unless the
  remote's host matches, keeping secret-bearing config repos off the wrong remote
  (records `pushed: "blocked"`, keeps the local commit).

### Changed
- Routine by-design gate skips (unknown-path exclusion, oversized) now log at `info`
  rather than `warn`, so an unattended `sac --quiet` run only surfaces situations that
  need a human (bulk-delete abort, push failure, a new sensitive file, errors). The
  degraded message tier is now `snapshot <timestamp>` (the provenance prefix carries
  the "auto" marker, so the core message no longer needs an `auto:` of its own).

## [0.1.0] - 2026-06-02

First open-source release — a from-scratch, tested rewrite of the single-file prototype.

### Added
- **Six deterministic gates** deciding what may enter history, zero LLM: denylist
  (`.gitignore` + optional engine glob), nested-repo skip, unknown-top-level-path
  exclusion (the core safety gate), directory-level size/file-count cap (measured on the
  new entry itself), sensitive-filename advisory, and bulk-delete interception.
- **Pluggable LLM provider layer** — a generic OpenAI-compatible HTTP provider (stdlib
  `urllib`, no extra deps), the Aliyun `bl` CLI, an arbitrary `command`, a pi-style research
  agent, and a chat-based research fallback that needs no coding agent. Configured via a
  named `providers` registry; defaults to an OpenAI-compatible provider built from the
  environment.
- **Two degradable LLM intervention points**: commit messages (LLM → top-path template →
  `auto: <repo> <timestamp>`) and unknown-path research (writes a track/ignore *suggestion*
  and a warning, never auto-applying). The LLM never blocks a commit.
- **Three modes**: in-place (`sac`, zero registration), managed (`sac --all` / `--repo`),
  and CI/script (`--json`, semantic exit codes). Plus `sac init`.
- **Three config layers** — built-in defaults → central `defaults` → repo-local
  `.smart-autocommit.json` → `repos[]` entry — backward-compatible with the prototype's flat
  config keys (`message_model`, `research_command`, …) for zero-migration adoption.
- **systemd `--user` timer** templates for unattended managed runs, with an `install.sh` /
  `uninstall.sh` that install `sac`, set up config, and (with `--service`) wire the timer.
- **15-scenario eval matrix** (`evals/`) covering all six gates, LLM degradation, dry-run,
  both push outcomes, Chinese paths, and research decisions — runnable as a JSONL scoreboard
  and as parametrized pytest. The deterministic path is verified to work with no LLM at all.

### Hardened (pre-release adversarial review)
- **Index safety.** sac commits only the paths it approved (`git commit --only`), so a file
  pre-staged under an unknown top can never bypass gate 3 into history; a run that does not
  commit unstages exactly what sac staged and never blanket-resets the user's own index.
- **Special-char paths.** Untracked/staged parsing uses `-z` (NUL-delimited), so filenames
  with spaces/quotes no longer break `git add` or abort a round.
- **State keying.** In-place repos sharing a basename get distinct lock/known-paths files
  (path-hashed), preventing cross-repo known-paths bleed; registered repos keep their name.
- **Degradation.** Provider calls are wrapped (a raising provider degrades to the template);
  the OpenAI provider enforces a wall-clock deadline and a body-size cap and tolerates
  `content: null`; research-provider and git-timeout errors can no longer abort a commit;
  a push timeout is treated as unreachable (local commit kept).
- **Legacy configs** default commit messages to Chinese (matching the prototype's behavior),
  and JSON `"//"` comment keys are stripped on load.
- `classify_push` distinguishes a server-side rejection (hook/branch-protection) from a true
  diverge, and gate 5 only warns on *newly-added* sensitive files (not every edit).

### Security
- The LLM only ever receives `--stat`/`--name-status` (filenames + line counts), never the
  diff body, enforced structurally in `message.py`. (The opt-in `agent` research provider
  runs a tool-using agent and is documented as outside this guarantee.)
- All path-reading git commands use `-c core.quotepath=false`; push never `--force`s.

[Unreleased]: https://github.com/crhan/smart-autocommit/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/crhan/smart-autocommit/releases/tag/v0.1.0
