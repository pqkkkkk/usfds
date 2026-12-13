# Plan: System Maintenance Mode & Admin-Configurable OLAP/Graph Engine Switching

> **Task ID:** `storage_engine_config_and_migration` (= this file name) · **Issues:** ISS-074 · **Spec:** `docs/arch/01-context-and-runtime.md`, `docs/arch/modules/insight-and-warehouse.md`, `docs/arch/modules/investigation-and-graph.md`, `docs/issues/12-12-2026.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Done (26-12-13)

## 1. Context (facts)
- Trong chế độ Client–Server, các adapter OLAP (`duckdb`, `clickhouse`) và Graph (`ladybug`, `apache_age`) đã được đăng ký đồng thời qua Registry Pattern tại `usfds-infra/src/usfds_infra/analytics/factory.py:11-25` và `usfds-infra/src/usfds_infra/graph/factory.py:11-43`, và driver đã được cài sẵn trong `deploy/Dockerfile.server:21` & `deploy/Dockerfile.worker:21`. Dữ liệu nguồn chuẩn (`C5`) nằm trên Object Storage (`predictions.parquet` & `warehouse/{project_id}/fact_transactions/`), còn bảng `olap_sync_state` và `graph_sync_state` đã tách trạng thái theo khóa `(project_id, engine_id, detection_job_id)`.
- Tuy nhiên, cấu hình engine hiện bị khóa cứng vào biến môi trường tĩnh (`usfds-server/src/usfds_server/config.py:201-258`, `usfds-worker/src/usfds_worker/config.py:27-41`); `providers/insight.py:52-74` và `usfds-worker/src/usfds_worker/main.py:295-310` khởi tạo ClickHouse từ env và không đọc từ `system_settings`.
- Chưa có cơ chế **Maintenance Mode** (chặn request ghi/tác vụ mới, đợi job đang chạy hoàn tất) và chưa có orchestration chuyển đổi động cơ lưu trữ toàn hệ thống (staging cấu hình đích → backfill dữ liệu lịch sử sang `target_engine_id` → cutover nguyên tử hoặc rollback nếu lỗi).
- `POST /api/v1/reports/sync` (`usfds-server/src/usfds_server/routers/insight_report_router.py:141-153`) dùng `enqueue_and_wait` với timeout 120s (khác `POST /api/v1/network/sync` chạy nền `queued: True` tại `network_graph_router.py:175-197`) → backfill lịch sử lớn bị `504 Timeout`.
- `GraphSyncService.execute_sync_io` ở mode `full_rebuild` (`usfds-core/src/usfds_core/services/investigation/graph_sync_service.py:260-267`) nạp toàn bộ job của project vào một `GraphSyncBatch` duy nhất (`target_job_id=None`) → rủi ro OOM (`INV-007`) và mất checkpoint từng job.
- `handle_olap_sync` (`usfds-worker/src/usfds_worker/handlers.py:671-680`) chưa nhận `engine_id` override (trong khi `handle_graph_sync:588-590` đã có), chưa có cơ chế thu hồi bản ghi `SYNCING` bị treo khi worker crash, và dự án `ARCHIVED` bị chặn `409` khiến báo cáo/đồ thị lịch sử của project đã lưu trữ bị trống sau khi đổi engine.
- Trên UI (`usfds-web/src/components/modules/InsightReportModule.tsx:227`, `NetworkGraphExplorer.tsx:527`), user chỉ có quyền đọc (`report:read` / `case:read`) bị ẩn nút Sync và không thấy banner cảnh báo khi dữ liệu lịch sử chưa được đồng bộ.
- `AGENTS.md` (Directive #1) và `docs/arch/03-system-invariants.md:18` (`P-01`) hiện giới hạn secret-entry UI chỉ cho external data sources (`ISS-070`); người dùng đã duyệt nới rộng cho phép `system_admin` cấu hình runtime & write-only Fernet-encrypted credentials của storage/analytic/graph engines trên UI.

## 2. Goal, scope verdict & non-goals
- **Goal:** Cho phép `system_admin` cấu hình động cơ OLAP (`duckdb` / `clickhouse`) và Graph (`ladybug` / `apache_age`), kiểm tra kết nối, và kích hoạt chuyển đổi động cơ an toàn qua **System Maintenance Mode** (`IDLE -> DRAINING -> MIGRATING -> IDLE | FAILED`) — tự động dừng tiếp nhận tác vụ mới, đợi toàn bộ job đang chạy hoàn tất, đồng bộ dữ liệu lịch sử theo từng `DetectionJob` sang `target_engine_id`, rồi cắt chuyển nguyên tử tại runtime (không cần sửa code/rebuild) hoặc hủy quay về động cơ cũ nếu lỗi.
- **Scope:** OK — đã tách phần cấu hình các tham số vận hành còn lại sang `ISS-075` (gắn với `ISS-058`) theo xác nhận của người dùng.
- **Non-goals / omitted:**
  - Không làm migrate chế độ Standalone/Desktop (SQLite + Local) sang Client–Server.
  - Không làm migrate Object Storage (RustFS ↔ AWS S3/R2) hay OLTP DB (PostgreSQL → PostgreSQL) trên UI.
  - Không làm dual-write / shadow live traffic khi đang chuyển đổi (dùng Maintenance Mode dừng nhận tác vụ mới rồi đồng bộ).
  - Không thêm adapter mới (Neo4j, BigQuery, Databricks thuộc `ISS-068 Roadmap`), nhưng mọi cơ chế cấu hình/sync/cutover đi qua `AnalyticEngineRegistry` & `GraphEngineRegistry` (`P-02`) nên tự tương thích khi thêm adapter sau này.
  - Không đưa các tham số bootstrap (`USFDS_DB_URL`, `USFDS_JWT_SECRET`, `USFDS_CREDENTIALS_ENCRYPTION_KEY`) lên UI.
- **Assumptions:**
  - `usfds-server` và `usfds-worker` dùng chung PostgreSQL (`system_settings`) và chung `USFDS_CREDENTIALS_ENCRYPTION_KEY` (đã là yêu cầu bắt buộc từ `ISS-070`).
  - Trong `auth_mode="required"`, việc lưu mật khẩu/URL có secret lên DB bị từ chối nếu chưa đặt `USFDS_CREDENTIALS_ENCRYPTION_KEY` (tái sử dụng `DisabledSecretCipher` tại `usfds-infra/src/usfds_infra/security/secret_cipher.py:59-71`).

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> DRAINING : "POST /system-metadata/storage-engines/migrate\n(Test Connection OK, stage target config)"
    DRAINING --> MIGRATING : "StorageMigrationPoller:\nactive_workloads == 0 -> fan-out per-job sync"
    DRAINING --> IDLE : "POST /system-metadata/maintenance/cancel\n(drop staged config)"
    MIGRATING --> IDLE : "pending==0 & syncing==0 & failed==0\n-> promote target config & active_engine_id"
    MIGRATING --> FAILED : "pending==0 & syncing==0 & failed>0\n(keep old active_engine_id)"
    FAILED --> MIGRATING : "POST /system-metadata/maintenance/retry\n(re-enqueue FAILED jobs only)"
    FAILED --> IDLE : "POST /system-metadata/maintenance/cancel\n(drop staged config, keep old engine)"
```

```mermaid
sequenceDiagram
    participant Admin as "usfds-web (Admin)"
    participant API as "usfds-server (Router + Middleware)"
    participant DB as "PostgreSQL (system_settings + *_sync_state)"
    participant Poller as "StorageMigrationPoller"
    participant Worker as "usfds-worker (QUEUE_ANALYTICS)"
    participant Target as "Target Engine (ClickHouse / AGE)"

    Admin->>API: "POST /storage-engines/test-connection"
    API->>Target: "No DB session held -> probe & check availability"
    Target-->>API: "{ok: true, latency_ms}"
    Admin->>API: "POST /storage-engines/migrate (domain, target_engine_id, config)"
    API->>DB: "Save system.maintenance = DRAINING + staged target config (Fernet)"
    Note over API: "MaintenanceModeMiddleware returns 503 for business routes;\nIngestion & Feedback pollers pause; RemoteTrainingPoller finishes active runs"
    Poller->>DB: "Count PENDING/RUNNING training, detection, ingestion, feedback"
    Poller->>DB: "Count == 0 -> status = MIGRATING; mark target jobs PENDING"
    Poller->>Worker: "Enqueue 1 JOB_OLAP_SYNC / JOB_GRAPH_SYNC per DetectionJob (use_staged_config=true)"
    Worker->>DB: "Phase 1: read staged config + mark job SYNCING (close session)"
    Worker->>Target: "Phase 2: stream Parquet C5 facts -> insert/merge batch"
    Worker->>DB: "Phase 3: mark job SYNCED (or FAILED)"
    Poller->>DB: "All jobs SYNCED -> promote storage_engine.{olap|graph}, status = IDLE"
    Admin->>API: "GET /system-metadata/maintenance-status"
    API-->>Admin: "{status: IDLE, active_engine_id: target_engine_id}"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Storage (`system_settings`) | Dùng 3 keys trong bảng `system_settings` có sẵn (**không cần Alembic migration**): `storage_engine.olap` (`category="warehouse"`), `storage_engine.graph` (`category="graph"`), `system.maintenance` (`category="system"`). | Bảng `system_settings` (`tables/system_settings.py`) đã có JSONB trên PG; giữ cấu trúc schema tối giản. |
| Config resolution & Secrets | Helper dùng chung `usfds-infra/src/usfds_infra/storage_engines/runtime.py` đọc `system_settings` và fallback về biến `USFDS_*` trong `.env` cho mọi trường chưa override. Secret (`clickhouse.password`, `apache_age.db_url`) mã hóa bằng `FernetSecretCipher` (`secret_cipher.py`); API trả về chỉ có `has_secret: bool` và `masked_db_url`, tuyệt đối không trả plaintext. Bỏ trống secret khi cập nhật sẽ giữ nguyên ciphertext cũ. | Bảo toàn 100% backward compatibility cho mọi test/deployment cũ; tái sử dụng `MultiFernet` & key rotation của `ISS-070`. |
| API / RBAC | Dưới `/api/v1/system-metadata`:<br>• `GET /maintenance-status` (`get_actor_context` — mọi user đã đăng nhập, chỉ trả trạng thái & tiến độ không nhạy cảm cho banner toàn cục)<br>• `GET /storage-engines/config` (`system_metadata:manage`) — trả cấu hình hiện tại (masked), danh sách engine đã đăng ký + trạng thái `available`, ma trận tiến độ sync đa project<br>• `PATCH /storage-engines/config` (`system_metadata:manage`) — cập nhật tham số non-switching (`sync_auto`, `sync_batch_size`, `stale_sync_timeout_minutes`, cấu hình non-active engine, cache params); chặn sửa `active_engine_id` trực tiếp (bắt buộc qua `/migrate`)<br>• `POST /storage-engines/test-connection` (`system_metadata:manage`) — 3-phase DB hygiene (`INV-008`), đóng session trước khi probe mạng<br>• `POST /storage-engines/migrate` (`system_metadata:manage`) — validate + test connection + vào `DRAINING` (`409` nếu đang không ở `IDLE`)<br>• `POST /storage-engines/maintenance/retry` (`system_metadata:manage`) — thử lại các job `FAILED` (`409` nếu không ở `FAILED`)<br>• `POST /storage-engines/maintenance/cancel` (`system_metadata:manage`) — hủy `DRAINING`/`FAILED`, xóa staged config, giữ nguyên engine cũ | Tái sử dụng permission `system_metadata:manage` (`GrantScope.SYSTEM`), bảo toàn `INV-001..003`. |
| Maintenance Middleware | `MaintenanceModeMiddleware` trong `api.py`: khi `system.maintenance.status != "IDLE"`, trả `503 Service Unavailable` (`ApiResponse.fail` + `Retry-After: 30`) cho mọi `/api/v1/*` trừ allowlist: `/health`, `/api/health`, `/api/v1/auth/*`, `/api/v1/system-metadata/maintenance-status`, `/api/v1/system-metadata/storage-engines*`, `/api/v1/system-metadata/maintenance*`. | Chặn tuyệt đối dữ liệu mới/job mới trong khi `system_admin` vẫn đăng nhập & vận hành cắt chuyển bình thường. |
| Poller Coordination | `IngestionSchedulerPoller` & `LabelFeedbackPoller` bỏ qua tick khi `system.maintenance.status != "IDLE"`. `RemoteTrainingPoller` **tiếp tục chạy** trong `DRAINING` để job Modal đang chạy có thể kết thúc. `StorageMigrationPoller` mới điều phối `DRAINING -> MIGRATING -> IDLE|FAILED`. | Ngăn deadlock khi có remote training job đang chạy trong lúc drain. |
| Worker & Sync Hardening | • Mở rộng payload `JOB_OLAP_SYNC` và `JOB_GRAPH_SYNC` (backward-compatible) thêm `engine_id`, `use_staged_config`, `allow_archived`, `migration_id` (không thêm `JOB_*` mới).<br>• `POST /api/v1/reports/sync` ở queue mode chuyển sang async `enqueue` trả `queued: True` (đồng nhất `POST /api/v1/network/sync`, bỏ timeout 120s); sync mode giữ nguyên trả kết quả trực tiếp.<br>• `GraphSyncService.execute_sync_io` mode `full_rebuild` purge 1 lần rồi chạy từng `DetectionJob` (`target_job_id=job.job_id`), không gộp tất cả job vào 1 `GraphSyncBatch` trong RAM (`INV-007`).<br>• Thu hồi bản ghi `SYNCING` quá hạn `stale_sync_timeout_minutes` (mặc định 30 phút) sang `FAILED`. | Loại bỏ OOM, loại bỏ 504 timeout, checkpoint độc lập từng job, và giữ `test_worker_guards.py` đồng bộ 1:1. |
| Config / Env | Thêm 3 biến env tùy chọn (có default an toàn): `USFDS_MAINTENANCE_POLLER_ENABLED=true`, `USFDS_MAINTENANCE_POLL_INTERVAL_SECONDS=3`, `USFDS_STORAGE_ENGINE_ALLOW_LOOPBACK=false` (tự động cho phép loopback trong `auth_mode="local_auto"`, chặn cloud metadata `169.254.0.0/16` & `metadata.google.internal` ở mọi mode). | Cập nhật `usfds-server/src/usfds_server/config.py` và `deploy/.env.example`. |

### Edge cases, concurrency & failure handling
- **Active job đang chạy khi bắt đầu migrate:** Ở trạng thái `DRAINING`, `IActiveWorkloadInspector` đếm `PENDING`/`RUNNING` trên 4 bảng (`training_runs`, `detection_jobs`, `ingestion_runs`, `label_feedback_jobs`). Chỉ chuyển sang `MIGRATING` khi tổng = 0. Admin có thể hủy ở `DRAINING` để thoát bảo trì ngay.
- **Fast-path không cần sync:** Chuyển sang engine `requires_sync=False` (vd rollback `clickhouse -> duckdb`, `apache_age -> ladybug`) hoặc hệ thống có 0 completed `DetectionJob` → ngay khi drain xong, promote cấu hình + `active_engine_id` và về `IDLE` tức thì.
- **Race condition & Duplicate migration:** Kiểm tra `system.maintenance.status == "IDLE"` trong transaction; mọi lệnh `/migrate` song song bị từ chối `409 Conflict`. Job fan-out dùng deterministic `job_id=f"mig-{migration_id}-{job_id}"` tránh enqueue trùng.
- **Worker crash giữa chừng:** `StorageMigrationPoller` quét các dòng `SYNCING` có `updated_at < now - stale_sync_timeout_minutes` và đánh dấu `FAILED`, sau đó chuyển `system.maintenance` sang `FAILED` để admin bấm **Thử lại** hoặc **Hủy** (không bao giờ treo vĩnh viễn).
- **Backward compatibility với tests monkeypatch `get_active_analytic_engine`:** `get_active_analytic_engine(storage=storage)` và `get_active_graph_engine(registry)` giữ nguyên chữ ký hàm (đọc `system_settings` qua short `session_scope(_server_deps._session_factory)` bên trong), và `WorkerContext` giữ ưu tiên override cho test khi `engine_id_override` không khác engine đang inject.
- **Project `ARCHIVED`:** Endpoint user thông thường (`/v1/reports/sync`, `/v1/network/sync`) vẫn chặn `ARCHIVED` với `409` (`INV-011`). Chỉ migration hệ thống truyền `allow_archived=include_archived` (mặc định `True`) để dự án lưu trữ vẫn xem được lịch sử sau cutover.
- **Desktop/local fallback:** Khi chạy local (SQLite), chọn `apache_age` không có Postgres URL sẽ báo `available=false` rõ ràng khi Test Connection / Migrate (không fallback ngầm).

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `usfds-core/src/usfds_core/domain/schemas/storage_engine_config.py` | M1 | Pydantic schemas cho `OlapEngineSettings`, `GraphEngineSettings`, `MaintenanceState`, `ActiveWorkloadSummary` |
| create | `usfds-core/src/usfds_core/services/system/storage_engine_ports.py` | M1 | `IActiveWorkloadInspector`, `IStorageEngineRuntimeResolver` ports |
| create | `usfds-core/src/usfds_core/services/system/storage_engine_service.py` | M1 | `StorageEngineConfigService` & `StorageMigrationService` (state machine `IDLE/DRAINING/MIGRATING/FAILED`, test connection, cutover, retry, cancel) |
| create | `usfds-core/src/usfds_core/services/system/__init__.py` | M1 | Exports |
| modify | `usfds-core/src/usfds_core/repositories/base_olap_sync_repo.py` | M1 | Thêm `list_by_engine`, `fail_stale_syncing` |
| modify | `usfds-core/src/usfds_core/repositories/base_graph_sync_repo.py` | M1 | Thêm `list_by_engine`, `fail_stale_syncing` |
| modify | `usfds-core/src/usfds_core/services/insight_report/olap_sync_service.py` | M1 | Hỗ trợ `allow_archived` + recovery stale `SYNCING` |
| modify | `usfds-core/src/usfds_core/services/investigation/graph_sync_service.py` | M1 | Per-job `full_rebuild` (bỏ gộp toàn bộ job vào 1 batch `INV-007`), `allow_archived`, recovery stale `SYNCING` |
| create | `usfds-infra/src/usfds_infra/storage_engines/__init__.py` | M1 | Exports |
| create | `usfds-infra/src/usfds_infra/storage_engines/runtime.py` | M1 | Resolve dynamic OLAP/Graph config từ `system_settings` + env fallback + `FernetSecretCipher` + SSRF check + `SqlActiveWorkloadInspector` |
| modify | `usfds-infra/src/usfds_infra/database/repos/olap_sync.py` | M1 | Implement `list_by_engine`, `fail_stale_syncing` |
| modify | `usfds-infra/src/usfds_infra/database/repos/graph_sync.py` | M1 | Implement `list_by_engine`, `fail_stale_syncing` |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M2 | `WorkerContext` giữ OLAP env fallbacks; `_resolve_worker_analytic_engine` & `_resolve_worker_graph_engine` đọc `system_settings` / staged config; `handle_olap_sync` & `handle_graph_sync` hỗ trợ `engine_id`, `use_staged_config`, `allow_archived`, stale recovery & per-job checkpoint |
| modify | `usfds-worker/src/usfds_worker/main.py` | M2 | Hot-spot (append-only): truyền OLAP env fallbacks vào `WorkerContext` |
| create | `usfds-server/src/usfds_server/services/migration_poller.py` | M3 | `StorageMigrationPoller` (3-phase DB hygiene `INV-008`) |
| create | `usfds-server/src/usfds_server/providers/storage_engines.py` | M3 | DI providers cho `StorageEngineConfigService` & `StorageMigrationService` |
| create | `usfds-server/src/usfds_server/schemas/storage_engine_api_schemas.py` | M3 | Request/Response schemas cho Storage Engines & Maintenance API |
| modify | `usfds-server/src/usfds_server/config.py` | M3 | Hot-spot (append-only): `maintenance_poller_enabled`, `maintenance_poll_interval_seconds`, `storage_engine_allow_loopback` |
| modify | `usfds-server/src/usfds_server/providers/insight.py` | M3 | Đọc dynamic OLAP config từ `system_settings` với env fallback (giữ nguyên chữ ký `get_active_analytic_engine(storage)`) |
| modify | `usfds-server/src/usfds_server/providers/graph.py` | M3 | Đọc dynamic Graph config từ `system_settings` với env fallback + cache key động |
| modify | `usfds-server/src/usfds_server/routers/insight_report_router.py` | M3 | `POST /api/v1/reports/sync` queue mode chuyển sang async `enqueue` (`queued: True`) |
| modify | `usfds-server/src/usfds_server/routers/system_metadata_router.py` | M3 | Thêm endpoints `/maintenance-status`, `/storage-engines/{config,test-connection,migrate}`, `/storage-engines/maintenance/{retry,cancel}` |
| modify | `usfds-server/src/usfds_server/services/ingestion_scheduler.py` | M3 | Bỏ qua tick khi hệ thống đang Maintenance Mode |
| modify | `usfds-server/src/usfds_server/services/feedback_poller.py` | M3 | Bỏ qua tick khi hệ thống đang Maintenance Mode |
| modify | `usfds-server/src/usfds_server/api.py` | M3 | Hot-spot (append-only): gắn `MaintenanceModeMiddleware` & khởi động `StorageMigrationPoller` trong lifespan |
| modify | `usfds-server/src/usfds_server/dependencies.py` | M3 | Hot-spot (append-only): re-export storage engine providers |
| modify | `usfds-server/tests/conftest.py` | M3 | Truyền OLAP env fallback & `analytic_engine=None` khi không override cho `client_queue_mode` (giữ tương thích monkeypatch hiện có) |
| modify | `deploy/.env.example` | M3 | Hot-spot (append-only): thêm 3 biến env bảo trì/loopback |
| create | `usfds-web/src/types/storageEngines.ts` | M4 | Types cho Storage Engines config, test-connection & Maintenance state |
| create | `usfds-web/src/api/storageEnginesApi.ts` | M4 | API client calls |
| create | `usfds-web/src/hooks/useStorageEnginesAdmin.ts` | M4 | Hook quản lý config, test connection, migrate, retry, cancel + polling tiến độ |
| create | `usfds-web/src/hooks/useMaintenanceStatus.ts` | M4 | Hook toàn cục theo dõi trạng thái bảo trì cho banner |
| create | `usfds-web/src/components/modules/admin/StorageEnginesAdminTab.tsx` | M4 | Giao diện cấu hình OLAP/Graph, Test Connection, Wizard chuyển đổi & Monitor tiến độ |
| create | `usfds-web/src/components/layout/MaintenanceBanner.tsx` | M4 | Banner bảo trì toàn cục hiển thị trạng thái `DRAINING` / `MIGRATING` / `FAILED` |
| modify | `usfds-web/src/pages/AdminUsersPage.tsx` | M4 | Thêm tab `"Động cơ lưu trữ & Bảo trì"` (gated bởi `canManageMetadataTab`) |
| modify | `usfds-web/src/App.tsx` | M4 | Hot-spot (append-only): render `<MaintenanceBanner />` trong shell |
| modify | `usfds-web/src/components/modules/InsightReportModule.tsx` | M4 | Hiển thị banner cảnh báo thiếu dữ liệu lịch sử cho **mọi user** (kể cả read-only) khi `requires_sync && synced_jobs < total_completed_jobs` |
| modify | `usfds-web/src/components/modules/investigation/NetworkGraphExplorer.tsx` | M4 | Hiển thị banner cảnh báo thiếu dữ liệu đồ thị cho **mọi user** (kể cả read-only) khi `requires_sync && synced_jobs < total_completed_jobs` |
| modify | `usfds-web/src/types/insightReport.ts` | M4 | Thêm `queued?: boolean` vào `OlapSyncResult` |
| modify | `usfds-web/src/hooks/index.ts`, `usfds-web/src/api/index.ts`, `usfds-web/src/types/index.ts`, `usfds-web/src/test/server.ts` | M4 | Hot-spot (append-only): barrel exports + default MSW handler cho `GET /v1/system-metadata/maintenance-status` |
| create | `usfds-core/tests/test_storage_engine_migration.py`, `usfds-infra/tests/test_storage_engine_runtime.py`, `usfds-worker/tests/test_storage_engine_migration_worker.py`, `usfds-server/tests/test_storage_engine_migration_api.py`, `usfds-web/src/components/modules/admin/StorageEnginesAdminTab.test.tsx` | M1–M4 | Acceptance & unit tests theo §5 |
| modify | `AGENTS.md`, `docs/arch/03-system-invariants.md`, `docs/arch/01-context-and-runtime.md`, `docs/arch/02-data-and-lifecycle-flows.md`, `docs/arch/modules/insight-and-warehouse.md`, `docs/arch/modules/investigation-and-graph.md` | M5 | Cập nhật chính sách `P-01` & `AGENTS.md` (đã được duyệt) + doc-sync `INV-015` |
| migration | — | — | Không cần Alembic revision mới (dùng bảng `system_settings` đã tồn tại) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No (`ISS-066`, `ISS-067`, `ISS-070`, `ISS-071` đều đã `Done`) |
| D2 | Needed by unfinished task? | No (`ISS-075` ở backlog `Open`) |
| C1 | Modified files owned by in-progress task? | No (task `In progress` duy nhất trên BOARD là `docs_dashboard_architecture_review`, không trùng file) |
| C2 | Hot-spot files touched | `usfds-server/src/usfds_server/{api,config,dependencies}.py`, `usfds-worker/src/usfds_worker/main.py`, `deploy/.env.example`, `usfds-web/src/{App.tsx,hooks/index.ts,api/index.ts,types/index.ts}` (toàn bộ append-only) |
| C3 | Schema change | No (tái sử dụng bảng `system_settings`, `olap_sync_state`, `graph_sync_state`) |
| C4 | Public contract change | Yes (tương thích ngược): `POST /api/v1/reports/sync` ở queue mode chuyển sang async `queued: True`; payload `JOB_OLAP_SYNC` / `JOB_GRAPH_SYNC` thêm trường tùy chọn `engine_id`, `use_staged_config`, `allow_archived`, `migration_id` → consumers: `usfds-web/src/hooks/useInsightEngineStatus.ts`, `usfds-worker/src/usfds_worker/handlers.py` |
| C5 | Shared UI shell change | Yes (append-only): `usfds-web/src/App.tsx` (thêm `<MaintenanceBanner />`) |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Toàn bộ endpoint quản trị yêu cầu `require_system_permission("system_metadata:manage")` (system-scope, chỉ `system_admin`); `GET /maintenance-status` yêu cầu `get_actor_context` (không thêm route nào vào `PUBLIC_ROUTES_ALLOWLIST`); `test_route_security_guard.py` xanh. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Secret ClickHouse / Apache AGE mã hóa Fernet tại nghỉ (`FernetSecretCipher`), write-only (không bao giờ trả plaintext ra API hay error message), bắt buộc có `USFDS_CREDENTIALS_ENCRYPTION_KEY` khi `auth_mode=required`; áp dụng SSRF guard chặn cloud metadata CIDRs khi test/kết nối. |
| Principles (`P-NN`) | Yes | `P-01`: cập nhật phạm vi Secrets UI (đã được user phê duyệt) cho `system_admin` cấu hình runtime & write-only encrypted engine credentials trong `system_settings`; `P-02`: dùng `AnalyticEngineRegistry` & `GraphEngineRegistry`, không `if/else` ở call site; `P-03`: backfill chạy nền trên `QUEUE_ANALYTICS`; `P-04`: `usfds-core` chỉ gọi port `IActiveWorkloadInspector` / `IStorageEngineRuntimeResolver`, adapter nằm trong `usfds-infra`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | Zero `usfds_infra` / `sqlalchemy` / `pandas` import trong `usfds-core`; không tạo migration mới; sửa `GraphSyncService.execute_sync_io` chạy per-job trong `full_rebuild` để tuân thủ `INV-007`; toàn bộ SQL repo tương thích PostgreSQL (`test_pg_compat_guard.py`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | 3-phase DB hygiene trong `StorageMigrationPoller`, `Test Connection`, `handle_olap_sync`, `handle_graph_sync`; idempotent job IDs `mig-{migration_id}-{job_id}`; recovery `SYNCING` treo; `409 Conflict` khi migration song song; endpoint user vẫn chặn `ARCHIVED` (`409`, `INV-011`), chỉ migration hệ thống cho phép `allow_archived`. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Backfill đọc từ canonical Parquet facts (`C5`) và giữ nguyên dedup/ground-truth math; `SqlInsightEngine` & `NetworkGraphService` chỉ đổi adapter phía sau port. |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `AGENTS.md`, `docs/arch/03-system-invariants.md`, `01-context-and-runtime.md`, `02-data-and-lifecycle-flows.md`, `modules/insight-and-warehouse.md`, `modules/investigation-and-graph.md` trong M5 với comment `[26-12-12]`. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_storage_engine_config_encrypts_secrets_and_preserves_on_blank_update` (`usfds-infra/tests/test_storage_engine_runtime.py`) | `system_settings` trống, `FernetSecretCipher` hoạt động | Lưu cấu hình ClickHouse có password, sau đó PATCH chỉ đổi `port` với `password=""` | DB chỉ chứa ciphertext Fernet, API view trả `has_secret=True` (không lộ password), giải mã runtime vẫn trả đúng password cũ | ISS-074, INV-004 |
| M1 | `test_storage_engine_config_rejects_secret_without_key_in_required_mode` (`usfds-infra/tests/test_storage_engine_runtime.py`) | `auth_mode="required"` và `USFDS_CREDENTIALS_ENCRYPTION_KEY=None` | Lưu cấu hình có password / `db_url` | Raises `ValueError` từ `DisabledSecretCipher`, không lưu plaintext | ISS-074, INV-004 |
| M1 | `test_storage_engine_ssrf_blocks_cloud_metadata_host` (`usfds-infra/tests/test_storage_engine_runtime.py`) | Default SSRF guard | Cấu hình/test ClickHouse host `169.254.169.254` hoặc `metadata.google.internal` | Bị từ chối với `ValueError` trước khi mở kết nối mạng | ISS-074, INV-004 |
| M1 | `test_graph_full_rebuild_processes_jobs_individually_not_single_batch` (`usfds-core/tests/test_storage_engine_migration.py`) | Project có 3 completed `DetectionJob`s | Gọi `GraphSyncService.execute_sync_io(..., mode="full_rebuild")` | `purge_project` gọi đúng 1 lần; `extract_sync_batch` được gọi 3 lần với `target_job_id` từng job riêng biệt (không bao giờ `target_job_id=None`) | ISS-074, INV-007 |
| M1 | `test_stale_syncing_records_are_recovered_to_failed` (`usfds-infra/tests/test_storage_engine_runtime.py`) | Bản ghi `olap_sync_state` và `graph_sync_state` kẹt ở `SYNCING` với `updated_at` quá 30 phút | Gọi `fail_stale_syncing` | Chuyển sang `FAILED` kèm thông báo timeout; bản ghi `SYNCING` mới hơn giữ nguyên | ISS-074, INV-008 |
| M2 | `test_worker_olap_and_graph_sync_use_staged_config_and_allow_archived` (`usfds-worker/tests/test_storage_engine_migration_worker.py`) | Project `ARCHIVED` có completed job; `system.maintenance` đang `MIGRATING` với staged config `clickhouse` / `apache_age` | Worker chạy `handle_olap_sync` & `handle_graph_sync` với `engine_id`, `use_staged_config=True`, `allow_archived=True` | Worker resolve đúng engine từ staged config, sync thành công job của project `ARCHIVED`, và vẫn chặn `409` (`ResourceConflictError`) nếu `allow_archived=False` | ISS-074, INV-008, INV-011 |
| M3 | `test_storage_engine_admin_endpoints_enforce_rbac_and_never_leak_secrets` (`usfds-server/tests/test_storage_engine_migration_api.py`) | `auth_mode="required"`, user thường & `system_admin` | Gọi `/storage-engines/*` khi chưa đăng nhập, bằng user thường, và bằng `system_admin` | Chưa đăng nhập → `401`; user thường → `403` cho `/storage-engines/*` nhưng `200` cho `GET /maintenance-status` (không lộ secret); `system_admin` → `200` không lộ plaintext password/URL | ISS-074, INV-001..004 |
| M3 | `test_maintenance_mode_drains_active_jobs_blocks_business_routes_and_completes_cutover` (`usfds-server/tests/test_storage_engine_migration_api.py`) | Hệ thống đang dùng `duckdb` với 1 `TrainingRun` `RUNNING` + 2 completed `DetectionJob`s (1 active project, 1 archived project) | Admin gọi `POST /storage-engines/migrate` sang fake `clickhouse` → client gọi `POST /api/v1/projects` → hoàn tất `TrainingRun` → chạy `StorageMigrationPoller.poll_once()` | (1) Trạng thái vào `DRAINING`, `POST /api/v1/projects` trả `503` bảo trì, `IngestionSchedulerPoller`/`LabelFeedbackPoller` bỏ qua tick; (2) Sau khi `TrainingRun` kết thúc, poller chuyển `MIGRATING`, fan-out 2 job sync lên queue, sync thành công cả 2, tự động chuyển `active_engine_id="clickhouse"` và về `IDLE`; (3) `POST /api/v1/projects` hoạt động lại `201` | ISS-074, INV-008 |
| M3 | `test_migration_failure_keeps_old_engine_and_supports_retry_and_cancel` (`usfds-server/tests/test_storage_engine_migration_api.py`) | Fake `clickhouse` fail ở lần sync đầu | Chạy migrate → job fail → kiểm tra state → (A) bấm `retry` khi engine hết lỗi → cutover; và (B) kịch bản fail rồi bấm `cancel` | Khi lỗi: `status="FAILED"`, `active_engine_id` vẫn là `"duckdb"`; `retry` chỉ chạy lại job lỗi rồi cutover thành công; `cancel` xóa staged config, thoát về `IDLE` với `"duckdb"` | ISS-074 |
| M3 | `test_olap_manual_sync_in_queue_mode_returns_queued_without_blocking` (`usfds-server/tests/test_storage_engine_migration_api.py`) | `client_queue_mode` với fake `clickhouse` | Gọi `POST /api/v1/reports/sync` | Trả `200` ngay với `queued: True` và đẩy `JOB_OLAP_SYNC` vào `QUEUE_ANALYTICS` (không dùng `enqueue_and_wait`) | ISS-074, INV-008 |
| M4 | `test_storage_engines_admin_tab_renders_config_tests_connection_and_runs_migration` (`usfds-web/src/components/modules/admin/StorageEnginesAdminTab.test.tsx`) | MSW mocks cấu hình OLAP/Graph + `POST /test-connection` + `POST /migrate` + `GET /maintenance-status` (cả trạng thái thành công và lỗi HTTP 500) | Render `StorageEnginesAdminTab`, test connection, kích hoạt chuyển đổi, kiểm tra tiến độ `DRAINING`/`MIGRATING`/`FAILED` và nút thử lại/hủy | Hiển thị đúng trạng thái tiếng Việt, gửi payload đúng contract, hiển thị thông báo lỗi khi API fail | ISS-074 |
| M4 | `test_global_maintenance_banner_and_readonly_sync_warning_visible` (`usfds-web/src/components/modules/admin/StorageEnginesAdminTab.test.tsx`) | User chỉ có quyền đọc (`report:read`, `case:read`) khi `maintenance-status != IDLE` và khi `requires_sync=true, synced_jobs < total_completed_jobs` | Render `MaintenanceBanner`, `InsightReportModule`, `NetworkGraphExplorer` | Hiển thị banner bảo trì toàn cục và cảnh báo dữ liệu lịch sử chưa đồng bộ đủ ngay cả khi user không có quyền tạo/đồng bộ | ISS-074 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)

- [x] **M1 — Core schemas, Storage Engine & Migration domain services, Infra runtime & sync hardening** (`usfds-core`, `usfds-infra`)
  - [x] [tests] Viết acceptance/unit tests M1 (`usfds-core/tests/test_storage_engine_migration.py`, `usfds-infra/tests/test_storage_engine_runtime.py`); xác nhận fail trước khi code
  - [x] [core] Thêm `storage_engine_config.py`, `services/system/{storage_engine_ports,storage_engine_service}.py`
  - [x] [core] Cập nhật `OlapSyncService` & `GraphSyncService` (per-job `full_rebuild`, `allow_archived`, stale `SYNCING` recovery) + mở rộng repo ports
  - [x] [infra] Tạo `usfds_infra/storage_engines/runtime.py` (Fernet cipher, `.env` fallback, SSRF check, `SqlActiveWorkloadInspector`) và cập nhật `SqlOlapSyncRepository` / `SqlGraphSyncRepository`
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M2 — Worker dynamic config resolution & per-job migration execution** (`usfds-worker`)
  - [x] [tests] Viết `usfds-worker/tests/test_storage_engine_migration_worker.py`
  - [x] [worker] Cập nhật `WorkerContext`, `_resolve_worker_analytic_engine`, `_resolve_worker_graph_engine`, `handle_olap_sync`, `handle_graph_sync`, `main.py` (append-only)
  - [x] [verify] `./scripts/test.sh core infra worker`
- [x] **M3 — Server APIs, Maintenance Middleware, Poller coordination & async `/reports/sync`** (`usfds-server`, `deploy`)
  - [x] [tests] Viết `usfds-server/tests/test_storage_engine_migration_api.py` (sync + queue mode + RBAC + middleware + poller + retry/cancel)
  - [x] [server] Tạo `migration_poller.py`, `providers/storage_engines.py`, `schemas/storage_engine_api_schemas.py`; cập nhật `providers/{insight,graph}.py`, `insight_report_router.py`, `system_metadata_router.py`, `ingestion_scheduler.py`, `feedback_poller.py`, `api.py`, `config.py`, `dependencies.py`, `deploy/.env.example`
  - [x] [verify] `./scripts/test.sh core infra worker server`
- [x] **M4 — Frontend Admin Storage Engines & Maintenance UI, Global Banner & Read-Only Sync Warning** (`usfds-web`)
  - [x] [tests] Viết `StorageEnginesAdminTab.test.tsx` (loaded, error, test-connection, migrate/retry/cancel, banner & read-only sync warning)
  - [x] [web] Tạo `types/storageEngines.ts`, `api/storageEnginesApi.ts`, `hooks/{useStorageEnginesAdmin,useMaintenanceStatus}.ts`, `components/modules/admin/StorageEnginesAdminTab.tsx`, `components/layout/MaintenanceBanner.tsx`; cập nhật `AdminUsersPage.tsx`, `App.tsx`, `InsightReportModule.tsx`, `NetworkGraphExplorer.tsx`, barrels & MSW `src/test/server.ts`
  - [x] [verify] `./scripts/test.sh web` và `cd usfds-web && npm run build && npm run lint`
- [x] **M5 — Policy & Architecture Doc-Sync & Full Suite Verification** (`docs`, `AGENTS.md`)
  - [x] [docs] Cập nhật `AGENTS.md` Directive #1 và `docs/arch/{03-system-invariants,01-context-and-runtime,02-data-and-lifecycle-flows,04-data-model-erd,modules/insight-and-warehouse,modules/investigation-and-graph}.md` kèm comment `[26-12-12]`
  - [x] [verify] `./scripts/test.sh` toàn bộ suite xanh + thực hiện `usfds-review` độc lập trước Final Report

Checkpoint log (the agent appends one line per finished milestone):
- **M1 (done):** Core & infra storage engine schemas/services, Fernet cipher & SSRF guard, per-job `GraphSyncService.full_rebuild`, `allow_archived`, stale `SYNCING` recovery — `./scripts/test.sh core` (`320 passed, 15 skipped`) & `infra` (`112 passed`) green.
- **M2 (done):** Worker dynamic OLAP/Graph config & Fernet staged decryption (`WorkerContext`, `handlers.py`, `config.py`, `main.py`), `allow_archived`, `skip_purge`, 3-phase `is_available()`, stale `SYNCING` recovery — `./scripts/test.sh core infra worker` (`320` / `112` / `20` passed) green.
- **M3 (done):** Server maintenance middleware (`503` + `Retry-After: 30`), `StorageMigrationPoller` (drain/fan-out/cutover/retry/cancel), paused ingestion/feedback pollers, dynamic OLAP/Graph providers, async queue-mode `/v1/reports/sync`, and RBAC admin endpoints — `./scripts/test.sh server` (`117 passed`) green.
- **M4 (done):** Web Admin storage engine UI (`StorageEnginesAdminTab`), `?tab=storage-engines`, global `<MaintenanceBanner />`, and read-only sync-gap warnings in `InsightReportModule` & `NetworkGraphExplorer` — `./scripts/test.sh web` (`41 files / 147 passed`), `npm run build`, and `npm run lint` (`0` errors, `0` warnings on M4 files) green.
- **M5 (done):** Review hardening (2 BLOCKERs & 5 RISKs fixed across core/infra/worker/server/web), policy/architecture doc-sync (`AGENTS.md`, `01..04`, `insight-and-warehouse.md`, `investigation-and-graph.md`), final re-verification, and fencing worker Phase 1/3 + terminal failure writes by `migration_id` alongside draining active `SYNCING` rows.

## 7. Review hotspots (filled in after implementation)
- **Bảo mật credential & SSRF (`INV-004`, `P-01`):**
  - `usfds-infra/src/usfds_infra/storage_engines/runtime.py:73-127,209-355` (`_validate_storage_host` hợp nhất `DEFAULT_BLOCKED_CIDRS` với env CSV, `resolve_clickhouse_config` chỉ dùng mật khẩu `.env` fallback khi host trùng `.env`), `usfds-infra/src/usfds_infra/security/secret_cipher.py:30` (`FernetSecretCipher`), và `usfds-core/src/usfds_core/domain/schemas/storage_engine_config.py:57-65` (`sanitize_error_message` lọc DSN credential trước khi ghi DB/hiển thị trên `GET /maintenance-status`).
- **State machine Maintenance Mode, Drain, Purge & Cutover (`INV-008`):**
  - `usfds-core/src/usfds_core/services/system/storage_engine_service.py:76-1105` (`StorageEngineConfigService` & `StorageMigrationService` khóa `get_for_update` trên PostgreSQL, thu hồi `SYNCING` quá hạn trên mọi engine trước khi drain, theo dõi `purge_completed` khi `full_rebuild`, từ chối `retry_migration` khi còn job `SYNCING`, cho phép `cancel_migration` từ `DRAINING | MIGRATING | FAILED`, và chặn `mark_purge_completed`/`fail_migration` theo `expected_migration_id`), `usfds-infra/src/usfds_infra/storage_engines/runtime.py` (`SqlActiveWorkloadInspector` đếm thêm `olap_sync_jobs` & `graph_sync_jobs` đang `SYNCING`), và `usfds-server/src/usfds_server/services/migration_poller.py:184-378` (`dispatch_migration_jobs` 3-phase purge + fan-out & `StorageMigrationPoller`).
- **Worker `QUEUE_ANALYTICS` failure & fencing `migration_id` khi hủy/ghi đè giữa Phase 2 (`INV-008`):**
  - `usfds-worker/src/usfds_worker/main.py` (`_TERMINAL_FAILED_LISTENER_QUEUES` gắn listener `"failed"` lên cả `QUEUE_ANALYTICS` cho `JOB_OLAP_SYNC` / `JOB_GRAPH_SYNC` và `_sync_terminal_failed_job_to_db` tái kiểm tra `is_active_migration(..., for_update=True)` trước khi ghi DB) và `usfds-worker/src/usfds_worker/handlers.py` (`handle_graph_sync` & `handle_olap_sync` khóa `system.maintenance` (`for_update=True`) và kiểm tra `migration_id` ở cả Phase 1, Phase 2 `not ok`, lẫn Phase 3 success/error; chỉ dọn đúng dòng `SYNCING` của chính nó nếu đợt cũ đã bị hủy về `IDLE`/`DRAINING`, tuyệt đối không ghi đè đợt mới; covered by `test_worker_phase3_and_terminal_fence_cancelled_and_superseded_migrations`, `test_drain_waits_on_active_syncing_recovers_stale_and_fences_purge_fail`, `test_workload_inspector_counts_active_syncing_and_stale_recovery_across_engines`, và `test_migration_drain_waits_for_active_syncing_row_then_proceeds`).
- **Maintenance `503` Middleware & Async `/reports/sync` Contract (`C4`, `INV-001`, `INV-002`, `INV-007`):**
  - `usfds-server/src/usfds_server/api.py:68-108` (`MaintenanceModeMiddleware` đặt trước `CORSMiddleware`, chỉ mở `/api/v1/auth/*` và `/api/v1/system-metadata/{maintenance-status,storage-engines*,maintenance*}`), `usfds-server/src/usfds_server/routers/insight_report_router.py:134-210` + `usfds-core/src/usfds_core/services/insight_report/olap_sync_service.py:258-380` (`prepare_queue_sync` kiểm tra `404` `job_id`, đánh dấu `PENDING`, trả `jobs_targeted` thật), và `usfds-core/src/usfds_core/services/investigation/graph_sync_service.py:224-365` (`execute_sync_io` chạy per-job khi `full_rebuild`, `mark_jobs_failed` làm sạch DSN).
- **Frontend Maintenance Banner & Admin Controls:**
  - `usfds-web/src/components/layout/MaintenanceBanner.tsx`, `usfds-web/src/components/modules/admin/StorageEnginesAdminTab.tsx`, `usfds-web/src/pages/AdminUsersPage.tsx` (deep-link `?tab=storage-engines`, xử lý lỗi refetch & nút Hủy ở `MIGRATING`), và banner cảnh báo sync-gap read-only trong `InsightReportModule.tsx` & `NetworkGraphExplorer.tsx`.

## 8. Open questions
- — (toàn bộ 3 quyết định phạm vi & chính sách `P-01` đã được người dùng chốt trước khi lập plan)

## 9. Manual E2E verification (post-merge)
- [ ] Khởi động stack Client–Server (`docker compose --profile clickhouse up -d`) với mặc định `USFDS_OLAP_ENGINE=duckdb`, `USFDS_GRAPH_ENGINE=ladybug`, có sẵn ít nhất 2 project (1 `ACTIVE`, 1 `ARCHIVED`) và các `DetectionJob` đã hoàn tất.
- [ ] Đăng nhập `system_admin` → **Quản trị hệ thống → Động cơ lưu trữ & Bảo trì**: nhập thông tin kết nối ClickHouse (`clickhouse:8123`), bấm **Kiểm tra kết nối** (OK), bấm **Chuyển đổi động cơ** (chọn `full_rebuild`, bao gồm project lưu trữ).
- [ ] Xác nhận user khác thấy banner bảo trì và request ghi trả `503`; sau khi job backfill hoàn tất 100%, hệ thống tự động về `IDLE` trên `clickhouse` không cần restart, và các tab Insight Report (kể cả project đã archive) hiển thị đầy đủ số liệu.
- [ ] Lặp lại kịch bản tương tự chuyển Graph từ `ladybug` → `apache_age`, và thử 1 lần nhập sai password / host tắt để xác nhận lỗi giữ nguyên engine cũ và nút **Hủy & Khôi phục** đưa hệ thống về bình thường.
