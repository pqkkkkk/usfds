# Plan: Pluggable OLAP Analytic Engine (`IAnalyticEngineProvider` / `SqlInsightEngine`) & ClickHouse Adapter

> **Task ID:** `pluggable_olap_engine_and_clickhouse` · **Issues:** `ISS-067` (mới, tách từ epic `.plan/pluggable_graph_and_olap_engines.md`; giải quyết phần Insight/OLAP của `ISS-057`) · **Spec:** `docs/arch/modules/insight-and-warehouse.md`, `docs/features/insight_report/suc-spec.md` (`SUC-22..25`)
> **Conflict verdict:** NEEDS-SEQUENCING (merge-order với `ISS-066`; chạy song song được trên 2 worktree nhờ tách bảng `olap_sync_state` vs `graph_sync_state`) · **Status:** Approved (26-11-30)

## 1. Context (facts)
- `DuckDBInsightEngine` (`usfds-core/src/usfds_core/services/insight_report/engine.py:116-2045`) gắn cứng vào DuckDB + pandas (`engine.py:8-10`), được khởi tạo trực tiếp bên trong `InsightReportService._build_engine` (`usfds-core/src/usfds_core/services/insight_report/service.py:210`) và không được inject từ `usfds-server/src/usfds_server/providers/insight.py:28-51` hay `usfds-worker/src/usfds_worker/handlers.py:398-410`.
- `engine.py` hiện nằm trong cả `CORE_ENGINE_IMPORT_ALLOWLIST` lẫn `PANDAS_IMPORT_ALLOWLIST` (`usfds-core/tests/test_architecture_guards.py:195,236`).
- Kiểm tra toàn bộ ~30 câu `self.conn.execute(...)` trong `engine.py` cho thấy phần lớn là chuẩn ANSI SQL aggregations (`SUM(CASE WHEN ...)`, `COUNT`, `GROUP BY`, `ROW_NUMBER`); chỉ có **7 điểm cú pháp đặc thù DuckDB**:
  1. `BOOL_OR(has_label_col)` (`engine.py:153`) → viết chuẩn SQL bằng `MAX(CASE WHEN has_label_col THEN 1 ELSE 0 END)`.
  2. `strftime(tx_timestamp, '%Y-%m-%d')` (`engine.py:570`) → dialect hook `format_date_day(col)`.
  3. `TRY_CAST(... AS TIMESTAMP)` (`engine.py:274,1113`) & `CAST(... AS DOUBLE/VARCHAR/INTEGER)` (`engine.py:1024,1120,1581,1636`) → dialect hooks `cast_float`, `cast_str`, `cast_int`, `safe_cast_timestamp`.
  4. `NTILE(10) OVER (...)` (`engine.py:952`) → chuẩn hóa bằng `ROW_NUMBER()` + `COUNT(*) OVER ()` hoặc dialect hook `decile_bucket`.
  5. Mảng `rule_codes` (`from_json`/`to_json`/`list_sort`/`list_distinct`/`list_concat`/`unnest`/`list_extract`/`len` tại `engine.py:168-202,275,1532,1565,1572,1583`) → dùng native `Array(String)`/`VARCHAR[]` kết hợp dialect hooks `array_length`, `array_first`, `unnest_rule_codes_subquery`, `merge_rule_codes_expr`.
  6. `QUALIFY row_number() OVER (...) <= 5` (`engine.py:1588`) → thay bằng subquery chuẩn `WHERE _rn <= 5`.
  7. Placeholder vị trí `?` (`engine.py:1234`, simulator) → chuẩn hóa named params (`:p0`, ...) được backend chuyển sang cú pháp native (`$p0` DuckDB / `{p0:Float64}` ClickHouse).
- `ProjectWarehouse` (`usfds-core/src/usfds_core/services/warehouse/project_warehouse.py:122-284`) vẫn đang được import bởi các module legacy khác (`features/compiler.py`, `data_management/duckdb_io.py`, `inference/prediction_results.py`, `investigation/behavior_profile.py`, và `DuckDBGraphFactSource` ở `ISS-066`). Do đó **giữ nguyên `project_warehouse.py` tương thích ngược** để chạy song song an toàn với `ISS-066` và không phá vỡ các module ngoài phạm vi.
- `InferenceService.handle_job_completion` (`usfds-core/src/usfds_core/services/inference/inference_service.py:473-478`) hiện chỉ ghi Parquet `ProjectWarehouse(self.file_storage).write_job_facts(job)` mà chưa có hook đồng bộ (push) dữ liệu sang external OLAP engine (ClickHouse).

## 2. Goal, scope verdict & non-goals
- **Goal:** Tách hoàn toàn tầng OLAP Analytic Engine khỏi `usfds-core` sang kiến trúc pluggable (`IAnalyticEngineProvider` + `IAnalyticQuerySession` + `ISqlDialect` + `AnalyticEngineRegistry`) với `SqlInsightEngine` dùng chung bảo toàn tuyệt đối các công thức FDS (`INV-013`), cung cấp 2 adapter sẵn sàng dùng (`duckdb` mặc định trên Parquet và `clickhouse` theo chiến lược Push / Materialized Sync + `olap_sync_state` + BullMQ `JOB_OLAP_SYNC`), cấu hình deployment-level qua `.env`, kèm API/UI hiển thị trạng thái engine và đồng bộ thủ công.
- **Scope:** OK (`ISS-067` theo phân tách đã chốt tại `.plan/pluggable_graph_and_olap_engines.md`; thiết kế tách bảng `olap_sync_state` riêng với `graph_sync_state` của `ISS-066` để cho phép 2 agent chạy song song).
- **Non-goals / omitted:**
  - Không triển khai BigQuery / Databricks SQL trong task này (thuộc `ISS-068`; kiến trúc `IAnalyticEngineProvider` + `ISqlDialect` đã chuẩn hóa sẵn để cắm thêm ở `usfds-infra` mà không sửa `usfds-core` hay router).
  - Không thay đổi các công thức toán học FDS (`INV-013`: funnel 4 tầng đơn điệu, VDR, FPR, insult rate, PSI, calibration, dual-threshold simulator, SLA/MTTR) và giữ nguyên 100% response JSON của `/api/v1/reports/{overview,effectiveness,patterns,sar,executive-summary,export}`.
  - Không chuyển đổi `behavior_profile.py`, `compiler.py`, `duckdb_io.py`, `prediction_results.py` khỏi `create_bounded_duckdb_connection` (thuộc các phần còn lại của `ISS-057`, giữ nguyên để không gây xung đột khi chạy song song với `ISS-066`).
  - Không xây UI chọn engine hoặc nhập credentials ClickHouse (deployment-level qua `.env`, tuân thủ Mandatory Directive #1).
- **Assumptions:**
  - Chế độ mặc định (`USFDS_OLAP_ENGINE=duckdb`) giữ nguyên 100% hành vi trên Desktop (SQLite + LocalStorage) và Client–Server (PostgreSQL + S3).
  - `clickhouse-connect` là **optional dependency** trong `usfds-infra` (lazy import bên trong `ClickHouseAnalyticEngine`, giống `modal` ở `ModalTrainingProvider`). Khi chưa cài hoặc thiếu `USFDS_CLICKHOUSE_HOST`, `is_available()` trả `(False, reason)` và server vẫn khởi động bình thường.
  - Mọi bài test trong `./scripts/test.sh` chạy **không cần Docker** (`usfds-testing`): `ClickHouseAnalyticEngine` được kiểm thử qua fake ClickHouse client/session xác minh DDL `ReplacingMergeTree`, batch insert `project_id`-scoped, `ClickHouseSqlDialect`, `TEMPORARY TABLE v_cases` + `v_transactions`, và toàn bộ công thức `INV-013` được kiểm thử contract parity trên `DuckDBAnalyticEngine` lẫn mock `ClickHouseAnalyticEngine`.

## 2.5 Design & Approach (user reviews this section)

### Diagram(s)

#### A. Tách lớp OLAP Engine, Shared `SqlInsightEngine` & Registry (`P-02`, `P-04`, `INV-013`)
```mermaid
flowchart LR
    subgraph Core["usfds-core (0 duckdb / 0 pandas trong insight_report)"]
        Port["IAnalyticEngineProvider<br/>+ IAnalyticQuerySession<br/>+ ISqlDialect<br/>+ AnalyticEngineRegistry"]
        SqlEngine["SqlInsightEngine<br/>(Shared FDS Formulas INV-013)"]
        Svc["InsightReportService"]
        SyncSvc["OlapSyncService<br/>(incremental / full_rebuild / status)"]
        Svc --> SqlEngine
        SqlEngine --> Port
        SyncSvc --> Port
        SyncSvc --> SyncRepo["IOlapSyncRepository"]
    end

    subgraph Infra["usfds-infra (Concrete Adapters, 0 pandas)"]
        Duck["DuckDBAnalyticEngine<br/>(engine_id='duckdb', Parquet + DuckDBDialect)"]
        CH["ClickHouseAnalyticEngine<br/>(engine_id='clickhouse', ReplacingMergeTree<br/>+ ClickHouseDialect, optional clickhouse-connect)"]
        Future["BigQuery / Databricks<br/>(ISS-068 future adapters)"]
        SqlSync["SqlOlapSyncRepository<br/>(table: olap_sync_state)"]
    end

    subgraph Delivery["usfds-server & usfds-worker"]
        Router["insight_report_router<br/>(overview, effectiveness, patterns,<br/>export, engine-status, sync)"]
        Worker["usfds-worker<br/>(handle_insight_report, handle_olap_sync)"]
        InfHook["InferenceService completion hook"]
    end

    Port -.-> Duck
    Port -.-> CH
    Port -.-> Future
    SyncRepo -.-> SqlSync
    Router --> Svc
    Router --> SyncSvc
    InfHook -->|"enqueue / inline"| Worker
    Worker --> Svc
    Worker --> SyncSvc
```

#### B. Chiến lược Push / Materialized Sync sang ClickHouse & Real-time `fraud_cases` Join
```mermaid
sequenceDiagram
    participant Inf as "InferenceService / handle_batch_inference"
    participant S3 as "IFileStorage (predictions.parquet)"
    participant OLTP as "PostgreSQL (olap_sync_state & fraud_cases)"
    participant Q as "BullMQ (QUEUE_ANALYTICS)"
    participant W as "Worker: handle_olap_sync"
    participant CH as "ClickHouse (fact_transactions)"

    Inf->>S3: "Write predictions.parquet & fact Parquet"
    Inf->>OLTP: "Save DetectionJob = COMPLETED"
    alt "active_olap_engine.requires_sync == True"
        Inf->>OLTP: "Upsert olap_sync_state = PENDING"
        Inf->>Q: "Enqueue JOB_OLAP_SYNC (attempts=3, non-blocking)"
        Q->>W: "Deliver JOB_OLAP_SYNC"
        W->>OLTP: "Phase 1: Read job & mark SYNCING (close session)"
        W->>S3: "Phase 2: Stream normalized fact batches (PyArrow, 0 pandas)"
        W->>CH: "Phase 2: Batch insert fact_transactions (project_id scoped)"
        W->>OLTP: "Phase 3: Mark SYNCED (+ records_synced) or FAILED"
    end

    Note over OLTP,CH: "Read path (Insight Report query)"
    W->>OLTP: "Load small project fraud_cases list"
    W->>CH: "Open scoped session_id -> TEMP TABLE v_cases + TEMP TABLE v_transactions"
    W->>CH: "Run SqlInsightEngine portable SQL (ClickHouseSqlDialect)"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Shared `IInsightEngine` + `SqlInsightEngine` + `ISqlDialect` | Định nghĩa port cấp cao `IInsightEngine` (để engine phi-SQL vẫn có thể implement trực tiếp sau này) và giữ **duy nhất 1** `SqlInsightEngine(IInsightEngine)` tại `usfds-core/src/usfds_core/services/insight_report/engine.py` (gỡ bỏ hoàn toàn `duckdb` và `pandas`) chạy trên port `IAnalyticQuerySession` (`dialect`, `has_dataset_labels`, `fetch_one(sql, params)`, `fetch_all(sql, params)`). `ISqlDialect` chuẩn hóa 9 primitive: `format_date_day`, `cast_float`, `cast_str`, `cast_int`, `safe_cast_timestamp`, `array_length`, `array_first`, `unnest_rule_codes_subquery`, `bool_any_expr`. Thay toàn bộ `QUALIFY` bằng subquery `WHERE _rn <= 5` và `NTILE(10)` bằng công thức `ROW_NUMBER()` + `COUNT(*) OVER ()`. | Tránh nhân bản ~2.000 dòng công thức FDS (`INV-013`) khi thêm ClickHouse, BigQuery, Databricks; giữ độ chính xác toán học 100% đồng nhất. |
| Port `IAnalyticEngineProvider` | Thuộc tính `engine_id`, `display_name`, `requires_sync`; method `is_available() -> (bool, reason)`, `health_check() -> (bool, reason)`, `ensure_schema()`, `sync_job_facts(job, file_storage) -> int` (returns rows synced), `purge_project(project_id)`, `open_query_session(project_id, jobs, cases, label_source, date_from, date_to) -> ContextManager[IAnalyticQuerySession]`. Đăng ký qua `AnalyticEngineRegistry`. | Tương đồng 1:1 với `IGraphEngineProvider` (`ISS-066`) và `IRemoteComputeProvider` (`ISS-009`); engine phi-SQL vẫn có thể mở rộng ở cấp `IInsightEngine` nếu cần sau này. |
| ClickHouse Schema & Dedup (`C5`) | Bảng `fact_transactions` dùng `ENGINE = ReplacingMergeTree(scanned_at) PARTITION BY (project_id, toYYYYMM(coalesce(tx_timestamp, toDateTime64(0, 3, 'UTC')))) ORDER BY (project_id, event_id, job_id)` mang đủ các cột `C5` + `project_id String` + `rule_codes Array(String)`. Khi mở query session, lọc `WHERE project_id = {project_id:String}` (+ `job_id IN ...`, `date_from`/`date_to`) và dedup chính xác `ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY scanned_at DESC, job_id DESC) = 1` (không phụ thuộc background merge của `ReplacingMergeTree`). | Đảm bảo kết quả dedup re-scan tức thời và nhất quán 100% với DuckDB mà không cần chờ ClickHouse `OPTIMIZE TABLE FINAL`. |
| Real-time `fraud_cases` Join | Không đồng bộ `fraud_cases` sang ClickHouse bằng CDC. Mỗi truy vấn Insight mở 1 ClickHouse HTTP `session_id` riêng, tạo `TEMPORARY TABLE v_cases ENGINE = Memory` (chỉ vài trăm–vài nghìn dòng của project hiện tại) rồi dựng `TEMPORARY TABLE v_transactions ENGINE = Memory` (hoặc view/CTE scoped). | Ground truth `VERIFIED_CASE` luôn phản ánh ngay lập tức sau khi analyst resolve Case (`INV-013`); dọn dẹp tự động khi kết thúc session. |
| DB Schema (`olap_sync_state`) | Bảng riêng của Module 6: `olap_sync_state` (`sync_id` PK, `project_id` FK `projects` CASCADE, `engine_id` `VARCHAR(64)`, `detection_job_id` FK `detection_jobs` CASCADE, `status` `VARCHAR(16)` `PENDING\|SYNCING\|SYNCED\|FAILED`, `records_synced` INT, `source_fingerprint` `VARCHAR(255)`, `error_message` TEXT, `attempt_count` INT, `synced_at` DATETIME, `created_at` DATETIME, `updated_at` DATETIME; `UQ(project_id, engine_id, detection_job_id)`). | Tách riêng hoàn toàn khỏi `graph_sync_state` (`ISS-066`) để 2 agent chạy song song không đụng schema/entity/repo và tuân thủ ranh giới sở hữu bảng của Module 6 (`04-data-model-erd.md`). |
| API & RBAC | Giữ nguyên 6 endpoint `/api/v1/reports/{overview,effectiveness,patterns,sar/{case_id},executive-summary,export}`. Thêm: (1) `GET /api/v1/reports/engine-status?project_id=` (`report:read`, kiểm tra project tồn tại `INV-002`, không lộ host/password); (2) `POST /api/v1/reports/sync` body `{ project_id, mode: "incremental"\|"full_rebuild", job_id?: UUID }` (`report:create`, chặn `409` nếu project `ARCHIVED` theo `INV-011`). | Tái sử dụng permission có sẵn (`report:read`, `report:create`). |
| Config / Env | `USFDS_OLAP_ENGINE=duckdb` (`duckdb` \| `clickhouse`), `USFDS_CLICKHOUSE_HOST=`, `USFDS_CLICKHOUSE_PORT=8123`, `USFDS_CLICKHOUSE_USER=default`, `USFDS_CLICKHOUSE_PASSWORD=`, `USFDS_CLICKHOUSE_DATABASE=usfds`, `USFDS_CLICKHOUSE_SECURE=false`, `USFDS_OLAP_SYNC_BATCH_SIZE=20000`, `USFDS_OLAP_SYNC_AUTO=true`. Đồng bộ cả `usfds-server/config.py`, `usfds-worker/config.py`, `deploy/.env.example`. | Deployment-level theo quyết định user; không có UI nhập secrets (`INV-004`). |
| No Pandas (`INV-016`) & Core Engine Guard (`P-04`) | Xóa `usfds-core/src/usfds_core/services/insight_report/engine.py` khỏi cả `CORE_ENGINE_IMPORT_ALLOWLIST` lẫn `PANDAS_IMPORT_ALLOWLIST`. `DuckDBAnalyticEngine` và `ClickHouseAnalyticEngine` trong `usfds-infra` dùng PyArrow / DuckDB `executemany` / native lists (**0 pandas**). | Thu nhỏ cả 2 allowlist bảo vệ kiến trúc ngay trong task này. |

### Edge cases, concurrency & failure handling
- **Engine được cấu hình tường minh nhưng không khả dụng (vd `USFDS_OLAP_ENGINE=clickhouse` nhưng chưa cài `clickhouse-connect` hoặc thiếu `USFDS_CLICKHOUSE_HOST`):** Server vẫn boot bình thường (`/health` OK); `GET /api/v1/reports/engine-status` trả `available=false` + `unavailable_reason`; các endpoint `/overview`, `/effectiveness`, `/patterns`, `/executive-summary`, `/export` (loại `executive`) và `/sync` trả HTTP `503 Service Unavailable` rõ lý do (riêng `/sar/{case_id}` chỉ đọc OLTP `fraud_cases` nên vẫn hoạt động).
- **Non-blocking post-inference sync:** Lỗi push sang ClickHouse sau khi `DetectionJob` hoàn tất **không bao giờ** làm fail `DetectionJob`; ghi `olap_sync_state.status = FAILED`, BullMQ tự retry (`attempts=3`, exponential backoff), và analyst có thể bấm "Đồng bộ OLAP" trên UI.
- **Worker DB hygiene (`INV-008`):** `handle_olap_sync` chạy qua `asyncio.to_thread` theo 3 pha: mở session ngắn đọc job & mark `SYNCING` → **đóng session** → stream `predictions.parquet` từ S3 & batch insert ClickHouse → mở session ngắn mark `SYNCED`/`FAILED`.
- **Empty dataset / 0 cases / `NaN` & `Infinity` (`INV-013`):** Khi `v_transactions` hoặc `v_cases` rỗng (đặc biệt trên ClickHouse nơi `SUM`/`AVG` trên 0 dòng trả `0` hoặc `nan`), mọi hàm tổng hợp trong `SqlInsightEngine` bọc `_safe_float` / `COALESCE` để đảm bảo không bao giờ phát `NaN`/`Infinity` ra JSON và luôn giữ funnel đơn điệu `Stage1 >= Stage2 >= Stage3 >= Stage4`.
- **Project Isolation (`INV-002`):** Mọi bản ghi trong ClickHouse `fact_transactions` mang `project_id`; mọi truy vấn lọc `project_id = {project_id:String}` và `purge_project` chạy `ALTER TABLE fact_transactions DELETE WHERE project_id = {project_id:String} SETTINGS mutations_sync = 1` (hoặc `ALTER TABLE ... DROP PARTITION` theo `project_id`).

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/domain/entities/enums.py` | M1 | Append-only hot-spot: thêm `OlapSyncStatus` (hoặc dùng `SyncStatus` nếu đã có) |
| create | `usfds-core/src/usfds_core/domain/entities/olap_sync.py` | M1 | Entity `OlapSyncRecord` |
| create | `usfds-core/src/usfds_core/repositories/base_olap_sync_repo.py` | M1 | Port `IOlapSyncRepository` |
| create | `usfds-core/src/usfds_core/services/insight_report/olap_ports.py` | M1 | `IAnalyticEngineProvider`, `IAnalyticQuerySession`, `ISqlDialect`, `AnalyticEngineRegistry`, `OlapEngineStatus`, `CaseRowRecord` |
| modify | `usfds-core/src/usfds_core/services/insight_report/engine.py` | M1 | Tái cấu trúc thành `SqlInsightEngine` chạy qua `IAnalyticQuerySession` + `ISqlDialect` (0 `duckdb`, 0 `pandas`) |
| create | `usfds-core/src/usfds_core/services/insight_report/olap_sync_service.py` | M1 | `OlapSyncService` (incremental sync, full_rebuild, status summary) |
| modify | `usfds-core/src/usfds_core/services/insight_report/service.py` | M1 | Nhận `analytic_engine: Optional[IAnalyticEngineProvider]` qua DI thay vì khởi tạo cứng `DuckDBInsightEngine` |
| modify | `usfds-core/src/usfds_core/services/insight_report/__init__.py` | M1 | Append-only hot-spot export |
| modify | `usfds-core/src/usfds_core/services/inference/inference_service.py` | M1 | Thêm optional `on_olap_sync` callback (non-blocking) sau `write_job_facts` (touchpoint merge nhẹ với `ISS-066`) |
| modify | `usfds-core/tests/test_architecture_guards.py` | M1 | Xóa `insight_report/engine.py` khỏi `CORE_ENGINE_IMPORT_ALLOWLIST` và `PANDAS_IMPORT_ALLOWLIST` |
| modify | `usfds-core/tests/test_insight_report_service.py` | M1 | Cập nhật dùng in-memory fake/test `IAnalyticEngineProvider` (hoặc giữ test parity tại `usfds-infra`) + test `AnalyticEngineRegistry` & `OlapSyncService` |
| create | `usfds-infra/src/usfds_infra/database/tables/olap_sync.py` | M2 | ORM model `OlapSyncStateModel` (`table: olap_sync_state`) |
| create | `usfds-infra/src/usfds_infra/database/repos/olap_sync.py` | M2 | `SqlOlapSyncRepository` |
| modify | `usfds-infra/src/usfds_infra/database/{models,repositories,__init__}.py` | M2 | Append-only hot-spots: đăng ký `OlapSyncStateModel`, `SqlOlapSyncRepository` |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_olap_sync_state.py` | M2 | 1 Alembic revision riêng cho `olap_sync_state` (rebase `down_revision` nếu merge sau `ISS-066`) |
| create | `usfds-infra/src/usfds_infra/analytics/__init__.py` | M2 | Exports |
| create | `usfds-infra/src/usfds_infra/analytics/fact_normalizer.py` | M2 | Streaming fact normalizer dùng bounded DuckDB `fetchmany()` (0 pandas) tái sử dụng cho cả DuckDB Parquet & ClickHouse push |
| create | `usfds-infra/src/usfds_infra/analytics/duckdb_engine.py` | M2 | `DuckDBAnalyticEngine(IAnalyticEngineProvider)` + `DuckDBSqlDialect` (0 pandas) |
| create | `usfds-infra/src/usfds_infra/analytics/clickhouse_engine.py` | M2 | `ClickHouseAnalyticEngine(IAnalyticEngineProvider)` + `ClickHouseSqlDialect` (lazy import `clickhouse_connect`, 0 pandas) |
| create | `usfds-infra/src/usfds_infra/analytics/factory.py` | M2 | `build_analytic_engine_registry(...)` dùng chung cho `usfds-server` và `usfds-worker` |
| modify | `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py` | M2 | Append-only hot-spot: thêm `JOB_OLAP_SYNC = "olap_sync"` |
| modify | `usfds-infra/src/usfds_infra/job_queue/__init__.py` | M2 | Append-only export `JOB_OLAP_SYNC` |
| create | `usfds-infra/tests/test_duckdb_analytic_engine.py` | M2 | Full FDS metric & `INV-013` parity tests trên `DuckDBAnalyticEngine` + `SqlInsightEngine` |
| create | `usfds-infra/tests/test_clickhouse_analytic_engine.py` | M2 | Unit/contract tests cho `ClickHouseAnalyticEngine` (`ReplacingMergeTree` DDL, `ClickHouseSqlDialect`, `project_id` scoping, batch insert, `is_available`, `TEMPORARY TABLE v_cases`) |
| create | `usfds-infra/tests/test_olap_sync_repository.py` | M2 | Tests persistence + upsert + cascade delete cho `SqlOlapSyncRepository` |
| modify | `usfds-server/src/usfds_server/config.py` | M3 | Append-only hot-spot: thêm `olap_engine`, `clickhouse_*`, `olap_sync_batch_size`, `olap_sync_auto` |
| modify | `usfds-server/src/usfds_server/providers/repos.py` | M3 | Append-only hot-spot: thêm `get_olap_sync_repo` |
| modify | `usfds-server/src/usfds_server/providers/insight.py` | M3 | Thêm `get_analytic_engine_registry`, `get_active_analytic_engine`, `get_olap_sync_service`, `build_olap_sync_trigger`; inject vào `get_insight_report_service` |
| modify | `usfds-server/src/usfds_server/providers/detection.py` | M3 | Gắn `on_olap_sync` trigger cho `InferenceService` (touchpoint merge nhẹ với `ISS-066`) |
| modify | `usfds-server/src/usfds_server/routers/insight_report_router.py` | M3 | Xử lý `503` khi OLAP engine unavailable; thêm `GET /api/v1/reports/engine-status` và `POST /api/v1/reports/sync` |
| modify | `usfds-server/src/usfds_server/schemas/insight_report_api_schemas.py` | M3 | Thêm `SyncOlapEngineRequest` |
| modify | `usfds-worker/src/usfds_worker/config.py` | M3 | Thêm `olap_engine`, `clickhouse_*`, `olap_sync_batch_size`, `olap_sync_auto` vào `WorkerSettings` |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M3 | Inject `analytic_engine` vào `handle_insight_report`; thêm `handle_olap_sync` (3-phase DB hygiene); gắn `on_olap_sync` vào `handle_batch_inference` (touchpoint merge nhẹ với `ISS-066`) |
| modify | `usfds-worker/src/usfds_worker/main.py` | M3 | Append-only hot-spot: đăng ký `JOB_OLAP_SYNC` vào `ANALYTICS_QUEUE_HANDLERS` |
| modify | `deploy/.env.example` | M3 | Append-only hot-spot: ghi chú `USFDS_OLAP_ENGINE`, `USFDS_CLICKHOUSE_*`, `USFDS_OLAP_SYNC_*` |
| modify | `deploy/docker-compose.yml` | M3 | Thêm service tùy chọn `clickhouse` (`profiles: ["clickhouse"]`) để tiện test E2E local |
| modify | `usfds-server/tests/test_insight_report_api.py` | M3 | Thêm API/RBAC/503/queue-sync tests cho `/api/v1/reports/engine-status` và `/sync` |
| modify | `usfds-web/src/types/insightReport.ts` | M4 | Thêm `OlapEngineStatus`, `OlapSyncSummary`, `OlapSyncResult` |
| modify | `usfds-web/src/api/insightReportApi.ts` | M4 | Thêm `getEngineStatus`, `syncEngine` |
| create | `usfds-web/src/hooks/useInsightEngineStatus.ts` | M4 | Hook chuẩn `INV-014` (auto-poll khi pending/syncing + `syncEngineMutation`) |
| modify | `usfds-web/src/components/modules/InsightReportModule.tsx` | M4 | Dùng `useInsightEngineStatus` hiển thị badge engine active, trạng thái sync và nút "Đồng bộ OLAP" / "Tái tạo toàn bộ" |
| modify | `usfds-web/src/components/modules/reports/InsightReportTabs.test.tsx` | M4 | MSW tests cho engine badge (`duckdb` vs `clickhouse`), sync status và trigger sync |
| modify | `docs/arch/01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `04-data-model-erd.md`, `modules/insight-and-warehouse.md` | M2/M4 | Cập nhật đồng bộ kiến trúc & ERD §6 (`INV-015` — **cần user duyệt trước khi sửa `docs/`**) |

## 4. Dependencies & conflicts (with other tasks on BOARD & parallel `ISS-066`)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No (đã tách riêng `olap_sync_state` khỏi `graph_sync_state` và giữ `project_warehouse.py` tương thích nên không phụ thuộc `ISS-066`) |
| D2 | Needed by unfinished task? | No (nền tảng cho `ISS-068` BigQuery/Databricks về sau) |
| C1 | Modified files owned by in-progress task? | Không đụng `docs_dashboard_architecture_review`. **Nếu chạy song song với `ISS-066`:** trùng nhẹ 3 file nối (`inference_service.py`, `providers/detection.py`, `usfds-worker/handlers.py`) + 1 file guard (`test_architecture_guards.py`) — đều là thay đổi cộng thêm 3–10 dòng, giải quyết sạch khi rebase PR thứ hai lên `main` |
| C2 | Hot-spot files touched | Yes (append-only): `usfds-core/domain/entities/enums.py`, `usfds-core/services/insight_report/__init__.py`, `usfds-infra/database/{models,repositories,__init__}.py`, `usfds-infra/job_queue/bullmq_queue.py`, `usfds-server/{config,providers/repos}.py`, `usfds-worker/main.py`, `deploy/.env.example` |
| C3 | Schema change | Yes: thêm bảng `olap_sync_state` (1 Alembic revision riêng; nếu chạy song song với `ISS-066`, PR merge sau cần đổi 1 dòng `down_revision` để giữ 1 head theo `INV-006`) |
| C4 | Public contract change | Additive only: thêm `GET /api/v1/reports/engine-status`, `POST /api/v1/reports/sync`, và `JOB_OLAP_SYNC`; không đổi contract 6 endpoint `/api/v1/reports/*` hiện có |
| C5 | Shared UI shell change | No |

### Quy trình chạy song song `ISS-066` (Graph) & `ISS-067` (OLAP) với 2 sub-agent
1. **Worktree A (`task/pluggable_graph_engine_and_age`):** sở hữu `graph_sync_state`, `usfds-infra/graph/**`, `providers/graph.py`, `network_graph_router.py`, `NetworkGraphExplorer`.
2. **Worktree B (`task/pluggable_olap_engine_and_clickhouse`):** sở hữu `olap_sync_state`, `usfds-infra/analytics/**`, `providers/insight.py`, `insight_report_router.py`, `InsightReportModule`.
3. **Thứ tự merge:** Merge Worktree A (`ISS-066`) vào `main` trước → Rebase Worktree B (`ISS-067`) lên `main` → chỉnh 1 dòng `down_revision` ở migration `olap_sync_state`, gộp 3 dòng hook ở `inference_service.py`/`providers/detection.py`/`handlers.py` + 2 dòng allowlist ở `test_architecture_guards.py` → chạy `./scripts/test.sh` xanh toàn bộ → Merge Worktree B.

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | `/api/v1/reports/engine-status` kiểm tra `report:read` + project tồn tại; `/api/v1/reports/sync` kiểm tra `report:create` + chặn `409` với project `ARCHIVED`. Mọi truy vấn & xóa trên ClickHouse bắt buộc lọc `project_id = {project_id:String}` qua tham số hóa. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Không tạo UI nhập credentials; `USFDS_CLICKHOUSE_*` chỉ đọc từ env và không bao giờ trả về qua `/engine-status` hay error payload. |
| Principles (`P-NN`) | Yes | `P-01` (chọn engine qua env deployment-level), `P-02` (`IAnalyticEngineProvider` + `AnalyticEngineRegistry`), `P-03` (sync & query chạy trên `usfds-worker` `QUEUE_ANALYTICS`), `P-04` (xóa `insight_report/engine.py` khỏi `CORE_ENGINE_IMPORT_ALLOWLIST`, chuyển DuckDB & ClickHouse về `usfds-infra`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | `usfds-core/services/insight_report/engine.py` không còn `duckdb`/`pandas` (thu hẹp cả 2 allowlist); `olap_sync_state` dùng 1 Alembic revision PG-compatible; `fact_normalizer.py` & `clickhouse_engine.py` stream theo batch có giới hạn bộ nhớ và 0 pandas. |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | `JOB_OLAP_SYNC` đồng bộ 1:1 ở `bullmq_queue.py`, `usfds-worker/main.py`, `InlineJobQueue`; `handle_olap_sync` dùng `asyncio.to_thread` + 3-phase DB hygiene; `olap_sync_state` có `ON DELETE CASCADE`; sync lỗi không làm fail `DetectionJob`. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Giữ chuẩn schema `C5` & label normalization `C4`; `SqlInsightEngine` dùng chung giữ nguyên mọi công thức `INV-013` (funnel đơn điệu, `[0,1]` rates, `VERIFIED_CASE` > `DATASET_FALLBACK`, 0 `NaN`/`Infinity`). |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `docs/arch/04-data-model-erd.md` (§6 thêm `olap_sync_state` để pass ERD guard), `01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `modules/insight-and-warehouse.md` (cần user duyệt mục sửa `docs/`). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_analytic_engine_registry_resolves_and_rejects_unknown` (`usfds-core/tests/test_insight_report_service.py`) | `AnalyticEngineRegistry` đăng ký 2 fake OLAP engines | Gọi `get`/`resolve` với tên hợp lệ và không hợp lệ | Trả đúng provider tương ứng, báo `ValueError` khi không tồn tại | `ISS-067` / `P-02` |
| M1 | `test_olap_sync_service_incremental_and_full_rebuild_updates_state` (`usfds-core/tests/test_insight_report_service.py`) | Project có 2 `COMPLETED` `DetectionJob` và fake engine `requires_sync=True` | Chạy `sync_project(mode="incremental")` rồi `sync_project(mode="full_rebuild")` | Incremental chỉ sync job chưa synced; full_rebuild gọi `purge_project` rồi nạp lại toàn bộ và lưu `SYNCED` + `records_synced` | `ISS-067` |
| M1 | `test_core_engine_and_pandas_allowlists_shrink_after_insight_engine_extraction` (`usfds-core/tests/test_architecture_guards.py`) | `insight_report/engine.py` đã chuyển sang `SqlInsightEngine` port-based | Chạy `test_architecture_guards.py` | Pass `INV-005`, `INV-016`, `P-04`; `insight_report/engine.py` bị gỡ khỏi cả 2 allowlist | `ISS-057` / `P-04` / `INV-016` |
| M2 | `test_duckdb_analytic_engine_preserves_fds_metric_invariants_without_pandas` (`usfds-infra/tests/test_duckdb_analytic_engine.py`) | Project với nhiều `DetectionJob` (có re-scan `event_id`), `fraud_cases` (resolved/open/intake-only), `rules`, `blacklist` | Chạy `overview`, `effectiveness`, `patterns`, `executive_summary`, `export` qua `DuckDBAnalyticEngine` + `SqlInsightEngine` | Khớp 100% bất biến `INV-013` (funnel đơn điệu, VDR/FPR/insult/PSI/calibration/simulator/SLA/MTTR, `VERIFIED_CASE` ưu tiên `DATASET_FALLBACK`, 0 `NaN`/`Infinity`) | `ISS-067` / `SUC-22..25` / `INV-013` |
| M2 | `test_clickhouse_analytic_engine_dialect_ddl_scoping_and_unavailable` (`usfds-infra/tests/test_clickhouse_analytic_engine.py`) | `ClickHouseAnalyticEngine` với fake client + `ClickHouseSqlDialect` và cấu hình thiếu host/driver | Gọi `is_available()`, `ensure_schema()`, `sync_job_facts()`, `open_query_session()`, `purge_project()` | Trả `(False, reason)` khi thiếu config/driver; DDL dùng `ReplacingMergeTree(scanned_at)`; mọi SQL dùng `ClickHouseSqlDialect` (`formatDateTime`, `ARRAY JOIN`, `length`, `Float64`), tạo `TEMPORARY TABLE v_cases` trong `session_id` riêng và lọc `project_id` qua tham số hóa | `ISS-067` / `INV-002` |
| M2 | `test_olap_sync_state_migration_pg_compat_and_upsert` (`usfds-infra/tests/test_olap_sync_repository.py`, `test_migrations.py`) | DB đã chạy Alembic upgrade head | Upsert trùng `(project_id, engine_id, detection_job_id)` và chạy `test_migrations.py` | 1 head duy nhất, 0 schema drift, PG compile OK, ERD parity OK, upsert cập nhật đúng trạng thái & `attempt_count` | `ISS-067` / `INV-006` / `INV-015` |
| M3 | `test_insight_engine_status_and_sync_api_rbac_and_503` (`usfds-server/tests/test_insight_report_api.py`) | Project `ACTIVE` & `ARCHIVED`, actor có/không có `report:read`/`report:create`, `USFDS_OLAP_ENGINE=clickhouse` unavailable | Gọi `GET /api/v1/reports/engine-status`, `POST /api/v1/reports/sync`, `GET /api/v1/reports/overview`, `GET /api/v1/reports/sar/{case_id}` | 401/403 đúng RBAC, 409 với project `ARCHIVED`, 503 cho `/overview` & `/sync` (trong khi `/sar/{case_id}` vẫn 200), không lộ ClickHouse host/password | `ISS-067` / `INV-001..004,011` |
| M3 | `test_detection_completion_triggers_non_blocking_olap_sync_in_queue_mode` (`usfds-server/tests/test_insight_report_api.py`) | `dispatch_backend="queue"` với `InlineJobQueue` và fake ClickHouse engine | Hoàn tất 1 `DetectionJob` (cả thành công lẫn ClickHouse lỗi mạng) | Enqueue `JOB_OLAP_SYNC` trên `QUEUE_ANALYTICS`; `olap_sync_state` chuyển `SYNCED` (hoặc `FAILED`) trong khi `DetectionJob` vẫn `COMPLETED` | `ISS-067` / `INV-008` |
| M3 | `test_worker_guards_include_olap_sync_job` (`usfds-worker/tests/test_worker_guards.py`) | Hằng số `JOB_OLAP_SYNC` mới | Chạy `test_worker_guards.py` | Đồng bộ 1:1 giữa `usfds_infra.job_queue`, `usfds_worker.main`, `InlineJobQueue` | `ISS-067` / `INV-008` |
| M4 | `test_insight_report_module_renders_olap_engine_status_and_triggers_sync` (`usfds-web/src/components/modules/reports/InsightReportTabs.test.tsx`) | MSW trả `/v1/reports/engine-status` cho `clickhouse` (`pending_jobs=1`) và `duckdb` (`requires_sync=false`) | Render `InsightReportModule` và bấm "Đồng bộ OLAP" | Ẩn nút sync khi `duckdb`; hiện badge ClickHouse + trạng thái sync; bấm nút gọi `POST /v1/reports/sync` thông qua hook `useInsightEngineStatus` (`INV-014`) và làm mới báo cáo | `ISS-067` / `INV-014` |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
The agent ticks items as it works. This is the task's only to-do list.

- [x] **M1 — Core OLAP Ports, `SqlInsightEngine` & `OlapSyncService`** (`usfds-core`): gỡ bỏ hoàn toàn `duckdb` và `pandas` khỏi `insight_report/engine.py`.
  - [x] [tests] Viết test M1 trong §5 (`test_insight_report_service.py`); xác nhận fail trước khi code.
  - [x] [core] Thêm `OlapSyncStatus` (`enums.py`), `OlapSyncRecord` (`domain/entities/olap_sync.py`), `IOlapSyncRepository` (`repositories/base_olap_sync_repo.py`).
  - [x] [core] Tạo `olap_ports.py` (`IAnalyticEngineProvider`, `IAnalyticQuerySession`, `ISqlDialect`, `AnalyticEngineRegistry`, DTOs) và `olap_sync_service.py` (`OlapSyncService`).
  - [x] [core] Tái cấu trúc `engine.py` thành `SqlInsightEngine` dùng `IAnalyticQuerySession` + `ISqlDialect` (thay `QUALIFY`, `NTILE`, `BOOL_OR`, `strftime`, array ops, named params); cập nhật `InsightReportService` nhận `analytic_engine` qua DI; thêm hook `on_olap_sync` vào `InferenceService`.
  - [x] [core] Thu hẹp `CORE_ENGINE_IMPORT_ALLOWLIST` và `PANDAS_IMPORT_ALLOWLIST` trong `test_architecture_guards.py`.
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Infra Persistence, DuckDB & ClickHouse Adapters** (`usfds-infra`, `docs/arch/04-data-model-erd.md`): hoàn thiện `olap_sync_state` và 2 OLAP adapters (0 pandas).
  - [x] [tests] Viết test M2 trong §5 (`test_duckdb_analytic_engine.py`, `test_clickhouse_analytic_engine.py`, `test_olap_sync_repository.py`).
  - [x] [infra] Tạo `OlapSyncStateModel`, `SqlOlapSyncRepository`, Alembic revision `<rev>_add_olap_sync_state.py`, đăng ký vào hot-spot files (append-only).
  - [x] [infra] Tạo `usfds_infra/analytics/{fact_normalizer,duckdb_engine,clickhouse_engine,factory}.py` (0 pandas; lazy import `clickhouse_connect`) và thêm `JOB_OLAP_SYNC` vào `bullmq_queue.py`.
  - [x] [docs] Cập nhật `docs/arch/04-data-model-erd.md` (§6 thêm `olap_sync_state`) để pass `INV-015` ERD parity.
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M3 — Server DI, Router Endpoints, Worker Handler & Config** (`usfds-server`, `usfds-worker`, `deploy`): cấu hình `.env`, auto-sync sau inference và API `/engine-status` + `/sync`.
  - [x] [tests] Viết test M3 trong §5 (`test_insight_report_api.py`, `test_worker_guards.py`).
  - [x] [server] Cập nhật `config.py`, `providers/repos.py`, `providers/insight.py`, `providers/detection.py`, `routers/insight_report_router.py`, `schemas/insight_report_api_schemas.py`.
  - [x] [worker] Cập nhật `usfds-worker/config.py`, `handlers.py` (`handle_insight_report`, `handle_olap_sync`, `handle_batch_inference`), `main.py` (đăng ký `JOB_OLAP_SYNC`), và `deploy/.env.example`.
  - [x] [verify] `./scripts/test.sh core infra server worker`
- [x] **M4 — Web UI Engine Status & Sync Trigger + Arch Doc Sync** (`usfds-web`, `docs/arch/`): hiển thị badge OLAP engine & nút đồng bộ trên `InsightReportModule`.
  - [x] [tests] Viết test M4 trong §5 (`InsightReportTabs.test.tsx`).
  - [x] [web] Cập nhật `types/insightReport.ts`, `api/insightReportApi.ts`, tạo hook `hooks/useInsightEngineStatus.ts` (`INV-014`), cập nhật `components/modules/InsightReportModule.tsx`.
  - [x] [docs] Cập nhật `docs/arch/01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `modules/insight-and-warehouse.md`.
  - [x] [verify] `./scripts/test.sh` (full suite: core, infra, server, worker, web)

Checkpoint log:
- 26-11-30 M1: `./scripts/test.sh core` — `250 passed, 15 skipped in 32.35s` (PASS). No deviations.
- 26-11-30 M2: `./scripts/test.sh core infra` — `core: 250 passed, 15 skipped in 21.05s`; `infra: 66 passed in 7.85s` (PASS). Alembic revision `1d0502372a8c` (down_revision `b536d6069bc6`). Fixed `test_migrations.py` downgrade target to explicit `f56bffce222f` instead of `-1`.
- 26-11-30 M3: `./scripts/test.sh core infra server worker` — `core: 250 passed, 15 skipped`; `infra: 66 passed`; `server: 80 passed`; `worker: 15 passed` (PASS). Added optional `clickhouse` profile service in `deploy/docker-compose.yml`.
- 26-11-30 M4: `./scripts/test.sh core infra server worker web` — `core: 250 passed, 15 skipped`; `infra: 66 passed`; `server: 80 passed`; `worker: 15 passed`; `web: 36 test files / 121 passed + 3/3 layering/theme guards` + `npm run build` & `npm run lint` exit 0 (PASS). No deviations.
- 26-11-30 Review fixes: Resolved all 5 blockers + 2 risks + 1 nit from `usfds-review` (ClickHouse `TEMPORARY TABLE v_facts`, null-safe `toString`, top-level `session_id` & db-free `ensure_schema()`, KS `CASE WHEN COUNT(*) > 0`, `handle_olap_sync` Phase 2 `try/except` preventing stuck `SYNCING`, `join_use_nulls`-safe `coalesce`, `ResourceConflictError` in `NON_RETRYABLE_ERRORS`, public `validate_sync_preconditions`). Re-verified `./scripts/test.sh core infra server worker web` (`core: 250 passed, 15 skipped`; `infra: 68 passed`; `server: 81 passed`; `worker: 15 passed`; `web: 36 files / 121 passed + 3/3 guards`, `npm run build` & `npm run lint` exit 0).

## 7. Review hotspots (filled in after implementation)
1. `usfds-core/src/usfds_core/services/insight_report/olap_ports.py:55-96` (M1): `render_named_params` SQL placeholder substitution skips single-quoted string literals and `::` casts so `:name` params are safely translated to `$name` (DuckDB) or `{name:Type}` (ClickHouse) without corrupting timestamps/strings; covered by `test_insight_report_service.py`, `test_duckdb_analytic_engine.py`, `test_clickhouse_analytic_engine.py`.
2. `usfds-core/src/usfds_core/services/insight_report/engine.py:665-705,1045-1080` (M1/Review): Portable SQL rewrites replacing DuckDB-only `NTILE(10)`, `QUALIFY`, `from_json`/`unnest`, `_opt_float` NaN sanitization, and `CASE WHEN COUNT(*) > 0 THEN MAX(...) ELSE NULL END` for single-class KS parity across DuckDB and ClickHouse; covered by `test_insight_report_service.py`, `test_duckdb_analytic_engine.py`, `test_clickhouse_analytic_engine.py`.
3. `usfds-infra/src/usfds_infra/analytics/clickhouse_engine.py:110-120,215-265,475-565` (M2/Review): Null-safe `toString()` dialect casts, top-level `session_id` kwarg + db-free `ensure_schema()` handshake, `ReplacingMergeTree(scanned_at)` DDL, session-scoped `TEMPORARY TABLE v_facts` + `v_cases` + `v_transactions` with `join_use_nulls`-safe `coalesce`, and parameterized `project_id` filtering; covered by `test_clickhouse_analytic_engine.py` (NOTE: real ClickHouse runtime SQL execution still requires manual E2E in §9).
4. `usfds-infra/src/usfds_infra/database/migrations/versions/1d0502372a8c_add_olap_sync_state.py:21-60` (M2): Single-head Alembic revision adding `olap_sync_state` (`if_not_exists=True`, `ON DELETE CASCADE` on `projects` & `detection_jobs`, `UQ(project_id, engine_id, detection_job_id)`); covered by `test_migrations.py` & `test_olap_sync_repository.py` (incl. `ON DELETE CASCADE` test).
5. `usfds-server/src/usfds_server/routers/insight_report_router.py:92-160` (M3/Review): RBAC (`report:read` / `report:create`), public `validate_sync_preconditions` (`ARCHIVED` `409`, `AnalyticEngineUnavailableError` -> `503`, keeping OLTP-only `/sar/{case_id}` at `200`), cross-project `job_id` `404`, and secret-free `/engine-status`; covered by `test_insight_report_api.py` & `test_route_security_guard.py`.
6. `usfds-worker/src/usfds_worker/handlers.py:160-255,565-645` & `usfds-worker/src/usfds_worker/main.py:94` (M3/Review): Non-blocking post-commit `JOB_OLAP_SYNC` dispatch, 3-phase DB hygiene with `try/except` around `ensure_schema()`/`purge_project()` (never leaves `olap_sync_state` stuck in `SYNCING`), and `ResourceConflictError` in `NON_RETRYABLE_ERRORS`; covered by `test_insight_report_api.py` & `test_worker_guards.py`.
7. `usfds-web/src/hooks/useInsightEngineStatus.ts:18-62` & `usfds-web/src/components/modules/InsightReportModule.tsx:160-245` (M4): Hook-routed engine status polling (`pending_jobs`/`syncing_jobs > 0`), cache invalidation after sync, and Vietnamese UI controls respecting `canCreateReport`; covered by `test_insight_report_module_renders_olap_engine_status_and_triggers_sync` & `test_layering_guard.mjs`.

## 8. Open questions
- **Phê duyệt sửa `docs/`:** Tương tự `ISS-066`, cần xác nhận cho phép cập nhật `docs/arch/{01,02,03,04,modules/insight-and-warehouse}.md` (`INV-015` + ERD guard).
- **Optional ClickHouse service trong `deploy/docker-compose.yml`:** Giữ nguyên `docker-compose.yml` mặc định gọn nhẹ (chỉ thêm env gợi ý trong `deploy/.env.example`) hay thêm 1 Docker Compose profile `clickhouse` (`profiles: ["clickhouse"]`) để dễ test E2E local?

## 9. Manual E2E verification (post-merge)
- [ ] Khởi chạy 1 instance ClickHouse (Docker `clickhouse/clickhouse-server:24-alpine` hoặc ClickHouse Cloud), cấu hình `USFDS_OLAP_ENGINE=clickhouse` + `USFDS_CLICKHOUSE_*` trong `.env`, chạy 1 Batch Detection job và xác nhận `JOB_OLAP_SYNC` tự động đẩy dữ liệu vào bảng `fact_transactions`.
- [ ] So sánh output của cả 4 tab Insight & Report (`Tổng quan`, `Hiệu quả`, `Loại hình & mẫu hình`, `Xuất báo cáo Executive`) giữa `USFDS_OLAP_ENGINE=duckdb` và `USFDS_OLAP_ENGINE=clickhouse` trên cùng 1 project: KPI, funnel 4 tầng, VDR, FPR, PSI, dual-threshold simulator khớp nhau hoàn toàn.
- [ ] Resolve 1 `fraud_cases` sang `RESOLVED_FRAUD` và tải lại tab `Tổng quan` ngay lập tức: xác nhận `VERIFIED_CASE` cập nhật real-time qua `TEMPORARY TABLE v_cases` mà không cần chạy lại OLAP sync.
- [ ] Kiểm tra 2 project khác nhau trên cùng database ClickHouse: xác nhận cô lập hoàn toàn theo `project_id` và `mode=full_rebuild` chỉ xóa/nạp lại dữ liệu của đúng project được chọn.
