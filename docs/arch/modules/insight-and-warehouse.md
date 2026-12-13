# Module 6 — Project Warehouse, Pluggable OLAP Engine, Insight & Compliance Reports
<!-- [26-11-27] Created. [26-11-28] English rewrite. [26-11-30] Pluggable OLAP engine (ISS-067) & custom report builder (ISS-069). [26-12-03] Deduplicated C4/C5/OlapSyncStatus refs to 02, removed INV-013 tag, added report_builder.py to code map. [26-12-12] ISS-074: runtime storage_engine.olap config in system_settings (Fernet-encrypted secret, .env fallback), async queue-mode POST /api/v1/reports/sync (queued: True), stale SYNCING recovery, SSRF check, and maintenance-mode migration cutover. -->

## 1. Responsibility & boundary
- **Does:**
  - Maintains the per-project analytic layer (`C5` facts in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)): each completed `DetectionJob`'s `predictions.parquet` becomes one append-only fact Parquet file (`warehouse/{project_id}/fact_transactions/job_{job_id}.parquet`) and, when configured for an external push-synced OLAP engine (`clickhouse` via `system_settings` `storage_engine.olap` or `USFDS_OLAP_ENGINE` `.env` fallback <!-- [26-12-12] -->), streams normalized fact batches into ClickHouse `fact_transactions` tracked in `olap_sync_state`.
  - Computes FDS analytics via a single dialect-portable `SqlInsightEngine(IInsightEngine)` in `usfds-core` (0 `duckdb`, 0 `pandas`, `P-04`, `INV-016`) over `IAnalyticQuerySession` + `ISqlDialect`, backed by pluggable adapters in `usfds-infra/analytics/` (`DuckDBAnalyticEngine` default, `ClickHouseAnalyticEngine` optional): executive overview (`SUC-22`), effectiveness (`SUC-23`), typology & patterns (`SUC-24`).
  - Exposes safe engine status (`GET /api/v1/reports/engine-status`) and manual sync (`POST /api/v1/reports/sync`, `incremental` / `full_rebuild`; non-blocking `queued: True` in queue mode <!-- [26-12-12] -->) without exposing OLAP credentials (`INV-004`).
  - Builds and exports compliance reports (`ComplianceReportBuilder`, `SUC-25`): SAR dossier (OLTP-only, stays available even if external OLAP is down) and executive audit report as `.md`, `.json`, `.csv`, `.html`.
  - Lets users build custom reports / charts (`SUC-26`): a whitelist semantic layer (`services/insight_report/custom_report/`: `catalog.py`, `spec.py`, `compiler.py`) turns a JSON spec (measures × dimensions × filters × chart type) into one dialect-portable parameterized query over `v_transactions`; specs can be saved per project (`custom_reports`).
- **Does not:** modify `predictions.parquet`, `fraud_cases`, or `detection_jobs`; load full transaction files with pandas in the API (`INV-007`, `INV-016`). In queue mode heavy queries and OLAP sync run on `usfds-analytics`.

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| OLTP sync tracker | `olap_sync_state` (PostgreSQL / SQLite) | Per-`(project_id, engine_id, detection_job_id)` sync status (`OlapSyncStatus`, see [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines)), `records_synced`, `attempt_count`, `synced_at`; `ON DELETE CASCADE` on `projects` & `detection_jobs`. |
| Fact warehouse (Parquet) | `warehouse/{project_id}/fact_transactions/job_{job_id}.parquet` | Exactly one append-only file per completed `DetectionJob`. Read on demand by `DuckDBAnalyticEngine` (zero-pandas normalizer). |
| External OLAP store (optional) | ClickHouse `{db}.fact_transactions` (`ReplacingMergeTree(scanned_at)`) | Partitioned by `(project_id, toYYYYMM(...))`, ordered by `(project_id, event_id, job_id)`. Every query & `purge_project` strictly filters `project_id = {project_id:String}` (`INV-002`). |
| Report exports | `exports/reports/{project_id}/{filename}` | Temporary; downloaded via presigned GET (S3) or streaming (local). |
| Saved custom reports | `custom_reports` (`project_id` CASCADE, `owner_id` RESTRICT, `UQ(project_id, name)`) | Stores only the spec JSON (no data, no scope). Hard-deletable (`INV-011`). Every lookup checks `project_id` and `GrantScope.OWN` (`INV-002`, `INV-003`). |

## 3. Shared contracts

- **`C5` — `fact_transactions` schema** (produced by `usfds-infra/analytics/fact_normalizer.py` and legacy `project_warehouse.py`, canonical schema in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)):
  - Core columns: `job_id`, `job_name`, `job_created_at`, `scanned_at`, `model_version_id`, `score_threshold`, `event_id`, `user_id`, `tx_timestamp`, `hour_utc`, `amount`, `model_score`, `rule_action`, `final_action`, `is_flagged`, `has_rule_hit`, `has_ai_hit`, `rule_codes` (`VARCHAR[]` / `Array(String)`), `dataset_label` (`-1|0|1`), `has_label_col` (`BOOLEAN` / `UInt8`).
  - Optional entity columns: `device_id`, `ip_address`, `card_id`, `merchant_id`, `merchant_category` (`NULL` for old facts via `union_by_name=true`).
- **Dedup & real-time `fraud_cases` join (`SqlInsightEngine`):** deterministic `ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY scanned_at DESC, job_id DESC) = 1`; facts join scoped `v_cases` (on ClickHouse: per-query `session_id` with `TEMPORARY TABLE v_cases ENGINE = Memory` + `TEMPORARY TABLE v_transactions`) incl. intake-only cases via `UNION ALL`; truth precedence `VERIFIED_CASE` > `DATASET_FALLBACK` > `UNVERIFIED`.
- **Portable SQL Dialect (`ISqlDialect`):** dialect primitives (`format_date_day`, `format_date_grain`, `cast_float`, `cast_str`, `cast_int`, `safe_cast_timestamp`, `array_length`, `array_first`, `unnest_rule_codes_subquery`, `bool_any_expr`) + named `:param` placeholders translated per backend (`$p` DuckDB / `{p:Type}` ClickHouse). No `QUALIFY`, `FILTER`, or `NTILE`.
- **Bounded memory & zero pandas (`INV-007`, `INV-016`):** `fact_normalizer.py`, `duckdb_engine.py`, `clickhouse_engine.py`, and `engine.py` have zero `pandas` imports; streaming reads use bounded DuckDB `fetchmany(batch_size)`.
- **Custom report semantic layer (`SUC-26`, read-only consumer of `C5`):**
  - Users pick only keys from the governed catalog (14 measures, 16 dimensions, `catalog.py`); SQL fragments live in the catalog, user filter values are bound `:pN` parameters, time grain / limit are whitelisted literals. The compiler never imports `duckdb`; execution goes through `SqlInsightEngine.execute_custom_query` (`LIMIT n+1` → `truncated`, max 500 rows, high-cardinality dimensions capped at 50 rows and forced to sort by a measure).
  - Label-based measures use `effective_label IN (0, 1)` only; rates are `x / NULLIF(n, 0)` (`[0,1]` or `null`) with row-level `is_small_sample` (`n < 30`, `BR-IR-04`); no `NaN` / `Infinity`.
  - Runs as operation `custom_query` of job `insight_report` (`QUEUE_ANALYTICS`, `attempts=3`); spec violations raise `ValueError` → `400` (`UnrecoverableError` in worker). Saved-report CRUD runs directly in the API.
- **Label normalization (`C4`):** `fact_normalizer.py` and `ProjectWarehouse` both use `domain/schemas/label_normalization.py` ([`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)).

## 4. Critical flow

```mermaid
flowchart LR
    JOB["DetectionJob\n(COMPLETED)"] -->|"streamed write (0 pandas)"| FACT["Parquet Facts (C5)\nwarehouse/{pid}/fact_transactions/"]
    JOB -.->|"non-blocking JOB_OLAP_SYNC\n(3-phase DB hygiene)"| CH["ClickHouse\nfact_transactions\n(ReplacingMergeTree)"]
    FACT -->|"DuckDBAnalyticEngine"| SESS["IAnalyticQuerySession\nv_transactions"]
    CH -->|"ClickHouseAnalyticEngine\n(scoped session_id)"| SESS
    CASES["fraud_cases\n(TEMP TABLE v_cases)"] --> SESS
    SESS -->|"ISqlDialect"| SQL["SqlInsightEngine\n(overview, effectiveness,\npatterns, simulator)"]
    SQL --> EXP["ComplianceReportBuilder\n(SAR / executive audit\n.md .json .csv .html)"]
```

## 5. Known traps & code / spec map
- **Metric math invariants (`ISS-046`):** 4-stage funnel is monotonically non-increasing (`Stage1 >= Stage2 >= Stage3 >= Stage4`); rates stay in `[0, 1]`; `VERIFIED` and `PENDING` are never mixed in one formula; all nullable floats pass through `_opt_float` so ClickHouse `NaN`/`Infinity` never leaks to JSON.
- `insight_report` and `olap_sync` run on `QUEUE_ANALYTICS` with `attempts=3`. `handle_olap_sync` splits DB read → S3/ClickHouse I/O → DB write (`INV-008`) and accepts `engine_id` / `use_staged_config` / `allow_archived` / `skip_purge` / `migration_id` overrides. Sync failures never fail a completed `DetectionJob`; deterministic errors stop retries via `UnrecoverableError`. <!-- [26-12-12] -->
- Adding a measure / dimension = add one entry to `custom_report/catalog.py` (`P-02`); saved specs are re-validated against the current catalog on every run, so a removed key fails with `400`. Limits are constants (`# TODO: ISS-058`).
- `clickhouse-connect` is an optional lazy-imported driver; when unconfigured or missing, server boots normally, `/engine-status` reports `available=false`, analytics & `/sync` return `503`, while `/sar/{case_id}` (OLTP-only) continues returning `200`. Runtime config lives in `system_settings` (`storage_engine.olap`, Fernet-encrypted password with `.env` fallback and SSRF check), queue-mode `POST /api/v1/reports/sync` returns `queued: True`, stale `SYNCING` records are auto-recovered, and switching engines runs under System Maintenance Mode (`ISS-074`). <!-- [26-12-12] -->
- Legacy `ProjectWarehouse` stays in `usfds-core/services/warehouse/` for other legacy callers (`behavior_profile`, `compiler`, `prediction_results`, `network_graph`) until the remaining parts of `ISS-057` migrate.
- **Code:** `usfds-core/src/usfds_core/{domain/schemas/storage_engine_config.py,services/system/{storage_engine_ports,storage_engine_service}.py,services/insight_report/{olap_ports,engine,olap_sync_service,report_builder,service,custom_report/*}.py}`, `usfds-infra/src/usfds_infra/{storage_engines/runtime.py,analytics/*}`, `usfds-infra/src/usfds_infra/database/{tables,repos}/{olap_sync,custom_report}.py`, `usfds-server/src/usfds_server/{providers/{insight,storage_engines}.py,services/migration_poller.py,routers/{insight_report_router,system_metadata_router}.py}`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_insight_report`, `handle_olap_sync`), `usfds-web/src/hooks/{useInsightEngineStatus,useCustomReports,useStorageEnginesAdmin,useMaintenanceStatus}.ts`. <!-- [26-12-12] -->
- **Spec:** [`insight_report/suc-spec.md`](../../features/insight_report/suc-spec.md).
