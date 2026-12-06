# Module 5 — Investigation, Case Management & Network Graph
<!-- [26-11-27] Created. [26-11-28] English rewrite. [26-11-30] Pluggable Graph Engine (ISS-066). [26-12-03] Deduplicated state machine & C5 refs to 02, removed INV-012 tag. [26-12-06] Clarified watermark-driven label feedback read contract (zero write hooks in CaseService). -->

## 1. Responsibility & boundary
- **Does:**
  - Turns suspicious transactions (`REVIEW` / `REJECT`) into investigation cases (`Case`), computes `priority_score` (0–100) and `RiskLevel`, resolves (`RESOLVED_FRAUD` / `RESOLVED_LEGITIMATE`), reopens, and writes an append-only `AuditLog`.
  - Manages the entity blacklist (`EntityBlacklist`: `USER_ID`, `CARD_ID`, `DEVICE_ID`, `IP_ADDRESS`, `MERCHANT_ID`) created from confirmed fraud cases.
  - Builds user behavior profiles (30 / 90 days) with DuckDB and multi-entity **graph exploration** via engine-agnostic `NetworkGraphService` backed by pluggable `IGraphEngineProvider` (`LadybugGraphEngine` `:memory:` default or persistent `ApacheAgeGraphEngine` on PostgreSQL + Apache AGE) and `GraphSyncService` (`P-02`).
- **Does not:** score models or write `ProjectWarehouse`; block transactions in the rule engine; push or enqueue feedback jobs directly. It only supplies `Case` and `EntityBlacklist` data to insight, graph overlay, label feedback sync, and compliance reports. <!-- [26-12-06] -->

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| Cases | `fraud_cases` | Unique `(project_id, event_id)` and `(project_id, case_code)`. `user_id` here is the **transaction subject**, not the investigator/owner. `project_id`, `detection_job_id`, `model_version_id` are soft references (no DB FK). |
| Blacklist | `entity_blacklist` | Partial unique index `WHERE status = 'ACTIVE'` on `(project_id, entity_type, entity_value)`; `source_case_id → fraud_cases.case_id`. |
| Audit trail | `audit_logs` | Append-only; indexed by `(entity_type, entity_id)` and `project_id`. |
| Graph sync state | `graph_sync_state` | Tracks per-job sync into external graph engines (`UQ(project_id, engine_id, detection_job_id)`); `ON DELETE CASCADE` on `projects` and `detection_jobs`. |
| Graph engines | `LadybugGraphEngine` (LRU + TTL `:memory:` cache) & `ApacheAgeGraphEngine` (`usfds_graph`) | Selected via `USFDS_GRAPH_ENGINE` (`ladybug` \| `apache_age`). LadybugDB uses PyArrow (`0 pandas`); Apache AGE opens dedicated `psycopg` sessions (`LOAD 'age'`, isolated `search_path`), scopes every vertex/edge by `project_id`, and stores daily `day_bucket` edges for exact `days` window filtering. |

## 3. Shared contracts

- **`Case.verified_label` → insight (module 6) & label feedback (module 2):** `RESOLVED_FRAUD → 1`, `RESOLVED_LEGITIMATE → 0`, open states → `None`. Highest-priority ground truth (`VERIFIED_CASE`, see [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#2-flow-b--inference--investigation--insight)). `LabelFeedbackPoller` reads a composite watermark over `fraud_cases.updated_at` and case counts out-of-band; `CaseService` remains completely decoupled with zero feedback write hooks (`P-01`). <!-- [26-12-06] -->
- **Optimistic locking:** every update goes through `ICaseRepository.save(case, expected_version)`; mismatch → `CaseConflictError` (`409`).
- **Graph & behavior profile input (from `C5` in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5)):**
  - Reads deduplicated `fact_transactions` from `ProjectWarehouse` (fallback: artifact Parquet / CSV).
  - Bipartite graph: `User` → `Device`, `IpAddress`, `Card`, `Merchant` via `USED_DEVICE`, `USED_IP`, `USED_CARD`, `TRANSACTED_AT`.
  - `LiveRiskOverlay` overlays `Case` + `EntityBlacklist` at query time without rebuilding the cached graph; expansion and canvas sizes are capped and super-nodes are flagged.

## 4. State machine & critical flow

```mermaid
stateDiagram-v2
    [*] --> OPEN : intake (REVIEW / REJECT)
    OPEN --> IN_PROGRESS : start work
    IN_PROGRESS --> PENDING_CUSTOMER : await customer
    PENDING_CUSTOMER --> IN_PROGRESS : customer replied
    OPEN --> RESOLVED_FRAUD : resolve-fraud (+ optional blacklist)
    IN_PROGRESS --> RESOLVED_FRAUD : resolve-fraud (+ optional blacklist)
    PENDING_CUSTOMER --> RESOLVED_FRAUD : resolve-fraud (+ optional blacklist)
    OPEN --> RESOLVED_LEGITIMATE : resolve-legitimate
    IN_PROGRESS --> RESOLVED_LEGITIMATE : resolve-legitimate
    PENDING_CUSTOMER --> RESOLVED_LEGITIMATE : resolve-legitimate
    RESOLVED_FRAUD --> IN_PROGRESS : reopen (clears resolution)
    RESOLVED_LEGITIMATE --> IN_PROGRESS : reopen (clears resolution)
```

- `resolve-fraud`: `reason` in `FRAUD_REASONS` + `summary` ≥ 10 chars; every `block_entities` value must exist in the transaction's `attributes` before writing `EntityBlacklist`.
- `resolve-legitimate`: `reason` in `LEGITIMATE_REASONS`; blacklisting is forbidden.
- **`GraphSyncStatus`:** transitions & non-blocking sync semantics live in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines).

## 5. Known traps & code / spec map
- `fraud_cases.user_id` is the customer, not an `OWN` owner; investigation permissions are project-level (`case:read/create/manual_review/escalate/reopen`, `blacklist:manage`).
- `deploy/docker-compose.yml` ships `apache/age` with `initdb/10-usfds-graph.sql`; setting `USFDS_GRAPH_ENGINE=apache_age` enables persistent graph storage and auto/manual sync (`POST /api/v1/network/sync`, `GET /api/v1/network/engine-status`, BullMQ `JOB_GRAPH_SYNC`). If the configured engine is unavailable (e.g. `apache_age` on Desktop SQLite), graph queries and sync return `503` without silent fallback. If a dataset has `user_id` but none of `device_id`, `ip_address`, `card_id`, `merchant_id`, the graph returns a missing-link-columns message.
- Legacy `InvestigationCase` / `InvestigationStatus` / `InvestigationService` coexist with `Case` / `CaseStatus` / `CaseService`; assign/claim is deprecated (`ISS-045`).
- Remaining DuckDB readers in `behavior_profile.py` and `duckdb_engine.py` still live in core (`P-04`, `ISS-057`); `network_graph.py` is extracted behind `IGraphEngineProvider` and `IGraphFactSource`.
- **Code:** `usfds-core/src/usfds_core/services/investigation/{case_service,behavior_profile,duckdb_engine,explainability,graph_ports,graph_sync_service,network_graph}.py`, `usfds-infra/src/usfds_infra/graph/{fact_source,ladybug_engine,apache_age_engine,factory}.py`, `usfds-infra/src/usfds_infra/database/{case_models,case_repositories,tables/graph_sync,repos/graph_sync}.py`, `usfds-server/src/usfds_server/{providers/graph,routers/investigation_router,routers/network_graph_router}.py`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_graph_sync`).
- **Spec:** [`investigation/suc-spec.md`](../../features/investigation/suc-spec.md).
