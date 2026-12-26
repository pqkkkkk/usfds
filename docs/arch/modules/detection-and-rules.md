# Module 4 — Detection Inference & Rule Engine
<!-- [26-11-27] Created. [26-11-28] English rewrite. [26-11-29] Rule archive lifecycle (ISS-065). [26-12-03] Fixed /api/v1/ path, removed Resolved line, deduplicated BR-DT-07/C3/state-machines to 02, noted prediction_results pandas allowlist status. [26-12-06] Documented auto-registration of uploaded inference files into Dataset(INFERENCE, PENDING_LABELS) for label feedback loop. [26-12-23] ISS-079: Pluggable 3-layer Detection Decision Engine (M1..M5, H1..H4, RuleVersion.risk_weight, EntityBlacklist snapshot, Project default decision policy). [26-12-26] ISS-083/084/087/088: Hybrid DuckDB/PyArrow rule backtest (sql_compiler.py), enriched.<key> validator hint, DetectionJob idempotency_key/policy_fingerprint, selective projection in BatchInferenceExecutor. -->

## 1. Responsibility & boundary
- **Does:**
  - Manages JsonLogic business rules (`Rule` + immutable `RuleVersion` with `risk_weight` 0–100) and backtests them via BullMQ `rule_backtest` (`RuleExecutor.backtest_from_storage` uses 0-pandas DuckDB SQL pushdown via `sql_compiler.py` → streamed PyArrow `iter_batches(20_000)` → chunked `backtest_dataframe` fallback when stateful feature materialization is needed, `ISS-083`). <!-- [26-12-23] [26-12-26] -->
  - Orchestrates hybrid fraud detection (`InferenceService.start_detection_job` + `BatchInferenceExecutor` + pure `DecisionEngine` (`0 pandas`, `0 DB`) in `services/inference/decision_engine/`): $M \ge 0$ `APPROVED` `ModelVersion`s aggregated via `M1..M5`, snapshot of `ACTIVE` `RuleVersion`s, and `ACTIVE` `EntityBlacklist` snapshot (`INV-010` canonical lookup), combined via `H1..H4` (`BR-DT-07`). Supports Project-level default policy (`GET/PUT /api/v1/projects/{id}/decision-policy`, inherited by jobs and `auto_detect`, `P-01`), optional `Idempotency-Key` header/body (`UQ(project_id, idempotency_key)`, same-owner guard per `INV-003`), and in-flight duplicate detection (`409` via `policy_fingerprint`, `ISS-088`). `BatchInferenceExecutor._evaluate_hybrid_decisions` projects only columns referenced by active rules/blacklist (avoiding full `to_dict(orient="records")` & fragmentation), writes `raw_attributes` only for flagged rows under 2M cells (router falls back to Parquet columns), and streams output via `upload_file` (`ISS-087`, `ISS-088`). When scoring an uploaded `input_file_path` (CSV/Parquet), automatically registers a `Dataset(purpose=INFERENCE, training_readiness=PENDING_LABELS)` + `RAW` `DatasetArtifact` (`detection_jobs.target_artifact_id`) to anchor the closed-loop label feedback pipeline. <!-- [26-12-06] [26-12-23] [26-12-26] -->
  - Paginates and exports prediction results with DuckDB over `predictions.parquet` (`prediction_results.py`).
  - Triggers warehouse fact write and non-blocking graph/OLAP syncs (best effort) after a job is `COMPLETED`.
- **Does not:** manage cases directly during batch scoring (`BatchInferenceExecutor` and `DecisionEngine` never touch the DB, reading only point-in-time `EntityBlacklist` snapshots passed in `BatchInferencePayload`, `INV-005`). <!-- [26-12-23] -->

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| Rule catalog | `rules`, `rule_versions` | Each `condition` / `action` / `risk_weight` edit creates a new immutable `RuleVersion`. `ACTIVE` requires locked (`BR-PM-04`) and valid (`BR-PM-05`) `project.raw_schema`. <!-- [26-12-23] --> |
| Detection jobs | `detection_jobs` | Holds `summary_metrics`, `input_path`, `output_path`, `target_artifact_id` (links back to `DatasetArtifact` / auto-registered `INFERENCE` dataset), `score_threshold`, `use_rules`, `decision_policy` (`DecisionPolicyConfig` snapshot), `idempotency_key` (`UQ(project_id, idempotency_key)`), and `policy_fingerprint` (indexed). <!-- [26-12-06] [26-12-23] [26-12-26] --> |
| Inference files | `datasets/{project_id}/inferences/inputs/{job_id}/...`, `datasets/{project_id}/inferences/{target}/{job_id}/predictions.parquet` | `predictions.parquet` feeds `ProjectWarehouse.write_job_facts` (`C5`) and `CaseService.intake`; uploaded `input_file_path` also links to `RAW` `dataset_artifacts` for label feedback sync. <!-- [26-12-06] --> |

## 3. Shared contracts

- **`predictions.parquet`:** input columns + `model_score`, `fraud_probability`, `triggered_rules`, `triggered_rule_details` (includes `risk_weight`), `raw_attributes` (flagged rows under 2M cells; `None` otherwise with router Parquet fallback <!-- [26-12-26] -->), `rule_action`, `final_action`, `is_flagged`, `prediction`, plus additive Decision Engine trace columns (`model_scores_breakdown`, `rule_risk_score`, `unified_risk_score`, `watchlist_hit`, `decision_trace`) carried into `Case.decision_evidence` (`send-to-investigation`). <!-- [26-12-23] -->
- **JsonLogic evaluation payload & validation:** `BatchInferenceExecutor` exposes `mapped.*`, `enriched.*`, and `"model_score"` / `"model": {"score", "fraud_probability", "ensemble_score", "<sanitized_model_name>": {"score", "calibrated_score"}}`; `RuleExecutor._build_payload` exposes `"model_score"` / `"model"` for dry-run parity. `validate_rule_condition` (`BR-PM-05`) accepts canonical mapped columns (bare and `mapped.*`/`mapped_features.*`), active Feature Management keys via `enriched.<feature_key>` (returning an actionable HTTP `400` hint when a bare active feature name is passed, `ISS-084`), plus `model_score`, `model.score`, `model.fraud_probability`, `model.ensemble_score`, and `model.<name>.score`/`.calibrated_score`. <!-- [26-12-23] [26-12-26] -->
- **Artifact dependency on module 3 (`C3` in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)):** for multi-model jobs, `InferenceService` validates & traces every `DecisionModelEntry` (`INV-002`) and builds per-model `InferenceModelSpec` (`C3`), reusing isolated `InferenceWorkspace` per model and caching domain FE transforms when models share the same `fe_artifact_path`. Single-model/legacy jobs preserve exact `BR-DT-07` parity (`H1`). <!-- [26-12-23] -->

## 4. State machine & critical flow

```mermaid
flowchart LR
    RAW["Input RAW\n(validate raw_schema)"] --> PREP["Per-model dual-schema\n+ cached FE & preprocessing"]
    PREP --> SCORE["0..N Model scoring + Layer 1\n(M1..M5 Aggregation)"]
    SCORE --> RULE["Blacklist snapshot + Layer 2\n(JsonLogic rules & risk_weight)"]
    RULE --> DEC["Layer 3 Hybrid policy\n(H1..H4 + ALLOW gate)"]
    DEC --> OUT["predictions.parquet"]
    OUT -->|"post-completion\nbest effort"| WH["ProjectWarehouse\nwrite_job_facts()"]
```

- **`RuleStatus` & `DetectionJobStatus`:** canonical transitions & archive guards (`POST /api/v1/rules/{id}/{archive,unarchive}`, `rule:archive`) live in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines) and `INV-011`.

## 5. Known traps & code / spec map
- Legacy `Deployment` / `Pipeline` flows (`online_inference`, `batch_inference`) still exist next to `start_detection_job`; `DetectionJob.deployment_id` temporarily stores `model_version_id`.
- `prediction_results.py` uses DuckDB for queries/exports, but still retains a legacy `.df()` entry in `PANDAS_IMPORT_ALLOWLIST` (`INV-016`, `ISS-055`).
- **Code:** `usfds-core/src/usfds_core/services/{inference,rule_engine}/`, `usfds-server/src/usfds_server/routers/{detection,rule}_router.py`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_batch_inference`, `handle_rule_backtest`).
- **Spec:** [`detection/inference/suc-spec.md`](../../features/detection/inference/suc-spec.md), [`detection/rule_management/suc-spec.md`](../../features/detection/rule_management/suc-spec.md), [`detection/user-flow-and-ui-design.md`](../../features/detection/user-flow-and-ui-design.md).
