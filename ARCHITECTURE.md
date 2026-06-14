# Architecture & design decisions

> For anyone (human or agent) who will read, extend, or audit this engine. It
> explains the **structure, the why, and where to extend**. Day-to-day usage is in
> [README.md](README.md); the agent contract is in [AGENTS.md](AGENTS.md).

## 1. The thesis

Traditional autocommit fails two ways: a **static allowlist** rots as the repo
changes, and **`git add -A`** rakes runtime junk into history — and *git history is a
one-way door*. smart-autocommit replaces the allowlist with **a controlled `add -A`
behind deterministic gates**, then hands the two judgement-heavy, fault-tolerant jobs
(writing the message, classifying an unknown path) to an LLM that is *always optional*.

Three principles are non-negotiable:

1. **The LLM never blocks a commit.** Every LLM/network/timeout/error path degrades
   silently to the deterministic path. Setting `message.enabled`/`research.enabled` to
   `false` returns to rules-only.
2. **Unknown paths default to *excluded*.** A new top-level segment is held back and
   flagged, never auto-committed — miss a round rather than write an unseen dir to
   history.
3. **The LLM only ever sees `--stat`/`--name-status`** (filenames + line counts), never
   the diff body — so secret *contents* can't leak into a message or be sent out.

## 2. Decisions (and why)

These were chosen after reading the three sibling CLIs in `~/project`
(proxyctl, meeting-asr, contract-archive-cli) to stay one-of-a-family.

| Decision | Choice | Why |
|---|---|---|
| Language / runtime | **Python ≥ 3.11**, uv, hatchling, `uv.lock` committed | code is pure stdlib and needs only 3.11; published to PyPI, so the floor maximizes reach (vermin + a 3.11 test run confirm it). uv + hatchling + src-layout is the house standard |
| Layout | **src-layout** `src/smart_autocommit/` | proxyctl / meeting-asr convention |
| Dependencies | **zero runtime deps — pure stdlib** | BRIEF §5 "portable, easy to install, few deps". The OpenAI client is `urllib`, not `requests`/`openai`. proxyctl ships with one dep (pyyaml); JSON config lets us ship with none |
| CLI framework | **hand-rolled argv dispatch** (proxyctl style), no argparse/click/typer | the command surface is tiny (`sac`, `sac init`, a handful of flags); a dispatch dict is the "data structure, not control flow" fit, and keeps deps at zero |
| Config format | **JSON** | the prototype + the live config + two of three siblings use JSON; stdlib `json`; backward-compatible with the existing `~/.config/smart-autocommit/config.json` (zero migration) |
| LLM backend | **pluggable provider layer** (generic OpenAI-compatible + `bl` + `command` + agent) | BRIEF §6: don't hard-bind a vendor. The prototype hard-coded `bl`/`pi`; this is the headline improvement |
| Service mode | **systemd `--user` timer** (Linux) / **launchd LaunchAgent** (macOS), installed by `install.sh --service` | managed mode is a periodic oneshot; each OS gets its native scheduler at the same 30-min cadence |

## 3. Module map

```
src/smart_autocommit/
├── cli.py            entry point: argv dispatch, three modes, `sac init`, --json/exit codes
├── engine.py         per-repo pipeline (gates → message → commit → push) under a flock
├── gates.py          the six deterministic gates (pure given the filesystem)
├── config.py         three-layer config + legacy compatibility + provider resolution
├── gitcmd.py         git wrapper (quotepath baked in), porcelain parse, push classify
├── message.py        commit message: LLM → template → auto: (the ONLY place changes meet an LLM)
├── research.py       unknown-path research: writes a suggestion + warning, never applies
├── state.py          known-paths / research log / locks, all OUTSIDE the managed repo
├── _io.py            exit codes, stderr logging, SacError, the flock context manager
└── providers/
    ├── base.py            TextProvider / ResearchProvider ABCs + Null* + parse_decision
    ├── openai_compat.py   OpenAI-compatible HTTP via urllib (zero-dep)
    ├── command.py         bailian (bl), generic command, pi-style research agent
    ├── research_chat.py   chat-style research: gather read-only evidence → ask a TextProvider
    └── research_escalating.py  chat first; escalate only a chat `track` to the agent
```

Data flow per repo (`engine.process_repo`):

```
load/seed known-paths
  → git add -u                       (tracked edits)
  → for each untracked entry: gates 1–4 → git add the survivors
  → gate 6 (bulk-delete) ─ abort+reset if over cap
  → gate 5 (sensitive)   ─ warn only
  → research unknown tops (post-gating; already excluded, never blocks)
  → anything staged? ─ no → stop
  → message: LLM → template → auto:   (only --stat/--name-status)
  → dry-run? ─ yes → log + git reset → stop
  → git commit → git push (never --force)
```

## 4. The six gates

| # | Gate | Where | Decision |
|---|------|-------|----------|
| 1 | denylist | `.gitignore` (git pre-filters) + optional engine glob `gates.denylist` | matched → skip |
| 2 | nested repo | entry contains `.git` | → skip (a gitlink would pollute the parent) |
| 3 | unknown path | path not covered by any known-paths prefix (`covered_by_known`, directory-boundary) | → exclude + queue research (**the core safety gate**) |
| 4 | dir size / file count | `du`/count of the **new entry itself** vs `max_dir_size_mb`/`max_dir_files` | over → skip |
| 5 | sensitive files | structural: only `--stat`/`--name-status` reach the LLM; filename scan | warn (never block) |
| 6 | bulk delete | staged `D` count vs `max_deletes` | over → abort + `git reset` |

Two subtleties that are easy to get wrong:

- **Directory-level, not single-file.** Real junk (deps, caches, orphan data) is
  thousands of small files; a per-file size cap catches none. Gate 4 sums a whole entry.
- **Measure the new entry, not its top dir.** If an already-large top dir were measured,
  a tiny legitimate change inside it would false-positive. Gate 4 stats the untracked
  entry git reported (untracked dirs collapse to one `dir/` entry — exactly the unit we want).

## 5. The two LLM points (both degradable)

**Commit message** (`message.py`) — high frequency. Builds a prompt from `--stat` +
`--name-status` only, calls the configured `TextProvider`, takes the first line. Fallback
chain: **LLM → top-path template (`auto: update a, b, …`) → `auto: <repo> <timestamp>`**.
This module is the single structural choke point for Gate 5: nothing else assembles repo
changes for a model, and it never reads a diff body.

**Unknown-path research** (`research.py`) — low frequency, only when gate 3 fires. The
engine collects the round's unknown paths and hands them to the provider in ONE
`research_batch` call, **after** the commit/push (it never blocks a commit). Provider
shapes:
- `agent` (e.g. `pi`, the owner default): a single agent session judges every candidate,
  deciding for itself how deep to look at each — the prompt gives the goal + read-only
  tools and states there is *no required procedure*, so the harness investigates rather
  than the prompt scripting a recipe. Verdicts come back as fenced JSON parsed by
  `parse_batch_decisions`, which accepts only paths from the candidate set (rejecting
  hallucination, restoring the exact original path incl. CJK / spaces).
- `chat` / `escalating` (**superseded**, kept for back-compat and no-agent environments):
  the per-path providers from earlier versions. `research_batch`'s default impl loops their
  single-path `research`, so they still work — just without the agent's self-directed depth.

**Auto-apply** (`research.auto_apply`, opt-in, default OFF). A confirmed verdict updates
sac's own rules, effective **next run**: `track` → known-paths (a directory-boundary
prefix), `ignore` → a repo-external auto-denylist enforced at gate 1 (the repo's
`.gitignore` is never edited). Bounded against the one-way door: a track-worthy path with
sensitive-looking files is **held for human review** (not auto-tracked), every confirmed
track still clears gates 1/2/4/6 next run, the next-run delay leaves a buffer, and every
change is written to an audit log (`audit/<repo>.jsonl`) for review/rollback. Off by
default because letting an LLM steer what enters history is a decision to opt into.

> **Gate-5 caveat for the `agent` researcher.** The chat researcher only ever sees the
> metadata the engine gathers, so the "only filenames reach the LLM" guarantee holds. The
> `agent` researcher (e.g. `pi`) runs a real agent with file-reading tools and is therefore
> *outside* that guarantee — it may read file contents while investigating, and its output
> is recorded to the research log. It is opt-in; use it only where that is acceptable.

By default research **records a suggestion + warning only** — advisory, a human lands it.
With `research.auto_apply` (opt-in, see above) a confirmed verdict updates known-paths /
the auto-denylist, but it still **never edits the managed repo's `.gitignore`**, takes
effect only next run, and holds sensitive paths for review. LLM judgement flip-flops, so
auto-apply stays off by default and bounded when on.

## 6. Three-layer config

Precedence, low → high: **built-in defaults → central `defaults` → repo-local
`.smart-autocommit.json` → the repo's `repos[]` entry → CLI flags**. The on-disk schema is
backward-compatible with the prototype's flat keys: `config.normalize_legacy` folds
`message_model`/`research_command`/`llm_message`/… into the structured `message`/`research`
form, so the existing live config keeps working untouched. Providers are a named registry;
`message.provider`/`research.provider` reference a name or inline a spec, and an absent
message provider falls back to an OpenAI-compatible provider built from the environment
(`SAC_API_KEY`/`OPENAI_API_KEY`, `SAC_BASE_URL`, `SAC_MODEL`) so the tool works out of the box.

## 7. Modes & service mode

- **In-place** (`sac`): resolve the repo from the cwd (`git rev-parse --show-toplevel`),
  inherit central `defaults`/`providers` if a config exists, honour a repo-local
  `.smart-autocommit.json`. Zero registration.
- **Managed** (`sac --all` / `--repo <name>`): iterate the central `repos[]`.
- **CI/script**: same commands, `--json` result on stdout, semantic exit code.

The two lifecycles are deliberately different processes, not one resident daemon: in-place
is a one-shot command; managed-unattended is an OS-native scheduler firing a oneshot
`sac --all`. `install.sh --service` picks the right one:

- **Linux — systemd `--user` timer** (templates in [`systemd/`](systemd/)). Uses `%h`
  specifiers (no rendering); `OnCalendar=*:0/30`, `Persistent=true`.
- **macOS — launchd LaunchAgent** (template in [`launchd/`](launchd/)). launchd has no `%h`,
  so `install.sh` renders `__HOME__` at install time; `StartCalendarInterval` at minute 0/30,
  and launchd's wake-catch-up stands in for `Persistent`.

Both share the same **PATH footgun**: the scheduler starts with a minimal PATH, so its
`Environment=PATH` (systemd) / `EnvironmentVariables.PATH` (launchd) must list `~/.local/bin`
plus any provider CLIs (`bl`, `pi`). For launchd, also `node`/`git` (e.g. Homebrew) since the
default login PATH isn't inherited.

## 8. State (outside the managed repo)

Config and state live in **separate** XDG locations (both overridable by
`$SMART_AUTOCOMMIT_STATE`, which collapses them into one dir):

- **config** — `$XDG_CONFIG_HOME/smart-autocommit` (default `~/.config/smart-autocommit`):
  just `config.json`.
- **state** — `$XDG_STATE_HOME/smart-autocommit` (default `~/.local/state/smart-autocommit`):
  `known/<repo>.txt`, `research/<repo>-<date>.md`, `denylist/<repo>.txt`,
  `audit/<repo>.jsonl`, `locks/<repo>.lock`.

State lives outside the repo on purpose: a known-paths file *inside* the repo would become a
new top-level path that trips its own gate 3 on first run, and would pollute history. The
split matters specifically when the managed repo **is** `~/.config` (dotfiles): if state
shared the config dir, every run would churn `locks/`/`known/` inside the very repo being
committed. A per-repo `flock` (non-blocking) makes concurrent timer runs safe — a busy lock
is a skip, not a failure.

## 9. Pitfalls inherited from the prototype (all handled)

- **git octal-escapes non-ASCII paths** → every git call goes through `gitcmd.git`, which
  bakes in `-c core.quotepath=false`. No call site can forget it.
- **`pi -p` deadlocks on stdin EOF** → the agent provider always passes `stdin=DEVNULL`.
- **qwen's compatible endpoint rejects the `developer` role** → providers only ever send
  the `user` role.
- **systemd `--user` PATH** excludes nvm bin → documented in the unit template + install.sh.
- **A heavy model is too slow for research** (>3 min observed) → research is a narrow
  classification; use a fast model.
- **dry-run still really stages** during gating (needed for an accurate gate 6 + message),
  then `git reset` restores — so a dry-run leaves the working tree exactly as it was.
- **push never `--force`s**; a diverged remote (`non-fast-forward`/`rejected`) keeps the
  local commit and is surfaced as an error, distinct from an unreachable remote (warn, retry).

## 10. What changed from the prototype

- LLM backend is now a **pluggable provider layer** (was hard-coded `bl`/`pi`).
- Gate 1 gained a real **engine-side denylist** (was purely `.gitignore`); gate 5 keeps the
  structural "only stat/name-status" invariant **plus** a sensitive-filename advisory.
- Split into a tested, typed package with a **15-scenario eval matrix** (the prototype had
  no tests); `dir_size_and_count` is computed once per entry and reused.
- Three real config layers (built-in / central / repo-local / repos-entry) with legacy
  compatibility, vs the prototype's single `config.json`.

## 11. Testing

`uv run pytest -q` runs unit tests (gates, gitcmd, config, message) plus the scenario matrix.
`uv run python -m evals.run` is the replayable scoreboard (one JSON line per scenario) — the
version gate before changing gates, prompts, or providers. Provider stubs are real
`command` providers (offline, deterministic), so the suite exercises the provider code
without a network or any real model. See [`evals/scenarios.py`](evals/scenarios.py).

## 12. Extension points

- A new provider: add a `TextProvider`/`ResearchProvider` subclass and a branch in
  `providers.build_*`.
- A new gate: a function in `gates.py` returning a decision, wired into `engine.process_repo`.
- Auto-apply research (`research_auto_apply`), pre-commit hooks, and a notification channel
  are deliberately unbuilt — research suggestions are the safe, human-in-the-loop default.
