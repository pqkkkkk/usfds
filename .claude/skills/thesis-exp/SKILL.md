---
name: thesis-exp
description: "State-driven workflow for thesis ML experiments in usfds-experiments. Use whenever the user sends short commands like \"thesis-exp iss-NNN\", \"thesis-exp iss-NNN run\", \"thesis-exp iss-NNN done\", or asks to plan, configure, execute (local/Colab CLI), analyze results, or extract academic findings for fraud detection models (XGBoost, Random Forest, FFNN, CNN, LSTM, GNN)."
---
# Thesis Experiment Workflow (`usfds-experiments`)

State-driven workflow for managing graduation thesis ML experiments in `usfds-experiments` centered on Notion. Reuses `usfds-core` (read-only) and runs on Local or Google Colab CLI (`google-colab-cli`).

## When to Use

- Short commands: `thesis-exp iss-NNN`, `thesis-exp iss-NNN run`, `thesis-exp iss-NNN done`.
- Planning, configuring (`configs/exp/`), writing thin model/preprocessing glue in `usfds-experiments/src/`, running `--env local|colab`, or analyzing `metrics.json` into Chapter 4 findings.

## Workspace Map (Source of Truth)

- **Notion Experiment Agent Context:** `https://app.notion.com/p/422b99c6a950803ea8d7cc1a6d3c1685`
- **Notion Experiment Board:** `https://app.notion.com/p/422b99c6a9508101a346dcd96dab0853` (data source: `collection://422b99c6-a950-8121-acf7-000b10e7e17c`)
- **Code & Outputs:** `usfds-experiments/` (`configs/exp/`, `src/usfds_experiments/`, `tests/`, `outputs/<exp_id>/`)
- **Shared Core (Read-Only):** `usfds-core/` (`MetricEvaluator`, `TemporalDataSplitter`, `ResamplerFactory`, schemas). Never edit `usfds-core/` inside `thesis-exp`; if a core bug/gap blocks an experiment, stop and report it as a separate USFDS engineering issue.
- **Downstream Report Target (Chapter 4):** `https://app.notion.com/p/422b99c6a95080f08b36e0c0a1fe3158`

## Mandatory Experimental & Git Standards

- **Reproducibility:** Pin `seed = 42` across `numpy`, `torch`, `scikit-learn`, `xgboost`, and resamplers (`set_global_seed(seed)`).
- **Anti-Leakage Splitting:** Always use `prepare_temporal_splits()` (3-way temporal split via `TemporalDataSplitter`). Fit all imputers, scalers, encoders, feature engineers, and resamplers strictly on `train` only. Tune thresholds (`best_f1`, `best_f2`) on `val` only; evaluate fixed thresholds on `test` via `MetricEvaluator`.
- **Standard Output (`metrics.json`):** `usfds_experiments/run.py` records `status`, `exp_id`, `run_key`, `dataset`, `model`, `variant`, `seed`, `smoke`, `device`, `git_commit`, `train_time_sec`, `infer_latency_ms`, `val_thresholds` (`default`, `best_f1`, `best_f2`), `test_ranking` (`pr_auc`, `roc_auc`, `precision_at_100`, `precision_at_0_2_recall`, `precision_at_k`, `recall_at_fpr_1pct`, `recall_at_fpr_5pct`), `test_default_05` (threshold metrics + ranking summary), `test_val_tuned_f1`, `test_val_tuned_f2` (`accuracy`, `precision`, `recall`, `f1_score`, `f2_score`, `mcc`, `confusion_matrix`), and `extra_meta`.
- **No Fabricated Numbers:** Only cite metrics actually present in `outputs/<exp_id>/*/{metrics.json,config_resolved.yaml}` or `§3 Raw Results`.
- **Git Branch & Commit:**
  - Default: work on branch `exp/iss-NNN` (branched from `main`). Work directly on `main` only if the user explicitly allows it for that task.
  - Auto-commit: commit `usfds-experiments/configs/exp/`, `usfds-experiments/src/`, `usfds-experiments/tests/`, and `usfds-experiments/outputs/<exp_id>/*/{metrics.json,config_resolved.yaml}` (`*.npy` and `artifacts/` are gitignored). Never touch `.plan/`, `CHANGELOG.md`, `docs/`, or other USFDS packages.

## State Machine (Command Router)

Lifecycle: **`Open` → `Planned` → `Run` → `Done`**

When the user sends `thesis-exp iss-NNN` (case-insensitive), query `Experiment Board` (`collection://422b99c6-a950-8121-acf7-000b10e7e17c`) for `Issue ID = "ISS-NNN"`, fetch the Issue page in full, and execute the stage matching its `Status`:

### Stage 1 — Plan & Prepare (`Status = "Open"`)

1. Read `§1 Issue & Hypothesis` on the Notion Issue page and inspect relevant code in `usfds-experiments/src/` and `usfds-core/` (read-only).
2. Create `exp/iss-NNN` branch (unless user explicitly allows `main`).
3. If the experiment needs new config options or thin adapter glue (e.g., wiring an existing `usfds-core` component):
   - Implement minimal changes in `usfds-experiments/src/` + focused tests in `usfds-experiments/tests/`.
   - Create `usfds-experiments/configs/exp/iss-NNN_<slug>.yaml`.
   - Verify with `.venv-exp/bin/python -m pytest -q -p no:cacheprovider usfds-experiments/tests`.
   - If datasets are available locally, run a quick `--smoke` check (`--env local --smoke`) to verify the YAML and pipeline end-to-end.
4. Write `§2 Plan & Runbook` on the Notion Issue page:
   - **Dataset & Split Design:** Datasets, fraud ratios, 3-way temporal split, anti-leakage checks.
   - **Model Matrix & Hyperparameters:** Controlled vs. varied variables (variants).
   - **Runbook:** Copy-paste commands for both Local (`--env local`) and Colab T4 (`--env colab --colab-session thesis-t4 --colab-gpu T4 --keep-session --resume`), plus expected `outputs/<exp_id>/` path.
   - **Expected Observations:** Concrete confirmation vs. refutation criteria for `§1` hypothesis.
5. Commit prepared config/code/tests on `exp/iss-NNN` (or `main` if allowed).
6. Update Notion `Status = "Planned"`.
7. Report concisely in chat: Issue link, summary of plan + YAML path, test/smoke status, and ask whether the user will run manually or wants the agent to run (`--env local` / `--env colab`).

### Stage 2 — Execute (when `Status = "Planned"` and execution is requested, or user runs manually)

- **If User asks Agent to run** (e.g. `thesis-exp iss-NNN run` or "chạy giúp tôi"):
  1. Run `.venv-exp/bin/python -m usfds_experiments.run --exp usfds-experiments/configs/exp/iss-NNN_<slug>.yaml --env <local|colab> ... --resume`.
  2. Verify all expected `outputs/<exp_id>/*/metrics.json` exist and have `status` in `{"completed", "skipped"}` with `smoke: false`.
  3. Commit `outputs/<exp_id>/*/{metrics.json,config_resolved.yaml}`, update `Results Path` and `Status = "Run"` on Notion.
  4. Proceed directly to Stage 3 (Analyze) unless the user asked to stop after execution.
- **If User runs manually:**
  - User executes the runbook command and either sets `Status = "Run"`, provides `metrics.json` / output path in chat, or pastes results into `§3 Raw Results`.
- **Guard:** If the user sends `thesis-exp iss-NNN` while `Status = "Planned"` without new results and without asking to run, remind them of the pending runbook in `§2` and ask whether to run automatically or wait for manual run.

### Stage 3 — Analyze & Findings (`Status = "Run"`, or `Status = "Planned"` with results provided)

1. Read `outputs/<exp_id>/*/{metrics.json,config_resolved.yaml}` (or `§3 Raw Results` / chat payload).
2. Populate/verify `§3 Raw Results` and `Results Path` on the Notion Issue page.
3. Write `§4 Findings & Review Hotspots` on the Notion Issue page:
   - **Decision & Debug Log:** What changed vs. baseline, bugs/anomalies encountered and root causes, why iteration stopped here.
   - **Comparative Metrics Table:** Cross-dataset, cross-model verified numbers (`PR-AUC`, `ROC-AUC`, `F1@0.5`, `F1@val`, `Recall@FPR=1%`, `Recall@FPR=5%`, `train_time_sec`, `infer_latency_ms`).
   - **Algorithmic Depth Analysis:** Why each model family performed as observed given data topology (tabular, imbalance, temporal, entity graph).
   - **Error & Trade-off Analysis:** FP/FN patterns, threshold sensitivity (`@0.5` vs `@best_f1` vs `@best_f2`), latency vs. PR-AUC trade-offs for USFDS.
   - **Review Hotspots:** 2–4 anomalies, leakage checks, or thesis defense questions to verify before locking.
4. Commit any analysis/output updates, ensure Notion `Status = "Run"` (ready for user review), and report the Notion link, Decision Log highlights, and Review Hotspots in chat.

### Stage 4 — Lock Done (`thesis-exp iss-NNN done`)

1. Apply any final user revisions to `§4 Findings & Review Hotspots`.
2. Set Notion `Status = "Done"` so `thesis-report` can cite the findings in Chapter 4.
3. Remind user if `exp/iss-NNN` branch is ready to merge into `main`.
