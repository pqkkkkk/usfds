# Module 6 — Project Warehouse, Pluggable OLAP Engine, Insight & Compliance Reports
<!-- [26-11-27] Created. [26-11-28] English rewrite. [26-11-30] Updated for pluggable IAnalyticEngineProvider (DuckDB + ClickHouse), SqlInsightEngine, olap_sync_state & JOB_OLAP_SYNC (ISS-067), and custom report builder / semantic layer + `custom_reports` (ISS-069). -->

## 1. Responsibility & boundary
- **Does:**
  - Maintains the per-project analytic layer (`C5` facts): each completed `DetectionJob`'s `predictions.parquet` becomes one append-only fact Parquet file (`warehouse/{project_id}/fact_transactions/job_{job_id}.parquet`) and, when configured for an external push-synced OLAP engine (`USFDS_OLAP_ENGINE=clickhouse`), streams normalized fact batches into ClickHouse `fact_transactions` tracked in `olap_sync_state`.
  - Computes FDS analytics via a single dialect-portable `SqlInsightEngine(IInsightEngine)` in `usfds-core` (0 `duckdb`, 0 `pandas`, `P-04`, `INV-016`) over `IAnalyticQuerySession` + `ISqlDialect`, backed by pluggable adapters in `usfds-infra/analytics/` (`DuckDBAnalyticEngine` default, `ClickHouseAnalyticEngine` optional): executive overview (`SUC-22`), effectiveness (`SUC-23`), typology & patterns (`SUC-24`).
  - Exposes safe engine status (`GET /api/v1/reports/engine-status`) and manual sync (`POST /api/v1/reports/sync`, `incremental` / `full_rebuild`) without ever exposing OLAP credentials (`INV-004`).
  - Builds and exports compliance reports (`ComplianceReportBuilder`, `SUC-25`): SAR dossier (OLTP-only, stays available even if external OLAP is down) and executive audit report as `.md`, `.json`, `.csv`, `.html`.
  - Lets users build custom reports / charts (`SUC-26`): a whitelist semantic layer (`services/insight_report/custom_report/`: `catalog.py`, `spec.py`, `compiler.py`) turns a JSON spec (measures × dimensions × filters × chart type) into one dialect-portable parameterized query over `v_transactions`; specs can be saved per project (`custom_reports`). <!-- [26-11-30] -->
- **Does not:** modify `predictions.parquet`, `fraud_cases` or `detection_jobs`; load full transaction files with pandas in the API (`INV-007`, `INV-016`). In queue mode heavy queries and OLAP sync run on `usfds-analytics`.

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| OLTP sync tracker | `olap_sync_state` (PostgreSQL / SQLite) | Per-`(project_id, engine_id, detection_job_id)` sync status (`PENDING\|SYNCING\|SYNCED\|FAILED`), `records_synced`, `attempt_count`, `synced_at`; `ON DELETE CASCADE` on `projects` & `detection_jobs`. |
| Fact warehouse (Parquet) | `warehouse/{project_id}/fact_transactions/job_{job_id}.parquet` | Exactly one append-only file per completed `DetectionJob`. Read on demand by `DuckDBAnalyticEngine` (zero-pandas normalizer). |
| External OLAP store (optional) | ClickHouse `{db}.fact_transactions` (`ReplacingMergeTree(scanned_at)`) | Partitioned by `(project_id, toYYYYMM(...))`, ordered by `(project_id, event_id, job_id)`. Every query & `purge_project` strictly filters `project_id = {project_id:String}` (`INV-002`). |
| Report exports | `exports/reports/{project_id}/{filename}` | Temporary; downloaded via presigned GET (S3) or streaming (local). |
| Saved custom reports | table `custom_reports` (`project_id` CASCADE, `owner_id` RESTRICT, `UQ(project_id, name)`) | Stores only the spec JSON (no data, no scope). Not a lineage resource, so it is hard-deletable (`INV-011`). Every lookup is keyed by `(project_id, custom_report_id)` (`INV-002`). <!-- [26-11-30] --> |

## 3. Shared contracts

- **`C5` — `fact_transactions` schema** (shared across `fact_normalizer.py` and legacy `project_warehouse.py`):
  - Core columns: `job_id`, `job_name`, `job_created_at`, `scanned_at`, `model_version_id`, `score_threshold`, `event_id`, `user_id`, `tx_timestamp`, `hour_utc`, `amount`, `model_score`, `rule_action`, `final_action`, `is_flagged`, `has_rule_hit`, `has_ai_hit`, `rule_codes` (`VARCHAR[]` / `Array(String)`), `dataset_label` (`-1|0|1`), `has_label_col` (`BOOLEAN` / `UInt8`).
  - Optional entity columns: `device_id`, `ip_address`, `card_id`, `merchant_id`, `merchant_category` (filled with `NULL` for old facts via `union_by_name=true`).
- **Dedup & real-time `fraud_cases` join (`SqlInsightEngine`):** deterministic `ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY scanned_at DESC, job_id DESC) = 1`; facts join scoped `v_cases` (on ClickHouse: per-query `session_id` with `TEMPORARY TABLE v_cases ENGINE = Memory` + `TEMPORARY TABLE v_transactions`) incl. intake-only cases via `UNION ALL`; truth precedence `VERIFIED_CASE` > `DATASET_FALLBACK` > `UNVERIFIED`.
- **Portable SQL Dialect (`ISqlDialect`):** dialect primitives (`format_date_day`, `format_date_grain`, `cast_float`, `cast_str`, `cast_int`, `safe_cast_timestamp`, `array_length`, `array_first`, `unnest_rule_codes_subquery`, `bool_any_expr`) + named `:param` placeholders translated per backend (`$p` DuckDB / `{p:Type}` ClickHouse). No `QUALIFY`, `FILTER`, or `NTILE`.
- **Bounded memory & zero pandas (`INV-007`, `INV-016`):** `fact_normalizer.py`, `duckdb_engine.py`, `clickhouse_engine.py`, and `engine.py` have zero `pandas` imports; streaming reads use bounded DuckDB `fetchmany(batch_size)`.
- **Custom report semantic layer (`SUC-26`, read-only consumer of `C5`):** <!-- [26-11-30] -->
  - Users pick only keys from the governed catalog (14 measures, 16 dimensions, `catalog.py`); SQL fragments live in the catalog, user filter values are bound `:pN` parameters, time grain / limit are whitelisted literals. The compiler never imports `duckdb`; execution goes through `SqlInsightEngine.execute_custom_query` (`LIMIT n+1` → `truncated`, max 500 rows, high-cardinality dimensions capped at 50 rows and forced to sort by a measure).
  - Label-based measures use `effective_label IN (0, 1)` only; rates are `x / NULLIF(n, 0)` (`[0,1]` or `null`) with a row-level `is_small_sample` (`n < 30`, `BR-IR-04`); no `NaN` / `Infinity` (`INV-013`).
  - Runs as operation `custom_query` of job `insight_report` (same queue, `attempts=3`); spec violations are `ValueError` → `400` (`UnrecoverableError` in the worker). Saved-report CRUD is plain DB work in the API.
- **Label normalization (`C4`):** `fact_normalizer.py` and `ProjectWarehouse` both use the shared `label_normalization.py`, consistent with mapping and rule backtest.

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
- Metric formulas (insult rate, verified FPR, VDR, missed fraud, `REJECT` vs `REVIEW`, case SLA / MTTR, calibration, dual-threshold simulator, model comparison + PSI) are standardized (`ISS-046`) and shared by all OLAP engines via `SqlInsightEngine` (`INV-013`). All nullable float results pass through `_opt_float` to prevent ClickHouse `NaN` from leaking to JSON.
- `insight_report` and `olap_sync` run on `QUEUE_ANALYTICS` with `attempts=3`. `handle_olap_sync` closes the DB session before S3/ClickHouse I/O and opens a short session afterwards to write `SYNCED`/`FAILED` (`INV-008`). Sync failures never fail a completed `DetectionJob`. `ValueError` / `LookupError` still stop retries via `UnrecoverableError`.
- Adding a measure / dimension = add one entry to `custom_report/catalog.py` (registry, `P-02`); a saved spec is re-validated against the current catalog on every run, so a removed key fails with `400` instead of silently changing results. Limits are constants (`# TODO: ISS-058`). <!-- [26-11-30] -->
- `clickhouse-connect` is an optional lazy-imported driver; when unconfigured or missing, server boots normally, `/engine-status` reports `available=false`, analytics & `/sync` return HTTP `503`, while `/sar/{case_id}` (OLTP-only) continues returning `200`.
- Legacy `ProjectWarehouse` stays in `usfds-core/services/warehouse/` for other legacy callers (`behavior_profile`, `compiler`, `prediction_results`, `network_graph`) until the remaining parts of `ISS-057` migrate.
- **Code:** `usfds-core/src/usfds_core/services/insight_report/{olap_ports,engine,olap_sync_service,service,custom_report/*}.py`, `usfds-infra/src/usfds_infra/analytics/*`, `usfds-infra/src/usfds_infra/database/{tables,repos}/{olap_sync,custom_report}.py`, `usfds-server/src/usfds_server/{providers/insight.py,routers/insight_report_router.py}`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_insight_report`, `handle_olap_sync`), `usfds-web/src/hooks/{useInsightEngineStatus,useCustomReports}.ts`.
- **Spec:** [`insight_report/suc-spec.md`](../../features/insight_report/suc-spec.md).
