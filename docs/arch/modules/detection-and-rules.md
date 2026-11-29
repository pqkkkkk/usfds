# Module 4 — Detection Inference & Rule Engine
<!-- [26-11-27] Created. [26-11-28] English rewrite; bug details moved to issues. [26-11-29] Updated Rule archive/unarchive lifecycle and archived-resource detection guards (ISS-065). -->

## 1. Responsibility & boundary
- **Does:**
  - Manages JsonLogic business rules (`Rule` + immutable `RuleVersion`) and backtests them (`RuleExecutor.backtest_dataframe` via BullMQ `rule_backtest`).
  - Orchestrates hybrid fraud detection (`InferenceService.start_detection_job` + `BatchInferenceExecutor`): optional `APPROVED` `ModelVersion` + snapshot of `ACTIVE` `RuleVersion`s, decided by `BR-DT-07`.
  - Paginates and exports prediction results with DuckDB over `predictions.parquet` (`prediction_results.py`).
  - Triggers the warehouse fact write (best effort) after a job is `COMPLETED`.
- **Does not:** manage cases; check `EntityBlacklist` during rule evaluation or batch scoring. `BatchInferenceExecutor` never touches the DB (`INV-005`).

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| Rule catalog | `rules`, `rule_versions` | Each `condition` / `action` edit creates a new immutable `RuleVersion`. `ACTIVE` requires a locked (`BR-PM-04`) and valid (`BR-PM-05`) `project.raw_schema`. |
| Detection jobs | `detection_jobs` | Holds `summary_metrics`, `input_path`, `output_path`, `score_threshold`, `use_rules`. |
| Inference files | `datasets/{project_id}/inferences/inputs/{job_id}/...`, `datasets/{project_id}/inferences/{target}/{job_id}/predictions.parquet` | `predictions.parquet` feeds `ProjectWarehouse.write_job_facts` and `CaseService.intake`. |

## 3. Shared contracts

- **`predictions.parquet`:** input columns + `model_score`, `fraud_probability`, `triggered_rules`, `triggered_rule_details`, `raw_attributes`, `rule_action`, `final_action`, `is_flagged`, `prediction`.
- **Hybrid decision (`BR-DT-07`, `INV-013`):** `Rule REJECT` → `REJECT`; else `Rule REVIEW` or `(has_model and model_score >= score_threshold)` → `REVIEW`; else `ALLOW`. `is_flagged = 1` for `REJECT` / `REVIEW`.
- **JsonLogic evaluation payload & validation:** `BatchInferenceExecutor` exposes `mapped.*`, `enriched.*`, and `"model_score"` / `"model": {"score", "fraud_probability"}`; `RuleExecutor._build_payload` exposes `"model_score"` / `"model"` for dry-run parity. `validate_rule_condition` (`BR-PM-05`) accepts canonical mapped columns (bare and `mapped.*`/`mapped_features.*`) plus `model_score` / `model.score` / `model.fraud_probability`. <!-- [26-11-28] -->
- **Artifact dependency on module 3 (`C3`):** for model jobs, `InferenceService` looks for `artifact_manifest.json`, companion `fitted_feature_engineers.joblib`, `fitted_pipeline.joblib`, and `column_mapping.json` in the run folder first, then falls back to lineage `TrainingRun → RunDataset → DatasetArtifact`. Single-pass FE computes `apply_domain_feature_engineers` once (`model_fe_df` + shallow copy `rule_fe_df`). <!-- [26-11-28] -->

## 4. State machine & critical flow

```mermaid
flowchart LR
    RAW["Input RAW\n(validate raw_schema)"] --> PREP["Dual-schema rename\n+ fitted FE\n+ rule enriched features"]
    PREP --> SCORE["Model scoring\n(.zip plugin / .joblib builtin)"]
    SCORE --> RULE["JsonLogic ACTIVE rules\n(snapshot)"]
    RULE --> DEC["Hybrid decision\n(BR-DT-07)"]
    DEC --> OUT["predictions.parquet"]
    OUT -->|"post-completion\nbest effort"| WH["ProjectWarehouse\nwrite_job_facts()"]
```

- **`RuleStatus`:** `DRAFT ↔ ACTIVE ↔ INACTIVE`; `DRAFT | INACTIVE ↔ ARCHIVED` via `POST /v1/rules/{id}/{archive,unarchive}` (`rule:archive`; legacy `DELETE /v1/rules/{id}` removed). Saves/restores `archived_from_status` (legacy `NULL` → `INACTIVE`), read-only while `ARCHIVED`, hidden from default list (`include_archived=false`); archiving blocked `409` if `ACTIVE` or active `use_rules=True` job exists. <!-- [26-11-29] -->
- **`DetectionJobStatus`:** `PENDING → RUNNING → COMPLETED | FAILED | CANCELLED` (immutable execution/audit history; `start_detection_job` rejects archived `Project`, `Dataset`, or `ModelVersion` with `409`/`400`). <!-- [26-11-29] -->

## 5. Known traps & code / spec map
- Legacy `Deployment` / `Pipeline` flows (`online_inference`, `batch_inference`) still exist next to the current `start_detection_job` flow; `DetectionJob.deployment_id` temporarily stores `model_version_id`.
- Resolved `[26-11-28]`: `ISS-053` (canonical mapped + `model_score` rule validation & dry-run parity), `ISS-049` (single-pass FE in batch inference), `ISS-002` (`RuleStatus.ARCHIVED` soft-archive + `409` conflict guard). <!-- [26-11-28] -->
- **Code:** `usfds-core/src/usfds_core/services/{inference,rule_engine}/`, `usfds-server/src/usfds_server/routers/{detection,rule}_router.py`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_batch_inference`, `handle_rule_backtest`).
- **Spec:** [`detection/inference/suc-spec.md`](../../features/detection/inference/suc-spec.md), [`detection/rule_management/suc-spec.md`](../../features/detection/rule_management/suc-spec.md), [`detection/user-flow-and-ui-design.md`](../../features/detection/user-flow-and-ui-design.md). <!-- [26-11-28] -->
