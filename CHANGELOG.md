# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

_Nothing yet._

## [0.5.1] - 2026-06-16

### Fixed
- **Push retry path now handles dirty remote output and pending local commits.** `git push`
  output is decoded with replacement instead of crashing the run on non-UTF-8 bytes, and a
  later clean run now retries a pending push when `HEAD` is still ahead of the configured
  remote-tracking branch. This fixes the failure mode where sac committed locally, crashed
  while reading push output, and then every later timer tick reported "no changes to commit"
  without pushing the saved commit.

## [0.5.0] - 2026-06-14

### Added
- **macOS service mode (launchd).** `install.sh --service` now installs a native scheduler
  per OS: the existing systemd `--user` timer on Linux, and a new launchd LaunchAgent on
  macOS (template in `launchd/com.crhan.smart-autocommit.plist`). Same cadence (every 30 min,
  `sac --all`). launchd has no `%h`, so `install.sh` renders `__HOME__` at install time and
  loads it with `launchctl bootstrap`. Previously `--service` errored out on macOS
  (`systemctl not found`) — README pointed every macOS user at a Linux-only path.

### Fixed
- **Runtime state no longer lands inside a managed `~/.config` repo.** `state_dir()`
  defaulted to `~/.config/smart-autocommit`, so managing `~/.config` (or any dotfiles repo
  containing the sac config) picked up the engine's own churning `locks/`/`known/` on every
  run — the exact pollution the state module promises to avoid. Config and state are now
  split by XDG: **config** stays in `$XDG_CONFIG_HOME/smart-autocommit` (`config.json`),
  **state** moves to `$XDG_STATE_HOME/smart-autocommit` (default `~/.local/state/...`).
  `$SMART_AUTOCOMMIT_STATE` still overrides both into one dir (legacy layout + test
  isolation). No migration needed: a missing `known/` re-initialises from tracked top-level
  paths; research/denylist/audit logs are advisory and simply start fresh in the new dir.
  A relative `$XDG_STATE_HOME`/`$XDG_CONFIG_HOME` is now ignored per the XDG spec — honouring
  one would resolve state relative to CWD (the managed repo) and re-introduce the pollution.

## [0.4.1] - 2026-06-03

### Fixed
- **Persisted timestamps now carry a timezone offset.** The audit trail's `ts` and the
  research cooldown's `last` were written with a naive `datetime.now()` (e.g.
  `2026-06-03T22:01:45`) — ambiguous across DST and hosts. They are now stamped
  local-aware (`…+08:00`) from a single `state.local_now()` source. `in_cooldown`
  normalises naive *and* aware values before subtracting, so existing cooldown records
  keep working (read back as local time) and no state migration is needed.

## [0.4.0] - 2026-06-03

### Added
- **Batch agentic research.** The engine now hands all of a round's unknown paths to the
  research provider in ONE call (`research_batch`). With the `agent` provider that means a
  single `pi` session judges every candidate, the agent deciding for itself how deep to
  look at each (the prompt states there is *no required procedure* — the harness does the
  work, not a hard-coded recipe). `parse_batch_decisions` extracts per-path verdicts from
  the agent's free output (fenced-JSON primary, `TRACK/IGNORE <path>` fallback) and accepts
  only paths from the candidate set, rejecting hallucinations and restoring the exact
  original path (CJK / spaces / decoration survive). Non-agent providers fall back to a
  per-path loop, so behaviour is unchanged for them.
- **Auto-apply (`research.auto_apply`, default OFF).** Opt in and a confirmed verdict
  updates sac's own rules, effective **next run**: `track` → known-paths (its files commit
  next run), `ignore` → an auto-denylist held in repo-external state (gate 1 skips it; the
  repo's `.gitignore` is never touched). Bounded for the one-way-door risk: a track-worthy
  path holding sensitive-looking files (key/cert/`.env`) is **held for human review**, every
  confirmed track still passes gates 1/2/4/6 next run, the next-run delay leaves a buffer,
  and every applied change is written to an audit log (`audit/<repo>.jsonl`).

### Changed
- **Gate 3 matches known-paths by directory-boundary prefix** (`covered_by_known`): `src`
  covers `src/main.py` but never `srcnew`. Identical to the old top-level behaviour for a
  legacy known set, but lets a finer prefix (`docs/zh`, an auto-applied verdict) approve a
  sub-path without trusting its whole top.

### Deprecated
- The `chat` and `escalating` research providers are **superseded** by the default agentic
  batch path for environments with a coding agent. They are kept for back-compat (and for
  open-source users with no agent installed), not removed.

## [0.3.0] - 2026-06-03

### Added
- **Escalating research provider** (`research.provider` `type: "escalating"`): chat judges
  the unknown path first, and **only a chat `track` is escalated** to the `agent` (pi) to
  re-check by reading file contents; a chat `ignore`/`undetermined` is trusted as-is and the
  agent is never spent. The rationale is the **asymmetric cost** of the two mistakes: a wrong
  `track` writes junk into git history — a one-way door — while a wrong `ignore` only misses a
  round (recoverable, warned, re-tried). So the costly content-reading agent is spent only on
  the irreversible direction. Catches the case chat structurally cannot — a directory disguised
  as source (e.g. an `api_client/` of `.py` files that are codegen output, the truth only in a
  `# Code generated … DO NOT EDIT` header). Configured by composing the existing `chat` and
  `agent` shapes inline; both build through the same dispatcher.
- Eval scenarios `escalate_chat_ignore`, `escalate_rescue`, `escalate_agent_unavailable`, and
  unit tests for the provider (matrix is now 20).

### Fixed
- **`parse_decision` tolerates markdown/list decoration** around the `DECISION:` marker
  (e.g. `**DECISION: ignore**`, `- DECISION: track`). A real `pi` run was observed judging a
  codegen package `ignore` correctly but wrapping the marker in markdown bold, which the old
  strict `startswith("DECISION:")` silently missed → the verdict degraded to undetermined and
  the path would be re-researched on every run. Affects every research provider (chat/agent/
  escalating), not just the new one.

### Security
- The escalating provider's `agent` stage is the documented `agent`-researcher exception to the
  "only stat/name-status reaches a model" guarantee (it reads file contents); its `chat` stage
  is not. The guarantee's wording is unchanged — it still does **not** cover `agent`.

## [0.2.0] - 2026-06-03

### Changed
- **Unknown-path research now runs after the commit/push, never before.** It used to be
  invoked before the commit, so a slow or agent-backed researcher delayed the very commit it
  must never block. The researched paths are already excluded by gate 3, so research only
  produces a logged suggestion — it no longer gates commit timing.
- **The default `agent` research toolset drops `bash`** (now `read,grep,find,ls`). bash is a
  write-capable shell; an unattended timer must not be able to spawn an agent with shell
  access. The deterministic facts a shell would gather (size, file count, nested-repo/symlink,
  `git check-ignore`) are pre-computed by the engine and supplied in the prompt, so removing
  bash costs no signal.

### Added
- **Research cooldown** (`research.cooldown_days`, default 7): a path with a recent definitive
  track/ignore suggestion is not re-researched, capping a long-lived unknown at one research
  run per window instead of one per timer tick — and stopping the research log from growing
  unbounded. Recorded in `research/<repo>.seen.json`; a failed/undetermined research is not
  recorded (so it retries next run); the cooldown is bypassed on dry-run.
- Eval scenarios `research_without_commit` and `research_cooldown` (matrix is now 17).

## [0.1.0] - 2026-06-02

First open-source release — a from-scratch, tested rewrite of the single-file prototype,
published to PyPI.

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
  `snapshot <timestamp>`) and unknown-path research (writes a track/ignore *suggestion*
  and a warning, never auto-applying). The LLM never blocks a commit.
- **Three modes**: in-place (`sac`, zero registration), managed (`sac --all` / `--repo`),
  and CI/script (`--json`, semantic exit codes). Plus `sac init`.
- **Three config layers** — built-in defaults → central `defaults` → repo-local
  `.smart-autocommit.json` → `repos[]` entry — backward-compatible with the prototype's flat
  config keys (`message_model`, `research_command`, …) for zero-migration adoption.
- **Commit provenance** so an autocommit is distinguishable from a human commit:
  `message.prefix` (default `auto(sac): `, lands on the subject — visible in
  `git log --oneline`) and `message.trailer` (default on — appends an
  `Auto-committed-by: smart-autocommit v<version> (<host>)` line).
- **Push allowlist** `push_allowed_hosts`: if set, sac refuses to push unless the
  remote's host matches, keeping secret-bearing config repos off the wrong remote
  (records `pushed: "blocked"`, keeps the local commit).
- **Quiet-by-design unattended runs**: routine by-design gate skips (unknown-path
  exclusion, oversized) log at `info`, so an unattended `sac --quiet` run only surfaces
  situations that need a human (bulk-delete abort, push failure, a new sensitive file,
  errors).
- **systemd `--user` timer** templates for unattended managed runs, with an `install.sh` /
  `uninstall.sh` that install `sac`, set up config, and (with `--service`) wire the timer.
- **15-scenario eval matrix** (`evals/`) covering all six gates, LLM degradation, dry-run,
  both push outcomes, Chinese paths, and research decisions — runnable as a JSONL scoreboard
  and as parametrized pytest. The deterministic path is verified to work with no LLM at all.
- **Runs on Python ≥ 3.11** (pure stdlib, zero runtime deps); CI exercises 3.11 and 3.14.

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

[Unreleased]: https://github.com/crhan/smart-autocommit/compare/v0.5.1...HEAD
[0.5.1]: https://github.com/crhan/smart-autocommit/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/crhan/smart-autocommit/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/crhan/smart-autocommit/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/crhan/smart-autocommit/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/crhan/smart-autocommit/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/crhan/smart-autocommit/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/crhan/smart-autocommit/releases/tag/v0.1.0
