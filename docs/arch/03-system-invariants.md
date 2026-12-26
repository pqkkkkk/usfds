# 03 — Architecture Principles & System Invariants
<!-- [26-11-27] Created (INV-001..015). [26-11-28] English rewrite; principles P-01..P-04 and INV-016 added. [26-11-29] INV-003 & INV-011 updated (ISS-065). [26-11-30] P-02, P-04, INV-016 updated (ISS-066, ISS-067). [26-12-01] INV-012 updated. [26-12-03] Removed INV-012..014 (moved FE layering to usfds-frontend-change skill; domain rules live in 02/modules), simplified INV-011, removed duplicate Guardrail matrix, fixed INV-001/003 drifts. [26-12-12] ISS-074: P-01 & INV-008 updated for runtime OLAP/Graph storage engine config and maintenance migration. [26-12-13] ISS-076: Added INV-004 subprocess env allowlist, 9 pure executors under INV-005, 13/13 handler Phase 2 zero-session guard under INV-008, and removed handlers.py from INV-016 allowlist. -->

Read this file for **every** task (plan and review).

- **Principles (`P-01..P-04`)** are design rules for new and changed code. Existing gaps are tracked as issues; a change must not widen a gap.
- **Invariants (`INV-001..011`, `INV-015`, `INV-016`)** must never be broken. Enforcement tiers:
  - **Tier 1 — static / structural guard:** automated test in `./scripts/test.sh` scanning app / AST / schema.
  - **Tier 2 — contract / property test:** cross-module integration or lifecycle / property test.
  - **Tier 3 — plan checklist + `usfds-review`:** semantic review during planning (§4.5) and independent review.

---

## Architecture principles

### `P-01` — Configurable
- **Rule:** Business-significant values (thresholds, limits, column roles, label mappings, compute routing) live in **system metadata** (`SystemColumnMetadata` and future kinds) editable via UI, never hardcoded in services. `USFDS_*` env vars are only for deployment infrastructure and secrets. <!-- [26-12-06] ISS-070: `system_settings` (`ingestion.policy`) is the first non-column kind: ingestion limits & intervals are editable by `system_admin`; only `USFDS_CREDENTIALS_ENCRYPTION_KEY` and network/SQLite safety flags stay in env. [26-12-12] ISS-074: `system_settings` also stores runtime OLAP/Graph storage engine configs (`storage_engine.olap`, `storage_engine.graph`) and `system.maintenance` state with `.env` fallback. -->
- **Secrets UI scope:** <!-- [26-12-06] ISS-070; [26-12-12] ISS-074 --> no UI may collect third-party service keys (LLM, Modal, S3 of USFDS itself). The allowed secret-entry UIs are `system_admin`-managed external data source credentials, internal OLAP (`clickhouse`) & Graph (`apache_age`) storage engine credentials (write-only, Fernet-encrypted at rest in `system_settings`, never returned; SSRF-checked), and issuing/revoking USFDS-internal Push API keys (SHA-256 hash stored, plaintext shown once).
- **Guard:** Tier 3 (`usfds-review`) · **Gap:** `ISS-058` (limits & routing still constants/env vars).

### `P-02` — Pluggable
- **Rule:** Variants (trainers, model plugins, feature scripts, compute providers, storage backends, queues, analytic/graph engines) are added by implementing a port and registering it — never via `if/else` on a type at call sites. Reference ports: [`training-and-models.md`](modules/training-and-models.md), [`investigation-and-graph.md`](modules/investigation-and-graph.md), [`insight-and-warehouse.md`](modules/insight-and-warehouse.md).
- **Guard:** Tier 3 (`usfds-review`) · **Gap:** `ISS-057`.

### `P-03` — Compute-isolated workloads
- **Rule:**
  - The API runs only business logic (validate, authorize, persist, dispatch). Full-dataset computation runs as a **self-contained job** (DTO in → `IFileStorage` / presigned URLs → notifier/result DTO out) via 9 pure DB-free compute executors (`ISS-076`) with no DB session or credentials (`INV-004`, `INV-005`). <!-- [26-12-13] -->
  - **Exception:** bounded interactive reads (pagination, graph neighbor expansion, dataset preview) stay in the API behind a port with bounded resources (`INV-007`).
- **Guard:** Tier 3 (`usfds-review`) + Tier 1 `INV-005` 9-executor AST guard · **Gap:** `ISS-056` (offloading non-training pure executors to remote compute; sync endpoints still run in-process when queue dispatch is off).

### `P-04` — Dependency inversion
- **Rule:** `usfds-core` depends only on ports; concrete adapters live in `usfds-infra` and are wired at composition roots (`usfds-server/providers`, `usfds-worker/main`). **Sole exception:** job executors (`executor.py`) may import compute libraries directly.
- **Guard:** Tier 1 (`test_architecture_guards.py`: `INV-005` + shrink-only `CORE_ENGINE_IMPORT_ALLOWLIST` for direct `duckdb`/`ladybug` imports) + Tier 3 (`duckdb_io` callers) · **Gap:** `ISS-057` (`ProjectWarehouse`, legacy DuckDB readers in `core`).

---

## Group A — Security, authorization & project isolation

### `INV-001` — Authenticated-by-default API & safe CORS
- **Rule:** Every FastAPI route outside `PUBLIC_ROUTES_ALLOWLIST` (`/health`, `/api/health`, `/api/v1/auth/{mode,login,refresh,logout}`) enforces an auth dependency (`get_actor_context` / `get_current_user` / `require_system_permission` / `get_push_auth_context`<!-- [26-12-06] ISS-070: Banking Push API accepts a project-scoped API key or a JWT; key runs as its creator, whose ACTIVE status and `dataset:create` (+ `detection:create` for auto-detect) are re-checked on every call; key scope/project mismatch is rejected -->). Any route in `MANUAL_SESSION_AUTH_ALLOWLIST` (currently empty) must still reject unauthenticated calls with `401`. If `USFDS_CORS_ORIGINS` contains `*`, `allow_credentials` must be `False` (`ISS-014`).
- **Guard:** Tier 1 (`usfds-server/tests/test_route_security_guard.py`) + Tier 2 (`test_auth_and_rbac_api.py`).

### `INV-002` — Project isolation & anti-404-oracle
- **Rule:**
  - Every query on a project resource (`dataset`, `feature`, `rule`, `training`, `detection`, `case`, `network`, `report`, `storage`) authorizes `project_id` **before** revealing whether the record exists; cross-project access returns `404` / `403` without leaking data (`ISS-042`).
  - `GET /api/v1/storage/presigned-download` signs a URL only after anti-path-traversal, registered-prefix, and project/ownership checks.
- **Guard:** Tier 1 (`test_route_security_guard.py`) + Tier 2 (`test_auth_and_rbac_api.py`).

### `INV-003` — 3-scope RBAC (`OWN < PROJECT < SYSTEM`) & no privilege escalation
- **Rule:**
  - `GrantScope.OWN` allows read/update/archive-unarchive (and non-lineage delete) only where `user_id == actor.user_id`; list queries filter `owner_id = actor.user_id` (`ISS-043`, `ISS-065`). Lineage archive/unarchive uses `{project,dataset,rule,feature,model}:archive`.
  - `SYSTEM_ONLY_PERMISSIONS` are never attached to `RoleScope.PROJECT` roles; non-`system_admin` cannot grant more than they hold; the last `project_admin` of a project cannot be removed or demoted.
- **Guard:** Tier 2 (`test_auth_and_rbac_api.py`, `test_authz_enforcement.py`, `test_authz_management.py`, `test_archive_lifecycle_api.py`, `test_feature_api.py`) + Tier 3 (`usfds-review`).

### `INV-004` — File I/O boundary & user-code sandbox
- **Rule:**
  - In S3 mode the server never reads a client-supplied local path (`ISS-015`). Plugin uploads are size-capped (`USFDS_MAX_PLUGIN_UPLOAD_MB`) and non-blocking (`ISS-016`, `ISS-019`).
  - User code (`SCRIPT` model plugins, `PYTHON_CODE` features) passes an AST import/builtin validator and runs in a timed-out subprocess (`ISS-022`) under an allowlist-only sanitized environment (`sandbox_env.py`, stripping `USFDS_*`, DB, S3, and cloud secrets) <!-- [26-12-13] ISS-076 -->.
  - Remote compute receives only `PresignedUrlStorage` with bounded TTL — **never** S3 or DB credentials.
- **Guard:** Tier 2 (`test_feature_management.py`, `test_modal_provider.py`, `test_s3_storage.py`, `test_compute_executors.py`) + Tier 3.

---

## Group B — Layering, persistence & performance

### `INV-005` — Clean Architecture boundary & DB-free executors
- **Rule:**
  - `usfds-core` never imports `usfds_infra`, `usfds_server`, `usfds_worker`, `sqlalchemy`, `fastapi`, `boto3`, `bullmq`, or `modal`.
  - All 9 pure compute executors (`DataIngestionExecutor`, `SchemaMappingExecutor`, `FeatureEngineeringExecutor`, `PluginDryRunExecutor`, `RuleExecutor.backtest_from_storage`, `TrainingRunExecutor`, `BatchInferenceExecutor`, `DuckDBLabelFeedbackMaterializer` feedback + combine) never receive or import a SQLAlchemy session, `usfds_infra.database`, or repository (only DTO payloads, `IFileStorage`, and optional result/notifier objects) <!-- [26-12-13] ISS-076 -->.
  - FastAPI routers never import ORM tables/models from `usfds_infra.database.{models,tables,case_models}`.
- **Guard:** Tier 1 (`test_all_9_compute_executors_have_zero_repository_or_sqlalchemy_imports` in `usfds-core/tests/test_architecture_guards.py` + `usfds-server/tests/test_route_security_guard.py`).

### `INV-006` — PostgreSQL compatibility & single migration path
- **Rule:** All SQL / ORM / DDL is PostgreSQL-compatible even though tests run on SQLite (`ISS-018`). `pg_compat.py` also rejects `SELECT DISTINCT` over non-JSONB `JSON` columns (`ISS-090`) <!-- [26-12-26] -->. Schema changes go only through Alembic with **one head**, `schema_drift == []`, and offline-renderable PostgreSQL SQL (`ISS-020`).
- **Guard:** Tier 1 (`usfds-infra/tests/test_pg_compat_guard.py`, `test_migrations.py`).

### `INV-007` — Bounded memory for large data
- **Rule:** Large-data reads in API/worker (ingestion, mapping, rule backtest, prediction results, warehouse, insight report, behavior profile, network graph) use bounded DuckDB (`create_bounded_duckdb_connection`: env-driven `USFDS_DUCKDB_MEMORY_LIMIT` default `2GB` & `USFDS_DUCKDB_THREADS` default `2`, `preserve_insertion_order=False` on wide schema mapping, spill dir) or streamed PyArrow batches (`iter_batches(20_000)`) — never full-file pandas loads in the API process (`ISS-012`, `ISS-044`, `ISS-082`, `ISS-083`) <!-- [26-12-26] -->.
- **Guard:** Tier 1 (`test_large_data_modules_do_not_call_pandas_full_file_readers` in `test_architecture_guards.py`, `test_staging_streaming.py`) + Tier 3.

### `INV-008` — Queue safety, idempotency & no DB session across network I/O
- **Rule:**
  - CPU-bound handlers in `usfds-worker` run via `asyncio.to_thread` to keep the BullMQ lock alive; fire-and-forget jobs (`training_run`, `batch_inference`) exit immediately if DB status is already terminal.
  - `JOB_*` / `QUEUE_*` catalogs in `usfds-infra`, `usfds-worker`, and `InlineJobQueue` stay 1:1; deterministic errors are wrapped in `UnrecoverableError` (`ISS-021`).
  - **Model A strict 2/3-phase DB hygiene (13/13 worker handlers & background pollers):** every worker handler and poller splits *short OLTP Phase 1 read/lock → compute/network/storage Phase 2 with **zero open OLTP sessions** → short OLTP Phase 3 commit/failure sync* (`ISS-076`) <!-- [26-12-13] -->. `RemoteTrainingPoller.submit_pending_once` submits staged remote runs with 0 DB session held in Phase 2 (`ISS-085`), and `network_graph_router` commits and closes the OLTP session before executing Apache AGE queries (`ISS-089`) <!-- [26-12-26] -->.
  - <!-- [26-12-06] ISS-070 --> `source_ingestion` (and the Auto-Pull poller) never holds a DB session across the external extract (neither `PULL` nor `PUSH_API`); `ingestion_runs` terminal states are immutable and a terminal BullMQ failure syncs the run to `FAILED`, a stale RUNNING run is failed on redelivery, an enqueue failure fails the run, and Push / admin-test endpoints commit before streaming the body or calling the connector.
  - <!-- [26-12-12] ISS-074 --> `StorageMigrationPoller`, storage engine connection tests, `handle_olap_sync`, and `handle_graph_sync` enforce 3-phase DB hygiene, drain active `SYNCING` rows (with cross-engine stale recovery), fence Phase 1/3 and terminal failed listener writes by `migration_id`, fan out idempotent backfill jobs (`mig-{migration_id}-{job_id}`), and run `GraphSyncService.full_rebuild` per job (`INV-007`).
- **Guard:** Tier 1 (`test_all_13_worker_handlers_hold_zero_oltp_sessions_during_phase2` in `usfds-worker/tests/test_worker_guards.py`) + Tier 2 (`test_queue_mode_api.py`, `test_queue_timeout_api.py`, `test_remote_poller.py`, `test_network_graph_api.py`, `test_ingestion_api.py`, `test_ingestion_runner_hygiene.py`, `test_storage_engine_migration_api.py`) + Tier 3.

### `INV-016` — No pandas for data processing
- **Rule:** New code never uses `pandas` in `usfds-core`, `usfds-infra`, `usfds-server`, or `usfds-worker` (`0` pandas in `usfds-worker` after removing `handlers.py` from allowlist <!-- [26-12-13] ISS-076 -->; neither `import pandas` nor `.df()` / `.fetchdf()` / `.to_pandas()`). Use bounded DuckDB (`INV-007`) or PyArrow; pass NumPy / Arrow at model fit/predict boundaries. Legacy files stay frozen in a shrink-only allowlist (sole approved exception: `services/training/models/deep/frame_features.py`).
- **Guard:** Tier 1 (`test_pandas_imports_limited_to_allowlist`, `test_pandas_allowlist_has_no_stale_entries`, `test_all_9_compute_executors_have_zero_repository_or_sqlalchemy_imports` in `test_architecture_guards.py`) · **Gap:** `ISS-055`.

---

## Group C — Data integrity & resource lifecycle

### `INV-009` — Two-tier preparation & anti-leakage
- **Rule:**
  - `FEATURE_ENGINEERED` artifacts keep `event_id`, `user_id`, `timestamp` (`BR-DM-07`, [`critical_changes.md`](../features/critical_changes.md)).
  - Train/test is split by event time **before** fitting any cleanser, `TARGET_RATE` encoder, or scaler; nothing is ever fit on test data.
  - Every column with `ml_role != FEATURE` (from the artifact's `SystemColumnMetadata` snapshot) is excluded from feature vectors in preprocessing, training, and inference (`C1` in [`02-data-and-lifecycle-flows.md`](02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)).
- **Guard:** Tier 2 (`test_architecture_guards.py`, `test_feature_engineering_service.py`, `test_artifact_manifest_and_pipeline.py`) + Tier 3.

### `INV-010` — Single source for column & label normalization (no silent corruption)
- **Rule:** System column lookup always uses `resolve_canonical_column()` (`ISS-027`). Binary label normalization (`C4` in [`02-data-and-lifecycle-flows.md`](02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)) never silently coerces unknown labels to `0` / `-1` while reporting `PASSED` (`ISS-047`); it fails fast or uses the shared normalizer everywhere.
- **Guard:** Tier 2 (`test_system_metadata.py`, `test_mapping_service.py`, `test_project_warehouse.py`, `test_rule_engine.py`) + Tier 3.

### `INV-011` — Archive-only lineage lifecycle & FK integrity
- **Rule:**
  - **All 7 lineage resources (`Project`, `Dataset`, `Rule`, `Feature`, `FeatureSet`, `Model`, `ModelVersion`) are archive-only:** no HTTP `DELETE` routes; transitions go exclusively through `POST /api/v1/.../{archive,unarchive}`, preserve all `IFileStorage` artifacts, hide `ARCHIVED` rows by default (`include_archived=False`), and block archiving/use of active or in-use resources with `409 Conflict` (exact rules & transitions in [`02-data-and-lifecycle-flows.md`](02-data-and-lifecycle-flows.md#4-state-machines)).
  - Non-lineage rows (`ProjectMember`, role assignments, non-`CORE` `SystemColumnMetadata`) retain hard delete (`CORE` metadata delete blocked `400`). `user_id` FKs use `ON DELETE RESTRICT` (`ISS-023`).
- **Guard:** Tier 2 (`test_archive_lifecycle.py`, `test_archive_repositories.py`, `test_archive_lifecycle_api.py`, `test_dataset_api.py`, `test_feature_api.py`, `test_rule_api.py`, `test_project_api.py`, `test_migrations.py`) + Tier 3.

---

## Group D — Doc sync

### `INV-015` — Architecture doc sync in the same PR
- **Rule:** Any task changing a contract (`C1–C5`), state machine, queue/storage layout, table relation, principle, or invariant updates `docs/arch/` in the same PR before merge ([`README.md`](README.md) §4).
- **Guard:** Tier 1 (`test_every_orm_table_is_documented_in_arch_erd` in `test_migrations.py`, `test_claude_and_agents_skills_stay_identical` in `test_architecture_guards.py`) + Tier 3 (`usfds-plan` §4.5, `usfds-review`, `usfds-task-workflow` §5).
