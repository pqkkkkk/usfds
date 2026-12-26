# 02 — Data Flows, Shared Contracts & State Machines
<!-- [26-11-27] Created. [26-11-28] English rewrite; ISS references. [26-11-29] Archive-only lineage (ISS-065). [26-11-30] Pluggable Graph & OLAP engines (ISS-066, ISS-067). [26-12-03] Fixed /api/v1/ archive endpoints, removed INV-012/013 tags, trimmed inline date comments. [26-12-06] Added closed-loop label feedback sync (watermark-driven), DatasetPurpose/TrainingReadiness, and LabelFeedbackJob state machine. [26-12-12] Added System Maintenance & Storage Engine Migration state machine (ISS-074). [26-12-13] ISS-076: Documented 9 pure DB-free executors, raw_schema FOR UPDATE lock, and Phase 2 ProjectWarehouse write (C5). -->

Maps the functional process and data process designs onto the flows that run in code, and names the **5 cross-module contracts** where a local change most easily breaks another module silently.

## 1. Flow A — Training (data prep → features → model registry)

**Two-tier data preparation** (decision: [`docs/features/critical_changes.md`](../features/critical_changes.md)): data management stops at feature-rich data that **keeps identifiers and time** (`event_id`, `user_id`, `timestamp`); model-family-specific math (tabular / sequence / graph) belongs to training.

```mermaid
flowchart LR
    U["Upload RAW\n(CSV/Parquet)"] --> ING["DatasetIngestionService\n(DuckDB: lock/validate\nProjectRawSchema)"]
    SRC["External source pull / Banking Push\n(SourceIngestionService, ISS-070)"] -->|"staged Parquet / file"| ING
    ING -->|"RAW artifact"| MAP["DataMappingService\n(DuckDB: canonical columns\n+ metadata snapshot)"]
    MAP -->|"MAPPED\nmapped.parquet"| FE["FeatureEngineeringService\n(temporal split -> cleanser\n-> CompiledFeaturePipeline)"]
    FE -->|"FEATURE_ENGINEERED\ntrain/test + fitted_fe.joblib"| TR["TrainingOrchestration\n& TrainingRunExecutor\n(local / BullMQ / Modal)"]
    FE -.->|"optional legacy"| PP["PreprocessingService\n(PRE_PROCESSED)"]
    PP -.-> TR
    TR -->|"artifact + checksum\n+ companion FE/mapping"| MV["ModelVersion\n(CANDIDATE -> APPROVED)"]
```

Guard points:
1. **Schema lock at ingestion (`BR-PM-01..03`):** the first RAW dataset locks `Project.raw_schema` (version 1); `DatasetIngestionService.finalize_import` acquires `get_by_id_for_update` on `Project` before locking `raw_schema` to eliminate concurrent first-import races (`ISS-076`) <!-- [26-12-13] -->. Later uploads may miss at most one column (the label, for inference) and extra columns are dropped.
2. **Temporal split before fit (anti-leakage, `INV-009`):** train/test is split by event time **before** fitting `StandardDataCleanser`, `TARGET_RATE` encoders and `CompiledFeaturePipeline`. `train_history_tail` (≤ 200k rows) is stored in `fitted_feature_engineers.joblib` for causal rolling features at test / inference time.
3. **Executors never touch the DB (`INV-005`, `P-03`):** all 9 pure compute executors (`DataIngestionExecutor`, `SchemaMappingExecutor`, `FeatureEngineeringExecutor`, `PluginDryRunExecutor`, `RuleExecutor.backtest_from_storage`, `TrainingRunExecutor`, `BatchInferenceExecutor`, and `DuckDBLabelFeedbackMaterializer` for feedback sync & dataset combine) accept only serializable DTOs + `IFileStorage` (or `PresignedUrlStorage` on remote compute) with zero repository or session dependencies; Phase 3 services finalize DB state idempotently (`ISS-076`) <!-- [26-12-13] -->.

## 2. Flow B — Inference → Investigation → Insight

```mermaid
flowchart LR
    IN["Batch input RAW\n(artifact / upload)"] --> INF["BatchInferenceExecutor\n(dual-schema rename\n+ FE + rule features)"]
    MV["APPROVED ModelVersion\n+ companion FE/mapping"] --> INF
    RL["ACTIVE RuleVersions\n(JsonLogic snapshot)"] --> INF
    INF -->|"hybrid decision\nBR-DT-07"| PRED["predictions.parquet"]
    PRED -->|"Phase 2 streamed DuckDB write<br/>(post-commit fallback)"| WH["ProjectWarehouse\nfact_transactions/job_{jid}.parquet"]
    PRED -->|"case intake\n(REVIEW/REJECT)"| CASE["CaseService\n(fraud_cases, blacklist,\naudit_logs)"]
    WH -->|"dedup latest event_id\n(or ClickHouse sync)"| IR["SqlInsightEngine\nvia IAnalyticEngineProvider\n(DuckDB / ClickHouse)"]
    CASE -->|"v_cases\nVERIFIED_CASE"| IR
    WH -->|"bipartite load / JOB_GRAPH_SYNC"| GR["NetworkGraphService<br/>(LadybugDB :memory: | Apache AGE)"]
    CASE -->|"LiveRiskOverlay"| GR
```

Business guard points:
1. **Configurable 3-layer Decision Engine (`BR-DT-07`, `P-02`, `ISS-079`):** `BatchInferenceExecutor` delegates row decisions to `DecisionEngine` (`0 pandas`, `0 DB`) across `EntityBlacklist` pre-screening snapshot (always wins `REJECT`), Layer 1 multi-model aggregation (`M1 WEIGHTED_AVERAGE`, `M2 THRESHOLD_CALIBRATED`, `M3 MAX_RISK`, `M4 MAJORITY_VOTING`, `M5 CHAMPION_CHALLENGER` over $M \ge 0$ models), Layer 2 `ACTIVE` JsonLogic rules (`RuleVersion.risk_weight` 0–100 + `model.<name>.score` vars), and Layer 3 hybrid fusion (`H1 PRIORITY_WATERFALL` preserving legacy behavior, `H2 UNIFIED_RISK_SCORE`, `H3 MATRIX_2D`, `H4 RULE_AST_ONLY`, plus `RuleAction.ALLOW` exemption with optional extreme ML override). `Project.default_decision_policy` supplies defaults for jobs and `auto_detect` (`P-01`). `is_flagged = 1` for `REJECT` / `REVIEW`. <!-- [26-12-23] -->
2. **Re-scan dedup (`ProjectWarehouse.load_fact_table`):** across many `job_*.parquet`, keep the latest record per `event_id` (`scanned_at DESC, job_id DESC`).
3. **Ground-truth precedence in insight:** `VERIFIED_CASE` (resolved `fraud_cases`) > `DATASET_FALLBACK` (`dataset_label` from input) > `UNVERIFIED`.
4. **Live overlay & pluggable graph sync:** graph structure `User ↔ {Device, IpAddress, Card, Merchant}` is served by `IGraphEngineProvider` (`LadybugGraphEngine` on-demand LRU+TTL cache or persistent `ApacheAgeGraphEngine` synced via non-blocking `JOB_GRAPH_SYNC` with daily `day_bucket` edges & `project_id` isolation); `Case` and `EntityBlacklist` state is overlaid at query time.
5. **Closed-loop label feedback (`LabelFeedbackPoller` → `JOB_LABEL_FEEDBACK_SYNC`):** uploaded batch inference files auto-register `Dataset(INFERENCE, PENDING_LABELS)` + `RAW` artifact (`target_artifact_id`). `LabelFeedbackPoller` polls composite watermarks over `fraud_cases` (zero write hooks in `CaseService`) and enqueues append-only `LabelFeedbackJob` records. `DuckDBLabelFeedbackMaterializer` (`0 pandas`) applies pluggable unflagged + readiness policies (`system_settings`) using latest resolved/reopened verdicts, materializes an immutable child `MAPPED` artifact (`parent_artifact_id`), transitions `PENDING_LABELS → READY` once ready (or via manual promote), and supports combining `READY` datasets into new `TRAINING` datasets (`LabelFeedbackSyncService.combine_datasets`). <!-- [26-12-06] -->

## 3. Shared contracts `C1–C5`

When a change touches one of these, check **every** producer and consumer listed.

| # | Contract | Producer | Consumers | Core rule |
|---|---|---|---|---|
| **C1** | System column metadata & `non_ml_columns` | `SystemColumnMetadataService` (5 immutable `CORE` columns `event_id`, `timestamp`, `amount`, `user_id`, `label` + `DOMAIN` columns), snapshotted into the `MAPPED` artifact | Data mapping, feature compiler, preprocessing, built-in trainer, batch inference, warehouse, rule executor | Canonical column lookup only via `resolve_canonical_column()` (`INV-010`). Feature vectors exclude every column whose snapshot `ml_role != FEATURE` (`INV-009`, dynamic `non_ml_columns` threaded through training & inference). |
| **C2** | `DatasetArtifact.output_paths` & lineage | Ingestion, mapping, feature engineering, preprocessing | Training orchestration, inference, dataset export | Fixed keys per stage: `RAW={raw}`, `MAPPED={mapped}`, `FEATURE_ENGINEERED={train, fitted_engineers, [test]}`, `PRE_PROCESSED={train, test, pipeline}`. `parent_artifact_id` forms the lineage chain. |
| **C3** | Model artifact & companion bundle | `TrainingRunExecutor`, `RoutingTrainingDispatcher` | Training orchestration, inference, batch inference, Modal provider | Trainers/plugins declare `framework`, `artifact_format`, `primary_artifact_filename`, and optional `export_artifacts` (`BUILTIN` tabular → `model.joblib` + `preprocessor.joblib`, plus `model.json` for XGBoost; `BUILTIN` deep (`ffnn`, `cnn`, `lstm`, `gnn_*`) → `model.joblib` with `artifact_format=frame_model_joblib`, self-preprocessing frame model scored on the full `FEATURE_ENGINEERED` batch with identifiers kept and label dropped; `SCRIPT` → `model_bundle.zip`). Run folder persists immutable `artifact_manifest.json`, sibling `fitted_feature_engineers.joblib`, optional `fitted_pipeline.joblib` (copied from `PRE_PROCESSED`), `column_mapping.json`, and dynamic `non_ml_columns`; inference dispatches loader by manifest (with legacy extension fallback). |
| **C4** | Binary label normalization (`0` / `1`) | `domain/schemas/label_normalization.py`, `DataMappingService` | Training, rule backtest, warehouse (`dataset_label`), insight engine | One shared normalizer: auto-detect (`0/1`, `true/false`, `yes/no`, `fraud/legit`) + explicit `positive_label_values` / `negative_label_values`; unmappable values fail fast, never silently become `0` (`INV-010`). |
| **C5** | Project fact warehouse schema | `BatchInferenceExecutor` (Phase 2 primary) / `ProjectWarehouse` (post-commit fallback & Insight bootstrap) <!-- [26-12-13] --> | Insight engine, network graph, behavior profile | Append-only `warehouse/{pid}/fact_transactions/job_{jid}.parquet` written non-blocking during Phase 2 (`warehouse_facts_written`; post-commit worker fallback / first-read bootstrap if skipped): core columns + optional entity columns (`device_id`, `ip_address`, `card_id`, `merchant_id`, `merchant_category`). Schema changes must stay backward compatible (`union_by_name=true`). |

## 4. State machines

Canonical lifecycle transitions and archive guards (`INV-011`) across all entities:

| Entity | Status field | Valid transitions | Key constraints |
|---|---|---|---|
| Project | `ProjectStatus` | `ACTIVE ↔ ARCHIVED` | Archive-only (`POST /api/v1/projects/{id}/{archive,unarchive}`, `project:archive`). Blocked `409` while active jobs/runs exist. Archiving preserves child statuses and blocks writes/runs under the project (`409`). `raw_schema` resets only with 0 datasets (active or archived), 0 rules (active or archived), 0 detection jobs (`BR-PM-03`). |
| Dataset | `DatasetStatus` (+ `DatasetPurpose`, `TrainingReadiness`) <!-- [26-12-06] --> | `ACTIVE ↔ ARCHIVED`; `INFERENCE`: `PENDING_LABELS ↔ READY` (auto feedback or manual promote; demoted on reopen) <!-- [26-12-06] --> | Archive-only (`POST /api/v1/datasets/{id}/{archive,unarchive}`, `dataset:archive`). Blocked `409` while active training/detection workloads or active `PENDING`/`RUNNING` `LabelFeedbackJob` reference it. Preserves S3 artifacts; hidden from default list (`include_archived=false`); archived datasets cannot be mapped, engineered, trained, or scanned. `PENDING_LABELS` datasets cannot start training (`BR-DM-FB`) or be selected as combined training sources. <!-- [26-12-06] --> |
| Dataset artifact | `PipelineStage` + `ValidationStatus` | `RAW → MAPPED → FEATURE_ENGINEERED [→ PRE_PROCESSED]` | Each stage creates a new artifact pointing to its parent; never overwrites. |
| Feature / FeatureSet | `FeatureStatus` / `FeatureSetStatus` | `Feature`: `DRAFT ↔ ACTIVE`, `DRAFT \| ACTIVE ↔ ARCHIVED`; `FeatureSet`: `ACTIVE ↔ ARCHIVED` | Archive-only (`POST /api/v1/{features,feature-sets}/{id}/{archive,unarchive}`, `feature:archive`). `Feature` saves/restores `archived_from_status` (legacy `NULL` → `DRAFT`). Blocked `409` for built-ins, features with dependents, in a `FeatureSet`, or used by an `ACTIVE` rule. |
| Model | `ModelStatus` | `ACTIVE ↔ ARCHIVED` | Archive-only (`POST /api/v1/training/models/{id}/{archive,unarchive}`, `model:archive`, or `model_builtin:manage` for global built-ins). Blocked `409` for active training runs, active detection jobs, or models with any `APPROVED` version. |
| ModelVersion | `ModelVersionStatus` | `DRAFT \| CANDIDATE → APPROVED → DEPRECATED`; non-`APPROVED` `↔ ARCHIVED` | `APPROVED` requires the artifact to exist and match SHA-256; several versions may be `APPROVED` at once. Archive-only (`POST /api/v1/training/models/{mid}/versions/{vid}/{archive,unarchive}`, `model:archive`) saves/restores `archived_from_status` (legacy `NULL` → `DEPRECATED`); `APPROVED` or active-job versions blocked `409`; preserves S3 artifacts. |
| Rule | `RuleStatus` | `DRAFT ↔ ACTIVE ↔ INACTIVE`; `DRAFT \| INACTIVE ↔ ARCHIVED` | `ACTIVE` only after `project.raw_schema` is locked (`BR-PM-04`) and condition is valid (`BR-PM-05`). Archive-only (`POST /api/v1/rules/{id}/{archive,unarchive}`, `rule:archive`) saves/restores `archived_from_status` (legacy `NULL` → `INACTIVE`); `ARCHIVED` is read-only; archiving blocked `409` if `ACTIVE` or active `use_rules=True` job exists. Any `condition` / `action` edit creates a new immutable `RuleVersion`. |
| TrainingRun / DetectionJob | `TrainingRunStatus` / `DetectionJobStatus` | `PENDING → RUNNING → COMPLETED \| FAILED \| CANCELLED` | Immutable execution/audit history (no archive/delete). Terminal states are immutable; workers/pollers ignore redelivery (`INV-008`). Remote `TrainingRun`s stage `remote_job_spec.json` and return `201 PENDING` (`external_job_id=NULL`) before `RemoteTrainingPoller` asynchronously transitions them to `RUNNING` or `FAILED` (`ISS-085`, `ISS-086`). `DetectionJob` supports optional `Idempotency-Key` (`UQ(project_id, idempotency_key)`, same-owner reuse per `INV-003`) and `policy_fingerprint` (`409 Conflict` when an identical in-flight `PENDING`/`RUNNING` job exists, `ISS-088`). <!-- [26-12-26] --> |
| Fraud case | `CaseStatus` | `OPEN → IN_PROGRESS ↔ PENDING_CUSTOMER → RESOLVED_FRAUD \| RESOLVED_LEGITIMATE` (reopen → `IN_PROGRESS`) | Immutable audit record (no archive/delete). Intake only for `REVIEW` / `REJECT`, unique per `(project_id, event_id)`. Updates must match `expected_version` (optimistic lock → `CaseConflictError`). Only `RESOLVED_FRAUD` may add `EntityBlacklist`. |
| Ingestion run <!-- [26-12-06] ISS-070 --> | `IngestionRunStatus` | `PENDING → RUNNING → COMPLETED \| NO_NEW_DATA \| FAILED` | Immutable execution history (no archive/delete); terminal states are immutable and redelivery is ignored (`INV-008`). One run creates exactly one `Dataset` + `RAW` artifact (`{base}_{YYYYMMDDTHHMMSS}_{run8}`); `UQ(project_id, idempotency_key)` makes Push retries idempotent. A schedule never has two live runs (compare-and-set claim on `next_run_at` + `stale_run_timeout_minutes`), and `last_watermark` advances to `MAX(watermark_column)` actually read only after the dataset is committed. |
| Graph sync state | `GraphSyncStatus` | `PENDING → SYNCING → SYNCED \| FAILED` (retryable via `incremental` / `full_rebuild`) | Unique per `(project_id, engine_id, detection_job_id)`; `ON DELETE CASCADE` on `project_id` and `detection_job_id`. Sync failures never fail `DetectionJob` (`ISS-066`). |
| OLAP sync state | `OlapSyncStatus` | `PENDING → SYNCING → SYNCED \| FAILED` (retry / `full_rebuild` resets) | Keyed by `UQ(project_id, engine_id, detection_job_id)` with `ON DELETE CASCADE` on `projects` & `detection_jobs`; non-blocking post-inference sync never fails a completed `DetectionJob` (`INV-008`, `ISS-067`). |
| Label feedback job | `FeedbackJobStatus` | `PENDING → RUNNING → COMPLETED \| SKIPPED \| FAILED \| CANCELLED` | Append-only per watermark sync attempt (`AUTO_POLLER \| MANUAL \| MANUAL_PROMOTE`); `uq_active_feedback_job_per_dataset` partial unique index on `(dataset_id) WHERE status IN ('PENDING', 'RUNNING')` prevents duplicate concurrent syncs / terminal history without in-place overwrite (`INV-008`). <!-- [26-12-06] --> |
| System maintenance / storage migration | `MaintenanceStatus` | `IDLE → DRAINING → MIGRATING → IDLE \| FAILED`; retry `FAILED → MIGRATING`; cancel `DRAINING \| MIGRATING \| FAILED → IDLE` | Non-IDLE blocks non-admin `/api/v1/*` business routes (`503` + `Retry-After: 30`), pauses `IngestionSchedulerPoller` & `LabelFeedbackPoller` (while `RemoteTrainingPoller` keeps draining), drains active runs to 0, fans out per-job backfill to `target_engine_id` (optionally `allow_archived=True` while user writes stay blocked per `INV-011`), and atomically cuts over `active_engine_id` on 100% completion (`ISS-074`). <!-- [26-12-12] --> |

> [!NOTE]
> Two legacy subsystems still exist: `InvestigationCase` / `InvestigationStatus` and `Deployment` / `Pipeline` (online inference). New work builds only on `Case` / `CaseService` and `DetectionJob` / `ModelVersion`.
