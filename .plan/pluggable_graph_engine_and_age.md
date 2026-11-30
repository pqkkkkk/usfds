# Plan: Pluggable Graph Engine, Graph Sync Pipeline & Apache AGE Adapter

> **Task ID:** `pluggable_graph_engine_and_age` · **Issues:** `ISS-066` (mới, đề xuất tách từ epic; giải quyết phần Graph của `ISS-057`) · **Spec:** `docs/arch/modules/investigation-and-graph.md`, `docs/features/investigation/suc-spec.md` (`SUC-19`)
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Approved (26-11-30)

## 1. Context (facts)
- `INetworkGraphService` đã tồn tại tại `usfds-core/src/usfds_core/services/investigation/network_graph.py:130-190`, nhưng implementation cụ thể `LadybugNetworkGraphService` nằm ngay trong `usfds-core` (`network_graph.py:193-1396`), import trực tiếp `duckdb`, `ladybug`, `pandas` (`network_graph.py:13-15`) và đang bị khóa trong cả `CORE_ENGINE_IMPORT_ALLOWLIST` lẫn `PANDAS_IMPORT_ALLOWLIST` (`usfds-core/tests/test_architecture_guards.py:199,239`).
- `network_graph_router.py:34-60` khởi tạo cứng singleton toàn cục `_GRAPH_SERVICE = LadybugNetworkGraphService(...)` và gọi trực tiếp `ProjectWarehouse(storage).sync_missing_jobs(...)` (`network_graph_router.py:100`).
- `get_edge_transactions` (`network_graph.py:1311-1396`) đọc trực tiếp từ `window_facts` (`ProjectWarehouse` / DuckDB), không truy vấn LadybugDB.
- `InferenceService.handle_job_completion` (`usfds-core/src/usfds_core/services/inference/inference_service.py:473-478`) là điểm hook duy nhất sau khi `DetectionJob` chuyển `COMPLETED` (dùng chung cho cả `usfds-server` chế độ `sync` và `usfds-worker` tại `handlers.py:186-191`), hiện mới gọi `ProjectWarehouse.write_job_facts(job)` mà chưa có cơ chế đồng bộ sang external Graph DB.
- `deploy/docker-compose.yml:29-31` đang chạy sẵn `apache/age:release_PG17_1.7.0` kèm script khởi tạo `deploy/initdb/10-usfds-graph.sql` (`CREATE EXTENSION IF NOT EXISTS age; SELECT create_graph('usfds_graph')`), và `psycopg` v3 đã cài sẵn trong `usfds-infra/pyproject.toml:18`. Tuy nhiên hệ thống chưa có adapter Apache AGE.
- Mẫu pluggable provider chuẩn của USFDS (`P-02`) là `IRemoteComputeProvider` + `RemoteProviderRegistry` (`usfds-core/src/usfds_core/services/training/providers/base_provider.py:11-81`), cấu hình deployment-level qua `USFDS_*` env (`config.py`, `deploy/.env.example`), không tạo UI nhập secrets.

## 2. Goal, scope verdict & non-goals
- **Goal:** Tách hoàn toàn tầng Graph Engine khỏi `usfds-core` sang kiến trúc pluggable (`IGraphEngineProvider` + `GraphEngineRegistry`) với 2 adapter sẵn sàng dùng (`ladybug` mặc định in-memory và `apache_age` trên PostgreSQL + Apache AGE), kèm pipeline đồng bộ dữ liệu idempotent (`graph_sync_state`, auto-sync sau `DetectionJob COMPLETED` qua BullMQ `JOB_GRAPH_SYNC`, manual incremental/full_rebuild API & UI status).
- **Scope:** OK (đã tách theo quyết định của user từ epic `.plan/pluggable_graph_and_olap_engines.md`: `ISS-066` làm Graph + Sync + Apache AGE trước; `ISS-067` làm OLAP + ClickHouse sau; `ISS-068` bổ sung Neo4j/TigerGraph/BigQuery/Databricks).
- **Non-goals / omitted:**
  - Không thay đổi module Insight & Report / OLAP (`ProjectWarehouse` & `DuckDBInsightEngine` thuộc `ISS-067`).
  - Không triển khai Neo4j / TigerGraph trong task này (thuộc `ISS-068`; port `IGraphEngineProvider` được thiết kế sẵn tương thích để cắm vào không cần sửa `usfds-core` hay router).
  - Không xây UI chọn/đổi engine hoặc nhập credentials/connection string (deployment-level qua `.env` theo quyết định của user và Mandatory Directive #1).
  - Không lưu raw transaction vào Apache AGE (`get_edge_transactions` tiếp tục đọc từ `IGraphFactSource` / `ProjectWarehouse`).
- **Assumptions:**
  - Chế độ mặc định (`USFDS_GRAPH_ENGINE=ladybug`) hoạt động 100% tương thích ngược trên Desktop (SQLite) lẫn Client–Server (PostgreSQL + S3).
  - Khi `USFDS_GRAPH_ENGINE=apache_age`, `USFDS_AGE_DB_URL` có thể để trống để tái sử dụng `USFDS_DB_URL` (cùng instance `apache/age:release_PG17_1.7.0` trong `docker-compose.yml`), hoặc trỏ tới 1 cluster PostgreSQL + Apache AGE độc lập của user.
  - Mọi bài kiểm thử tự động trong `./scripts/test.sh` chạy **không cần Docker** (`usfds-testing`); `ApacheAgeGraphEngine` được kiểm thử qua fake `connection_factory` xác minh đúng Cypher tham số hóa, `agtype` parsing, `project_id` isolation, `day_bucket` filtering và batching; kịch bản chạy thật trên container `apache/age` nằm ở §9 Manual E2E.

## 2.5 Design & Approach (user reviews this section)

### Diagram(s)

#### A. Tách lớp Graph Engine & Registry (`P-02`, `P-04`)
```mermaid
flowchart LR
    subgraph Core["usfds-core (0 duckdb / 0 ladybug / 0 pandas)"]
        Port["IGraphEngineProvider<br/>+ GraphEngineRegistry"]
        FactPort["IGraphFactSource"]
        Domain["NetworkGraphService<br/>(LiveRiskOverlay, Patterns,<br/>Super-node, Ranking, Caps)"]
        SyncSvc["GraphSyncService<br/>(incremental / full_rebuild / status)"]
        Domain --> Port
        Domain --> FactPort
        SyncSvc --> Port
        SyncSvc --> FactPort
        SyncSvc --> SyncRepo["IGraphSyncRepository"]
    end

    subgraph Infra["usfds-infra (Concrete Adapters, 0 pandas)"]
        Ldb["LadybugGraphEngine<br/>(engine_id='ladybug', :memory: LRU+TTL)"]
        Age["ApacheAgeGraphEngine<br/>(engine_id='apache_age', psycopg + Cypher)"]
        DuckFact["DuckDBGraphFactSource<br/>(bounded DuckDB + PyArrow)"]
        SqlSync["SqlGraphSyncRepository<br/>(table: graph_sync_state)"]
    end

    subgraph Delivery["usfds-server & usfds-worker"]
        Router["network_graph_router<br/>(hubs, subgraph, expand,<br/>edge-tx, engine-status, sync)"]
        Worker["usfds-worker<br/>(handle_graph_sync on QUEUE_ANALYTICS)"]
        InfHook["InferenceService completion hook"]
    end

    Port -.-> Ldb
    Port -.-> Age
    FactPort -.-> DuckFact
    SyncRepo -.-> SqlSync
    Router --> Domain
    Router --> SyncSvc
    InfHook -->|"enqueue / inline"| Worker
    Worker --> SyncSvc
```

#### B. Luồng Đồng bộ Dữ liệu sang Apache AGE (Auto post-inference + Manual Sync)
```mermaid
sequenceDiagram
    participant Inf as "InferenceService / handle_batch_inference"
    participant DB as "OLTP DB (graph_sync_state)"
    participant Q as "BullMQ (QUEUE_ANALYTICS)"
    participant W as "Worker: handle_graph_sync"
    participant Fact as "DuckDBGraphFactSource (S3/Local)"
    participant AGE as "PostgreSQL + Apache AGE"

    Inf->>DB: "Save DetectionJob = COMPLETED"
    alt "active_graph_engine.requires_sync == True"
        Inf->>DB: "Upsert graph_sync_state = PENDING"
        Inf->>Q: "Enqueue JOB_GRAPH_SYNC (attempts=3, non-blocking)"
        Q->>W: "Deliver JOB_GRAPH_SYNC"
        W->>DB: "Phase 1: Read job(s) & mark SYNCING (close session)"
        W->>Fact: "Phase 2: Extract deduplicated affected entities + daily edge buckets"
        W->>AGE: "Phase 2: Dedicated psycopg conn -> LOAD 'age' -> UNWIND MERGE (project_id)"
        W->>DB: "Phase 3: Mark SYNCED (+ counts) or FAILED (+ error)"
    end
```

#### C. Mô hình Đồ thị & Cô lập `project_id` trên Apache AGE
```mermaid
erDiagram
    User ||--o{ USED_DEVICE : "project_id, day_bucket"
    User ||--o{ USED_IP : "project_id, day_bucket"
    User ||--o{ USED_CARD : "project_id, day_bucket"
    User ||--o{ TRANSACTED_AT : "project_id, day_bucket"
    USED_DEVICE }o--|| Device : "project_id, id"
    USED_IP }o--|| IpAddress : "project_id, id"
    USED_CARD }o--|| Card : "project_id, id"
    TRANSACTED_AT }o--|| Merchant : "project_id, id"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Port `IGraphEngineProvider` | Thuộc tính `engine_id`, `display_name`, `requires_sync`; method `is_available()`, `health_check()`, `ensure_schema()`, `sync_batch(batch)`, `purge_project(project_id)`, `query_hub_candidates(ctx, limit)`, `query_node(ctx, entity_type, entity_value)`, `query_1hop_from_user(ctx, user_id, allowed_types)`, `query_1hop_from_secondary(ctx, entity_type, entity_value)`, `query_secondary_users_risk(ctx, entity_type, entity_value)`. | Mọi nghiệp vụ FDS (`LiveRiskOverlay`, `DEVICE_IP_CARD_HUB`, `MERCHANT_RING`, ranking, super-node, canvas cap) tập trung 1 nơi tại `NetworkGraphService` (`usfds-core`). Neo4j/TigerGraph ở `ISS-068` chỉ cần implement đúng port này. |
| Re-scan Dedup & Cửa sổ `days` | `DuckDBGraphFactSource.extract_sync_batch` đọc `ProjectWarehouse` đã dedup `event_id` mới nhất; với `incremental`, xác định tập `(user_id, entity_type, entity_value, day_bucket)` bị ảnh hưởng bởi `target_job_id`, tính lại tổng chính xác cho đúng các bucket/node đó rồi **overwrite** bằng `MERGE ... SET` (không dùng `+=`). Cạnh lưu `day_bucket = 'YYYY-MM-DD'` để truy vấn lọc `r.day_bucket = '' OR r.day_bucket >= $cutoff_day` chính xác cho mọi giá trị `days`. | Tránh đếm trùng khi cùng `event_id` được scan lại ở nhiều `DetectionJob`; bảo toàn hành vi lọc thời gian `days=30/90/365` giống hệt LadybugDB. |
| Apache AGE Session Hygiene | `ApacheAgeGraphEngine` mở connection `psycopg` riêng (từ `USFDS_AGE_DB_URL` hoặc fallback `USFDS_DB_URL` qua `to_psycopg_conninfo`), chạy `LOAD 'age'; SET search_path = ag_catalog, "$user", public;` chỉ trên connection đó; **tuyệt đối không** sửa `search_path` của SQLAlchemy OLTP pool. Validate `graph_name` bằng regex `^[a-z_][a-z0-9_]{0,62}$`. Mọi Cypher dùng `SELECT * FROM cypher('<graph>', $$ ... $$, %s::agtype)` với tham số JSON `agtype`, chỉ `RETURN` scalar properties để parse an toàn. | Ngăn SQLAlchemy tạo bảng OLTP nhầm vào `ag_catalog` (cảnh báo tại `deploy/initdb/10-usfds-graph.sql:2-4`); ngăn Cypher/SQL injection và giữ cô lập hoàn toàn giữa OLTP và Graph. |
| DB Schema (`graph_sync_state`) | Bảng riêng của Module 5: `graph_sync_state` (`sync_id` PK, `project_id` FK `projects` CASCADE, `engine_id` `VARCHAR(64)`, `detection_job_id` FK `detection_jobs` CASCADE, `status` `VARCHAR(16)` `PENDING\|SYNCING\|SYNCED\|FAILED`, `nodes_synced` INT, `edges_synced` INT, `source_fingerprint` `VARCHAR(255)`, `error_message` TEXT, `attempt_count` INT, `synced_at` DATETIME, `created_at` DATETIME, `updated_at` DATETIME; `UQ(project_id, engine_id, detection_job_id)`). | Tách riêng hoàn toàn khỏi `olap_sync_state` (`ISS-067`) để chạy song song 2 sub-agent không đụng schema/entity/repo và giữ đúng ranh giới sở hữu bảng của Module 5 (`04-data-model-erd.md` §5). 1 Alembic revision duy nhất. |
| API & RBAC | Giữ nguyên 4 endpoint cũ (`/hubs`, `/subgraph`, `/expand`, `/edge-transactions`) không đổi contract response. Thêm: (1) `GET /api/v1/network/engine-status?project_id=` (`case:read`, kiểm tra project tồn tại `INV-002`, không trả DB URL/secrets); (2) `POST /api/v1/network/sync` body `{ project_id, mode: "incremental"\|"full_rebuild", job_id?: UUID }` (`case:create`, chặn `409` nếu project `ARCHIVED` theo `INV-011`). | Tái sử dụng permission có sẵn (`case:read`, `case:create`), không cần đổi custom roles. |
| Config / Env | `USFDS_GRAPH_ENGINE=ladybug` (`ladybug` \| `apache_age`), `USFDS_AGE_DB_URL=` (optional, fallback `USFDS_DB_URL`), `USFDS_AGE_GRAPH_NAME=usfds_graph`, `USFDS_GRAPH_SYNC_BATCH_SIZE=500`, `USFDS_GRAPH_SYNC_AUTO=true`. Đồng bộ cả `usfds-server/config.py`, `usfds-worker/config.py`, `deploy/.env.example`. | Deployment-level theo quyết định user; không có UI nhập secret. |
| No Pandas (`INV-016`) | `LadybugGraphEngine` và `DuckDBGraphFactSource` trong `usfds-infra` dùng PyArrow (`pyarrow.Table` / `COPY ... FROM arrow_table`) và DuckDB `fetchall()` — **0 dòng pandas**; gỡ `usfds-core/src/usfds_core/services/investigation/network_graph.py` khỏi cả `CORE_ENGINE_IMPORT_ALLOWLIST` lẫn `PANDAS_IMPORT_ALLOWLIST`. | Giảm đồng thời nợ kỹ thuật `ISS-055` (`INV-016`) và `ISS-057` (`P-04`). |

### Edge cases, concurrency & failure handling
- **Engine được cấu hình tường minh nhưng không khả dụng (vd `USFDS_GRAPH_ENGINE=apache_age` trên Desktop SQLite hoặc AGE chưa bật):** Server vẫn boot bình thường (`/health` OK); `GET /api/v1/network/engine-status` trả `available=false` kèm `unavailable_reason`; các endpoint truy vấn `/hubs`, `/subgraph`, `/expand` và `/sync` trả HTTP `503 Service Unavailable` rõ lý do (không âm thầm fallback sang `ladybug`).
- **Sync không làm hỏng `DetectionJob`:** Hook sau `handle_job_completion` bọc `try/except`; lỗi enqueue hay lỗi kết nối AGE chỉ log warning và ghi `graph_sync_state.status = FAILED`, không ảnh hưởng trạng thái `COMPLETED` của `DetectionJob`.
- **Idempotency & Concurrency:**
  - `JOB_GRAPH_SYNC` chạy trên `QUEUE_ANALYTICS` với `attempts=3`, exponential backoff, `job_id` xác định theo `(project_id, engine_id, mode, job_id)` để tránh đẩy trùng job.
  - `handle_graph_sync` chạy qua `asyncio.to_thread` với **3-phase DB hygiene (`INV-008`)**: Phase 1 đọc & mark `SYNCING` (đóng session) → Phase 2 đọc S3/DuckDB + ghi AGE (không giữ OLTP session) → Phase 3 mở session ngắn mark `SYNCED`/`FAILED`.
  - Khi `mode=full_rebuild`, gọi `purge_project(project_id)` rồi nạp lại toàn bộ `COMPLETED` jobs của project theo batch (`batch_size=500`) và cập nhật toàn bộ `graph_sync_state` về `SYNCED`.
- **Fallback theo `case_id` (`artifact_path` khi project chưa có `COMPLETED` DetectionJob):** Với `ladybug`, giữ nguyên fallback đọc `artifact_path` như cũ; với `apache_age`, nếu project chưa có job nào synced và có `artifact_path`, trả `available=false` với thông báo hướng dẫn chạy phát hiện hoặc đồng bộ đồ thị (không ghi dữ liệu tạm của 1 artifact đơn lẻ vào graph chung của project).
- **Project Isolation (`INV-002`):** Mọi vertex/edge trong `usfds_graph` đều mang `project_id: str(project_id)`. Mọi truy vấn đọc/xóa đều ràng buộc `project_id: $project_id`, không thể đọc hay xóa nhầm dữ liệu project khác trong cùng graph `usfds_graph`.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/domain/entities/enums.py` | M1 | Append-only hot-spot: thêm `GraphSyncStatus` |
| create | `usfds-core/src/usfds_core/domain/entities/graph_sync.py` | M1 | Entity `GraphSyncRecord` |
| create | `usfds-core/src/usfds_core/repositories/base_graph_sync_repo.py` | M1 | Port `IGraphSyncRepository` |
| create | `usfds-core/src/usfds_core/services/investigation/graph_ports.py` | M1 | `IGraphEngineProvider`, `IGraphFactSource`, `GraphEngineRegistry`, DTOs (`GraphSyncBatch`, `GraphEngineStatus`, ...) |
| modify | `usfds-core/src/usfds_core/services/investigation/network_graph.py` | M1 | Tái cấu trúc thành `NetworkGraphService(INetworkGraphService)` engine-agnostic (gỡ bỏ `duckdb`, `ladybug`, `pandas`) |
| create | `usfds-core/src/usfds_core/services/investigation/graph_sync_service.py` | M1 | `GraphSyncService` (incremental sync, full_rebuild, status summary) |
| modify | `usfds-core/src/usfds_core/services/investigation/__init__.py` | M1 | Append-only hot-spot export |
| modify | `usfds-core/src/usfds_core/services/inference/inference_service.py` | M1 | Thêm optional `on_graph_sync` callback (non-blocking) sau `write_job_facts` |
| modify | `usfds-core/tests/test_architecture_guards.py` | M1 | Xóa `network_graph.py` khỏi `CORE_ENGINE_IMPORT_ALLOWLIST` và `PANDAS_IMPORT_ALLOWLIST` |
| modify | `usfds-core/tests/test_network_graph.py` | M1 | Chuyển sang test `NetworkGraphService` + `GraphSyncService` dùng fake `IGraphEngineProvider` / `IGraphFactSource` |
| create | `usfds-infra/src/usfds_infra/database/tables/graph_sync.py` | M2 | ORM model `GraphSyncStateModel` |
| create | `usfds-infra/src/usfds_infra/database/repos/graph_sync.py` | M2 | `SqlGraphSyncRepository` |
| modify | `usfds-infra/src/usfds_infra/database/{models,repositories,__init__}.py` | M2 | Append-only hot-spots: đăng ký `GraphSyncStateModel`, `SqlGraphSyncRepository` |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_graph_sync_state.py` | M2 | 1 Alembic revision cho `graph_sync_state` |
| create | `usfds-infra/src/usfds_infra/graph/__init__.py` | M2 | Exports |
| create | `usfds-infra/src/usfds_infra/graph/fact_source.py` | M2 | `DuckDBGraphFactSource(IGraphFactSource)` (bounded DuckDB, 0 pandas) |
| create | `usfds-infra/src/usfds_infra/graph/ladybug_engine.py` | M2 | `LadybugGraphEngine(IGraphEngineProvider)` (PyArrow `COPY FROM`, LRU+TTL cache, 0 pandas) |
| create | `usfds-infra/src/usfds_infra/graph/apache_age_engine.py` | M2 | `ApacheAgeGraphEngine(IGraphEngineProvider)` (`psycopg`, Cypher tham số hóa, `project_id` + `day_bucket`, 0 pandas) |
| create | `usfds-infra/src/usfds_infra/graph/factory.py` | M2 | `build_graph_engine_registry(...)` dùng chung cho `usfds-server` và `usfds-worker` |
| modify | `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py` | M2 | Append-only hot-spot: thêm `JOB_GRAPH_SYNC = "graph_sync"` |
| modify | `usfds-infra/src/usfds_infra/job_queue/__init__.py` | M2 | Append-only export `JOB_GRAPH_SYNC` |
| create | `usfds-infra/tests/test_ladybug_graph_engine.py` | M2 | Di dời + mở rộng integration tests cho `LadybugGraphEngine` & `DuckDBGraphFactSource` |
| create | `usfds-infra/tests/test_apache_age_graph_engine.py` | M2 | Unit/contract tests cho `ApacheAgeGraphEngine` (Cypher params, `project_id`, `day_bucket`, `agtype`, batching, `is_available`) |
| create | `usfds-infra/tests/test_graph_sync_repository.py` | M2 | Tests persistence + upsert + cascade delete cho `SqlGraphSyncRepository` |
| modify | `usfds-server/src/usfds_server/config.py` | M3 | Append-only hot-spot: thêm `graph_engine`, `age_db_url`, `age_graph_name`, `graph_sync_batch_size`, `graph_sync_auto` |
| modify | `usfds-server/src/usfds_server/providers/repos.py` | M3 | Append-only hot-spot: thêm `get_graph_sync_repo` |
| create | `usfds-server/src/usfds_server/providers/graph.py` | M3 | Providers: `get_graph_engine_registry`, `get_active_graph_engine`, `get_network_graph_service`, `get_graph_sync_service`, `build_graph_sync_trigger` |
| modify | `usfds-server/src/usfds_server/providers/detection.py` | M3 | Gắn `on_graph_sync` trigger graph sync cho `InferenceService` |
| modify | `usfds-server/src/usfds_server/routers/network_graph_router.py` | M3 | Dùng DI từ `providers/graph.py`, xử lý `503` khi engine unavailable, thêm `GET /engine-status` và `POST /sync` |
| modify | `usfds-server/src/usfds_server/schemas/network_graph_schemas.py` | M3 | Thêm `SyncNetworkGraphRequest` |
| modify | `usfds-worker/src/usfds_worker/config.py` | M3 | Thêm `graph_engine`, `age_db_url`, `age_graph_name`, `graph_sync_batch_size`, `graph_sync_auto` vào `WorkerSettings` |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M3 | Thêm `handle_graph_sync` (3-phase DB hygiene) và gắn graph sync trigger vào `handle_batch_inference` |
| modify | `usfds-worker/src/usfds_worker/main.py` | M3 | Append-only hot-spot: đăng ký `JOB_GRAPH_SYNC` vào `ANALYTICS_QUEUE_HANDLERS` |
| modify | `deploy/.env.example` | M3 | Append-only hot-spot: ghi chú `USFDS_GRAPH_ENGINE`, `USFDS_AGE_DB_URL`, `USFDS_AGE_GRAPH_NAME`, `USFDS_GRAPH_SYNC_*` |
| modify | `usfds-server/tests/test_network_graph_api.py` | M3 | Thêm API/RBAC/503/queue-sync tests cho `/engine-status` và `/sync` |
| modify | `usfds-web/src/types/investigation.ts` | M4 | Thêm `NetworkEngineStatus`, `NetworkSyncSummary`, `NetworkSyncResult` |
| modify | `usfds-web/src/api/investigationApi.ts` | M4 | Thêm `networkEngineStatus`, `networkSync` |
| modify | `usfds-web/src/hooks/useNetworkGraph.ts` | M4 | Thêm `engineStatusQuery` (poll khi pending/syncing) + `syncGraphMutation` |
| modify | `usfds-web/src/components/modules/investigation/NetworkGraphExplorer.tsx` | M4 | Hiển thị badge engine active, trạng thái sync, nút "Đồng bộ đồ thị" & "Tái tạo toàn bộ" |
| modify | `usfds-web/src/components/modules/investigation/NetworkGraphExplorer.test.tsx` | M4 | MSW tests cho engine badge (`ladybug` vs `apache_age`), trạng thái sync và trigger sync |
| modify | `docs/arch/01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `04-data-model-erd.md`, `modules/investigation-and-graph.md` | M2/M4 | Cập nhật đồng bộ kiến trúc & ERD (`INV-015` — **cần user duyệt trước khi sửa `docs/`**) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No (nền tảng cho `ISS-067` và `ISS-068` về sau) |
| C1 | Modified files owned by in-progress task? | No (`docs_dashboard_architecture_review` chỉ sở hữu `DocsDashboardPage.tsx` và `docs_dashboard/**`) |
| C2 | Hot-spot files touched | Yes (append-only): `usfds-core/domain/entities/enums.py`, `usfds-core/services/investigation/__init__.py`, `usfds-infra/database/{models,repositories,__init__}.py`, `usfds-infra/job_queue/bullmq_queue.py`, `usfds-server/config.py`, `usfds-server/providers/repos.py`, `usfds-worker/main.py`, `deploy/.env.example` |
| C3 | Schema change | Yes: thêm bảng `graph_sync_state` (1 Alembic revision riêng) |
| C4 | Public contract change | Additive only: thêm `GET /api/v1/network/engine-status`, `POST /api/v1/network/sync`, và `JOB_GRAPH_SYNC`; giữ nguyên 100% contract của 4 endpoint `/api/v1/network/{hubs,subgraph,expand,edge-transactions}` |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | `/engine-status` kiểm tra `get_actor_context` + `case:read` + `_project()`; `/sync` kiểm tra `case:create` + `_project()` + chặn `409` nếu project `ARCHIVED`. Trên Apache AGE mọi node/edge mang `project_id` và mọi Cypher lọc `project_id = $project_id` qua tham số hóa. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Không có UI nhập secret; `USFDS_AGE_DB_URL` chỉ đọc từ env, tuyệt đối không trả về trong `/engine-status` hay error payload. |
| Principles (`P-NN`) | Yes | `P-01` (engine chọn qua env deployment-level, không hardcode), `P-02` (`IGraphEngineProvider` + `GraphEngineRegistry`), `P-03` (sync chạy nền trên `usfds-worker`), `P-04` (xóa `network_graph.py` khỏi `CORE_ENGINE_IMPORT_ALLOWLIST`, chuyển Ladybug/AGE sang `usfds-infra`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | `usfds-core` không import `duckdb`/`ladybug`/`psycopg`/`pandas`; `graph_sync_state` dùng 1 Alembic revision PG-compatible; `DuckDBGraphFactSource` dùng `create_bounded_duckdb_connection` + PyArrow/fetchall (0 pandas); xóa `network_graph.py` khỏi `PANDAS_IMPORT_ALLOWLIST`. |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | `JOB_GRAPH_SYNC` đăng ký 1:1 ở `bullmq_queue.py`, `usfds-worker/main.py`, `InlineJobQueue` (`test_worker_guards.py` pass); handler dùng `asyncio.to_thread` + 3-phase DB hygiene; `graph_sync_state` có `ON DELETE CASCADE` theo `project_id`/`detection_job_id`; sync lỗi không fail `DetectionJob`. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Đọc chuẩn từ `C5` (`ProjectWarehouse` `fact_transactions`), bảo toàn logic `LiveRiskOverlay` và phát hiện mẫu `DEVICE_IP_CARD_HUB`/`MERCHANT_RING`. |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `docs/arch/04-data-model-erd.md` (bắt buộc để pass `test_every_orm_table_is_documented_in_arch_erd`), `01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `modules/investigation-and-graph.md` trong cùng PR (cần user duyệt mục sửa `docs/`). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_graph_engine_registry_resolves_registered_and_rejects_unknown` (`usfds-core/tests/test_network_graph.py`) | `GraphEngineRegistry` đăng ký 2 fake engines | Gọi `get`/`resolve` với tên hợp lệ và không hợp lệ | Trả đúng provider tương ứng, báo `ValueError` khi không tồn tại | `ISS-066` / `P-02` |
| M1 | `test_network_graph_service_applies_live_overlay_and_patterns_independently_of_engine` (`usfds-core/tests/test_network_graph.py`) | `NetworkGraphService` gắn fake `IGraphEngineProvider` + `LiveRiskOverlay` có Case/Blacklist | Gọi `list_hubs`, `get_subgraph`, `expand_node` | Trả đúng `risk_status`, `DEVICE_IP_CARD_HUB`, `MERCHANT_RING`, cờ super-node và giới hạn canvas mà không cần LadybugDB | `ISS-066` / `SUC-19` |
| M1 | `test_graph_sync_service_incremental_and_full_rebuild_updates_sync_state` (`usfds-core/tests/test_network_graph.py`) | Project có 2 `COMPLETED` `DetectionJob` và fake engine `requires_sync=True` | Chạy `sync_project(mode="incremental")` rồi `sync_project(mode="full_rebuild")` | Incremental chỉ sync job chưa synced; full_rebuild gọi `purge_project` rồi sync lại toàn bộ và cập nhật `GraphSyncStatus.SYNCED` + số node/edge | `ISS-066` |
| M1 | `test_core_engine_and_pandas_allowlists_shrink_after_network_graph_extraction` (`usfds-core/tests/test_architecture_guards.py`) | `network_graph.py` đã tách adapter | Chạy suite `test_architecture_guards.py` | Pass toàn bộ `INV-005`, `INV-016`, `P-04`; `network_graph.py` không còn trong cả 2 allowlist | `ISS-057` / `P-04` / `INV-016` |
| M2 | `test_ladybug_graph_engine_parity_with_pyarrow_no_pandas` (`usfds-infra/tests/test_ladybug_graph_engine.py`) | `ProjectWarehouse` có nhiều job (gồm re-scan trùng `event_id`) | Truy vấn `list_hubs`, `get_subgraph`, `expand_node`, `get_edge_transactions` qua `LadybugGraphEngine` + `DuckDBGraphFactSource` | Kết quả, cache hit/invalidation, dedup `event_id` và `days` window khớp hoàn toàn hành vi cũ | `ISS-066` / `SUC-19` |
| M2 | `test_fact_source_extract_sync_batch_deduplicates_rescan_across_daily_buckets` (`usfds-infra/tests/test_ladybug_graph_engine.py`) | `EV-1` bị scan ở Job 1 (`ALLOW`) và re-scan ở Job 2 (`REJECT`, cùng ngày) | Gọi `extract_sync_batch(project_id, [job1, job2], target_job_id=job2.job_id)` | Bucket ngày bị ảnh hưởng mang `tx_count=1`, `flagged_tx_count=1` (không double-count thành 2) | `ISS-066` |
| M2 | `test_apache_age_engine_cypher_scoping_day_bucket_and_unavailable_on_sqlite` (`usfds-infra/tests/test_apache_age_graph_engine.py`) | `ApacheAgeGraphEngine` gắn fake `psycopg` connection & cấu hình SQLite vs Postgres URL | Chạy `is_available()`, `sync_batch()`, `query_hub_candidates(days=30)`, `query_1hop_*()`, `purge_project()` | Trả `(False, reason)` khi URL không phải Postgres; mọi câu Cypher đều truyền `project_id` qua `%s::agtype`, lọc `day_bucket >= cutoff_day`, set `search_path` trên session AGE riêng, và parse đúng `agtype` | `ISS-066` / `INV-002` |
| M2 | `test_graph_sync_state_migration_pg_compat_and_upsert` (`usfds-infra/tests/test_graph_sync_repository.py`, `test_migrations.py`) | DB đã chạy Alembic upgrade head | Upsert trùng `(project_id, engine_id, detection_job_id)` và chạy `test_migrations.py` | 1 head duy nhất, 0 schema drift, PG compile OK, ERD parity OK, upsert cập nhật đúng trạng thái & `attempt_count` | `ISS-066` / `INV-006` / `INV-015` |
| M3 | `test_network_engine_status_and_sync_api_rbac_and_503` (`usfds-server/tests/test_network_graph_api.py`) | Project `ACTIVE` & `ARCHIVED`, actor có/không có `case:read` / `case:create`, cấu hình `ladybug` vs `apache_age` unavailable | Gọi `GET /api/v1/network/engine-status` và `POST /api/v1/network/sync` | 401/403 đúng RBAC, 409 với project `ARCHIVED`, 503 khi engine được cấu hình không khả dụng, không rò rỉ DB URL/password trong response | `ISS-066` / `INV-001..004,011` |
| M3 | `test_detection_completion_triggers_non_blocking_graph_sync_in_queue_mode` (`usfds-server/tests/test_network_graph_api.py`) | `dispatch_backend="queue"` với `InlineJobQueue` và fake external graph engine | Hoàn tất 1 `DetectionJob` (cả trường hợp sync thành công lẫn engine ném lỗi mạng) | Enqueue `JOB_GRAPH_SYNC` trên `QUEUE_ANALYTICS`; `graph_sync_state` chuyển `SYNCED` (hoặc `FAILED` khi lỗi) trong khi `DetectionJob` vẫn giữ `COMPLETED` | `ISS-066` / `INV-008` |
| M3 | `test_worker_guards_include_graph_sync_job` (`usfds-worker/tests/test_worker_guards.py`) | Hằng số `JOB_GRAPH_SYNC` mới | Chạy `test_worker_guards.py` | Đồng bộ 1:1 giữa `usfds_infra.job_queue`, `usfds_worker.main` và `InlineJobQueue` | `ISS-066` / `INV-008` |
| M4 | `test_network_graph_explorer_renders_engine_status_and_triggers_sync` (`usfds-web/src/components/modules/investigation/NetworkGraphExplorer.test.tsx`) | MSW trả `engine-status` (`apache_age`, `pending_jobs=1`) và `ladybug` (`requires_sync=false`) | Render `NetworkGraphExplorer` và bấm nút "Đồng bộ đồ thị" | Ẩn nút sync khi `ladybug`; hiện badge engine + trạng thái sync khi `apache_age`; bấm nút gửi `POST /v1/network/sync` và làm mới dữ liệu | `ISS-066` / `INV-014` |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
The agent ticks items as it works. This is the task's only to-do list.

- [x] **M1 — Core Graph Ports, Domain Service & Sync Coordinator** (`usfds-core`): tách hoàn toàn `duckdb`/`ladybug`/`pandas` khỏi `usfds-core/services/investigation/network_graph.py`.
  - [x] [tests] Viết các test M1 trong §5 (`usfds-core/tests/test_network_graph.py`); xác nhận fail trước khi code.
  - [x] [core] Thêm `GraphSyncStatus` (`enums.py`), `GraphSyncRecord` (`domain/entities/graph_sync.py`), `IGraphSyncRepository` (`repositories/base_graph_sync_repo.py`).
  - [x] [core] Tạo `graph_ports.py` (`IGraphEngineProvider`, `IGraphFactSource`, `GraphEngineRegistry`, DTOs) và `graph_sync_service.py` (`GraphSyncService`).
  - [x] [core] Tái cấu trúc `network_graph.py` sang `NetworkGraphService(INetworkGraphService)` không import `duckdb`/`ladybug`/`pandas`; thêm hook `on_graph_sync` vào `InferenceService`.
  - [x] [core] Thu hẹp `CORE_ENGINE_IMPORT_ALLOWLIST` và `PANDAS_IMPORT_ALLOWLIST` trong `test_architecture_guards.py`.
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Infra Persistence, DuckDB Fact Source, LadybugDB & Apache AGE Adapters** (`usfds-infra`, `docs/arch/04-data-model-erd.md`): hoàn thiện persistence + 2 concrete graph adapters (0 pandas).
  - [x] [tests] Viết các test M2 trong §5 (`test_ladybug_graph_engine.py`, `test_apache_age_graph_engine.py`, `test_graph_sync_repository.py`).
  - [x] [infra] Tạo `GraphSyncStateModel`, `SqlGraphSyncRepository`, Alembic revision `<rev>_add_graph_sync_state.py`, và đăng ký vào hot-spot files (append-only).
  - [x] [infra] Tạo `usfds_infra/graph/{fact_source,ladybug_engine,apache_age_engine,factory}.py` (0 pandas) và thêm `JOB_GRAPH_SYNC` vào `bullmq_queue.py`.
  - [x] [docs] Cập nhật `docs/arch/04-data-model-erd.md` (bảng `graph_sync_state`) để đạt `INV-015` ERD parity.
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M3 — Server DI, Router Endpoints, Worker Handler & Config** (`usfds-server`, `usfds-worker`, `deploy`): đấu nối chọn engine qua `.env`, auto-sync sau inference và API `/engine-status` + `/sync`.
  - [x] [tests] Viết các test M3 trong §5 (`test_network_graph_api.py`, `test_worker_guards.py`).
  - [x] [server] Cập nhật `config.py`, `providers/repos.py`, tạo `providers/graph.py`, gắn hook vào `providers/detection.py`, cập nhật `network_graph_router.py` & `network_graph_schemas.py`.
  - [x] [worker] Cập nhật `usfds-worker/config.py`, thêm `handle_graph_sync` (3-phase DB hygiene) vào `handlers.py`, đăng ký `JOB_GRAPH_SYNC` trong `main.py`, cập nhật `deploy/.env.example`.
  - [x] [verify] `./scripts/test.sh core infra server worker`
- [x] **M4 — Web UI Engine Status & Sync Trigger + Arch Doc Sync** (`usfds-web`, `docs/arch/`): hiển thị engine & trạng thái sync trên `NetworkGraphExplorer`, đồng bộ tài liệu kiến trúc.
  - [x] [tests] Viết test M4 trong §5 (`NetworkGraphExplorer.test.tsx`).
  - [x] [web] Cập nhật `types/investigation.ts`, `api/investigationApi.ts`, `hooks/useNetworkGraph.ts`, `components/modules/investigation/NetworkGraphExplorer.tsx`.
  - [x] [docs] Cập nhật `docs/arch/01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `modules/investigation-and-graph.md`.
  - [x] [verify] `./scripts/test.sh` (full suite: core, infra, server, worker, web)

Checkpoint log:
- [26-11-30] M1: PASS core (`247 passed, 15 skipped`), removed `network_graph.py` from `CORE_ENGINE_IMPORT_ALLOWLIST` & `PANDAS_IMPORT_ALLOWLIST`; deviations: none.
- [26-11-30] M2: PASS core (`247 passed, 15 skipped`) + infra (`67 passed`), Alembic revision `d43ede460388` (down_revision `b536d6069bc6`), updated `docs/arch/04-data-model-erd.md` (`graph_sync_state`); deviations: adjusted `test_alembic_archive_columns_upgrade_downgrade_and_pg_sql` downgrade target from `-1` to `f56bffce222f`.
- [26-11-30] M3: PASS core (`247 passed, 15 skipped`) + infra (`67 passed`) + server (`80 passed`) + worker (`15 passed`), wired `GET /api/v1/network/engine-status`, `POST /api/v1/network/sync`, `JOB_GRAPH_SYNC` 3-phase worker handler, and non-blocking post-inference sync trigger; deviations: none.
- [26-11-30] M4: PASS core (`247 passed, 15 skipped`) + infra (`67 passed`) + server (`80 passed`) + worker (`15 passed`) + web (`36 files / 121 passed`, `npm run build` & `npm run lint` exit 0), synced `docs/arch/{01,02,03,04,modules/investigation-and-graph}.md`; deviations: none.
- [26-11-30] Review fixes: Resolved all 3 adversarial review blockers & 3 risks (bare `%s` AGE 1.7.0 Param, unique colon-free BullMQ `job_id`, `:UserDay` + `r2` days-windowed AGE queries, DSN credential redaction on connect/session errors, `ag_graph` existence check & distinct `(u, e)` edge count, skip warehouse sync on `requires_sync` reads & no-op incremental queue dispatch); PASS core (`247 passed, 15 skipped`) + infra (`68 passed`) + server (`81 passed`) + worker (`15 passed`) + web (`36 files / 121 passed`, `npm run build` & `npm run lint` exit 0).

## 7. Review hotspots (filled in after implementation)
1. `usfds-core/src/usfds_core/services/investigation/network_graph.py:130-135,233-360` (M1): Engine availability guard (`GraphEngineUnavailableError`) and engine-agnostic `LiveRiskOverlay` + pattern detection (`DEVICE_IP_CARD_HUB`, `MERCHANT_RING`), super-node and canvas caps; covered by `test_network_graph_service_applies_live_overlay_and_patterns_independently_of_engine`.
2. `usfds-core/src/usfds_core/services/investigation/graph_sync_service.py:194-265` (M1): Sync state machine (`PENDING -> SYNCING -> SYNCED | FAILED`) and `execute_sync_io` split for `incremental` vs `full_rebuild` (purge + resync); covered by `test_graph_sync_service_incremental_and_full_rebuild_updates_sync_state`.
3. `usfds-infra/src/usfds_infra/graph/apache_age_engine.py:113-172,226-390,415-780` (M2/Review): Dedicated `psycopg` session hygiene (`LOAD 'age'`, isolated `search_path`, credential-redacted connect/session errors), bare `%s` Param for AGE 1.7.0 `cypher()`, `ag_graph` existence guard & distinct logical `(u, e)` edge count, strict `project_id` scoping, and `:UserDay` + `r2` `day_bucket >= $cutoff_day` windowed queries; covered by `test_apache_age_engine_cypher_scoping_day_bucket_and_unavailable_on_sqlite` and `test_apache_age_windowed_queries_exclude_pre_window_transactions_and_handle_missing_graph`.
4. `usfds-infra/src/usfds_infra/graph/fact_source.py:390-680` (M2/Review): Bounded DuckDB re-scan deduplication & daily-bucket recomputation for affected `(user_id, day_bucket)` (`user_days`) and `(user_id, entity, day_bucket)` tuples (0 pandas); covered by `test_fact_source_extract_sync_batch_deduplicates_rescan_across_daily_buckets`.
5. `usfds-infra/src/usfds_infra/database/migrations/versions/d43ede460388_add_graph_sync_state.py:21-62` (M2): Single-head Alembic revision creating `graph_sync_state` (`if_not_exists=True`, `ON DELETE CASCADE`, `uq_graph_sync_state_project_engine_job`); covered by `test_graph_sync_state_migration_pg_compat_and_upsert` and `test_migrations.py`.
6. `usfds-server/src/usfds_server/routers/network_graph_router.py:92-215` (M3/Review): RBAC (`case:read` / `case:create`), `ARCHIVED` project `409 Conflict` guard, `503` on unavailable configured engine, skipping warehouse sync on `requires_sync` reads, early no-op incremental return, and unique colon-free BullMQ `job_id`; covered by `test_network_engine_status_and_sync_api_rbac_and_503`, `test_network_sync_queue_mode_uses_unique_colon_free_job_ids_and_skips_noop_incremental`, and `test_route_security_guard.py`.
7. `usfds-worker/src/usfds_worker/handlers.py:235-268,480-565` (M3/Review): Non-blocking post-inference graph sync trigger (unique colon-free `job_id`) in `handle_batch_inference` and strict 3-phase DB hygiene (`INV-008`) in `handle_graph_sync`; covered by `test_detection_completion_triggers_non_blocking_graph_sync_in_queue_mode` and `test_worker_guards_include_graph_sync_job`.
8. `usfds-web/src/hooks/useNetworkGraph.ts:53-70,199-214` & `usfds-web/src/components/modules/investigation/NetworkGraphExplorer.tsx:147-225` (M4): Conditional polling while `pending_jobs`/`syncing_jobs > 0`, hiding sync controls on `ladybug`, and RBAC-gated sync triggers on `apache_age`; covered by `test_network_graph_explorer_renders_engine_status_and_triggers_sync`.

## 8. Open questions
- **Phê duyệt sửa `docs/`:** Theo `AGENTS.md`, cần xác nhận cho phép cập nhật `docs/arch/{01,02,03,04,modules/investigation-and-graph}.md` (bắt buộc bởi `INV-015` và guard `test_every_orm_table_is_documented_in_arch_erd`) và ghi nhận `ISS-066`/`ISS-067`/`ISS-068` vào `docs/issues/` khi hoàn tất.

## 9. Manual E2E verification (post-merge)
- [ ] Khởi chạy stack `deploy/docker-compose.yml` với `USFDS_GRAPH_ENGINE=apache_age` (dùng container `apache/age:release_PG17_1.7.0` sẵn có), chạy 1 Batch Detection job và xác nhận `JOB_GRAPH_SYNC` tự động đẩy node/edge sang graph `usfds_graph`.
- [ ] Kiểm tra trên `NetworkGraphExplorer`: badge hiển thị `PostgreSQL Apache AGE`, trạng thái `Đã đồng bộ`, truy vấn `Hubs` / `Subgraph` / `Expand` / `Edge Transactions` khớp kết quả với `USFDS_GRAPH_ENGINE=ladybug`.
- [ ] Chạy re-scan cùng dataset (`event_id` trùng lặp) và kiểm tra số giao dịch trên cạnh không bị đếm đôi; kiểm tra chuyển đổi bộ lọc `days=30` vs `days=90` và bấm nút `Tái tạo toàn bộ (full_rebuild)`.
- [ ] Tạo 2 project khác nhau trên cùng instance `usfds_graph` và xác nhận truy vấn ở Project A không bao giờ thấy node/edge của Project B.
