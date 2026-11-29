# USFDS Experiments — Agent Instructions

> Read `usfds-experiments/README.md` and skill `.agents/skills/thesis-exp/SKILL.md` before working in `usfds-experiments/`.

## Workflow Override

Tasks inside `usfds-experiments/` (or invoked with `thesis-exp iss-NNN`) follow a **separate experiment lifecycle** instead of the main USFDS engineering workflow (`usfds-plan`, `usfds-task-workflow`, `usfds-review`):

- **Source of Truth:** Notion [Agent Context](https://app.notion.com/p/422b99c6a950803ea8d7cc1a6d3c1685) and [Experiment Board](https://app.notion.com/p/422b99c6a9508101a346dcd96dab0853).
- **Lifecycle:** `Open` → `Planned` → `Run` → `Done` (see `.claude/skills/thesis-exp/SKILL.md`).
- **Do NOT touch:** `.plan/`, `CHANGELOG.md`, `docs/`, `usfds-core/`, `usfds-infra/`, `usfds-server/`, `usfds-worker/`, `usfds-web/`. Treat `usfds-core/` as read-only reuse.

## Commands

```bash
# Unit & protocol tests
.venv-exp/bin/python -m pytest -q -p no:cacheprovider usfds-experiments/tests

# Local smoke / full run
.venv-exp/bin/python -m usfds_experiments.run --exp usfds-experiments/configs/exp/<file>.yaml --env local [--smoke] [--resume]

# Google Colab T4 CLI run
.venv-exp/bin/python -m usfds_experiments.run --exp usfds-experiments/configs/exp/<file>.yaml --env colab --colab-session thesis-t4 --colab-gpu T4 --keep-session --resume
```

## Git Rules

- Default branch: `exp/iss-NNN` (or work directly on `main` only when explicitly permitted by the user).
- Auto-commit `configs/exp/`, `src/usfds_experiments/`, `tests/`, and `outputs/<exp_id>/*/{metrics.json,config_resolved.yaml}`.
- Coding style: tabs for indentation in Python, no semicolons, minimal diff.
