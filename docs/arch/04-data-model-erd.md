# 04 — Data Model (ERD, relations level)
<!-- [26-11-28] Created. [26-11-29] Archive columns (ISS-065). [26-11-30] graph_sync_state, olap_sync_state, custom_reports. [26-12-03] Fixed table count (30), added model_versions.run_id uniqueness, removed INV-012 tag. [26-12-06] ISS-070 ingestion tables & ISS-071 datasets feedback columns, label_feedback_jobs; consolidated system_configs into system_settings (36 tables). [26-12-12] ISS-074: system_settings keys/category updated for storage_engine.{olap,graph} & system.maintenance. [26-12-18] ISS-077: training_runs nullable JSON columns preprocessing_config & selected_features (Alembic rev 25b0ae96afa9). [26-12-23] ISS-079: Detection Decision Engine columns projects.default_decision_policy, detection_jobs.decision_policy, rule_versions.risk_weight, fraud_cases.decision_evidence (Alembic rev c7a9d4e2b801). -->

Relations-level view of the OLTP schema: tables, primary / foreign keys, cardinality, and only the columns that carry a cross-module contract (`project_id`, `user_id`, `status`, versions, artifact references). Full columns and types live in the ORM (`usfds-infra/src/usfds_infra/database/tables/*.py`, `case_models.py`); schema changes go only through Alembic (`INV-006`).

Conventions:
- Solid line = DB foreign key. Dotted line = **soft reference** (ID column without FK; integrity is enforced in code).
- `users` / `projects` appear as stubs in several diagrams; they are owned by module 1.
- `project_id` nullable (`null`) = system-wide built-in row.
- `user_id` FKs to `users` use `ON DELETE RESTRICT` unless the edge is labelled otherwise (`INV-011`); `project_id` FKs use `ON DELETE CASCADE`.

## 1. Auth, RBAC & projects — [module 1](modules/auth-and-access.md)

```mermaid
erDiagram
    users ||--o{ user_sessions : "has (cascade)"
    users ||--o{ system_user_roles : "granted (cascade)"
    roles ||--o{ system_user_roles : "assigned"
    roles ||--o{ role_permissions : "has"
    permissions ||--o{ role_permissions : "in"
    users ||--o{ projects : "owns (restrict)"
    projects ||--o{ project_members : "has (cascade)"
    users ||--o{ project_members : "member (cascade)"
    roles ||--o{ project_members : "role"

    users {
        string user_id PK
        string status "ACTIVE | DISABLED"
    }
    roles {
        string role_id PK
        string scope "SYSTEM | PROJECT, UQ(scope, name)"
    }
    permissions {
        string permission_id PK
        string scope
    }
    projects {
        string project_id PK
        string user_id FK
        string status "ACTIVE | ARCHIVED"
        datetime archived_at "nullable"
        json raw_schema "locked by ingestion"
        json default_decision_policy "nullable, ISS-079"
    }
    project_members {
        string project_id PK
        string user_id PK
        string role_id PK
    }
```

## 2. Data, system metadata & features — [module 2](modules/data-and-features.md)

```mermaid
erDiagram
    projects ||--o{ datasets : "cascade"
    users ||--o{ datasets : "restrict"
    datasets ||--o{ dataset_artifacts : "cascade"
    dataset_artifacts |o--o{ dataset_artifacts : "parent_artifact_id (lineage C2)"
    projects |o--o{ features : "null = built-in"
    features ||--o{ feature_dependencies : "feature (cascade)"
    features ||--o{ feature_dependencies : "depends_on (restrict)"
    projects |o--o{ feature_sets : "null = built-in"
    feature_sets ||--o{ feature_set_items : "cascade"
    features ||--o{ feature_set_items : "restrict"
    dataset_artifacts ||--o{ dataset_artifact_features : "cascade"
    features |o--o{ dataset_artifact_features : "set null"
    feature_sets |o--o{ dataset_artifact_features : "source_feature_set_id (set null)"
    dataset_artifacts ||--o{ dataset_artifact_feature_sets : "cascade"
    feature_sets ||--o{ dataset_artifact_feature_sets : "cascade"

    datasets {
        string dataset_id PK
        string project_id FK
        string user_id FK "UQ(project_id, dataset_name)"
        string status "ACTIVE | ARCHIVED"
        datetime archived_at "nullable"
        string dataset_purpose "TRAINING | INFERENCE"
        string training_readiness "READY | PENDING_LABELS"
        json source_metadata "nullable"
    }
    dataset_artifacts {
        string artifact_id PK
        string dataset_id FK
        string parent_artifact_id FK
        string pipeline_stage "PipelineStage"
        json output_paths "C2"
        json validation_report "C1 snapshot"
    }
    features {
        string feature_id PK
        string project_id FK "UQ(project_id, feature_key)"
        string user_id FK "set null"
        string status "DRAFT | ACTIVE | ARCHIVED"
        string archived_from_status "nullable"
        datetime archived_at "nullable"
    }
    feature_sets {
        string feature_set_id PK
        string project_id FK "UQ(project_id, set_key)"
        string status "ACTIVE | ARCHIVED"
        datetime archived_at "nullable"
    }
    dataset_artifact_features {
        string artifact_id PK
        string feature_key PK
        string feature_id FK
        string source_feature_set_id FK
    }
    system_column_metadata {
        string metadata_id PK
        string column_key "unique"
        string category "CORE | DOMAIN"
        string ml_role "C1 non_ml_columns"
    }
```

`system_column_metadata` is global (no `project_id`); it is the first kind of system metadata (`P-01`).

## 3. Training & model registry — [module 3](modules/training-and-models.md)

```mermaid
erDiagram
    projects |o--o{ models : "null = built-in"
    models ||--o{ model_versions : "cascade"
    models |o--o{ training_runs : "set null"
    projects |o--o{ training_runs : "cascade"
    training_runs ||--o{ run_datasets : "cascade"
    run_datasets }o..|| dataset_artifacts : "soft: dataset_artifact_id"
    model_versions |o..o| training_runs : "soft: run_id / version_id"

    models {
        string model_id PK
        string project_id FK
        string user_id FK
        string status "ACTIVE | ARCHIVED"
        datetime archived_at "nullable"
    }
    model_versions {
        string version_id PK
        string model_id FK
        string project_id FK
        string user_id FK
        string run_id "nullable, UQ(run_id)"
        string semver "v1, v2 ... UQ(project_id, model_id, semver)"
        string status "ModelVersionStatus"
        string archived_from_status "nullable"
        datetime archived_at "nullable"
        string artifact_uri "C3"
    }
    training_runs {
        string run_id PK
        string project_id FK
        string user_id FK
        string model_id FK
        string status "TrainingRunStatus"
        string external_job_id "remote compute"
        json preprocessing_config "nullable, ISS-077"
        json selected_features "nullable, ISS-077"
    }
    run_datasets {
        string id PK
        string run_id FK
        string dataset_artifact_id "soft"
    }
```

## 4. Detection & rules — [module 4](modules/detection-and-rules.md)

```mermaid
erDiagram
    projects ||--o{ rules : "cascade"
    users ||--o{ rules : "restrict"
    rules ||--o{ rule_versions : "cascade, immutable"
    projects ||--o{ detection_jobs : "cascade"
    users ||--o{ detection_jobs : "restrict"
    detection_jobs }o..o| model_versions : "soft: model_version_id"
    detection_jobs }o..o| dataset_artifacts : "soft: target_artifact_id"

    rules {
        string rule_id PK
        string project_id FK "UQ(project_id, rule_code)"
        string user_id FK
        string status "DRAFT | ACTIVE | INACTIVE | ARCHIVED"
        string archived_from_status "nullable"
        datetime archived_at "nullable"
    }
    rule_versions {
        string rule_version_id PK
        string rule_id FK
        int version_number "UQ(rule_id, version_number)"
        float risk_weight "default 25.0, ISS-079"
    }
    detection_jobs {
        string job_id PK
        string project_id FK
        string user_id FK
        string status "DetectionJobStatus"
        string model_version_id "soft"
        string deployment_id "legacy, holds model_version_id"
        json decision_policy "nullable, ISS-079"
        string idempotency_key "nullable, UQ(project_id, idempotency_key), ISS-088"
        string policy_fingerprint "nullable, indexed, ISS-088"
    }
```
<!-- [26-12-26] ISS-088: detection_jobs adds idempotency_key (uq_detection_jobs_project_idempotency_key) and policy_fingerprint (ix_detection_jobs_policy_fingerprint) via rev f17efd305203. -->

## 5. Investigation — [module 5](modules/investigation-and-graph.md)

```mermaid
erDiagram
    fraud_cases ||--o{ entity_blacklist : "source_case_id"
    fraud_cases }o..|| projects : "soft: project_id"
    fraud_cases }o..o| detection_jobs : "soft: detection_job_id"
    fraud_cases }o..o| model_versions : "soft: model_version_id"
    projects ||--o{ graph_sync_state : "cascade"
    detection_jobs ||--o{ graph_sync_state : "cascade"

    fraud_cases {
        string case_id PK
        string project_id "soft, UQ(project_id, event_id), UQ(project_id, case_code)"
        string user_id "transaction subject, NOT owner"
        string status "CaseStatus"
        int version "optimistic lock"
        json decision_evidence "nullable, ISS-079"
    }
    entity_blacklist {
        string blacklist_id PK
        string project_id "soft"
        string source_case_id FK
        string status "partial UQ when ACTIVE"
    }
    audit_logs {
        string log_id PK
        string project_id
        string entity_id "append-only"
    }
    graph_sync_state {
        string sync_id PK
        string project_id FK "UQ(project_id, engine_id, detection_job_id)"
        string engine_id "apache_age | ..."
        string detection_job_id FK
        string status "PENDING | SYNCING | SYNCED | FAILED"
    }
```

## 6. Insight & warehouse — [module 6](modules/insight-and-warehouse.md)

```mermaid
erDiagram
    projects ||--o{ olap_sync_state : "cascade"
    detection_jobs ||--o{ olap_sync_state : "cascade"
    projects ||--o{ custom_reports : "project_id (CASCADE)"
    users ||--o{ custom_reports : "owner_id (RESTRICT)"

    olap_sync_state {
        string sync_id PK
        string project_id FK "UQ(project_id, engine_id, detection_job_id)"
        string engine_id "duckdb | clickhouse"
        string detection_job_id FK
        string status "PENDING | SYNCING | SYNCED | FAILED"
        int records_synced
        datetime synced_at "nullable"
    }

    custom_reports {
        string custom_report_id PK
        string project_id FK "UQ(project_id, name)"
        string owner_id FK
        json spec "validated against the catalog, spec_version"
    }
```

The warehouse facts (`C5`) are stored as per-job Parquet files (read on demand by `DuckDBAnalyticEngine`) and optionally materialized into an external OLAP store (e.g. ClickHouse `fact_transactions` via `ClickHouseAnalyticEngine`), tracked per job in `olap_sync_state`; analytics sessions join OLTP `fraud_cases` (module 5) in real time for `VERIFIED_CASE` ground truth, and `custom_reports` stores saved user-built report configurations. <!-- [26-11-30] -->

## 7. Data source ingestion & system settings — [module 2](modules/data-and-features.md)
<!-- [26-12-06] ISS-070: system_settings, data_source_connections, ingestion_schedules, ingestion_runs, ingestion_api_keys. -->

```mermaid
erDiagram
    users |o--o{ system_settings : "updated_by (RESTRICT)"
    projects |o--o{ data_source_connections : "nullable project, null = global (CASCADE)"
    users ||--o{ data_source_connections : "owner (RESTRICT)"
    projects ||--o{ ingestion_schedules : "CASCADE"
    data_source_connections ||--o{ ingestion_schedules : "uses (RESTRICT)"
    users ||--o{ ingestion_schedules : "owner (RESTRICT)"
    projects ||--o{ ingestion_runs : "CASCADE"
    users ||--o{ ingestion_runs : "triggered_by (RESTRICT)"
    data_source_connections |o--o{ ingestion_runs : "source (SET NULL)"
    ingestion_schedules |o--o{ ingestion_runs : "schedule (SET NULL)"
    datasets |o--o{ ingestion_runs : "produced (SET NULL)"
    dataset_artifacts |o--o{ ingestion_runs : "raw artifact (SET NULL)"
    projects ||--o{ ingestion_api_keys : "scoped_to (CASCADE)"
    users ||--o{ ingestion_api_keys : "created_by (RESTRICT)"

    system_settings {
        string setting_key PK "e.g. ingestion.policy, label_feedback, storage_engine.olap, storage_engine.graph, system.maintenance"
        string category "ingestion | LABEL_FEEDBACK | graph | warehouse | system"
        json value "JSONB on PostgreSQL"
        string updated_by "nullable"
        string updated_by_user_id FK "nullable"
        datetime created_at
        datetime updated_at
    }
    %% [26-12-12] ISS-074: storage_engine.{olap,graph} & system.maintenance stored in system_settings (Fernet secrets inside JSON).

    data_source_connections {
        string connection_id PK
        string project_id FK "nullable = global"
        string user_id FK
        string connector_type "sql_database | external_s3"
        json non_secret_config
        text encrypted_secret "Fernet ciphertext, never returned by the API"
        bool is_active
    }

    ingestion_schedules {
        string schedule_id PK
        string project_id FK
        string connection_id FK
        string user_id FK
        json resource_spec
        string watermark_column
        string watermark_type "TIMESTAMP | NUMERIC | S3_LAST_MODIFIED"
        string last_watermark "advanced only when a run COMPLETED"
        int interval_minutes "configurable, >= ingestion.policy.min_interval_minutes"
        bool is_enabled
        datetime next_run_at "IX(is_enabled, next_run_at) for atomic claim"
    }

    ingestion_runs {
        string run_id PK
        string project_id FK
        string user_id FK
        string source_type "sql_database | external_s3 | push_api | file_upload"
        string idempotency_key "nullable, UQ(project_id, idempotency_key)"
        string status "PENDING | RUNNING | COMPLETED | NO_NEW_DATA | FAILED"
        string connection_id FK "nullable"
        string schedule_id FK "nullable"
        string dataset_id FK "nullable"
        string artifact_id FK "nullable"
        string watermark_from "nullable"
        string watermark_to "nullable"
        json result_meta "e.g. detection_job_id"
    }

    ingestion_api_keys {
        string key_id PK
        string project_id FK
        string user_id FK "run owner for push runs"
        string key_prefix
        string key_hash "SHA-256, unique"
        json scopes "ingest:push, detection:trigger"
        bool is_active
        datetime expires_at "nullable"
    }
```

Every ingestion source converges on `DatasetIngestionService.import_dataset` (one `Dataset` + RAW `DatasetArtifact` per run, `C2`). `system_settings` is the shared JSON configuration registry (`P-01`); the `ingestion.policy` document is validated by `IngestionPolicyConfig`. Connection secrets live only in `data_source_connections.encrypted_secret`; Push API keys store only their SHA-256 hash (`INV-004`). <!-- [26-12-06] -->

### Label Feedback Loop & System Configs <!-- [26-12-06] ISS-071 -->

- `datasets` gains `dataset_purpose` (`TRAINING | INFERENCE`, default `TRAINING`), `training_readiness` (`READY | PENDING_LABELS`, default `READY`), and `source_metadata` (JSON).
- `system_settings` (with `setting_key = 'label_feedback'`) stores configurable runtime metadata for policy registries & Hard ML Gates (`system_configs` was consolidated into `system_settings`). <!-- [26-12-06] -->
- `label_feedback_jobs` is the append-only synchronization execution ledger (no `attempt_count`; concurrency enforced by partial unique index `uq_active_feedback_job_per_dataset` on `(dataset_id) WHERE status IN ('PENDING', 'RUNNING')`).

```mermaid
erDiagram
    projects ||--o{ label_feedback_jobs : "scopes"
    datasets ||--o{ label_feedback_jobs : "syncs"
    dataset_artifacts ||--o{ label_feedback_jobs : "produces result_artifact_id"
    label_feedback_jobs {
        string job_id PK
        string project_id FK
        string dataset_id FK
        string trigger_source
        string status
        string source_watermark
        string planned_artifact_id
        string result_artifact_id FK
        string label_fingerprint
        json policy_snapshot
        json summary
        datetime next_maturity_at
        text error_message
        string created_by
        datetime created_at
        datetime started_at
        datetime completed_at
        float duration_seconds
    }
```
