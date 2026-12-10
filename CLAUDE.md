# Agent Team

Skill `skills/agent-team/` (installed per host by `install.sh`) plus an opt-in live dashboard in `dashboard/` (Python stdlib, static HTML in `dashboard/static/`). See `README.md` for layout.

## Test
- `bash tests/check-agent-team.sh skills/agent-team`: static rules check (C1–C5, C7–C11)
- `python3 tests/parse-spec.py --test`: Input-rules parser against `tests/spec-cases.tsv`
- `python3 tests/test_check_run.py`: eval grader unit tests
- `python3 -m unittest discover dashboard/tests`: dashboard collector, store, server

## Evals (spend real money)
- Free: `python3 tests/eval/run-evals.py --list`, `--dry-run`
- Ask before running `python3 tests/eval/run-evals.py` (stop cases) or `--full` (spawns subagents, costs more)

## Install
- `bash install.sh --host claude` (link/unlink the skill for a host)

## Local-only files
- `PLAN.md`, `docs/`, `.claude/skills/impeccable/`, `.claude/agents/impeccable-*.md` are gitignored. Don't edit the impeccable files; they are a third-party install.
