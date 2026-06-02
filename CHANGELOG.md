# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

### Security
- The LLM only ever receives `--stat`/`--name-status` (filenames + line counts), never the
  diff body, enforced structurally in `message.py`.
- All path-reading git commands use `-c core.quotepath=false`; push never `--force`s.

[Unreleased]: https://github.com/crhan/smart-autocommit/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/crhan/smart-autocommit/releases/tag/v0.1.0
