# AGENTS.md

The repository-level contract for coding agents working **inside** the
smart-autocommit source tree. Day-to-day usage is in [README.md](README.md); the
design rationale is in [ARCHITECTURE.md](ARCHITECTURE.md). This file records the
**non-obvious traps** — update it when you hit one.

## What this is

A smart git auto-commit engine. Deterministic gates decide *what may enter history*;
the LLM only writes the message and researches unknown paths, and **never blocks a
commit**. One config manages many repos. Pure stdlib, Python ≥ 3.11, zero runtime deps.

It does **not**: edit `.gitignore` for you, force-push, scan diff *contents* for
secrets (only filenames), or run as a resident daemon (managed mode is a systemd timer).

## Build / test

```sh
uv sync                                   # set up the venv (Python 3.11)
uv run pytest -q                          # unit tests + the scenario matrix
uv run python -m evals.run                # replayable scoreboard (JSONL); the version gate
uv run python -m compileall -q src evals  # quick syntax sweep
```

Validate edited code through `uv run …`, never a globally installed `sac` (it may be a
different version). The scenario stubs are offline `command` providers — **tests never
call a real model or network**; keep it that way.

## Hard invariants (don't regress these)

- **The LLM never blocks a commit.** Any provider failure must degrade to `None` and let
  the deterministic path continue. Providers catch their own exceptions; they never raise
  into the engine. If you add a provider, follow that contract.
- **Only `--stat`/`--name-status` reach a model.** `message.py` is the *single* place that
  assembles changes for an LLM, and it must never read a diff body. `test_message.py`
  asserts the added line content never appears in the prompt — keep that test green.
  *Exception, documented:* the opt-in `agent` research provider runs a tool-using agent that
  can read file contents — it is deliberately outside this guarantee (the default `chat`
  researcher is not). Don't extend the guarantee's wording to claim it covers `agent`.
- **Unknown paths default to EXCLUDED** — a path not covered by any known-paths prefix
  (`covered_by_known`, directory-boundary), then researched. Never flip gate 3 to
  default-include.
- **`escalating` research degrades to `None`, never a frozen `track`.** When chat says
  `track` but the agent can't review (missing/timeout/no `DECISION`), the provider returns
  `None` — *not* chat's unreviewed `track`. The engine records a decision into the research
  cooldown only when it is non-`None`; returning `track` would freeze an *unverified*
  judgement and stop the path being re-examined. `None` leaves it unrecorded and retried next
  run, which is safe because research only ever *suggests*. Don't "helpfully" fall back to the
  chat verdict on a failed escalation.
- **Auto-apply (`research.auto_apply`) is opt-in and bounded — don't widen it.** OFF by
  default (turning it on lets an LLM verdict steer what enters history). Even on: (1) a
  track-worthy path with sensitive-looking files is HELD for human review, never
  auto-tracked; (2) an auto-applied `track` approves gate 3 ONLY — it still passes gates
  1/2/4/6 next run and must never bypass them; (3) it takes effect NEXT run, never the same
  run it is researched (the default-exclude buffer); (4) the `ignore` auto-denylist lives in
  repo-EXTERNAL state — never edit the managed repo's `.gitignore`; (5) every applied change
  is audited (`audit/<repo>.jsonl`). Only a definitive verdict applies — `None` never does.
- **Push never `--force`s.** Keep `classify_push` distinguishing diverged (error, keep
  local) from unreachable (warn, retry).

## Conventions

- **stderr for everything human; stdout is sacred** — only `--json` writes to stdout
  (`_io.emit_json`). Logs go through `_io.log`.
- **Semantic exit codes** (`_io.py`): 0 ok · 1 a repo failed a gate/commit · 2 usage/config.
  Raise `SacError(msg, code=…, hint=…)` for fatal user errors; don't `print()+exit`.
- **Every git command that reads a path goes through `gitcmd.git`** (it bakes in
  `-c core.quotepath=false`). Never shell out to git directly for path-reading.
- **Gates are pure given the filesystem** — keep `classify_entry` side-effect-free so it
  stays unit-testable; staging happens in the engine.
- **Gate ordering matters**: denylist → nested → unknown → size, per entry. `test_gates.py`
  pins it.
- **State lives outside the managed repo** (`state.py`) — don't write engine state into a
  repo you manage; it would trip its own gate 3 and pollute history.

## Traps (empirically confirmed)

- **`pi -p` deadlocks waiting for stdin EOF** → `AgentResearchProvider` passes
  `stdin=DEVNULL`. Don't remove it.
- **git escapes non-ASCII paths to octal** without `core.quotepath=false` → would corrupt
  `top_segment`. Already centralized in `gitcmd.git`.
- **qwen's OpenAI-compatible endpoint 400s on the `developer` role** for reasoning models →
  we only send `user`. Don't add system/developer roles to `openai_compat.py`.
- **systemd `--user` starts with a minimal PATH** that excludes nvm bin → `bl`/`pi` vanish
  and the engine silently degrades the whole time. The unit template documents adding the
  tool dirs to `Environment=PATH`.
- **调度器任务(systemd `--user` / launchd)不继承登录 shell 的环境** —— PATH 不继承,
  自定义的 `XDG_CONFIG_HOME`/`XDG_STATE_HOME` 更不继承。所以被调度的 `sac` 无论安装者
  shell 里设了什么,都按*默认值*(`~/.config`、`~/.local/state`)解析 config/state。
  后果:任何写进 unit/plist 的绝对路径(比如 launchd 的 `StandardOutPath` 日志)都必须用
  这个默认值,且 `install.sh` 的 `mkdir` 必须建这个默认目录 —— **不要**把安装器的 mkdir
  写成 `${XDG_STATE_HOME:-…}`-aware,否则会建一个任务永远用不到的目录,而任务真正要用的目录
  始终不存在(launchd 打不开日志 → agent 起不来)。installer-mkdir、plist-path、运行时
  `state_dir()` 三者必须指向同一个默认路径。自定义 XDG 的用户自己把 `XDG_*` key 手动加进
  unit/plist(README 和 plist 注释里有说明)。
- **dry-run REALLY stages then resets.** Don't "optimize" away the `git reset` in the
  dry-run branch — gate 6 and the message need a real staged set, and the reset is what
  leaves the tree untouched.
- **`subprocess.run` rejects `input=` and `stdin=` together** — `CommandTextProvider` picks
  exactly one. Watch for it if you touch that code.
- **`config.normalize_legacy` must stay pure** (returns a new dict) — the central `defaults`
  and each repo entry are normalized separately and merged; mutating the input would leak
  across repos.
- **CI tool versions: pin them; Action major aliases aren't guaranteed.** `uvx <tool>`
  floats to the newest release — a fresh ruff rule turned CI red once. ruff is now pinned in
  `[dependency-groups]` and run via `uv run ruff`, not `uvx`. And when bumping a GitHub
  Action don't infer `@vN` from `releases/latest`: `astral-sh/setup-uv` ships only a `v6`/`v7`
  major alias (no `@v8`, just concrete `v8.x` tags). Verify with
  `gh api repos/<owner>/<repo>/git/ref/tags/vN` before pinning.

## Commit / PR

- Commit per logical unit; precise `git add` (never `git add -A`/`.`). Messages say *what*
  and *why*, conventional-ish prefixes (`feat:`/`fix:`/`test:`/`docs:`/`refactor:`).
- `BRIEF.md` is the owner's build brief with host-specific paths — it is gitignored and must
  not be committed to the public repo. Keep owner/host specifics out of code and docs.
- Bump `[project] version` + add a CHANGELOG entry for user-facing changes.
