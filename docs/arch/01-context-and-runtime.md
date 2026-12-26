# 01 — System Context, Packages & Runtime (As-Built)
<!-- [26-11-27] Created. [26-11-28] English rewrite; single-organization framing; out-of-scope packages removed. [26-11-30] Updated Graph DB, OLAP analytic engine, OLTP table count, and BullMQ analytics queue for ISS-066 & ISS-067. [26-12-03] Fixed table count (30), ClickHouse port (8123), ResourceConflictError & waiting-children, and FE skill reference. [26-12-06] Consolidated system_configs into system_settings (36 ORM tables); added IngestionSchedulerPoller, LabelFeedbackPoller, DuckDBLabelFeedbackMaterializer, and source_ingestion / label_feedback_sync / dataset_combine queue jobs. [26-12-12] Added runtime OLAP/Graph storage_settings overrides, System Maintenance Mode middleware, StorageMigrationPoller, and async queue-mode /reports/sync (ISS-074). [26-12-13] ISS-076: Documented Model A internal worker 2/3-phase DB hygiene (13/13 handlers) and 9 pure DB-free compute executors. -->

Three views of the running system: **system boundary**, **package structure (Clean Architecture)**, and **runtime & deployment**.

## 1. System context

USFDS is a fraud detection system deployed for **one organization** (not multi-tenant) when they self-host it. Inside it, a **`Project` is a workspace isolation boundary**: every business resource (`datasets`, `features`, `rules`, `models`, `detection_jobs`, `fraud_cases`, warehouse files) is scoped by `project_id` (`INV-002`). Exceptions are the system-wide `BUILTIN` catalog (built-in models, built-in features), `system_column_metadata`, and `system_settings` (`ingestion.policy`, `label_feedback`, `storage_engine.olap`, `storage_engine.graph`, `system.maintenance`) <!-- [26-12-06] [26-12-12] -->.

```mermaid
flowchart LR
    DS["Data Scientist\n(data, features, training, models)"] --> Web["usfds-web\n(React SPA / Electron)"]
    FA["Fraud Analyst\n(detection, rules, cases, graph, reports)"] --> Web
    ADM["System / Project Admin\n(users, RBAC, metadata, projects)"] --> Web
    EXT["Customer system / bank\n(raw CSV / Parquet feed)"] --> Server["usfds-server\n(FastAPI REST API)"]
    Web -->|"REST JSON + JWT"| Server
    Web -.->|"Presigned PUT/GET (S3 mode)"| Obj["Object storage\n(RustFS / S3)"]
    Server -->|"SQL / queue"| DB["OLTP + queue DB\n(PostgreSQL / SQLite)"]
    Server -->|"Dispatch jobs"| Worker["usfds-worker\n(BullMQ compute)"]
    Server -->|"Spawn & poll (optional)"| Remote["Remote compute\n(Modal CPU/GPU)"]
```

## 2. Packages & dependency direction

In scope: **5 packages** (4 Python Poetry packages on Python 3.12 + 1 TypeScript/React package). Other packages in the repo are out of current scope. Dependencies point inward to `usfds-core` (`INV-005`, `P-04`).

```mermaid
flowchart TD
    Web["usfds-web\n(React 19 + Vite + Electron)"] -->|"HTTP REST / presigned"| Server["usfds-server\n(FastAPI API + DI root)"]
    Server --> Infra["usfds-infra\n(SQLAlchemy, Alembic, S3/Local, BullMQ, Modal, JWT)"]
    Server --> Core["usfds-core\n(entities, ports, services, ML)"]
    Worker["usfds-worker\n(BullMQ handlers)"] --> Infra
    Worker --> Core
    Infra --> Core
```

| Package | Role | Allowed internal deps | Boundary |
|---|---|---|---|
| `usfds-core` | Domain entities, enums, ports (repository, storage, compute, dispatcher, notifier), business / ML / analytics services | none | Must not import `sqlalchemy`, `fastapi`, `boto3`, `bullmq`, `modal`, `usfds_infra`, `usfds_server`, `usfds_worker`. Direct `duckdb` / `ladybug` imports are frozen legacy (`P-04`, `ISS-057`). |
| `usfds-infra` | Infrastructure adapters: ORM tables + Alembic migrations, SQL / S3 / local / BullMQ / Modal / JWT implementations, `IDataSourceConnector`, `DuckDBLabelFeedbackMaterializer`, PostgreSQL-compat test guard <!-- [26-12-06] --> | `usfds-core` | Only package that touches SQLAlchemy, boto3, BullMQ, Modal SDK. |
| `usfds-server` | FastAPI composition root, routers, DI providers, auth/RBAC + `MaintenanceModeMiddleware` <!-- [26-12-12] -->, `RemoteTrainingPoller`, `IngestionSchedulerPoller`, `LabelFeedbackPoller`, `StorageMigrationPoller` <!-- [26-12-06] [26-12-12] --> | `usfds-core`, `usfds-infra` (dev: `usfds-worker`) | No complex business logic; no direct ORM queries outside repositories/providers. |
| `usfds-worker` | Internal worker (Model A) for heavy jobs on 4 BullMQ queues; `InlineJobQueue` test double | `usfds-core`, `usfds-infra` | Runs via `asyncio.to_thread` with strict 2/3-phase DB hygiene (0 OLTP sessions in Phase 2 across 13/13 handlers); 9 compute jobs use DB-free executors (`INV-005`), 4 remain internal-only (`ISS-076`). <!-- [26-12-13] --> |
| `usfds-web` | UI (browser SPA or Electron desktop) | HTTP only | Layers `components → hooks (React Query) → api/client.ts` (skill `usfds-frontend-change`). |

## 3. Runtime modes (desktop vs client–server)

Deployment settings come from `USFDS_*` env vars (`usfds-server/src/usfds_server/config.py`, `deploy/.env.example`). Env is for deployment infrastructure and secrets; business values belong in system metadata (`P-01`).

| Component | Desktop / local (default) | Client–server (`deploy/docker-compose.yml`) |
|---|---|---|
| OLTP database | SQLite (`usfds.db`, WAL, `foreign_keys=ON`) | PostgreSQL 17 (`USFDS_DB_URL=postgresql+psycopg://...`) |
| File storage | `LocalFileStorage` (`USFDS_STORAGE_BACKEND=local`) | `S3FileStorage` (`USFDS_STORAGE_BACKEND=s3`) on **RustFS** (S3v4 path-style; internal `endpoint_url` vs `public_endpoint_url` for presigning) |
| Job dispatch | `sync` (in the server process) | `queue` (**BullMQ on PostgreSQL**, schema `bullmq`), consumed by `usfds-worker` |
| Authentication | `USFDS_AUTH_MODE=local_auto` (auto-login `bootstrap_admin`) | `USFDS_AUTH_MODE=required` (HS256 JWT bearer + rotating refresh sessions) |
| Remote training | Off (`USFDS_MODAL_ENABLED=false`) | Optional **Modal** (CPU 4 vCPU/8 GB, GPU T4/16 GB; `modal` SDK installed in `Dockerfile.server`, `torch==2.10.0` + `torch-geometric>=2.5.0,<3.0.0` pinned); `POST /api/v1/training/runs` returns `201 PENDING` immediately and `RemoteTrainingPoller` performs worker-less async submission (`submit_pending_once`, 0 DB session in Phase 2) and status polling every 15 s (opt-in CPU fallback via `USFDS_MODAL_ALLOW_CPU_FALLBACK`, default `false`; empty `USFDS_MODAL_GPU_TYPE=""` hides `gpu` tier) <!-- [26-12-26] ISS-081, ISS-085, ISS-086 --> |
| Default ports | Server `8200`, web dev `5173` | Server `8000`, web nginx `5173`, Postgres `5400`, RustFS `9000/9001`, ClickHouse (optional `clickhouse` profile) `8123` |

### Storage concepts → as-built

| Concept | As-built | Notes |
|---|---|---|
| OLTP DB | PostgreSQL (SQLite locally), 36 ORM tables via Alembic <!-- [26-12-06] +5 ISS-070 ingestion tables, +1 ISS-071 label_feedback_jobs table (system_configs consolidated into system_settings) --> | See [`04-data-model-erd.md`](04-data-model-erd.md). |
| File storage (data lake) | RustFS (S3-compatible) or local filesystem behind `IFileStorage` | Raw / mapped / enriched Parquet, model artifacts, `predictions.parquet`, exports. |
| Analytic DB (OLAP) | **Pluggable `IAnalyticEngineProvider`** (`duckdb\|clickhouse`, runtime-configured via `system_settings` `storage_engine.olap` with `USFDS_OLAP_ENGINE` `.env` fallback and maintenance-mode migration <!-- [26-12-12] ISS-074 -->): default **Bounded DuckDB** (`:memory:`, env-driven `USFDS_DUCKDB_MEMORY_LIMIT` default `2GB` & `USFDS_DUCKDB_THREADS` default `2` <!-- [26-12-26] ISS-082 -->) over Parquet facts, or optional **ClickHouse** (`ReplacingMergeTree`, push-synced via `JOB_OLAP_SYNC`, tracked in `olap_sync_state`) | Adapters live in `usfds-infra/analytics/*`; shared `SqlInsightEngine` runs in `usfds-core` (`P-02`, `P-04`, `ISS-067`). <!-- [26-11-30] --> |
| Graph DB | **Pluggable `IGraphEngineProvider`** (`ladybug\|apache_age`, runtime-configured via `system_settings` `storage_engine.graph` with `USFDS_GRAPH_ENGINE` `.env` fallback and maintenance-mode migration <!-- [26-12-12] ISS-074 -->) | Default: embedded **LadybugDB** (`:memory:`, PyArrow, LRU + TTL cache). Optional: persistent **PostgreSQL Apache AGE** (`usfds_graph`, dedicated `psycopg` session, composite B-tree `idx_*_{end,start}_pid_day` indexes, `SET LOCAL statement_timeout`, auto/manual sync via `JOB_GRAPH_SYNC` & `graph_sync_state`). <!-- [26-11-30] [26-12-26] ISS-089 --> |
| Job queue | **BullMQ on PostgreSQL** (`bullmq` schema) | No Redis / RabbitMQ. |

## 4. Client–server–worker runtime & remote compute
<!-- [26-11-28] Clarify BullMQ and remote worker communication. [26-12-26] ISS-085: worker-less async remote submission via RemoteTrainingPoller. -->

```mermaid
flowchart LR
    Client["usfds-web"] -->|"HTTP REST"| API
    Client -.->|"Presigned PUT/GET"| S3["RustFS / S3"]
    subgraph Server["usfds-server"]
        API["FastAPI / dispatch\n(MaintenanceModeMiddleware)"]
        Poller["RemoteTrainingPoller /<br/>IngestionSchedulerPoller /<br/>LabelFeedbackPoller /<br/>StorageMigrationPoller"]
    end
    subgraph PG["PostgreSQL"]
        DB["OLTP tables"]
        Queue["BullMQ queues<br/>(bullmq schema)"]
    end
    subgraph Workers["Workers / compute"]
        W["usfds-worker<br/>(BullMQ consumer)"]
        Remote["Remote provider worker<br/>(Modal CPU / GPU)"]
    end
    API -->|"OLTP SQL"| DB
    API -->|"enqueue job"| Queue
    API -.->|"enqueue_and_wait: poll status / result"| Queue
    W -->|"poll and lock job"| Queue
    Queue -->|"deliver job"| W
    W -->|"completion / failure"| Queue
    W -->|"update job / facts"| DB
    W -->|"read/write Parquet & models"| S3
    API -->|"stage remote_job_spec.json + 201 PENDING"| S3
    API -.->|"notify_remote_poller() after commit"| Poller
    Poller -->|"async submit (0 DB session in Phase 2)"| Remote
    Remote -.->|"external job ID"| Poller
    Poller -->|"poll external job ID (default: 15 s)"| Remote
    Remote -.->|"status / result"| Poller
    Poller -->|"update RUNNING / terminal status"| DB
    Remote -.->|"presigned GET/PUT, no storage credentials"| S3
```

### BullMQ queues & jobs (`usfds-worker/src/usfds_worker/main.py`)

| Queue (`USFDS_WORKER_QUEUES`) | Job | Server call style | Timeout / retry |
|---|---|---|---|
| `usfds-training` (`training`) | `training_run` | Fire-and-forget (`enqueue`) | `attempts=1`; handler skips if DB status is already terminal |
| `usfds-training` (`training`) | `plugin_dry_run` | Request/reply (`enqueue_and_wait`) | `USFDS_QUEUE_WAIT_TIMEOUT_SECONDS` (300 s), `attempts=1` |
| `usfds-batch-inference` (`batch_inference`) | `batch_inference` | Fire-and-forget | `attempts=1`; skips terminal status; dedicated concurrency `USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY` (default `1`) <!-- [26-12-26] ISS-088 --> |
| `usfds-batch-inference` (`batch_inference`) | `rule_backtest` | Request/reply | 300 s, `attempts=1` |
| `usfds-data-pipeline` (`data_pipeline`) | `dataset_ingestion`, `schema_mapping`, `feature_engineering` | Request/reply | 300 s, `attempts=1` |
| `usfds-data-pipeline` (`data_pipeline`) | `source_ingestion` | Fire-and-forget (`enqueue`, `job_id=ingest-run-{run_id}`) | **`attempts=1`**; 3-phase DB hygiene (`INV-008`): short session → external extract with **no** session → short session; skips non-`PENDING` runs; terminal BullMQ failure marks `ingestion_runs` `FAILED` (`ISS-070`) <!-- [26-12-06] --> |
| `usfds-data-pipeline` (`data_pipeline`) | `label_feedback_sync` | Fire-and-forget (`enqueue` by `LabelFeedbackPoller` or manual API) | **`attempts=3`**; idempotent `planned_artifact_id` overwrite, append-only `label_feedback_jobs` (`INV-008`, `ISS-071`) <!-- [26-12-06] --> |
| `usfds-data-pipeline` (`data_pipeline`) | `dataset_combine` | Request/reply (`enqueue_and_wait`) | 300 s, `attempts=1`; bounded DuckDB union of `READY` datasets (`ISS-071`) <!-- [26-12-06] --> |
| `usfds-analytics` (`analytics`) | `insight_report` | Request/reply | `USFDS_ANALYTICS_WAIT_TIMEOUT_SECONDS` (120 s), **`attempts=3`** |
| `usfds-analytics` (`analytics`) | `graph_sync` | Fire-and-forget (`enqueue`) | **`attempts=3`** (exponential backoff) for normal sync / **`attempts=1`** per-job backfill; 3-phase DB hygiene (`INV-008`), non-blocking post-inference sync (`ISS-066`); optional `engine_id` / `use_staged_config` / `allow_archived` / `skip_purge` / `migration_id` (`ISS-074`) <!-- [26-11-30] [26-12-12] --> |
| `usfds-analytics` (`analytics`) | `olap_sync` | Fire-and-forget post-inference, manual queue-mode sync (`POST /api/v1/reports/sync`, `queued: True`), & migration backfill <!-- [26-12-12] --> | **`attempts=3`** for normal/manual sync / **`attempts=1`** per-job backfill, 3-phase DB hygiene (`INV-008`, `ISS-067`); optional `engine_id` / `use_staged_config` / `allow_archived` / `skip_purge` / `migration_id` (`ISS-074`) <!-- [26-11-30] [26-12-12] --> |

<!-- [26-12-13] ISS-076 -->
**Internal worker isolation (`Model A`):** all 13/13 worker handlers follow strict 2/3-phase DB hygiene (short OLTP Phase 1/3 sessions, **0 open OLTP sessions** in Phase 2); 9 compute workloads (`training_run`, `batch_inference`, `dataset_ingestion`, `schema_mapping`, `feature_engineering`, `plugin_dry_run`, `rule_backtest`, `label_feedback_sync`, `dataset_combine`) delegate Phase 2 to pure DB-free executors (`INV-005`, ready for future remote offload in `ISS-056`), while the 4 internal workloads (`source_ingestion`, `graph_sync`, `olap_sync`, `insight_report`) remain internal-worker only.

<!-- [26-12-06] ISS-070 -->
**Data source ingestion runtime (`ISS-070`).** External sources are read by pluggable `IDataSourceConnector` adapters (`usfds-infra/ingestion/`, `P-02`): `sql_database` (PostgreSQL; SQLite only with `USFDS_INGESTION_ALLOW_SQLITE=true`) and `external_s3`; Banking Push API (`POST /api/v1/datasets/ingest/push`) writes a temp file → `IFileStorage.upload_file`. Connection secrets are Fernet/MultiFernet-encrypted (`USFDS_CREDENTIALS_ENCRYPTION_KEY`, shared by server and worker; refused in `AUTH_MODE=required` when unset) and never returned by the API. Auto-Pull: `IngestionSchedulerPoller` in `usfds-server` (tick `USFDS_INGESTION_SCHEDULER_TICK_SECONDS`, gated by DB policy `ingestion.policy.scheduler_enabled`) claims due `ingestion_schedules` by compare-and-set on `next_run_at` + live-run guard, then enqueues `source_ingestion`. Business limits (max file size, batch/row caps, timeouts, min/default interval, stale-run timeout) live in `system_settings` key `ingestion.policy` (`P-01`); env holds only infrastructure/secrets. SSRF guard blocks link-local, IPv4/IPv6 loopback, unspecified (`0.0.0.0`, `::`), CGNAT (`100.64.0.0/10`) and cloud metadata hosts, with DNS-rebinding mitigation via libpq `hostaddr` pinning (`sql_database`) and per-client `urllib3` `PoolManager` DNS pinning (`external_s3`); schedule execution enforces a single live run per schedule via `uq_active_ingestion_run_per_schedule` <!-- [26-12-06] -->. Push API hardening: the API key is verified (read-only) before the body is read, multipart requires `Content-Length` (`411` otherwise) and is capped by `max_file_size_mb`, and the DB transaction is committed before the body streams so no connection or write lock is held during the upload; a RUNNING run older than `stale_run_timeout_minutes` is failed on BullMQ redelivery, and an enqueue failure marks the run `FAILED`.

Failure semantics (`ISS-021`, `INV-008`):
- Deterministic errors (`ValueError`, `LookupError`, `FileNotFoundError`, `TypeError`, `MemoryError`, `ResourceConflictError`) are wrapped in `bullmq.UnrecoverableError` → no retry; the server re-raises the original exception (`MemoryError` maps to HTTP `507 Insufficient Storage` on schema mapping <!-- [26-12-26] ISS-082 -->).
- `enqueue_and_wait` timeout: if the job has not started (`waiting` / `delayed` / `prioritized` / `waiting-children`) the server removes it and returns `504` (`cancelled=True`); if it is running, the job continues and the server returns `504` (`cancelled=False`, with `job_id`).

## 5. Storage key layout

All file I/O goes through `IFileStorage`; download authorization in `storage_router.py` depends on these prefixes.

| Prefix | Writer | Purpose |
|---|---|---|
| `uploads/{purpose}/{project_id\|global}/{uuid}/{filename}` | Client (presigned PUT) | Staging for `dataset_raw`, `detection_input`, `model_plugin` |
| `uploads/source_ingest/{project_id}/{run_id}/data.parquet` | `PullExecutor` (worker / sync server) | Staged Parquet of a Pull run, removed after import or failure (`ISS-070`) <!-- [26-12-06] --> |
| `uploads/push_ingest/{project_id}/{uuid}/{filename}` | Push API (`push_dataset`) | Staged Banking Push file (`.csv`/`.parquet`/`.json`; NDJSON stored as `.json`), removed after import or failure (`ISS-070`) <!-- [26-12-06] --> |
| `datasets/{dataset_id}/raw/{filename}` | `DatasetIngestionService` | Normalized raw file |
| `datasets/{dataset_id}/mapped/{artifact_id}/mapped.parquet` | `DataMappingService` | Data mapped to system columns |
| `datasets/{dataset_id}/artifacts/{artifact_id}/...` | Feature engineering / preprocessing | `train_enriched.parquet`, `test_enriched.parquet`, `fitted_feature_engineers.joblib`, `fitted_pipeline.joblib` |
| `models/{model_id}/plugin_source.zip` | Plugin registration | Custom plugin source |
| `models/{model_id}/runs/{run_id}/...` | `TrainingRunExecutor` | Model artifact (`model.joblib` + `preprocessor.joblib`, or `model_bundle.zip`) + companions (`C3`) |
| `datasets/{project_id}/inferences/inputs/{job_id}/{filename}` | `InferenceService` | Copy of batch detection input |
| `datasets/{project_id}/inferences/{target}/{job_id}/predictions.parquet` | `BatchInferenceExecutor` | Scores + rules + final decision |
| `warehouse/{project_id}/fact_transactions/job_{job_id}.parquet` | `ProjectWarehouse` | Append-only fact table for insight, graph, behavior profile (`C5`) |
| `exports/{datasets\|detection\|reports}/...` | Routers | Temporary user downloads (presigned GET or stream) |
