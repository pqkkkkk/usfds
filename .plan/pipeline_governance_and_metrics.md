# Plan: Pipeline Governance, Artifact Contracts, AuthZ & TASK-105 Metrics

> **Status:** Done (`26-11-28`) — Supersedes `.plan/training_evaluation_metrics.md`
> **Issues:** `ISS-001`, `ISS-002`, `ISS-004`, `ISS-038`, `ISS-048`, `ISS-049`, `ISS-050`, `ISS-051`, `ISS-052`, `ISS-053`
> **Branch:** `main` (explicitly approved by user; zero Alembic DB migrations)

---

## 1. Context

Ten open defects span four interconnected gaps in the USFDS lifecycle:
1. **Training & Inference Artifact Contracts (`ISS-001`, `ISS-050`, `ISS-051`, `ISS-049`):** `TrainingRunExecutor` hardcodes `model.joblib` / `preprocessor.joblib` without writing a per-run manifest or bundling `PRE_PROCESSED` `fitted_pipeline.joblib` + dynamic `non_ml_columns` (`DOMAIN` `IDENTIFIER`). Inference duplicates FE work across rule/model branches, skips `fitted_pipeline.joblib` in batch/`zip` paths, and `plugins/register.py:48` retains a residual `main.py` check.
2. **Project Workloads, Rule Governance & Feature AuthZ (`ISS-048`, `ISS-002`, `ISS-053`, `ISS-052`):** `ProjectManagementService._check_active_workloads` uses `hasattr(..., "_runs")` and lacks `training_run_repo`/`detection_job_repo` wiring in API & worker providers; `DELETE /rules/{rule_id}` leaves orphaned audit risk unless soft-archived (`RuleStatus.ARCHIVED`) with `409 Conflict` when active or used by running jobs; `validate_rule_condition` rejects canonical mapped fields (`mapped.*`) and `model_score`/`model.*`; `feature_router` & `feature_service` lack `GrantScope.OWN` + anti-404-oracle and cross-project dataset validation.
3. **Presigned Staging Streaming (`ISS-004`, Option A):** `InferenceService._resolve_input_source` loads entire staged uploads into RAM (`read_bytes`/`write_bytes`), `training_service.py` deletes staged plugin zips before validation finishes, and `S3FileStorage.ensure_bucket()` lacks a 1-day lifecycle expiration rule for `uploads/`.
4. **TASK-105 Training Evaluation Metrics (`ISS-038`):** `MetricEvaluator`, `BuiltinModelTrainer`, `runner_template.py`, and the `usfds-web` Training Run & Model Hub views still expose legacy metrics (`youden_j`, `high_recall_90`, `high_recall_95`, `score_distribution`, `log_loss`, `ks_statistic`, `inference_latency_ms`) instead of the 11 domain-aligned fraud detection metrics (`mcc`, `precision_at_k`, `precision_at_0_2_recall`, `auc_pr_card`, `pr_curve_card`, `card_precision_at_k`, `cp_at_100`, `card_metrics_meta`).

---

## 2. Goal & Scope

- Deliver all 10 issues cleanly with **zero Alembic migrations**.
- Keep API/FE staging contracts intact (`ISS-004` Option A).
- Maintain strict `usfds-core` Clean Architecture (`P-04`), zero `pandas` in `metric_evaluator.py` (`INV-016`), and hook-based `usfds-web` layering (`INV-014`).

### 2.5 Design & Approach

```mermaid
flowchart LR
    subgraph Training["Training Run Execution (ISS-001, ISS-050, ISS-051, ISS-038)"]
        T1["Trainer / Plugin\nframework + artifact_format\n+ primary + exports"] --> T2["TrainingRunExecutor\nfail-fast primary check\n+ copy fitted_pipeline.joblib\n+ write artifact_manifest.json"]
        T2 --> T3["MetricEvaluator (NumPy)\n11 TASK-105 metrics\n+ card_ids & timestamps"]
        T2 --> T4["RoutingTrainingDispatcher\nstandard outputs + read_urls"]
    end
    subgraph Inference["Batch & Online Inference (ISS-001, ISS-049, ISS-050, ISS-004)"]
        I1["Staged Upload\nDuckDB stream validate\n+ save_file copy"] --> I2["Apply FE Once\nmodel_fe_df + shallow copy rule_fe_df"]
        I2 --> I3["Resolve Manifest\njoblib / xgboost_json / plugin_bundle_zip\n+ chain fitted_pipeline -> preprocessor\n+ drop dynamic non_ml_columns"]
    end
```

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> ACTIVE: PATCH /status ACTIVE
    ACTIVE --> INACTIVE: PATCH /status INACTIVE
    DRAFT --> ARCHIVED: DELETE or PATCH ARCHIVED (no active job)
    INACTIVE --> ARCHIVED: DELETE or PATCH ARCHIVED (no active job)
    ACTIVE --> ACTIVE: DELETE/ARCHIVE -> 409 RuleInUseError
```

**Contracts & Edge Cases:**
- `artifact_manifest.json` stores `schema_version`, `framework`, `primary_artifact`, `artifact_format`, `exports`, `companions` (`fitted_pipeline.joblib`, `preprocessor.joblib`, `feature_engineer.joblib`), and `non_ml_columns`. Inference falls back deterministically by extension for legacy `ModelVersion`s without a manifest.
- `RuleStatus.ARCHIVED` is excluded from default `GET /rules` (unless `status=ARCHIVED`), excluded from `ProjectManagementService` active rule counts / schema unlock blockers, and immutable on edit/status changes.
- `RuleExecutor._build_payload` exposes `model_score` and `model: {"score": ..., "fraud_probability": ...}` for dry-run parity.
- `MetricEvaluator` uses `min(k, n_day)` as denominator for `daily_avg` `precision_at_k` when `n_day < k`, resolves card ID via `card_id -> user_id -> customer_id -> client_id -> account_id` (only `null` when none exist), and drops `youden_j`, `high_recall_90`, `high_recall_95`, `score_distribution`, `log_loss`, `ks_statistic`, `inference_latency_ms`.

---

## 3. Files & Ownership

| Layer | Planned Files |
| --- | --- |
| `usfds-core` | `domain/entities/enums.py`, `domain/schemas/{training_payload,model_plugin,inference_payload,rule_schemas}.py`, `repositories/{base_training_run_repo,in_memory_repos}.py`, `storage/staging.py`, `services/data_management/ingestion.py`, `services/project_management/{project_service,schema_validator}.py`, `services/rule_engine/{manager,executor}.py`, `services/features/feature_service.py`, `services/preprocessing/preprocessing_service.py`, `services/training/**`, `services/inference/**` |
| `usfds-infra` | `database/repos/model.py`, `storage/s3_storage.py` |
| `usfds-server` | `providers/project.py`, `routers/{rule_router,feature_router}.py`, `schemas/rule_api_schemas.py` |
| `usfds-worker` | `handlers.py` |
| `usfds-web` | `hooks/{index,useRuleCatalog,useModelHub,useTrainingRunDetail}.ts`, `types/{rule,metrics,model}.ts`, `components/modules/{rule/RuleCatalogView,rule/RuleWorkspace,model/TrainingRunDetailView,model/ModelHubView}.tsx`, `tests/test_layering_guard.mjs` |
| `docs & tests` | `docs/arch/*`, `docs/features/detection/training/suc-spec.md`, `docs/issues/*`, `.plan/*`, package test suites |

---

## 4. Dependencies & Conflicts

Checked `.plan/BOARD.md`: `docs_dashboard_architecture_review` owns `docs_dashboard` files only — **PARALLEL-SAFE**.

### 4.5 System Invariant & Blast-Radius Impact

| Invariant / Principle | Impact & Mitigation |
| --- | --- |
| `P-04` (Clean Arch / no DuckDB in core services except `duckdb_io`) | `inference_service.py` calls `duckdb_io` + `ProjectSchemaValidator.validate_duckdb_view`; zero `import duckdb`. |
| `INV-016` (No `pandas` in evaluators / allowlist hygiene) | `metric_evaluator.py` uses pure NumPy + stdlib `datetime`; `inference_service.py` retains `import pandas` for `online_inference` so `PANDAS_IMPORT_ALLOWLIST` remains accurate. |
| `INV-014` (`usfds-web` layering `component -> hook -> api`) | Extracted `useRuleCatalog`, `useModelHub`, `useTrainingRunDetail` and shrank `COMPONENT_API_IMPORT_ALLOWLIST`. |
| `INV-006` / `INV-009` (AuthZ `OWN` scope + project ownership) | `feature_router.py` enforces `GrantScope.OWN` + 404 anti-oracle; `feature_service.py` verifies `dataset.project_id == project_id`. |
| `INV-015` (Doc sync) | Pre-approved edits to `docs/arch/`, `docs/features/`, `docs/issues/`, and `.plan/BOARD.md` tagged `[26-11-28]`. |

---

## 5. Acceptance Tests

1. **M1 (`ISS-048`, `ISS-002`, `ISS-053`, `ISS-052`):** Active `TrainingRun` blocks project delete/archive (`project_service`, `project_router`, `handlers`); `DELETE` & `PATCH ARCHIVED` soft-archive `DRAFT`/`INACTIVE` rules, return `409` for `ACTIVE` rules or projects with active `use_rules=True` jobs, hide from default list, auto-unlock schema on last dataset deletion; `validate_rule_condition` accepts `mapped.*` & `model_score`/`model.*` + dry-run parity; custom `("feature:read", GrantScope.OWN)` enforces ownership/anti-404-oracle and `dataset.project_id` match.
2. **M2 (`ISS-001`, `ISS-050`, `ISS-051`, `ISS-049`):** `TrainingRunExecutor` writes `artifact_manifest.json`, fails fast on missing primary artifact, propagates `PRE_PROCESSED` `fitted_pipeline.joblib` + dynamic `non_ml_columns`, exports `model.json` (`xgboost_json`); batch, online & `.zip` inference honor manifest, chain `fitted_pipeline -> preprocessor`, drop dynamic `non_ml_columns`, and run `apply_domain_feature_engineers` once; custom entrypoint zip flattening works without `main.py`.
3. **M3 (`ISS-004`):** `_resolve_input_source` streams DuckDB schema check and `save_file` copy without `read_bytes`; `training_service.py` retains staged plugin zip on validation failure and deletes on success; `S3FileStorage.ensure_bucket()` configures idempotent 1-day `uploads/` expiration lifecycle rule.
4. **M4 (`ISS-038`):** `MetricEvaluator` computes all 11 `TASK-105` metrics with pure NumPy, `min(k, n_day)` daily normalization, step-function AP-style `precision_at_0_2_recall`, card ID fallback chain, strict RFC 8259 JSON, and deletes legacy metrics (`BuiltinModelTrainer` + `runner_template.py`).
5. **M5 (Web UI):** `RuleCatalogView` Archive action + `ARCHIVED` filter/badge, read-only `ARCHIVED` in `RuleWorkspace`, `TrainingRunDetailView` inline `<svg>` PR curve + `TASK-105` KPIs + `useTheme().chartTokens`, `ModelHubView` `CP@100` / `P@100` / `Best MCC` with `—` fallback, hooks layering guard passing, Vitest + MSW + `build` + `lint` green.
6. **M6 (Docs & Review):** Full `./scripts/test.sh`, `usfds-web` build/lint/test, doc-sync `[26-11-28]`, independent `usfds-review` pass.

---

## 6. Milestones

- [x] **M1:** Project Workloads, Rule Archive, Rule Validation & Feature `OWN` AuthZ (`ISS-048`, `ISS-002`, `ISS-053`, `ISS-052`)
- [x] **M2:** Artifact Manifest, Companion Pipelines, Dynamic `non_ml_columns` & Single-pass FE (`ISS-001`, `ISS-050`, `ISS-051`, `ISS-049`)
- [x] **M3:** Presigned Staging Streaming & S3 1-Day Lifecycle (`ISS-004`)
- [x] **M4:** Training Evaluation Metrics `TASK-105` (`ISS-038`)
- [x] **M5:** Web UI (`ISS-002` Rule Archive + `ISS-038` Metrics UI + `INV-014` Hooks)
- [x] **M6:** Docs Sync, Full Test Suite & Independent Adversarial Review

---

## 7. Review Hotspots

- **Artifact manifest & dual-pipeline chaining (`C3`, `INV-009`):** `usfds-core/src/usfds_core/services/training/executor.py` (primary artifact fail-fast, `fitted_pipeline.joblib` copy, `artifact_manifest.json`, dynamic `non_ml_columns`), `usfds-core/src/usfds_core/services/inference/inference_service.py` (`_trace_model_version_lineage` separating `dataset_prep_artifact_path` vs `model_prep_artifact_path`, `online_inference`), and `usfds-core/src/usfds_core/services/inference/executor.py` (`resolve_artifact_format`, `apply_dataset_pipeline`, single-pass FE `model_fe_df` + shallow copy `rule_fe_df`).
- **Rule Archive & Validation (`ISS-002`, `ISS-053`, `INV-011`):** `usfds-core/src/usfds_core/services/rule_engine/manager.py` (`RuleInUseError`, soft-archive `RuleStatus.ARCHIVED`, immutability), `usfds-server/src/usfds_server/routers/rule_router.py` (`409` mapping & `rule:delete` gating on `PATCH ARCHIVED`), `usfds-core/src/usfds_core/services/project_management/schema_validator.py` (`validate_rule_condition` canonical mapped + `model_score`), and `usfds-core/src/usfds_core/services/rule_engine/executor.py` (dry-run `model_score`).
- **Project Workloads & Feature `OWN` AuthZ (`ISS-048`, `ISS-052`, `INV-003`):** `usfds-infra/src/usfds_infra/database/repos/model.py` (`list_active_by_project`), `usfds-core/src/usfds_core/services/project_management/project_service.py`, `usfds-server/src/usfds_server/routers/feature_router.py` (`GrantScope.OWN` + DAG catalog filter + 404 anti-oracle), and `usfds-core/src/usfds_core/services/features/feature_service.py` (`dataset.project_id` check).
- **Staging Streaming & S3 Lifecycle (`ISS-004`):** `usfds-core/src/usfds_core/storage/staging.py`, `usfds-core/src/usfds_core/services/inference/inference_service.py` (`_resolve_input_source` via `duckdb_io` + `save_file`), `usfds-core/src/usfds_core/services/training/training_service.py` (post-validation zip cleanup), and `usfds-infra/src/usfds_infra/storage/s3_storage.py` (`ensure_bucket` 1-day `uploads/` expiration rule).
- **TASK-105 Pure-NumPy Metrics (`ISS-038`, `INV-016`, `INV-013`):** `usfds-core/src/usfds_core/services/training/evaluators/metric_evaluator.py`, `builtin_trainer.py`, `plugins/runner_template.py`, and `usfds-web/src/components/modules/model/{TrainingRunDetailView,ModelHubView}.tsx` + `usfds-web/src/hooks/*`.
- **Adversarial Review Verdict (`usfds-review`):** `PASS WITH NOTES` — all `core`/`infra`/`server`/`worker`/`cli` suites pass; `usfds-web` build/lint/layering guard and all M5 Vitest tests pass; two pre-existing Windows Node 24/jsdom/MSW blob-stream tests (`projectScopedApi.test.ts` and `DatasetHubView.test.tsx`) fail independently of this diff (`TypeError: object.stream is not a function`).
