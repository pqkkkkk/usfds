# Module 2 — Data Management, System Metadata & Feature Engineering
<!-- [26-11-27] Created. [26-11-28] English rewrite; P-01 registry. [26-11-29] Archive-only lifecycle (ISS-065). [26-12-03] Fixed /api/v1/ paths, deduplicated C1/C2/C4 & archive rules to 02, clarified pandas allowlist scope. -->

## 1. Responsibility & boundary
- **Does:**
  - Ingests raw datasets (CSV / Parquet), locks and validates `ProjectRawSchema`, profiles and quality-checks data with bounded DuckDB.
  - Owns **system metadata** — the `P-01` registry (`SystemColumnMetadata`: 5 immutable `CORE` columns + `DOMAIN` columns); maps source columns to system columns (`DataMappingService`).
  - Manages the dynamic feature catalog (`Feature`, `FeatureSet`, dependency DAG, compatibility checks, preview) and runs the **two-tier feature compiler**: Tier 1 DuckDB (`VELOCITY` / `EXPRESSION` + `TARGET_RATE`), Tier 2 subprocess (`PYTHON_CODE`).
  - Prepares data in two tiers (`FEATURE_ENGINEERED` keeps identifiers and time) with optional flat `PRE_PROCESSED`.
  - <!-- [26-12-06] ISS-070 --> Ingests from **pluggable external sources** (`IDataSourceConnector` registry: PostgreSQL / external S3 pull, manual or scheduled Auto-Pull with watermarks; Banking Push API with project-scoped API keys). Every source feeds the same `DatasetIngestionService` path, so `ProjectRawSchema` locking (`BR-PM-01..03`) is unchanged; one run = one `Dataset` + `RAW` artifact; optional `auto_detect` starts a detection job after commit.
- **Does not:** train or score models; drop `event_id`, `user_id`, `timestamp` at `FEATURE_ENGINEERED` (`BR-DM-07`, `INV-009`).

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| Datasets & lineage | `datasets`, `dataset_artifacts` (`parent_artifact_id`), `datasets/{dataset_id}/{raw,mapped,artifacts}/...` | Archive-only (`POST /api/v1/datasets/{id}/{archive,unarchive}`, `dataset:archive`); archive guards & `raw_schema` lock rules in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines) & `INV-011`. |
| System metadata | `system_column_metadata` | The 5 `CORE` columns (`event_id`, `timestamp`, `amount`, `user_id`, `label`) cannot be deleted (`400`); `DOMAIN` rows retain hard delete. `ml_role` decides `non_ml_columns` (`C1`). |
| Ingestion (`ISS-070`) <!-- [26-12-06] --> | `system_settings`, `data_source_connections`, `ingestion_schedules`, `ingestion_runs`, `ingestion_api_keys` | `system_admin` manages connections & policy (`system_metadata:manage`); project roles manage schedules/keys/pulls (`dataset:create`, `project:update`). Secrets: ciphertext only (`encrypted_secret`), `has_secret` in API. `ingestion_runs.schedule_id`/`connection_id` are `SET NULL` so history survives; deleting a connection used by an enabled schedule is `409`. |
| Features & lineage | `features`, `feature_dependencies`, `feature_sets`, `feature_set_items`, `dataset_artifact_features`, `dataset_artifact_feature_sets` | `project_id IS NULL` = built-in catalog. Archive-only (`POST /api/v1/{features,feature-sets}/{id}/{archive,unarchive}`, `feature:archive`); transitions & `409` guards in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines) & `INV-011`. |

## 3. Shared contracts

- **Cross-module contracts (`C1`, `C2`, `C4`):** canonical definitions live in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5). Module-specific implementations:
  - `DataMappingService` writes `{column_mapping, column_semantic_types, retained_columns, non_ml_columns, metadata_snapshot}` into the `MAPPED` artifact's `validation_report` (`C1`).
  - `DatasetArtifact.output_paths` schema lives in `domain/schemas/artifact_output.py` (`C2`).
- **`CompiledFeaturePipeline`** (`fitted_feature_engineers.joblib`): Kahn topological order of the DAG, `TargetRate` encoders fit on train, and `train_history_tail` (≤ `USFDS_FEATURE_HISTORY_TAIL_ROWS`) for **causal rolling parity** train → test → inference. Tier-2 `PYTHON_CODE` exchanges Parquet + JSON `states` with a timed-out subprocess under an AST import allowlist — user code is never pickled. The pickle stores module paths, so moving pickled classes breaks old artifacts.
- **`materialize_rule_enriched_features()`** (`features/compiler.py`): compiles `enriched.*` features on the fly for rule backtest and rule-only batch detection.

## 4. State machine & critical flow

```mermaid
flowchart LR
    RAW["RAW\n(DuckDB ingestion\n+ lock ProjectRawSchema)"] --> MAP["MAPPED\n(DuckDB coercion\n+ metadata snapshot)"]
    MAP --> SPLIT["TemporalDataSplitter\n(split BEFORE fit)"]
    SPLIT --> FE["FEATURE_ENGINEERED\n(cleanser + CompiledFeaturePipeline\nkeeps event_id, user_id, timestamp)"]
    FE -.->|"optional tabular"| PP["PRE_PROCESSED\n(drop non_ml_columns\nscale / encode / SMOTE)"]
```

- **Anti-leakage (`INV-009`):** split by event time before fitting `StandardDataCleanser`, `TARGET_RATE`, or any transformer. `LeakedFeatureEngineeringExecutionService` exists only for comparison experiments.

## 5. Known traps & code / spec map
- Mapping writes `timestamp` as `VARCHAR` without milliseconds (`%Y-%m-%d %H:%M:%S`); downstream consumers must parse it.
- `ingestion.py` and `mapping.py` stream with bounded DuckDB, while legacy paths in `data_management/{service,profiling,validation}.py` alongside `features/` and `preprocessing/` remain in `PANDAS_IMPORT_ALLOWLIST` (`INV-016`, `ISS-055`).
- <!-- [26-12-06] ISS-070 --> Ingestion traps: S3 `LastModified` has 1-second resolution and, for multipart uploads, is the upload *start* time, so a large object that finishes landing after `now - lag` can be **skipped permanently** (raise `default_watermark_lag_seconds` or re-pull ad hoc); a SQL backlog above `max_pull_rows` fails every cycle until the cap is raised or the window narrowed; NDJSON is stored as `.json`; `DNS rebinding` is not mitigated by the SSRF host check; sync (desktop) mode runs auto-detect inline without graph/OLAP sync callbacks.
- **Code:** `usfds-core/src/usfds_core/services/{data_management,features,preprocessing}/` (`source_ingestion_service.py`, `ingestion_ports.py`), `usfds-infra/src/usfds_infra/ingestion/`, `usfds-server/src/usfds_server/routers/{dataset,feature,system_metadata}_router.py`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_dataset_ingestion`, `handle_schema_mapping`, `handle_feature_engineering`).
- **Spec:** [`data_management/`](../../features/data_management/), [`feature_management/context-modeling.md`](../../features/feature_management/context-modeling.md), [`critical_changes.md`](../../features/critical_changes.md).
