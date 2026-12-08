# Plan: Pluggable Data Source Ingestion (SQL Pull, External S3 Pull, Banking Push API, Watermark & Auto-Pull)

> **Task ID:** `pluggable_data_source_ingestion` · **Issues:** `ISS-070` (đề xuất tạo mới khi duyệt plan; loại trừ Label Feedback Loop do thuộc workstream khác) · **Spec:** `docs/arch/modules/data-and-features.md`, `docs/diagram/functional-process.png`, Notion `5.3.1–5.3.3`
> **Conflict verdict:** `PARALLEL-SAFE` · **Status:** Done (26-12-06) — xem §2.6 Revisions

## 1. Context (facts)
- Điểm nạp dữ liệu duy nhất hiện tại là `DatasetIngestionService.import_dataset` (`usfds-core/src/usfds_core/services/data_management/ingestion.py:64-304`), chỉ nhận `file_path` đã nằm sẵn trong `IFileStorage` (do client tải lên qua `POST /api/v1/storage/presigned-upload` tại `usfds-server/src/usfds_server/routers/storage_router.py:60-112`, hoặc chọn tệp cục bộ ở Electron tại `usfds-web/src/components/modules/data_management/ImportDatasetModal.tsx:99-131` → `POST /api/v1/datasets/import` tại `usfds-server/src/usfds_server/routers/dataset_router.py:124-204`).
- `InferenceService._resolve_input_source` (`usfds-core/src/usfds_core/services/inference/inference_service.py:660-798`) hỗ trợ nhận trực tiếp `target_artifact_id` ở stage `RAW` hoặc `input_file_path`; do đó mọi nguồn dữ liệu mới chỉ cần hội tụ về `Dataset` + `DatasetArtifact(RAW)` (`C2`: `output_paths={"raw": ...}`) kèm khóa/kiểm định `Project.raw_schema` là dùng ngay được cho cả Training lẫn Batch Detection.
- Hệ thống đã thiết lập mẫu Port + Registry (`P-02`, `P-04`) ở `usfds-infra/src/usfds_infra/analytics/factory.py:11-26` (`ISS-067`) và `usfds-infra/src/usfds_infra/graph/factory.py:11-44` (`ISS-066`), cùng mẫu nền `RemoteTrainingPoller` chạy trong FastAPI `lifespan` với 3-phase DB hygiene (`usfds-server/src/usfds_server/services/remote_poller.py:35-155`, `usfds-server/src/usfds_server/api.py:50-66`).
- Tình trạng dependencies: `usfds-core/pyproject.toml:17` đã có `pyarrow>=26.0.0`; `usfds-infra/pyproject.toml:17-23` đã có `sqlalchemy`, `psycopg`, `boto3`, `bcrypt`, `pyjwt` (và `cryptography` 50.0.2 đã nằm trong `usfds-infra/poetry.lock:546`, cần khai báo tường minh vào `usfds-infra/pyproject.toml`); `usfds-server/pyproject.toml:17-23` chưa khai báo `python-multipart` cho FastAPI `UploadFile` / `Form`.
- Ràng buộc cấu hình & API key hiện tại: `AGENTS.md:116` quy định *"Ensure no custom UI for API keys is generated. Rely strictly on standard `.env.example` configurations."* (cùng nguyên tắc `P-01` tại `docs/arch/01-context-and-runtime.md:47` và `docs/arch/03-system-invariants.md:17`). Cần xác nhận thu hẹp phạm vi điều khoản này (chỉ cấm UI nhập third-party LLM/infra keys; cho phép `system_admin` quản lý kết nối nguồn dữ liệu được mã hóa và cấp/thu hồi Push API Keys nội bộ của USFDS) trước khi triển khai UI.
- Hiện tại trong tầng DB chỉ có bảng `system_column_metadata` (`usfds-infra/src/usfds_infra/database/tables/system_metadata.py:11-26`) phục vụ chuẩn hóa cột (`C1`); **chưa có bảng tổng quát lưu cấu hình / settings hệ thống** (`ISS-058` tại `docs/issues/11-28-2026.md:50-59`).
- Alembic head hiện tại là `5d6e9064f70b` (`usfds-infra/src/usfds_infra/database/migrations/versions/5d6e9064f70b_unique_model_version_run_id.py:15`).

## 2. Goal, scope verdict & non-goals
- **Goal:** Xây dựng kiến trúc thu thập dữ liệu dạng pluggable (`IDataSourceConnector` + `DataSourceConnectorRegistry` + `ISecretCipher` + `ingestion_runs`) hỗ trợ 3 nguồn dữ liệu ngân hàng (`SqlDatabaseConnector` Pull, `ExternalS3Connector` Pull, và `Banking Push API` streaming `multipart/form-data` / binary + 2-step presigned push xác thực bằng Push API Key), kèm cơ chế **Incremental Watermark**, **Auto-Pull Scheduler** chạy nền, và giao diện quản trị kết nối / chính sách nạp / Push API Keys trong System Metadata & Data Management — tất cả hội tụ về `DatasetArtifact(RAW)` không dùng `pandas` (`INV-016`).
- **Scope:** `OK` (đã thống nhất phạm vi gồm Port/Registry, SQL Pull, External S3 Pull, Banking Push API, Watermark/Auto-Pull và Admin UI trong 1 task xoay quanh `IDataSourceConnector`; Label Feedback Loop nằm ngoài phạm vi).
- **Non-goals / omitted:**
  - Không làm **Label Feedback Loop** (đã có workstream riêng; kiến trúc `IDataSourceConnector` mở sẵn để cắm vào sau).
  - Không làm SFTP/MFT, Paginated HTTP Banking API, hoặc Kafka / real-time streaming (giữ giới hạn batch-only theo `5.3.1`; có thể bổ sung qua `IDataSourceConnector` sau).
  - Không cho phép nhập câu lệnh SQL thô tùy ý (`raw SQL`) trong `SqlDatabaseConnector` (chỉ chọn bảng/view trong danh sách `allowed_tables` + lọc tham số hóa theo watermark/thời gian để chống SQL injection và data exfiltration).
  - Không tự động cấu hình hạ tầng mạng doanh nghiệp (VPC peering, VPN, AWS PrivateLink); giả định môi trường triển khai USFDS nằm trong mạng/VPC nội bộ của tổ chức nên kết nối được tới Read-Replica DB / Landing S3 Bucket (khi DB bị cách ly hoàn toàn, ngân hàng dùng Banking Push API).
- **Assumptions:**
  - Toàn bộ `./scripts/test.sh` chạy **không cần Docker**: `SqlDatabaseConnector` kiểm thử bằng SQLite read-only (`mode=ro`) + mock SQLAlchemy/optional driver; `ExternalS3Connector` kiểm thử bằng `moto` S3; Push API & `IngestionSchedulerPoller` kiểm thử bằng `InlineJobQueue` + `TestClient`.
  - USFDS tự triển khai trong hạ tầng nội bộ một tổ chức (`docs/arch/01-context-and-runtime.md:8`), do đó dải IP nội bộ RFC1918 trong VPC được phép kết nối mặc định, trong khi địa chỉ cloud metadata (`169.254.0.0/16`, `fe80::/10`, `metadata.google.internal`) bị chặn mặc định.


## 2.6 Approved revisions (26-12-06, supersede conflicting text below)
Quyết định của user sau review plan (ưu tiên hơn mọi mô tả cũ bên dưới):
1. **1 run = 1 `Dataset`**; tên dataset `{base}_{YYYYMMDDTHHMMSS}_{run8}`. **`interval_minutes` configurable**: mỗi schedule tự đặt, ràng buộc `>= IngestionPolicyConfig.min_interval_minutes` (mặc định 15, chỉnh được ≥1); `default_interval_minutes` (mặc định 60) cho UI. Cả 2 nằm trong `system_settings["ingestion.policy"]` (`P-01`).
2. **Watermark:** `last_watermark` tịnh tiến tới `MAX(watermark_column)` thực sự đọc được (`ExtractResult.max_watermark`); cận trên `now - lag` chỉ áp cho `TIMESTAMP` / `S3_LAST_MODIFIED`; `NUMERIC` không có cận trên. `WatermarkType` = `TIMESTAMP | NUMERIC | S3_LAST_MODIFIED` (bỏ `STRING`, `S3_KEY`).
3. **Push API key** chạy dưới quyền người tạo key: run thuộc `user_id` của key; mỗi lần dùng kiểm tra user còn `ACTIVE` và còn `dataset:create` trên project (và `detection:create` nếu `auto_detect`).
4. **NDJSON** được lưu thành `.json` (DuckDB `read_json_auto` đọc được); không sửa `ALLOWED_EXTENSIONS`.
5. **Vá lỗ hổng:** (a) chặn chạy chồng: schedule có run `PENDING/RUNNING` (chưa quá `stale_run_timeout_minutes`, mặc định 360) thì không claim / `trigger` trả `409`; (b) SQLite connector chỉ bật khi `USFDS_INGESTION_ALLOW_SQLITE=true` và từ chối kết nối trùng DB của chính USFDS; `ssl_ca_path` phải là file tồn tại; (c) ở `AUTH_MODE=required` từ chối lưu secret nếu chưa đặt `USFDS_CREDENTIALS_ENCRYPTION_KEY`; dùng `MultiFernet` (key phân tách bằng dấu phẩy) để xoay key; (d) Arrow schema dựng từ SQLAlchemy reflection của bảng whitelist; (e) nhánh đồng bộ terminal-failure riêng cho `ingestion_runs` trong worker; (f) Push stream ghi temp file rồi `IFileStorage.upload_file`, endpoint `async def` + `request.stream()`; (g) ghi rõ giới hạn DNS-rebinding trong docs.
6. **Cắt phạm vi:** bỏ `GET /env-connections`; bỏ generic `/settings*` (chỉ giữ `GET/PATCH /ingestion-settings`; bảng `system_settings` + `SystemSettingsService` vẫn có để mở cho `ISS-058`); bỏ Push `presign` + `commit` (luồng `presigned-upload` + `/import` hiện có đủ dùng); chỉ PostgreSQL + SQLite dialect (MySQL/MSSQL/Oracle đăng ký sau qua registry).
7. Ghi chú triển khai: `ingestion.py` không cần sửa (`import_dataset` đã có `max_file_size` + cleanup staged); `IngestionPolicyConfig` đặt ở `usfds-core/.../domain/schemas/ingestion_policy.py` (entities giữ thuần dataclass); thêm cột `name` cho `data_source_connections`/`ingestion_schedules`, `options`/`result_meta`/`error_message`/mốc thời gian cho `ingestion_runs`, `watermark_type` cho `ingestion_schedules`. Các test §5 liên quan tới mục bị cắt (env-connections, settings generic, presign/commit, `.env` masked view) được thu hẹp tương ứng.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

#### A. Kiến trúc Pluggable Data Source Ingestion & Hội tụ về `DatasetArtifact(RAW)`
```mermaid
flowchart LR
    subgraph Sources["External & Local Sources"]
        UP["Manual Upload<br/>(Web / Electron)"]
        SQL["Banking DB / DWH<br/>(Read-Only SQL)"]
        ES3["External S3 / Lake<br/>(Landing Bucket)"]
        PUSH["Customer System ETL<br/>(Banking Push API)"]
    end

    subgraph Infra["usfds-infra (0 pandas)"]
        CIPHER["FernetSecretCipher<br/>(encrypt/decrypt secrets)"]
        SQLA["SqlDatabaseConnector<br/>(SQLAlchemy -> PyArrow Parquet)"]
        S3A["ExternalS3Connector<br/>(boto3 + DuckDB merge)"]
        REG["DataSourceConnectorRegistry"]
    end

    subgraph Core["usfds-core (Ports & Unified Pipeline)"]
        PORT["IDataSourceConnector<br/>+ ISecretCipher"]
        RUNSVC["SourceIngestionService<br/>(Pull / Push / Watermark / Schedule)"]
        ING["DatasetIngestionService<br/>(DuckDB schema lock + SHA-256 + EDA)"]
    end

    subgraph Downstream["Existing USFDS Pipeline"]
        RAW["Dataset + DatasetArtifact (RAW)<br/>output_paths.raw (C2)"]
        TRAIN["Mapping -> FE -> Training"]
        DET["Batch Detection<br/>(target_artifact_id)"]
    end

    UP --> ING
    SQL --> SQLA
    ES3 --> S3A
    SQLA -.-> PORT
    S3A -.-> PORT
    CIPHER -.-> PORT
    REG --> PORT
    PUSH --> RUNSVC
    RUNSVC --> PORT
    RUNSVC --> ING
    ING --> RAW
    RAW --> TRAIN
    RAW --> DET
```

#### B. Luồng thực thi Pull / Auto-Pull / Push API & 3-Phase DB Hygiene (`INV-008`)
```mermaid
sequenceDiagram
    participant SRC as "Admin / Poller / Customer ETL"
    participant API as "usfds-server (Ingestion / Poller)"
    participant DB as "OLTP DB (ingestion_runs, schedules)"
    participant Q as "BullMQ (QUEUE_DATA_PIPELINE)"
    participant W as "usfds-worker (handle_source_ingestion)"
    participant EXT as "Banking DB / External S3"
    participant S3 as "Internal IFileStorage"

    alt "Manual Pull / Auto-Pull Scheduler"
        SRC->>API: "POST /ingest/pull hoặc Poller claim schedule"
        API->>DB: "Kiểm tra ARCHIVED/idempotency, tạo IngestionRun = PENDING"
        API->>Q: "Enqueue JOB_SOURCE_INGESTION (202 Accepted)"
    else "Banking Push API (API Key / JWT)"
        SRC->>API: "POST /ingest/push (stream 1MB chunks -> temp disk) hoặc /presign + /commit"
        API->>S3: "Lưu staged payload vào uploads/push_ingest/{pid}/{run_id}/"
        API->>DB: "Tạo IngestionRun = PENDING (idempotency_key)"
        API->>Q: "Enqueue JOB_SOURCE_INGESTION (202 Accepted)"
    end

    Q->>W: "Deliver JOB_SOURCE_INGESTION"
    W->>DB: "Phase 1: Đọc run + giải mã connection config, mark RUNNING (đóng session)"
    W->>EXT: "Phase 2 (Pull): Stream chunk -> temp Parquet (0 DB session, 0 pandas)"
    W->>S3: "Phase 2: Upload staged Parquet lên uploads/source_ingest/..."
    W->>DB: "Phase 3: DatasetIngestionService -> RAW Artifact, mark COMPLETED + advance watermark"
    opt "auto_detect = true và có dữ liệu mới"
        W->>Q: "Trigger InferenceService.start_detection_job(target_artifact_id)"
    end
```

#### C. Mô hình dữ liệu mở rộng (5 bảng OLTP mới — gồm `system_settings` dùng chung)
```mermaid
erDiagram
    users |o--o{ system_settings : "updated_by (RESTRICT)"
    projects ||--o{ data_source_connections : "nullable project (CASCADE)"
    users ||--o{ data_source_connections : "owner (RESTRICT)"
    projects ||--o{ ingestion_schedules : "has (CASCADE)"
    data_source_connections ||--o{ ingestion_schedules : "uses (RESTRICT)"
    users ||--o{ ingestion_schedules : "owner (RESTRICT)"
    projects ||--o{ ingestion_runs : "has (CASCADE)"
    users ||--o{ ingestion_runs : "triggered_by (RESTRICT)"
    data_source_connections |o--o{ ingestion_runs : "source (SET NULL)"
    ingestion_schedules |o--o{ ingestion_runs : "schedule (SET NULL)"
    datasets |o--o{ ingestion_runs : "produced (SET NULL)"
    dataset_artifacts |o--o{ ingestion_runs : "raw_artifact (SET NULL)"
    projects ||--o{ ingestion_api_keys : "scoped_to (CASCADE)"
    users ||--o{ ingestion_api_keys : "created_by (RESTRICT)"

    system_settings {
        string setting_key PK "e.g. ingestion.policy"
        string category "ingestion | graph | warehouse"
        json value "JSONB on PG, JSON on SQLite"
        string description "nullable"
        string updated_by_user_id FK "nullable"
        datetime updated_at
    }
    data_source_connections {
        string connection_id PK
        string project_id FK "nullable = global"
        string user_id FK
        string connector_type "sql_database | external_s3"
        json non_secret_config
        text encrypted_secret "Fernet ciphertext"
        bool is_active
    }
    ingestion_schedules {
        string schedule_id PK
        string project_id FK
        string connection_id FK
        string user_id FK
        json resource_spec
        string watermark_column
        string last_watermark "nullable"
        int interval_minutes
        bool is_enabled
        datetime next_run_at
    }
    ingestion_runs {
        string run_id PK
        string project_id FK
        string user_id FK
        string source_type "sql_database | external_s3 | push_api | file_upload"
        string idempotency_key "nullable, UQ(project_id, idempotency_key)"
        string watermark_from "nullable"
        string watermark_to "nullable"
        string status "PENDING | RUNNING | COMPLETED | NO_NEW_DATA | FAILED"
        string dataset_id FK "nullable"
        string artifact_id FK "nullable"
        int rows_ingested
        int bytes_ingested
    }
    ingestion_api_keys {
        string key_id PK
        string project_id FK
        string user_id FK
        string key_prefix
        string key_hash "SHA-256 unique"
        json scopes "ingest:push, detection:trigger"
        bool is_active
        datetime expires_at "nullable"
    }
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| **Registry cấu hình chung (`system_settings` — `P-01`, `ISS-058`)** | Thay vì tạo bảng riêng `system_ingestion_settings` cho từng phân hệ (gây bùng nổ bảng), tạo **1 bảng dùng chung toàn hệ thống** `system_settings` (`setting_key` PK, `category`, `value` kiểu `JSON().with_variant(JSONB(), "postgresql")`, `description`, `updated_by_user_id` FK `users` `RESTRICT`, `updated_at`). Chính sách Ingestion lưu dưới key `"ingestion.policy"` và luôn được validate qua Pydantic schema `IngestionPolicyConfig` ở `usfds-core` trước khi lưu (`max_file_size_mb`, `pull_batch_size`, `max_pull_rows`, `connect_timeout_seconds`, `query_timeout_seconds`, `scheduler_enabled`, `default_watermark_lag_seconds`). Giữ riêng `data_source_connections` (vì cần cột `encrypted_secret` tách biệt và FK `ON DELETE RESTRICT` từ schedules) và `ingestion_schedules` (vì cần index `(is_enabled, next_run_at)` cho atomic row-level claim + cập nhật `last_watermark` từng chu kỳ). | Tránh bùng nổ bảng và mở sẵn nền tảng cho `ISS-058` (`graph.limits`, `warehouse.duckdb`, `training.compute_routing`, ...) mà không phải tạo thêm bảng mới về sau; đồng thời vẫn đảm bảo an toàn mật khẩu và concurrency cho kết nối & lịch kéo. |
| **Port `IDataSourceConnector` & Registry (`P-02`, `P-04`)** | Định nghĩa `IDataSourceConnector`, `ISecretCipher`, `DataSourceConnectorRegistry`, `ConnectorHealthResult`, `SourceResourceInfo`, `SourcePreviewResult`, `ExtractResult` trong `usfds-core/src/usfds_core/services/data_management/ingestion_ports.py`. Method của port: `connector_type`, `test_connection(config, secret)`, `list_resources(config, secret, filter)`, `preview(config, secret, spec, limit=20)`, `extract_to_parquet(config, secret, spec, watermark_from, watermark_to, dest_path, max_bytes, batch_size)`. `usfds-core` tuyệt đối không import `sqlalchemy`, `boto3`, hay driver DB ngoài. | Tách hoàn toàn logic điều phối khỏi adapter hạ tầng; bổ sung SFTP / HTTP / Label Feedback sau này chỉ cần đăng ký connector mới trong `usfds-infra/ingestion/factory.py`. |
| **Mã hóa Secret & Xem cấu hình `.env` (`P-01`, `INV-004`)** | `FernetSecretCipher` (`usfds-infra/src/usfds_infra/security/secret_cipher.py`) mã hóa `encrypted_secret` dùng `USFDS_CREDENTIALS_ENCRYPTION_KEY` (nếu trống ở local mode thì suy dẫn deterministic HKDF/SHA-256 từ `USFDS_JWT_SECRET`, ở `AUTH_MODE=required` log cảnh báo nếu chưa đặt key riêng). API **không bao giờ** trả `encrypted_secret` hay plaintext secret (`has_secret: bool`); `PATCH` bỏ trống secret thì giữ nguyên secret cũ. Bổ sung `GET /api/v1/system-metadata/env-connections` chỉ đọc (read-only) trả trạng thái & giá trị đã che (masked, ví dụ `postgresql://usfds:***@postgres:5432/usfds`, `ClickHouse`, `Apache AGE`, `RustFS`, `Modal`) để admin đối chiếu cấu hình hạ tầng `.env`. | Tách rạch ròi: bí mật hạ tầng lõi (OLTP/RustFS/Modal/OLAP/Graph) giữ trong `.env` và chỉ xem trạng thái che mật khẩu trên UI; cấu hình kết nối nguồn dữ liệu nghiệp vụ cho phép `system_admin` quản lý an toàn qua DB mã hóa. |
| **SQL Pull (`SqlDatabaseConnector`)** | Hỗ trợ built-in PostgreSQL (`psycopg`) & SQLite (`sqlite:///...?mode=ro` read-only), lazy-import optional drivers (MySQL `pymysql`, MSSQL `pyodbc`, Oracle `oracledb`). Cấu hình non-secret: `dialect`, `host`, `port`, `database`, `schema_name`, `username`, `ssl_mode` (`disable`/`require`/`verify-full`), `ssl_ca_path` (tùy chọn), `allowed_tables` (whitelist bắt buộc). Ép session read-only (`SET TRANSACTION READ ONLY` trên PG), kiểm tra `table_name` khớp whitelist + `^[A-Za-z_][A-Za-z0-9_]*$`, lọc `watermark_column > :wm_from AND watermark_column <= :wm_to` bằng bound params, stream `fetchmany(batch_size)` thẳng sang `pyarrow.parquet.ParquetWriter` (`0 pandas`, `INV-007`, `INV-016`). | Chống SQL injection, chống ghi ngược vào Core Banking DB, không nạp cả triệu dòng vào RAM; khi `0` dòng trả `row_count=0` để worker đánh dấu `NO_NEW_DATA` thay vì tạo dataset rỗng. |
| **External S3 Pull (`ExternalS3Connector`)** | Hỗ trợ AWS S3 / MinIO / RustFS / Cloudflare R2 qua `boto3`. Cấu hình: `endpoint_url`, `region`, `bucket`, `allowed_prefix`, `use_ssl`, `verify_ssl`, `path_style`, `access_key`, secret `secret_key` (nếu bỏ trống dùng IAM Role/Instance Profile). Kiểm tra chống path traversal (`..`, ngoài `allowed_prefix`). Hỗ trợ kéo 1 object (`.csv`/`.parquet`/`.pq`/`.json`) hoặc toàn bộ partition prefix (vd `tx/dt=2026-12-05/`): đọc danh sách object có `LastModified > wm_from` (hoặc `key > wm_from`), gộp nhiều tệp bằng bounded DuckDB (`read_parquet`/`read_csv_auto` với `union_by_name=true`) ra 1 tệp `.parquet` chuẩn trước khi giao cho `DatasetIngestionService`. | Hỗ trợ chuẩn Data Lakehouse phân vùng của ngân hàng, 0 `pandas`, tương thích `moto` khi chạy test không Docker. |
| **Banking Push API (1-Step Stream + 2-Step Presigned)** | **1) `POST /api/v1/datasets/ingest/push`:** chấp nhận `multipart/form-data` (`file: UploadFile` + metadata `Form`: `project_id`, `dataset_name`, `display_name`, `description`, `contains_pii`, `data_classification`, `auto_detect`, `model_version_id`, `use_rules`, `score_threshold`) HOẶC raw binary/NDJSON (`application/octet-stream`, `text/csv`, `application/x-ndjson`, `application/parquet` kèm header `X-Filename`, `X-Project-Id`, `X-Dataset-Name`, `Idempotency-Key`, `X-Auto-Detect`). Đọc stream từng chunk `1 MB` ra file tạm trên đĩa (kiểm tra `max_file_size_mb` ngay khi đọc, vượt quá trả `413` và xóa temp), đẩy lên `uploads/push_ingest/{project_id}/{run_id}/{safe_name}`, tạo `IngestionRun(PENDING)` và enqueue `JOB_SOURCE_INGESTION` (`202 Accepted` + `{run_id, status}`).<br>**2) `POST /api/v1/datasets/ingest/push/presign` & `POST /api/v1/datasets/ingest/push/commit`:** dùng cho lô cực lớn qua S3 để tránh timeout/giới hạn body ở reverse proxy.<br>**3) Worker xử lý:** chạy `DatasetIngestionService.import_dataset(...)` tạo `Dataset` + `RAW DatasetArtifact`; nếu `auto_detect=true` thì gọi `InferenceService.start_detection_job(target_artifact_id=raw_artifact.artifact_id, ...)` và lưu `detection_job_id` vào `ingestion_runs.result_meta`. | API server không bao giờ load toàn bộ payload hay chạy DuckDB trên process HTTP (`P-03`, `INV-007`), phù hợp cả script ETL ngân hàng đẩy multipart/binary lẫn lô hàng trăm MB qua S3. |
| **Push API Key Auth (`INV-001..003`)** | Bảng `ingestion_api_keys` gắn chặt `project_id`, sinh token dạng `usfds_ing_<32-byte-urlsafe>`, chỉ lưu `key_prefix` (12 ký tự đầu) và `key_hash = SHA-256`, trả plaintext **1 lần duy nhất** lúc tạo. Scopes: `["ingest:push"]` hoặc `["ingest:push", "detection:trigger"]`. Dependency `get_push_auth_context` hỗ trợ `X-API-Key` / `Authorization: ApiKey <key>` hoặc `Authorization: Bearer <JWT>` thông thường. Kiểm tra: key `is_active`, chưa `expires_at`, khớp `project_id` (`403` nếu đẩy sang project khác), và tự động cập nhật `last_used_at` (không ảnh hưởng DB session khi streaming). | Đăng ký `get_push_auth_context` vào `AUTH_DEPENDENCY_NAMES` trong `test_route_security_guard.py` để giữ nguyên guard `INV-001` & `INV-002`. |
| **Watermark & Auto-Pull Scheduler** | **Watermark:** mỗi `IngestionSchedule` lưu `watermark_column` (cột timestamp hoặc monotonic ID), `watermark_type` (`TIMESTAMP` \| `NUMERIC` \| `STRING` \| `S3_LAST_MODIFIED` \| `S3_KEY`), `last_watermark`, và `interval_minutes` (`>= 5`). Khi chạy, hệ thống tính `watermark_from = last_watermark` và `watermark_to = now - default_watermark_lag_seconds` (mặc định 60s để tránh hụt giao dịch đang commit chậm ở Core Banking). `last_watermark` **chỉ được cập nhật khi `IngestionRun` đạt `COMPLETED`** (nếu `FAILED` thì giữ nguyên để lần sau kéo lại; nếu `0` dòng thì ghi `NO_NEW_DATA` và không tạo `Dataset` rỗng).<br>**Auto-Pull:** `IngestionSchedulerPoller` (mô phỏng `RemoteTrainingPoller`) chạy định kỳ mỗi `USFDS_INGESTION_SCHEDULER_TICK_SECONDS` trong `api.py` `lifespan` (chỉ chạy khi `settings.ingestion_scheduler_enabled=true` **và** `system_settings["ingestion.policy"].scheduler_enabled=true`). Mỗi nhịp thực hiện `claim_due_schedules` nguyên tử (`UPDATE ... WHERE schedule_id=:id AND next_run_at <= :now`) để chống chạy trùng nếu có nhiều replica server, rồi dispatch `JOB_SOURCE_INGESTION` (hoặc chạy `sync` ở Desktop mode). | Giải quyết dứt điểm trùng lặp / sót dữ liệu theo lô định kỳ; cấu hình bật/tắt, batch size, lag và giới hạn dung lượng chỉnh được trực tiếp ở System Metadata UI (`P-01`). |
| **API & RBAC (`INV-001..003`)** | **System Admin (`/api/v1/system-metadata/*`, dùng `system_metadata:manage`):**<br>- `GET /env-connections` (xem thông số `.env` đã che secret)<br>- `GET /settings?category=` & `GET/PATCH /settings/{setting_key}` (quản trị generic `SystemSettingsService` — mở rộng cho `ISS-058`)<br>- `GET/PATCH /ingestion-settings` (typed shortcut đọc/ghi key `"ingestion.policy"` với Pydantic `IngestionPolicyConfig`)<br>- `GET/POST/PATCH/DELETE /data-sources` + `POST /data-sources/{id}/test` (quản lý kết nối global hoặc gắn `project_id`)<br>**Project-scoped (`/api/v1/datasets/*`, dùng `get_actor_context` + `project_id`):**<br>- `GET /sources?project_id=` (`dataset:read`, trả các kết nối active áp dụng cho project, không lộ secret)<br>- `GET /sources/{connection_id}/resources?project_id=` (`dataset:read`)<br>- `POST /sources/{connection_id}/preview?project_id=` (`dataset:read`, max 50 dòng)<br>- `POST /ingest/pull` (`dataset:create`, `202 Accepted` ở queue mode)<br>- `POST /ingest/push`, `/ingest/push/presign`, `/ingest/push/commit` (`get_push_auth_context`, scope `ingest:push` + `dataset:create`, thêm `detection:create` / `detection:trigger` nếu `auto_detect=true`)<br>- `GET/POST/PATCH/DELETE /ingestion-schedules` + `POST /ingestion-schedules/{id}/trigger` (`dataset:read` / `dataset:update`)<br>- `GET /ingestion-runs` & `GET /ingestion-runs/{run_id}` (`dataset:read`, tôn trọng `GrantScope.OWN` lọc theo `user_id`)<br>- `GET/POST/DELETE /ingestion-api-keys` (`project:update` hoặc `system_admin`, `INV-002`, `INV-003`) | Tái sử dụng permission hiện có (`system_metadata:manage`, `dataset:*`, `detection:create`, `project:update`), không phá vỡ ma trận RBAC mặc định của 5 roles. |
| **Config / Env** | `USFDS_CREDENTIALS_ENCRYPTION_KEY=` (Fernet 32-byte URL-safe base64 key), `USFDS_INGESTION_SCHEDULER_ENABLED=true`, `USFDS_INGESTION_SCHEDULER_TICK_SECONDS=30`, `USFDS_INGESTION_ALLOW_PRIVATE_NETWORKS=true`, `USFDS_INGESTION_BLOCKED_CIDRS=169.254.0.0/16,fe80::/10,127.0.0.0/8` (test/dev có thể tắt block loopback hoặc cho phép SQLite file). Đồng bộ `usfds-server/config.py`, `usfds-worker/config.py`, `deploy/.env.example`. | Tách bạch infrastructure network/crypto flags (`.env`) với ngưỡng nghiệp vụ (`system_settings["ingestion.policy"]` trên UI). |

### Edge cases, concurrency & failure handling
- **Xóa tệp staging khi thất bại:** nếu `SqlDatabaseConnector` / `ExternalS3Connector` / Push API lỗi ở bước stream hoặc `DatasetIngestionService` từ chối schema (`BR-PM-01..03`), luôn dọn sạch file tạm trên local disk và key `uploads/{push_ingest,source_ingest}/...` qua `cleanup_staged_upload`.
- **Chống trùng Push API khi ngân hàng retry (`Idempotency-Key`):** ràng buộc `UQ(project_id, idempotency_key)` trong `ingestion_runs`. Nếu request gửi lại cùng `idempotency_key`, API trả về ngay `IngestionRun` đã tồn tại (HTTP `200`/`202`) thay vì tạo thêm bản ghi hay dataset trùng.
- **Đa bản sao `usfds-server` chạy Scheduler đồng thời:** `claim_due_schedules()` cập nhật `next_run_at = now + interval_minutes` có điều kiện `WHERE schedule_id = :id AND is_enabled = true AND next_run_at <= :now` (kiểm tra `rowcount == 1`), bảo đảm chỉ duy nhất 1 instance tạo `IngestionRun` và đẩy job cho mỗi chu kỳ.
- **Worker crash / stall (`INV-008`):** đăng ký `JOB_SOURCE_INGESTION` vào `_TERMINAL_SYNC_JOB_NAMES` trong `usfds-worker/src/usfds_worker/main.py` để BullMQ `failed` listener tự chuyển `IngestionRun` kẹt ở `PENDING`/`RUNNING` sang `FAILED`, và watermark **không** bị tịnh tiến sai.
- **Project / Connection bị Archive hoặc đang sử dụng (`INV-011`):**
  - Pull, Push (kể cả bằng API Key) và Auto-Pull Scheduler đều chặn với `409 Conflict` (hoặc skip với `FAILED` ở scheduler) nếu `project.status == ARCHIVED`.
  - `DELETE /api/v1/system-metadata/data-sources/{id}` bị chặn `409 Conflict` nếu đang có `IngestionSchedule` (`is_enabled=true`) tham chiếu tới.
- **Bảo mật kết nối VPC & SSRF:** cho phép kết nối tới các host nội bộ VPC (`USFDS_INGESTION_ALLOW_PRIVATE_NETWORKS=true`) vì hệ thống đặt trong hạ tầng tổ chức, nhưng `network_guard.py` luôn phân giải DNS kiểm tra chặn tuyệt đối dải cloud metadata (`169.254.0.0/16`, `fe80::/10`, `metadata.google.internal`) trước khi `SqlDatabaseConnector` hoặc `ExternalS3Connector` mở socket. Nếu server trong Kubernetes/Docker có 2 network khác nhau giữa `server` và `worker`, khuyến cáo dùng chung network hoặc mở egress cho `worker` để "Kiểm tra kết nối" trên UI phản ánh đúng khả năng chạy job thực tế.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/domain/entities/enums.py` | M1 | Append-only hot-spot: thêm `DataSourceType`, `IngestionRunStatus`, `WatermarkType` |
| create | `usfds-core/src/usfds_core/domain/entities/system_settings.py` | M1 | Entity dùng chung `SystemSetting` (kèm typed schema `IngestionPolicyConfig` cho key `"ingestion.policy"`) |
| create | `usfds-core/src/usfds_core/domain/entities/ingestion.py` | M1 | `DataSourceConnection`, `IngestionSchedule`, `IngestionRun`, `IngestionApiKey` |
| modify | `usfds-core/src/usfds_core/domain/entities/__init__.py` | M1 | Append-only hot-spot export entities mới |
| create | `usfds-core/src/usfds_core/repositories/base_system_settings_repo.py` | M1 | Port `ISystemSettingsRepository` |
| create | `usfds-core/src/usfds_core/repositories/base_ingestion_repo.py` | M1 | Ports `IDataSourceConnectionRepository`, `IIngestionScheduleRepository`, `IIngestionRunRepository`, `IIngestionApiKeyRepository` |
| create | `usfds-core/src/usfds_core/services/data_management/system_settings_service.py` | M1 | `SystemSettingsService` (lưu/validate JSON config theo key, cung cấp `get_ingestion_policy()` / `update_ingestion_policy()`) |
| create | `usfds-core/src/usfds_core/services/data_management/ingestion_ports.py` | M1 | `IDataSourceConnector`, `ISecretCipher`, `DataSourceConnectorRegistry` & DTOs |
| modify | `usfds-core/src/usfds_core/services/data_management/ingestion.py` | M1 | Mở rộng nhẹ tham số tùy chọn provenance/source metadata hoặc tái sử dụng `import_dataset` an toàn |
| create | `usfds-core/src/usfds_core/services/data_management/source_ingestion_service.py` | M1 | Điều phối Pull, Push, Watermark calculation/advancement, Schedule creation/claim, API Key validation |
| modify | `usfds-core/src/usfds_core/services/data_management/__init__.py` | M1 | Append-only hot-spot export |
| create | `usfds-core/tests/test_source_ingestion_service.py` | M1 | Unit/contract tests cho `SystemSettingsService`, registry, watermark lag, 0-row `NO_NEW_DATA`, idempotency, API key scope & ARCHIVED `409` |
| modify | `usfds-infra/pyproject.toml` | M2 | Khai báo tường minh `cryptography = ">=42.0.0"` (đã có trong `poetry.lock`) |
| create | `usfds-infra/src/usfds_infra/security/secret_cipher.py` | M2 | `FernetSecretCipher` (Fernet + mask helper) |
| modify | `usfds-infra/src/usfds_infra/security/__init__.py` | M2 | Append-only export `FernetSecretCipher` |
| create | `usfds-infra/src/usfds_infra/database/tables/system_settings.py` | M2 | ORM table dùng chung `system_settings` (`JSON().with_variant(JSONB(), "postgresql")`) |
| create | `usfds-infra/src/usfds_infra/database/tables/ingestion.py` | M2 | 4 ORM tables: `data_source_connections`, `ingestion_schedules`, `ingestion_runs`, `ingestion_api_keys` |
| create | `usfds-infra/src/usfds_infra/database/repos/system_settings.py` | M2 | `SqlSystemSettingsRepository` (upsert + list by category) |
| create | `usfds-infra/src/usfds_infra/database/repos/ingestion.py` | M2 | 4 SQLAlchemy repositories + atomic `claim_due_schedules` (PG-compat) |
| modify | `usfds-infra/src/usfds_infra/database/{models,repositories,__init__}.py` | M2 | Append-only hot-spots đăng ký ORM models & repos |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_data_source_ingestion.py` | M2 | 1 Alembic revision mới (`down_revision = '5d6e9064f70b'`) cho 5 bảng mới (`system_settings` + 4 bảng ingestion) |
| create | `usfds-infra/src/usfds_infra/ingestion/__init__.py` | M2 | Exports |
| create | `usfds-infra/src/usfds_infra/ingestion/network_guard.py` | M2 | Chặn cloud metadata CIDRs / SSRF guard (cho phép VPC private CIDRs theo config) |
| create | `usfds-infra/src/usfds_infra/ingestion/sql_connector.py` | M2 | `SqlDatabaseConnector` (read-only, whitelist table, stream `fetchmany` → `pyarrow.parquet`, 0 pandas) |
| create | `usfds-infra/src/usfds_infra/ingestion/external_s3_connector.py` | M2 | `ExternalS3Connector` (boto3 + prefix lock + bounded DuckDB partition merge, 0 pandas) |
| create | `usfds-infra/src/usfds_infra/ingestion/factory.py` | M2 | `build_data_source_registry(...)` |
| modify | `usfds-infra/src/usfds_infra/job_queue/{bullmq_queue,__init__}.py` | M2 | Append-only hot-spots: thêm `JOB_SOURCE_INGESTION = "source_ingestion"` |
| create | `usfds-infra/tests/{test_secret_cipher,test_sql_connector,test_external_s3_connector,test_ingestion_repositories}.py` | M2 | Tests không Docker (Fernet, SQLite read-only/SQLi guard/PyArrow stream, `moto` S3 single & prefix merge, `system_settings` JSON/JSONB, atomic claim & cascade FKs) |
| modify | `usfds-server/pyproject.toml` | M3 | Thêm `python-multipart = ">=0.0.9"` cho multipart `UploadFile` / `Form` |
| modify | `usfds-server/src/usfds_server/{config,dependencies,api}.py` | M3 | Append-only hot-spots: env config, exports, đăng ký `ingestion_router` và `IngestionSchedulerPoller` trong `lifespan` |
| modify | `usfds-server/src/usfds_server/providers/{repos,data,auth}.py` | M3 | Append-only `repos.py`, providers `get_system_settings_service`, `get_source_ingestion_service`, `get_push_auth_context` |
| create | `usfds-server/src/usfds_server/schemas/ingestion_api_schemas.py` | M3 | Request/Response DTOs cho Admin Connections, System Settings / Policy, Pull, Push, Schedules, Runs, API Keys |
| modify | `usfds-server/src/usfds_server/routers/system_metadata_router.py` | M3 | Thêm endpoints `/env-connections`, `/settings*`, `/ingestion-settings`, `/data-sources*` (`system_metadata:manage`) |
| create | `usfds-server/src/usfds_server/routers/ingestion_router.py` | M3 | Endpoints `/api/v1/datasets/{sources,ingest/pull,ingest/push*,ingestion-schedules*,ingestion-runs*,ingestion-api-keys*}` |
| create | `usfds-server/src/usfds_server/services/ingestion_scheduler.py` | M3 | `IngestionSchedulerPoller` (3-phase DB hygiene) |
| modify | `usfds-worker/src/usfds_worker/{config,handlers,main}.py` | M3 | Append-only `main.py` (`JOB_SOURCE_INGESTION`, `_TERMINAL_SYNC_JOB_NAMES`); thêm `handle_source_ingestion` (3-phase DB hygiene + optional `auto_detect`) |
| modify | `deploy/.env.example` | M3 | Append-only hot-spot: thêm `USFDS_CREDENTIALS_ENCRYPTION_KEY`, `USFDS_INGESTION_*` |
| modify | `usfds-server/tests/test_route_security_guard.py` | M3 | Thêm `get_push_auth_context` vào `AUTH_DEPENDENCY_NAMES` (giữ `INV-001`, `INV-002`) |
| create | `usfds-server/tests/test_ingestion_api.py` | M3 | Tests đầy đủ RBAC, `system_settings` + `ingestion-settings`, Push API multipart/binary/size-cap/idempotency/API key, Pull, Auto-detect, Scheduler tick, `InlineJobQueue` |
| modify | `usfds-worker/tests/test_worker_guards.py` | M3 | Kiểm tra `JOB_SOURCE_INGESTION` 1:1 giữa `infra`, `worker`, `InlineJobQueue` và terminal failure sync |
| create | `usfds-web/src/types/ingestion.ts` | M4 | Types khớp DTO backend |
| create | `usfds-web/src/api/ingestionApi.ts` | M4 | API client qua `client.ts` (kèm multipart/form-data push nếu cần và CRUD) |
| create | `usfds-web/src/hooks/{useIngestionAdmin,useDatasetIngestionSources,useIngestionRuns,useIngestionSchedules,useIngestionApiKeys}.ts` | M4 | React Query hooks theo quy tắc `usfds-frontend-change` |
| create | `usfds-web/src/components/modules/data_management/{IngestionConfigAdminTab,IngestionSchedulesPanel,IngestionRunsPanel,PushApiKeysPanel}.tsx` | M4 | Giao diện quản trị System Metadata (kết nối DB/S3, `.env` masked view, policy auto-pull), lịch kéo, lịch sử runs, tạo/thu hồi Push API keys |
| modify | `usfds-web/src/components/modules/data_management/ImportDatasetModal.tsx` | M4 | Thêm tab chọn nguồn (`Tải tệp` \| `Banking SQL DB` \| `External S3`) tái sử dụng pipeline `RAW` |
| modify | `usfds-web/src/components/modules/data_management/DatasetHubView.tsx` | M4 | Tích hợp panel/tab theo dõi `Lịch sử nạp (Runs)`, `Lịch tự động (Auto-Pull)` và `Push API Keys` trong Data Management |
| modify | `usfds-web/src/pages/AdminUsersPage.tsx` | M4 | Thêm tab `Nguồn dữ liệu & Nạp tự động` cạnh `Metadata cột hệ thống` (gắn quyền `manageSystemMetadata`) |
| create | `usfds-web/src/components/modules/data_management/IngestionSources.test.tsx` | M4 | Vitest + MSW tests cho Admin tab, Import Modal đa nguồn, Schedules, Runs, API Key copy-once |
| modify | `docs/arch/{01-context-and-runtime,02-data-and-lifecycle-flows,03-system-invariants,04-data-model-erd,modules/data-and-features}.md` + `docs/issues/` + `AGENTS.md` | M5 | Cập nhật kiến trúc, ERD 5 bảng mới (gồm `system_settings`), tạo `ISS-070`, cập nhật `ISS-058`, và cập nhật `AGENTS.md:116` (**chỉ sửa sau khi user duyệt**) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No (độc lập với `docs_dashboard_architecture_review` và `ISS-069` `custom_report_builder`) |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (`docs_dashboard_architecture_review` chỉ chạm `DocsDashboard*`; `ISS-069` chỉ chạm `insight_report` / `custom_reports`) |
| C2 | Hot-spot files touched | Yes (append-only): `enums.py`, `entities/__init__.py`, `data_management/__init__.py`, `usfds-infra/database/{models,repositories,__init__}.py`, `bullmq_queue.py`, `bullmq/__init__.py`, `usfds-server/{config,dependencies,api,providers/repos}.py`, `usfds-worker/main.py`, `deploy/.env.example` |
| C3 | Schema change | Yes: thêm 5 bảng (`system_settings` dùng chung, `data_source_connections`, `ingestion_schedules`, `ingestion_runs`, `ingestion_api_keys`) qua 1 Alembic revision mới (`down_revision = '5d6e9064f70b'`; kiểm tra rebase `down_revision` nếu `ISS-069` merge trước) |
| C4 | Public contract change | Additive only: không thay đổi hợp đồng hiện có của `POST /api/v1/datasets/import`, `C1–C5` hay `DatasetArtifact.output_paths` |
| C5 | Shared UI shell change | No (chỉ thêm tab bên trong `AdminUsersPage.tsx` và mở rộng `ImportDatasetModal.tsx` / `DatasetHubView.tsx`) |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Mọi route mới dưới `/api/v1/system-metadata/*` ép `require_system_permission("system_metadata:manage")` (trừ `GET /sources` ở `/datasets` dùng `get_actor_context`). Mọi route dưới `/api/v1/datasets/*` dùng `get_actor_context` hoặc `get_push_auth_context` (đăng ký vào `AUTH_DEPENDENCY_NAMES` trong `test_route_security_guard.py`), luôn kiểm tra `project_id` trước khi trả `404`/`403` (`INV-002`) và lọc `GrantScope.OWN` trên `ingestion_runs` (`INV-003`). Push API key bị khóa chặt vào 1 `project_id` và chỉ kiểm tra hash SHA-256. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Push API stream từng chunk `1 MB` ra temp file (kiểm tra `max_file_size_mb`), không đọc file client path tùy ý ở server trong S3 mode. Secret kết nối DB/S3 lưu mã hóa Fernet (`ISecretCipher`), không bao giờ trả lại qua API GET (`has_secret` only) và không truyền qua payload BullMQ (worker tự đọc + giải mã ở Phase 1). `network_guard.py` chặn cloud metadata CIDRs. |
| Principles (`P-NN`) | Yes | `P-01`: ngưỡng kích thước, `pull_batch_size`, `max_pull_rows`, lag, `scheduler_enabled` sống trong bảng chung `system_settings` (key `"ingestion.policy"`) chỉnh qua Admin UI — mở sẵn cho `ISS-058`. `P-02` & `P-04`: `IDataSourceConnector` + `DataSourceConnectorRegistry` nằm trong `usfds-core`, adapters nằm trong `usfds-infra/ingestion/*`. `P-03`: toàn bộ trích xuất SQL/S3 và validate DuckDB chạy trên `usfds-worker` qua `JOB_SOURCE_INGESTION`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | `usfds-core` không import `sqlalchemy`, `boto3`, `cryptography`, `duckdb` mới; các router không import ORM tables (`INV-005`). 5 bảng mới qua 1 Alembic revision có offline PG SQL sạch (`JSON().with_variant(JSONB(), "postgresql")` trên `system_settings.value`) (`INV-006`). `SqlDatabaseConnector` stream `fetchmany` → `pyarrow.parquet.ParquetWriter`; `ExternalS3Connector` gộp file bằng bounded DuckDB (`INV-007`). Tuyệt đối **0 pandas** trong toàn bộ file mới (`INV-016`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Worker chạy qua `asyncio.to_thread` với **3-phase DB hygiene** (không giữ session mở khi đọc SQL/S3 mạng). `JOB_SOURCE_INGESTION` đồng bộ 1:1 với `InlineJobQueue` và có mặt trong `_TERMINAL_SYNC_JOB_NAMES`. Tôn trọng `INV-011`: chặn pull/push/schedule khi project `ARCHIVED` (`409`), chặn xóa connection đang gắn schedule active (`409`), xóa file staging nếu fail. Scheduler claim nguyên tử chống double-run đa replica. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Mọi nguồn đều hội tụ về `DatasetIngestionService.import_dataset`, sinh chuẩn `DatasetArtifact(RAW)` với `output_paths={"raw": ...}` (`C2`) và khóa/kiểm định `Project.raw_schema` (`BR-PM-01..03`). Không ảnh hưởng `C1`, `C3–C5` hay công thức `INV-009/010/013`. |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật đồng bộ `docs/arch/{01-context-and-runtime,02-data-and-lifecycle-flows,03-system-invariants,04-data-model-erd,modules/data-and-features}.md` (5 bảng mới gồm `system_settings` & flow `JOB_SOURCE_INGESTION`) trong M5 sau khi được user duyệt. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_connector_registry_dispatches_by_type_and_rejects_unknown` (`usfds-core/tests/test_source_ingestion_service.py`) | `DataSourceConnectorRegistry` đã đăng ký fake `sql_database` & `external_s3` connectors | Gọi `resolve(connector_type)` cho loại hợp lệ và loại chưa đăng ký | Trả đúng adapter không cần `if/else`; ném `LookupError` rõ ràng khi loại không tồn tại | `P-02`, `P-04` |
| M1 | `test_pull_advances_watermark_only_on_success_and_skips_empty_batch` (`usfds-core/tests/test_source_ingestion_service.py`) | `IngestionSchedule` có `last_watermark="2026-12-01T00:00:00Z"`, fake connector trả 0 dòng rồi trả 5 dòng có watermark `"2026-12-02T00:00:00Z"`, hoặc ném lỗi mạng | Thực thi `run_pull` cho lần lỗi, lần 0 dòng, và lần có 5 dòng | Lần lỗi: `status=FAILED`, giữ nguyên `last_watermark`; lần 0 dòng: `status=NO_NEW_DATA`, không tạo `Dataset`; lần 5 dòng: `status=COMPLETED`, tạo `DatasetArtifact(RAW)` và cập nhật `last_watermark` | Watermark / Auto-Pull |
| M1 | `test_push_idempotency_and_archived_project_conflict` (`usfds-core/tests/test_source_ingestion_service.py`) | Project `ACTIVE` nhận 2 lần push cùng `idempotency_key`; Project `ARCHIVED` nhận push/pull | Gọi `register_push_run` và `trigger_pull` | Push trùng `idempotency_key` trả về `IngestionRun` cũ không tạo thêm run/dataset; project `ARCHIVED` ném `ResourceConflictError` | Idempotency / `INV-011` |
| M1 | `test_api_key_validation_enforces_project_scope_expiry_and_revocation` (`usfds-core/tests/test_source_ingestion_service.py`) | 1 `IngestionApiKey` scope `["ingest:push"]` gắn Project A, 1 key hết hạn, 1 key đã revoke | Kiểm tra xác thực vào Project A, Project B, và trigger `auto_detect` khi thiếu scope `detection:trigger` | Project B bị từ chối (`PermissionDeniedError`); key hết hạn/revoke bị từ chối (`AuthenticationError`); thiếu scope `detection:trigger` khi `auto_detect=true` bị từ chối | Push Auth / `INV-002` |
| M2 | `test_fernet_secret_cipher_roundtrip_and_masking` (`usfds-infra/tests/test_secret_cipher.py`) | `FernetSecretCipher` khởi tạo từ key hợp lệ và secret `{"password": "s3cr3t"}` | `encrypt` → lưu chuỗi → `decrypt` và `mask_secret` | Giải mã khớp 100% dữ liệu gốc; `mask_secret` che giá trị nhạy cảm | `INV-004` |
| M2 | `test_sql_connector_enforces_whitelist_read_only_and_streams_parquet` (`usfds-infra/tests/test_sql_connector.py`) | File SQLite chứa bảng `transactions` (50 dòng) và `users_secret`; kết nối cấu hình `allowed_tables=["transactions"]` | Gọi `list_resources`, `preview`, `extract_to_parquet` có filter watermark, và thử kéo bảng `users_secret` hoặc tên cột độc hại | Chỉ thấy `transactions`; kéo `users_secret`/tên độc hại bị chặn `ValueError`; file Parquet đầu ra đọc được đủ số dòng trong cửa sổ watermark bằng PyArrow (`batch_size=10`), 0 pandas | SQL Pull / `INV-007` / `INV-016` |
| M2 | `test_external_s3_connector_merges_prefix_with_watermark_and_blocks_traversal` (`usfds-infra/tests/test_external_s3_connector.py`) | `moto` S3 bucket có `bank/2026-12-01/part1.csv` và `bank/2026-12-02/part2.csv`; `allowed_prefix="bank/"` | Gọi `extract_to_parquet` trên prefix `bank/` với `watermark_from` và thử truy cập `../other/` | Prefix traversal bị chặn `ValueError`; chỉ file mới hơn watermark được gộp qua DuckDB thành 1 file `.parquet` sạch | External S3 Pull / `INV-007` |
| M2 | `test_ssrf_network_guard_blocks_metadata_allows_vpc_private` (`usfds-infra/tests/test_sql_connector.py`) | `network_guard` với cấu hình mặc định cho phép VPC private | Kiểm tra `http://169.254.169.254` vs `10.20.1.15` | Chặn `169.254.169.254` (SSRF metadata), cho phép `10.20.1.15` (VPC nội bộ) | Network / VPC security |
| M2 | `test_ingestion_repos_atomic_claim_and_cascade_fks` (`usfds-infra/tests/test_ingestion_repositories.py`) | 2 worker/replica cùng gọi `claim_due_schedules` cho 1 `IngestionSchedule` đến hạn | Gọi `claim_due_schedules` lần 1 và lần 2 ngay sau đó | Lần 1 claim được đúng 1 schedule và đẩy `next_run_at` về tương lai; lần 2 trả danh sách rỗng | Concurrency / `INV-006` |
| M3 | `test_admin_system_metadata_ingestion_rbac_and_secret_redaction` (`usfds-server/tests/test_ingestion_api.py`) | `AUTH_MODE=required` với user `data_scientist` vs `system_admin` | Gọi `GET /env-connections`, `GET/PATCH /settings/ingestion.policy`, `PATCH /ingestion-settings`, `POST/GET/PATCH/DELETE /data-sources` | Non-admin nhận `403` trên endpoint quản trị; admin cập nhật `ingestion.policy` trong `system_settings`; tạo kết nối có password → `GET` chỉ trả `has_secret=true`, không lộ password; `PATCH` để trống password giữ nguyên secret cũ; xóa connection có schedule active bị `409` | `INV-001`..`004`, `P-01`, `ISS-058` |
| M3 | `test_push_api_multipart_stream_size_cap_and_presign_commit` (`usfds-server/tests/test_ingestion_api.py`) | Project `ACTIVE`, có Push API key hợp lệ, `max_file_size_mb=1` | Gửi `POST /ingest/push` (multipart CSV hợp lệ), gửi file vượt `1 MB`, gửi lặp lại cùng `Idempotency-Key`, và test `/presign` + `/commit` trên `moto` S3 | Upload hợp lệ trả `202` + `IngestionRun` → worker tạo `RAW` artifact; file >1MB trả `413` và dọn staged; lặp `Idempotency-Key` không tạo duplicate; presign+commit tạo đúng `RAW` artifact | Push API / `INV-007` |
| M3 | `test_push_api_with_auto_detect_triggers_detection_job` (`usfds-server/tests/test_ingestion_api.py`) | Project có sẵn `ACTIVE` rule; Push API key có scope `["ingest:push", "detection:trigger"]` | Gửi `POST /ingest/push` kèm `auto_detect=true, use_rules=true` qua `InlineJobQueue` | Worker tạo `RAW DatasetArtifact` rồi kích hoạt `DetectionJob` (`COMPLETED`), gắn `detection_job_id` vào `IngestionRun.result_meta` | Push + Auto-Detect |
| M3 | `test_pull_and_scheduler_poller_end_to_end_queue_mode` (`usfds-server/tests/test_ingestion_api.py`) | SQLite connection + `IngestionSchedule` đến hạn, `dispatch_backend=queue` (`InlineJobQueue`) | Gọi `POST /ingest/pull` và gọi `IngestionSchedulerPoller.poll_once()` (khi `scheduler_enabled=true` vs `false`) | `poll_once()` bỏ qua khi `scheduler_enabled=false`; khi `true` sẽ tạo `IngestionRun` + `DatasetArtifact(RAW)` + cập nhật `last_watermark`; `GET /ingestion-runs` lọc theo `GrantScope.OWN` | Pull + Scheduler + `INV-003` |
| M3 | `test_route_and_worker_guards_cover_ingestion_endpoints_and_jobs` (`test_route_security_guard.py`, `test_worker_guards.py`) | Chạy toàn bộ route & worker guard suites | Kiểm tra mọi route mới khi thiếu JWT/API key và kiểm tra `JOB_SOURCE_INGESTION` | Không có route nào lọt khỏi `INV-001`/`INV-002`; `JOB_SOURCE_INGESTION` khớp 1:1 giữa `infra`, `worker`, `InlineJobQueue` | `INV-001`, `INV-002`, `INV-008` |
| M4 | `test_admin_ingestion_config_tab_manages_connections_and_policy` (`IngestionSources.test.tsx`) | `AdminUsersPage` với user có quyền `system_metadata:manage` (MSW mock) | Mở tab `Nguồn dữ liệu & Nạp tự động`, xem `.env` masked view, sửa policy `max_file_size_mb`, tạo mới & test connection SQL | UI hiển thị đầy đủ trạng thái `.env` read-only, cập nhật policy và danh sách kết nối mà không lộ secret | Web Admin (`P-01`) |
| M4 | `test_import_modal_sql_and_s3_tabs_trigger_pull_and_show_runs` (`IngestionSources.test.tsx`) | `ImportDatasetModal` & `DatasetHubView` (MSW mock có 1 SQL connection + 1 S3 connection) | Chọn tab `Banking SQL DB`, chọn bảng, xem preview 5 dòng, bấm `Kéo dữ liệu` → xem `IngestionRunsPanel` | Payload `POST /datasets/ingest/pull` gửi đúng `connection_id`, `resource_spec`; run mới xuất hiện trong bảng trạng thái | Web Import / Runs |
| M4 | `test_schedules_and_push_api_keys_copy_once_ux` (`IngestionSources.test.tsx`) | Project workspace `DatasetHubView` | Tạo `IngestionSchedule` auto-pull 60 phút, tạo `IngestionApiKey`, thu hồi key | Dialog hiển thị plaintext API key **1 lần duy nhất** kèm nút sao chép & lệnh `curl` mẫu; bảng API keys sau đó chỉ hiện `key_prefix` | Web Schedules / Keys |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Core domain, ports, watermark & unit contracts** (`usfds-core`):
  - [x] [tests] Viết `usfds-core/tests/test_source_ingestion_service.py` theo bảng §5; xác nhận fail đúng lý do trước khi cài đặt
  - [x] [core] Cập nhật `enums.py` (append-only), tạo `domain/entities/system_settings.py`, `domain/entities/ingestion.py`, `repositories/base_system_settings_repo.py`, `repositories/base_ingestion_repo.py`, `services/data_management/{system_settings_service,ingestion_ports,source_ingestion_service}.py`, cập nhật barrel `__init__.py`
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Infra adapters, Fernet cipher, ORM & Alembic migration** (`usfds-infra`):
  - [x] [tests] Viết tests `test_secret_cipher.py`, `test_sql_connector.py`, `test_external_s3_connector.py`, `test_ingestion_repositories.py`
  - [x] [infra] Khai báo `cryptography` trong `pyproject.toml`; cài đặt `FernetSecretCipher`, 5 ORM tables (`system_settings` + 4 bảng ingestion) + repos, tạo 1 Alembic revision mới (`python -m usfds_infra.database.migrate revision "add data source ingestion"`), cài `network_guard.py`, `SqlDatabaseConnector`, `ExternalS3Connector`, `factory.py`, thêm `JOB_SOURCE_INGESTION` vào `bullmq_queue.py`
  - [x] [verify] `./scripts/test.sh core infra` (kèm `test_pg_compat_guard.py` & `test_migrations.py`)
- [x] **M3 — Server APIs, Push streaming, API key auth, Worker & Poller** (`usfds-server`, `usfds-worker`, `deploy`):
  - [x] [tests] Cập nhật `test_route_security_guard.py`, `test_worker_guards.py`, và viết `usfds-server/tests/test_ingestion_api.py`
  - [x] [server] Thêm `python-multipart` vào `usfds-server/pyproject.toml`; cập nhật `config.py`, `providers/{repos,data,auth}.py`; thêm endpoint `/ingestion-settings`, `/data-sources*` (cắt `/env-connections` và `/settings*` chung theo §2.6) trong `system_metadata_router.py`; tạo `ingestion_router.py`, `ingestion_api_schemas.py`, `services/ingestion_scheduler.py`; gắn router + `IngestionSchedulerPoller` vào `api.py`
  - [x] [worker] Cập nhật `usfds-worker/{config,handlers,main}.py` (`handle_source_ingestion` 3-phase DB hygiene + `_TERMINAL_SYNC_JOB_NAMES`) và `deploy/.env.example`
  - [x] [verify] `./scripts/test.sh core infra server worker`
- [x] **M4 — Web Admin UI & Data Management Multi-Source UX** (`usfds-web`):
  - [x] [tests] Viết `usfds-web/src/components/modules/data_management/IngestionSources.test.tsx` (Vitest + MSW)
  - [x] [web] Tạo `types/ingestion.ts`, `api/ingestionApi.ts`, hooks `useIngestion*`; tạo `IngestionConfigAdminTab.tsx`, `IngestionSchedulesPanel.tsx`, `IngestionRunsPanel.tsx`, `PushApiKeysPanel.tsx`; cập nhật `AdminUsersPage.tsx`, `ImportDatasetModal.tsx`, `DatasetHubView.tsx` theo `docs/design-system.md` & tiếng Việt chuẩn
  - [x] [verify] `./scripts/test.sh` (full suite: `core`, `infra`, `server`, `worker`, `web` + layering guard)
- [x] **M5 — Architecture Doc-Sync & Issue Tracking** (`docs/` — sau khi user duyệt):
  - [x] [docs] Ghi nhận `ISS-070` vào `docs/issues/`; cập nhật `docs/arch/{01-context-and-runtime,02-data-and-lifecycle-flows,03-system-invariants,04-data-model-erd,modules/data-and-features}.md` (append `[YY-MM-DD]`); cập nhật `AGENTS.md:116`
  - [x] [verify] `./scripts/test.sh` (xác minh `test_every_orm_table_is_documented_in_arch_erd` & `test_architecture_guards.py` xanh 100%)

Checkpoint log:
- [26-12-06] M1 ✅ core 12 tests (watermark/CAS/idempotency/keys/policy), pass.
- [26-12-06] M2 ✅ infra: migration `5098edd039cc`, Fernet/MultiFernet, SQL (PostgreSQL+SQLite) & S3 connectors, SSRF guard; pass.
- [26-12-06] M3 ✅ server 104 / worker 17 passed. Deviations: route-security guard accepts `get_push_auth_context` for INV-001/INV-002; `IngestionPolicyConfig` in `domain/schemas/ingestion_policy.py`; no `/env-connections`, no generic `/settings*`, no Push presign/commit.
- [26-12-06] M4 ✅ web 39 files / 140 tests, `npm run build` + `npm run lint` clean of errors. The `.env` masked-view test was dropped with `/env-connections`.
- [26-12-06] M5 ✅ arch docs, ERD, ISS-070, ISS-058 note, AGENTS.md narrowed.
- [26-12-06] Adversarial review: CHANGES REQUIRED (2 blockers) → fixed (Push session commit before streaming, eager API-key verify + 411 for unbounded multipart) plus risks 3-8, 10, nits; full suite core 310 / infra 99 / server 104 / worker 17 / cli 5 / web 140 green.

## 7. Review hotspots (filled in after implementation)
1. `usfds-server/routers/ingestion_router.py` `push_dataset` (M3): auth → commit → stream to temp file → `upload_file` → register run; size cap (Content-Length + post-parse for multipart, mid-stream for raw), 411 for unbounded multipart. Tests: `test_push_api_*`.
2. `usfds-core/.../source_ingestion_service.py` `begin_run` / `complete_pull_run` / `_import_run` (M1/M3): owner re-validation, watermark advance only with the COMPLETED run, rollback of half-applied RAW-schema lock before `fail_run`.
3. `usfds-infra/database/repos/ingestion.py` `claim_due_schedules` (M2): compare-and-set on `next_run_at` + live-run guard (PostgreSQL row semantics are not exercised by SQLite tests).
4. `usfds-infra/ingestion/{sql_connector,external_s3_connector,network_guard}.py` (M2): identifier allow-list, read-only transaction, SSRF blocklist (DNS rebinding unmitigated).
5. `usfds-server/providers/ingestion.py` `PushAuthContext` (M3): key runs as its creator, ACTIVE + RBAC re-checked per call.

## 8. Open questions
1. **Điều chỉnh nguyên tắc `AGENTS.md:116`:** **Đã xác nhận (OK)** — thu hẹp thành cấm UI nhập API key của dịch vụ ngoài (LLM/Modal); cho phép `system_admin` quản lý kết nối nguồn dữ liệu mã hóa Fernet và cấp/thu hồi Push API keys của USFDS (chỉ lưu hash SHA-256, chỉ hiển thị plaintext 1 lần).
2. **Phê duyệt sửa `docs/` (`INV-015`) & Issue ID `ISS-070`:** **Đã xác nhận (OK)** — tạo issue `ISS-070` trong `docs/issues/` và cập nhật đồng bộ 5 tài liệu trong `docs/arch/` (bao gồm sơ đồ ERD cho 5 bảng mới) ở Milestone M5.
3. **Dependencies mới trong Poetry:** **Đã xác nhận (OK)** — bổ sung tường minh `cryptography` vào `usfds-infra/pyproject.toml` (đã có trong `poetry.lock`) và `python-multipart` vào `usfds-server/pyproject.toml`.
4. **Xác nhận chốt kiến trúc 5 bảng với bảng cấu hình chung `system_settings`:** Bạn xác nhận phương án thay `system_ingestion_settings` bằng bảng dùng chung toàn hệ thống `system_settings` (`setting_key` + `category` + `value JSONB` cho key `"ingestion.policy"` và mở rộng cho `ISS-058`), giữ riêng 4 bảng nghiệp vụ/vận hành (`data_source_connections`, `ingestion_schedules`, `ingestion_runs`, `ingestion_api_keys`) để tôi bắt đầu triển khai M1–M5?

## 9. Manual E2E verification (post-merge)
- [ ] Khởi động stack client–server (`deploy/docker-compose.yml`: PostgreSQL + RustFS + `usfds-server` + `usfds-worker` + `usfds-web`) kèm 1 PostgreSQL DB giả lập Core Banking chứa dữ liệu giao dịch có cột `trans_date_time`.
- [ ] Trên UI `Quản trị -> Nguồn dữ liệu & Nạp tự động`: kiểm tra mục cấu hình `.env` (che secret), tạo kết nối PostgreSQL Read-Only và kết nối External S3 (RustFS bucket riêng), bấm `Kiểm tra kết nối` thành công, chỉnh `scheduler_enabled = true`.
- [ ] Trên UI `Quản lý dữ liệu`: kéo thử dữ liệu từ tab `Banking SQL DB` và `External S3` → xác minh `DatasetArtifact(RAW)` được tạo và chạy tiếp Mapping → Feature Engineering → Training / Batch Detection bình thường.
- [ ] Tạo `IngestionSchedule` (interval 5 phút, cột watermark `trans_date_time`) và `IngestionApiKey`: xác nhận chu kỳ kế tiếp tự kéo thêm dòng mới chèn vào DB giả lập (không trùng dòng cũ); kiểm tra đẩy batch bằng `curl -F file=@batch.csv -H "X-API-Key: ..."` với `auto_detect=true` kích hoạt được `DetectionJob` tự động.
