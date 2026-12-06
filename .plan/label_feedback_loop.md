# Plan: Vòng lặp Phản hồi Nhãn Tự động (Label Feedback Loop) & Chính sách Cấu hình Hệ thống

> **Task ID:** `label_feedback_loop` (= this file name) · **Issues:** ISS-070 (đề xuất cấp mới khi merge), đóng góp một phần ISS-058 (`P-01`) · **Spec:** `docs/features/investigation/suc-spec.md` (`SUC-18`, `BR-IV-04`), `docs/features/detection/inference/suc-spec.md` (`SUC-15`, `SUC-16`), Notion `5.3 Thiết kế kiến trúc hệ thống` (`5.3.2–5.3.3`)
> **Conflict verdict:** `PARALLEL-SAFE` · **Status:** Approved (26-12-06) — In progress (M1)

## 1. Context (facts)
- Dữ liệu tải lên trực tiếp cho tác vụ phát hiện (`POST /api/v1/detection/jobs` với `input_file_path`) hiện chỉ được sao chép vào `datasets/{project_id}/inferences/inputs/{job_id}/...` với `job.target_artifact_id = None` ([`inference_service.py:738-798`](usfds-core/src/usfds_core/services/inference/inference_service.py#L738-L798), `:888-904`), nằm ngoài mô hình quản lý `datasets` / `dataset_artifacts`.
- `fraud_cases` lưu tối đa 1 hồ sơ điều tra duy nhất cho mỗi `(project_id, event_id)` (`uq_case_project_event` tại [`case_models.py:38`](usfds-infra/src/usfds_infra/database/case_models.py#L38)) và chỉ tiếp nhận các giao dịch bị gắn cờ (`REVIEW`/`REJECT`, [`case_service.py:87-88`](usfds-core/src/usfds_core/services/investigation/case_service.py#L87-L88)). Hồ sơ đã đóng (`RESOLVED_FRAUD` / `RESOLVED_LEGITIMATE`) có thể bị `reopen` (`status -> IN_PROGRESS`, `verified_label -> None`) và phán quyết lại với `version` & `updated_at` tăng dần ([`case_service.py:111-144`](usfds-core/src/usfds_core/services/investigation/case_service.py#L111-L144)).
- Cơ sở dữ liệu đã có sẵn mẫu partial unique index tương thích SQLite + PostgreSQL (`uq_active_blacklist` dùng `sqlite_where`/`postgresql_where` tại [`case_models.py:64-65`](usfds-infra/src/usfds_infra/database/case_models.py#L64-L65)).
- `DataManagementService` ([`service.py:252-325`](usfds-core/src/usfds_core/services/data_management/service.py#L252-L325)) và `TrainingOrchestrationService` ([`training_service.py:217-260`](usfds-core/src/usfds_core/services/training/training_service.py#L217-L260)) chưa phân biệt nguồn gốc `TRAINING` vs `INFERENCE` hay trạng thái sẵn sàng nhãn (`READY` vs `PENDING_LABELS`).
- Hệ thống siêu dữ liệu hiện tại mới chỉ có `system_column_metadata` ([`tables/system_metadata.py:11-27`](usfds-infra/src/usfds_infra/database/tables/system_metadata.py#L11-L27)), chưa có kho cấu hình chính sách nghiệp vụ mở rộng theo `P-01` (`ISS-058`).
- Trong [`seed_rbac.py:142`](usfds-infra/src/usfds_infra/database/seed_rbac.py#L142), `data_scientist` hiện có `dataset:update` ở phạm vi `GrantScope.OWN`, khiến Data Scientist không thể chạy Feature Engineering trên tập dữ liệu `INFERENCE` do `fraud_analyst` tạo qua `detection:create`.
- `usfds-server` đã có sẵn mẫu background poller 3-phase DB hygiene (`RemoteTrainingPoller` tại [`remote_poller.py:35-155`](usfds-server/src/usfds_server/services/remote_poller.py#L35-L155), khởi chạy trong [`api.py:50-67`](usfds-server/src/usfds_server/api.py#L50-L67)) hoạt động trên cả chế độ Desktop (`sync`) lẫn Client–Server (`queue`).
- BullMQ hỗ trợ sẵn retry + exponential backoff qua `attempts`/`backoff` tại [`bullmq_queue.py:118-123`](usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py#L118-L123), và `usfds-worker` đã có listener đồng bộ lỗi terminal về DB (`_TERMINAL_SYNC_JOB_NAMES`, `_sync_terminal_failed_job_to_db`, `worker.on("failed", ...)`) tại [`main.py:129-201`](usfds-worker/src/usfds_worker/main.py#L129-L201), [`:310-311`](usfds-worker/src/usfds_worker/main.py#L310-L311).

## 2. Goal, scope verdict & non-goals
- **Goal:** Khép kín vòng lặp phản hồi nhãn tự động từ `Investigation` về `Data Management` bằng cách (1) hợp nhất mọi dữ liệu upload cho Inference vào mô hình `Dataset` (`purpose = INFERENCE`, `training_readiness = PENDING_LABELS`), (2) vận hành background job tự động theo bảng append-only `label_feedback_jobs` + partial unique index + cơ chế retry native của BullMQ (không dùng bảng mutable `dataset_feedback_state`, không lưu `attempt_count`, debounce + idempotent qua `source_watermark`/`label_fingerprint`, xử lý triệt để `Resolve`/`Reopen`/đổi nhãn bằng artifact `MAPPED` bất biến mới, 0 pandas), (3) đưa toàn bộ chính sách gán nhãn & tiêu chí sẵn sàng (`READY`) vào kiến trúc Pluggable Registry (`P-02`) + System Metadata Admin UI (`P-01`), (4) hỗ trợ gộp ≥ 2 dataset `READY` cho học máy truyền thống (`Combine Datasets`), và (5) nâng `dataset:update` của `data_scientist` lên `GrantScope.PROJECT`.
- **Scope:** `OK` — Một task full-stack liền mạch theo 5 milestone kiểm chứng từng tầng (`M1` core+infra/migration → `M2` DuckDB materializer+worker → `M3` server API+poller+RBAC → `M4` web UI → `M5` docs/arch sync).
- **Non-goals / omitted:**
  - Không làm *incremental warm-start training* (tiếp tục cập nhật trọng số từ `ModelVersion` cũ cho DL); các mô hình học sâu dùng trực tiếp `Dataset(INFERENCE)` đã `READY`, còn mô hình học máy truyền thống dùng `Combine Datasets` để gộp tập cũ + tập mới.
  - Không tự động khởi chạy `TrainingRun` khi dataset chuyển `READY` (giữ Human-in-the-loop cho Data Scientist).
  - Không thay đổi hợp đồng `C5` (`ProjectWarehouse` / ClickHouse) hay `IGraphEngineProvider`.
- **Assumptions:**
  - Mọi `DetectionJob` dùng `input_file_path` đều chạy trong Project đã khóa `Project.raw_schema` (`BR-PM-01`, `BR-PM-04`); nếu chưa khóa schema thì từ chối upload inference để không khóa sai schema thiếu cột nhãn.
  - Chính sách phản hồi nhãn (`label_feedback`) quản trị ở cấp hệ thống trong tab **System Metadata** (`system_metadata:manage`), áp dụng thống nhất cho toàn tổ chức (`01-context-and-runtime.md` §1); khi Admin cập nhật `system_configs` (`label_feedback`), `updated_at` thay đổi → `source_watermark` của mọi dataset `INFERENCE` đang hoạt động tự động thay đổi theo → `LabelFeedbackPoller` tự động nhận biết và đồng bộ lại (không cần cờ `is_dirty` hay bảng state rời).
  - Ở môi trường demo/dev, mặc định `maturity_days = 0`, `min_verified_cases = 1`, `min_resolution_ratio = 0.8`, `min_labeled_rows = 20`, `min_positive_samples = 1`, `min_negative_samples = 1`, `debounce_seconds = 30`, `allow_manual_promote = True` — toàn bộ đều chỉnh được trên Admin UI.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

```mermaid
flowchart LR
    UP["Upload Inference File\n(SUC-15)"] --> ING["DatasetIngestionService\nDataset(INFERENCE, PENDING_LABELS)\n+ Artifact(RAW)"]
    ING --> DET["DetectionJob\n(target_artifact_id = RAW)\n-> predictions.parquet"]
    DET -->|"send-to-investigation"| CASE["CaseService\n(fraud_cases: version, updated_at)"]
    DET -->|"source tables"| POLL["LabelFeedbackPoller\n(3-phase INV-008: source_watermark\n+ debounce + next_maturity_at)"]
    CASE -->|"source tables"| POLL
    SYS["system_configs\n(label_feedback policy + updated_at)"] -->|"source + P-01 policy"| POLL
    POLL -->|"INSERT PENDING (uq_active_feedback_job)\n+ planned_artifact_id"| JOBS["label_feedback_jobs\n(append-only, no attempt_count)"]
    JOBS -->|"dispatch_backend=queue\nBullMQ attempts=3"| WK["usfds-worker\nJOB_LABEL_FEEDBACK_SYNC"]
    JOBS -->|"dispatch_backend=sync"| TH["asyncio.to_thread\nLabelFeedbackSyncService"]
    WK -->|"on failed terminal"| FAIL["_sync_terminal_failed_job_to_db\n(status=FAILED -> release lock)"]
    WK --> MAT["DuckDBLabelFeedbackMaterializer\n(ILabelFeedbackMaterializer, 0 pandas)"]
    TH --> MAT
    MAT -->|"datasets/{ds}/mapped/{planned_id}\n+ SUC-04 validation"| ART["DatasetArtifact(MAPPED)\n+ update training_readiness"]
    ART -->|"READY (DL / standalone)"| FE["SUC-05 FE -> SUC-08 Train"]
    ART -->|"READY + Base Dataset (ML)"| CMB["POST /datasets/combine\nJOB_DATASET_COMBINE"]
    CMB --> FE
```

```mermaid
stateDiagram-v2
    [*] --> PENDING_LABELS : "Dataset(INFERENCE) created"
    PENDING_LABELS --> PENDING_LABELS : "Sync runs: Hard ML Gate or Readiness Policy fails"
    PENDING_LABELS --> READY : "Auto-sync passes Hard ML Gate + Readiness Policy"
    PENDING_LABELS --> READY : "Manual Promote (passes Hard ML Gate + allow_manual_promote + AuditLog)"
    READY --> READY : "Case resolve/reopen -> Resync creates new immutable MAPPED & still passes gates"
    READY --> PENDING_LABELS : "Case reopen -> Resync drops revoked row & violates gates"
```

```mermaid
stateDiagram-v2
    [*] --> PENDING : "Poller or POST /feedback-sync (uq_active lock held)"
    PENDING --> RUNNING : "Worker / thread claims job"
    PENDING --> CANCELLED : "Cancelled before execution (lock released)"
    RUNNING --> RUNNING : "Transient error -> BullMQ auto-retry (attempts=3, lock stays held)"
    RUNNING --> COMPLETED : "New MAPPED artifact saved (lock released)"
    RUNNING --> SKIPPED : "label_fingerprint unchanged (lock released)"
    RUNNING --> FAILED : "UnrecoverableError or BullMQ retries exhausted -> _sync_terminal_failed_job_to_db (lock released)"
```

```mermaid
erDiagram
    datasets ||--o{ label_feedback_jobs : "1:N append-only jobs (cascade)"
    projects ||--o{ label_feedback_jobs : "cascade"
    datasets {
        string dataset_id PK
        string project_id FK
        string dataset_purpose "TRAINING | INFERENCE"
        string training_readiness "READY | PENDING_LABELS"
        json source_metadata "nullable (job_id / combined_from)"
    }
    label_feedback_jobs {
        string job_id PK
        string project_id FK
        string dataset_id FK "uq_active_feedback_job_per_dataset (PENDING, RUNNING)"
        string trigger_source "AUTO_POLLER | MANUAL | POLICY_CHANGE | MANUAL_PROMOTE"
        string status "PENDING | RUNNING | COMPLETED | SKIPPED | FAILED | CANCELLED"
        string source_watermark "sha256(cases | jobs | policy_updated_at)"
        string planned_artifact_id "fixed UUID for retry-safe S3 key"
        string result_artifact_id "nullable soft ref DatasetArtifact(MAPPED)"
        string label_fingerprint "nullable sha256"
        json policy_snapshot "nullable"
        json summary "nullable (4-group counts, delta, readiness)"
        datetime next_maturity_at "nullable"
        text error_message "nullable"
        string created_by
        datetime created_at
        datetime started_at "nullable"
        datetime completed_at "nullable"
        float duration_seconds "nullable"
    }
    system_configs {
        string config_id PK
        string config_key "UQ (e.g. label_feedback)"
        string category "LABEL_FEEDBACK | ..."
        json config_value
        datetime updated_at
    }
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Pluggable Policies (`P-02`) | Hai port + registry tại `usfds-core/services/feedback/policies.py`: `IUnflaggedLabelPolicy` (`assume_legit_after_maturity`, `verified_only`, `dataset_fallback_only`) và `IReadinessGatePolicy` (`threshold_ratio`, `strict_all_resolved`, `verified_count_only`). Mỗi policy khai báo `policy_key`, `display_name`, `description`, `params_schema`. | Thêm policy mới chỉ cần cài class + đăng ký 1 dòng vào registry; API và Admin UI tự render danh sách & tham số động, không có `if/else` tại call site. |
| System Metadata (`P-01`) | Bảng mới `system_configs` (seed mặc định `config_key = "label_feedback"` trong `seed_system_metadata.py`). API: `GET /api/v1/system-metadata/label-feedback-policy` (`get_actor_context`) và `PUT /api/v1/system-metadata/label-feedback-policy` (`system_metadata:manage`). Response trả cả `config` hiện hành lẫn `available_unflagged_policies` & `available_readiness_policies`. | Giữ nguyên `system_column_metadata` cho cột chuẩn, mở rộng System Metadata tổng quát đúng hướng `ISS-058`. Khi `PUT` đổi policy, `system_configs.updated_at` thay đổi → `source_watermark` của các `INFERENCE` dataset tự đổi theo → poller tự động đánh giá lại mà không cần cờ `is_dirty`. |
| Unified `Dataset` & Guard (`C2`, `INV-011`) | Thêm cột `dataset_purpose` (`TRAINING \| INFERENCE`, default `TRAINING`), `training_readiness` (`READY \| PENDING_LABELS`, default `READY`), `source_metadata` (`JSON`) vào `datasets`. Khi `SUC-15` nhận `input_file_path`, tự động gọi `DatasetIngestionService.import_dataset(..., dataset_purpose=INFERENCE, training_readiness=PENDING_LABELS)` và gán `job.target_artifact_id = raw_artifact.artifact_id`. Chặn `409 Conflict` ở `execute_feature_engineering`, `map_schema` (trên `INFERENCE` chưa `READY`), và `TrainingOrchestrationService.prepare_and_dispatch` nếu `training_readiness != READY`. | Hợp nhất 100% file inference vào `Dataset ↔ DatasetArtifact`; không phá vỡ `Dataset(TRAINING)` cũ khi đem chạy backtest `DetectionJob`. |
| 4 nhóm dòng khi đồng bộ nhãn (`BR-IV-04`) | Materializer đọc `RAW` + `predictions.parquet` (job `COMPLETED` mới nhất của dataset) + `fraud_cases`: (1) `VERIFIED_CASE` (`RESOLVED_FRAUD=1`, `RESOLVED_LEGITIMATE=0`, ưu tiên cao nhất), (2) `OPEN_CASE` (`OPEN`/`IN_PROGRESS`/`PENDING_CUSTOMER` → **bắt buộc loại**), (3) `FLAGGED_UNSENT` (`is_flagged=1` nhưng chưa có `Case` → **bắt buộc loại, không gán `0`**), (4) `ALLOW` → áp `IUnflaggedLabelPolicy` đang cấu hình. | Chống nhiễm độc nhãn từ cảnh báo chưa được gửi sang Investigation (`FLAGGED_UNSENT`) và giải quyết Selection Bias + Verification Latency (`[CC-REF-01]`). |
| Theo dõi job append-only, Thay đổi nhãn & Reopen (`INV-011`) | Dùng bảng append-only **`label_feedback_jobs`** (cùng mẫu `training_runs` / `detection_jobs`, **không** dùng `dataset_feedback_state`, **không** lưu `attempt_count`) kèm partial unique index `uq_active_feedback_job_per_dataset (dataset_id) WHERE status IN ('PENDING', 'RUNNING')`. **Không thêm write hook trong `CaseService` hay `InferenceService.handle_job_completion`**: `LabelFeedbackPoller` tính trực tiếp `source_watermark = sha256(cases:(resolved_count, sum_resolved_version, open_count) | jobs:(completed_count) | policy:(updated_at))` từ các bảng sự thật và kiểm tra `debounce_seconds` so với `MAX(updated_at)`. Job đọc `RAW` tạo `DatasetArtifact(MAPPED)` bất biến mới tại `datasets/{dataset_id}/mapped/{planned_artifact_id}/mapped.parquet` (`planned_artifact_id` cố định từ lúc tạo job để retry ghi đè đúng key, 0 S3 orphan), ghi delta `{added, relabeled, revoked}`. Nếu `label_fingerprint` không đổi → kết thúc trạng thái `SKIPPED`. | Không ghi đè artifact cũ (`ModelVersion` cũ giữ nguyên lineage bất biến); tách biệt 100% HTTP `resolve`/`reopen` khỏi đồng bộ nặng; chống trùng job chạy song song ở cấp DB; đầy đủ lịch sử từng job sync dài. |
| Auto-Mapping không cần thao tác tay (`C1`) | Background sync tự giải mã `column_mapping`, `column_semantic_types`, `label_value_mapping`, `time_format` theo thứ tự: (1) lineage của `ModelVersion` từ `DetectionJob` mới nhất, (2) artifact `MAPPED` gần nhất trong cùng `Project` (vì cùng chung `Project.raw_schema`), (3) `resolve_canonical_column()` từ `SystemColumnMetadata`. Chạy `DataQualityValidationService.validate_duckdb()` (`SUC-04`) và lưu đầy đủ `C1` (`non_ml_columns`, `metadata_snapshot`, `column_mapping`). | Giảm 0 bước map tay cho `INFERENCE` dataset; bảo toàn 100% hợp đồng `C1` cho `SUC-05` và `SUC-08`. |
| API & RBAC (`INV-001..003`) | Nâng `dataset:update` của `data_scientist` từ `GrantScope.OWN` → `GrantScope.PROJECT` trong `seed_rbac.py`. Mở rộng `DatasetResponse` với `dataset_purpose`, `training_readiness`, `source_metadata`, `latest_feedback_job` (thay cho `feedback_state`). Bổ sung endpoint trên `/api/v1/datasets`: `GET /{dataset_id}/feedback-jobs` (`dataset:read`), `POST /{dataset_id}/feedback-sync` (`dataset:update` `PROJECT`, trả `409 Conflict` nếu đang có job `PENDING`/`RUNNING`), `POST /{dataset_id}/promote-readiness` (`dataset:update` `PROJECT`, cần `reason >= 10` ký tự, ghi `AuditLog`, chỉ cho phép khi `allow_manual_promote=True` & qua Hard ML Gates), `POST /combine` (`dataset:create` + `dataset:read` `PROJECT`, gộp ≥ 2 dataset `READY` có `MAPPED` artifact → tạo `Dataset(TRAINING, READY)` mới, dedup `event_id` ưu tiên dataset mới nhất / `INFERENCE` verified). `GET /api/v1/datasets` thêm filter `purpose`, `readiness`. | Giải quyết triệt để quyền thao tác của `data_scientist` trên `Dataset(INFERENCE)` do `fraud_analyst` tạo; đáp ứng cả học sâu (train trực tiếp trên `INFERENCE` dataset) lẫn học máy truyền thống (`Combine Datasets`). |
| Background Job, BullMQ Retry & Queue (`P-03`, `P-04`, `INV-007`, `INV-008`, `INV-016`) | Cổng `ILabelFeedbackMaterializer` ở `usfds-core`, adapter `DuckDBLabelFeedbackMaterializer` ở `usfds-infra` (bounded DuckDB, 0 pandas, 0 `duckdb` trong `usfds-core`). BullMQ thêm `JOB_LABEL_FEEDBACK_SYNC` và `JOB_DATASET_COMBINE` vào `QUEUE_DATA_PIPELINE` (đồng bộ 1:1 `bullmq_queue.py`, `job_queue/__init__.py`, `worker/main.py`, `worker/testing.py`). BullMQ sở hữu retry & backoff (`attempts=3`, `bullmq_queue.py:118-123`): lỗi tạm thời trong `handle_label_feedback_sync` giữ DB `status = RUNNING` (giữ khóa `uq_active_feedback_job_per_dataset`) và re-raise để BullMQ retry; lỗi deterministic trong `NON_RETRYABLE_ERRORS` bọc `UnrecoverableError`. Mở rộng `_TERMINAL_SYNC_JOB_NAMES` và `_sync_terminal_failed_job_to_db` cho `QUEUE_DATA_PIPELINE` (`worker/main.py:129-201,310`) để cập nhật `status = FAILED` & giải phóng khóa khi BullMQ hết retry hoặc stalled (`InlineJobQueue` mô phỏng tương đương cho `client_queue_mode`; chế độ `sync` Desktop đánh dấu `FAILED` trực tiếp). | Hoạt động đồng nhất cả Desktop (SQLite/`sync`) lẫn Client–Server (PostgreSQL/BullMQ/S3); không trùng lặp cơ chế đếm retry của BullMQ vào DB. |
| Config / Env (`P-01`) | Chỉ thêm biến hạ tầng triển khai: `USFDS_FEEDBACK_POLLER_ENABLED=true`, `USFDS_FEEDBACK_POLL_INTERVAL_SECONDS=15` (`usfds-server/config.py`, `deploy/.env.example`). Mọi tham số nghiệp vụ (`unflagged_policy`, `readiness_policy`, `maturity_days`, `min_verified_cases`, `min_resolution_ratio`, `debounce_seconds`, `allow_manual_promote`, Hard ML Gate minimums) nằm hoàn toàn trong `system_configs`. | Tách bạch tuyệt đối env hạ tầng khỏi metadata nghiệp vụ theo `P-01`. |

### Edge cases, concurrency & failure handling
- **Chống chạy song song (Concurrent active jobs):** Partial unique index `uq_active_feedback_job_per_dataset (dataset_id) WHERE status IN ('PENDING', 'RUNNING')` đảm bảo ở cả SQLite và PostgreSQL tại mọi thời điểm tối đa chỉ có 1 job đang chạy/chờ cho mỗi dataset. `create_active_job` bắt `IntegrityError` chuyển thành `ResourceConflictError` (`409` khi user bấm Sync Now trùng lúc job đang chạy; poller bỏ qua êm khi đã có active job).
- **Analyst cập nhật nhãn trong lúc job đang `RUNNING`:** `fraud_cases` tăng `version` và cập nhật `updated_at` → `current_watermark` tăng (`W1 -> W2`). Trong lúc Job #1 (`W1`) đang `RUNNING`, poller thấy đang có active job nên không chen ngang. Ngay khi Job #1 chốt (`COMPLETED`/`SKIPPED` với `source_watermark = W1`), chu kỳ poller kế tiếp phát hiện `W2 != W1`, kiểm tra đủ `debounce_seconds` rồi tạo Job #2 (`W2`) — không bao giờ mất cập nhật và không cần hook/revision phụ.
- **Chống vòng lặp lỗi vô hạn mà KHÔNG cần `attempt_count`:** Nếu job gần nhất của dataset kết thúc ở `status == FAILED` với `latest_job.source_watermark == current_watermark`, `LabelFeedbackPoller` **bỏ qua không tự động trigger lại** cho tới khi `current_watermark` thay đổi (có phán quyết/reopen mới, `DetectionJob` mới, hoặc Admin đổi policy) HOẶC user bấm thủ công **"Sync Now"** (`trigger_source = MANUAL`).
- **BullMQ retry & chống S3 orphan:** `planned_artifact_id` được sinh cố định khi tạo bản ghi `label_feedback_jobs`; các lần BullMQ retry khi worker OOM/mất mạng ở pha ghi file đều ghi đè đúng khóa `datasets/{dataset_id}/mapped/{planned_artifact_id}/mapped.parquet` (0 S3 orphan). Khi `COMPLETED`, cập nhật `result_artifact_id = planned_artifact_id`.
- **Maturity window hết hạn mà không có case mới:** Ngoài trường hợp `current_watermark != latest_job.source_watermark`, `LabelFeedbackPoller` kiểm tra thêm: nếu `latest_job.status IN ('COMPLETED', 'SKIPPED')`, `dataset.training_readiness == PENDING_LABELS`, và `latest_job.next_maturity_at is not None and latest_job.next_maturity_at <= now` thì tự tạo job đồng bộ mới để đưa nhóm `ALLOW` vừa trưởng thành vào nhãn `0`.
- **Lỗi đồng bộ không được làm hỏng `CaseService` hay `DetectionJob` (`INV-008`):** Không có bất kỳ write hook nào từ `CaseService` hoặc `InferenceService.handle_job_completion` sang module feedback; giao dịch OLTP điều tra và chấm điểm độc lập 100%.
- **Dataset `INFERENCE` chưa từng có `DetectionJob` hoàn tất hoặc `DetectionJob` chạy trên `Dataset(TRAINING)`:** Nếu chưa có job `COMPLETED` → giữ `PENDING_LABELS` với lý do rõ ràng. Nếu `DetectionJob` chạy trên `Dataset(TRAINING)` → không bao giờ hạ `training_readiness` của tập `TRAINING` xuống `PENDING_LABELS` và poller không tự động ghi đè tập `TRAINING`.
- **Tên dataset tự sinh tránh trùng `UQ(project_id, dataset_name)`:** Định dạng `inf_{slug}_{job_id[:8]}` (cắt gọn ≤ 100 ký tự); nếu hiếm gặp vẫn trùng thì nối hậu tố ngắn ngẫu nhiên.
- **Schema mismatch khi `Combine Datasets`:** `combine_mapped_artifacts` dùng `UNION ALL BY NAME` trên các artifact `MAPPED` của cùng `project_id` (chỉ nhận các cột nằm trong hợp của `retained_columns` với kiểu tương thích; ép về canonical core columns + optional columns chung/union `NULL`), khử trùng `event_id` theo thứ tự ưu tiên `(is_inference_verified DESC, dataset_priority DESC, artifact_created_at DESC)` để nhãn `VERIFIED_CASE` luôn thắng nhãn lịch sử (`BR-IV-04`).
- **Tương thích ngược unit test cũ của `InferenceService`:** Khi `InferenceService` được khởi tạo trong unit test không truyền `dataset_repo` / `artifact_repo`, nhánh `input_file_path` giữ nguyên hành vi fallback lưu `inferences/inputs/...`; khi có đủ `dataset_repo` + `artifact_repo` (server/worker/integration), luôn đăng ký thành `Dataset(INFERENCE)`.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/domain/entities/enums.py` | M1 | append-only (`DatasetPurpose`, `TrainingReadiness`, `FeedbackJobStatus`, `FeedbackTriggerSource`) |
| modify | `usfds-core/src/usfds_core/domain/entities/dataset.py` | M1 | thêm `dataset_purpose`, `training_readiness`, `source_metadata` |
| create | `usfds-core/src/usfds_core/domain/entities/feedback.py` | M1 | `SystemConfig`, `LabelFeedbackJob` (không `attempt_count`), `FeedbackPolicyConfig` |
| create | `usfds-core/src/usfds_core/repositories/base_feedback_repo.py` | M1 | `ISystemConfigRepository`, `ILabelFeedbackJobRepository` (`create_active_job`, `get_active_by_dataset`, `get_latest_by_dataset`, `list_by_dataset`, watermark/poller queries) |
| create | `usfds-core/src/usfds_core/services/feedback/__init__.py` | M1 | exports |
| create | `usfds-core/src/usfds_core/services/feedback/policies.py` | M1 | `IUnflaggedLabelPolicy`, `IReadinessGatePolicy`, built-in policies & registries (`P-02`) |
| create | `usfds-core/src/usfds_core/services/feedback/ports.py` | M1 | `ILabelFeedbackMaterializer`, DTOs (`MaterializedFeedbackResult`, `CombineMappedResult`, `FeedbackDatasetStats`) |
| create | `usfds-core/src/usfds_core/services/feedback/config_service.py` | M1 | `LabelFeedbackConfigService` (validate/load/save `system_configs` `label_feedback`) |
| create | `usfds-core/src/usfds_core/services/feedback/sync_service.py` | M1 | `LabelFeedbackSyncService` (tạo/chạy `LabelFeedbackJob`, 3-phase helpers, fingerprint `SKIPPED`, manual promote, combine datasets) |
| modify | `usfds-core/src/usfds_core/services/data_management/ingestion.py` | M1 | nhận optional `dataset_purpose`, `training_readiness`, `source_metadata`, `allow_lock_schema=True` |
| modify | `usfds-core/src/usfds_core/services/data_management/service.py` | M1 | guard `training_readiness == READY` ở `execute_feature_engineering` / `map_schema`; filter `purpose`/`readiness` ở `list_datasets` |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | guard `training_readiness == READY` (`409`) ở `prepare_and_dispatch` |
| modify | `usfds-core/src/usfds_core/services/inference/inference_service.py` | M1 | auto-register `Dataset(INFERENCE, PENDING_LABELS)` khi upload `input_file_path` (không cần dirty hook) |
| modify | `usfds-infra/src/usfds_infra/database/tables/dataset.py` | M1 | thêm 3 cột trên `DatasetModel` |
| create | `usfds-infra/src/usfds_infra/database/tables/feedback.py` | M1 | `SystemConfigModel`, `LabelFeedbackJobModel` (kèm `uq_active_feedback_job_per_dataset`, không `attempt_count`) |
| create | `usfds-infra/src/usfds_infra/database/repos/feedback.py` | M1 | `SqlSystemConfigRepository`, `SqlLabelFeedbackJobRepository` |
| modify | `usfds-infra/src/usfds_infra/database/repos/dataset.py` | M1 | map 3 cột mới + filter `purpose`/`readiness` |
| modify | `usfds-infra/src/usfds_infra/database/{models,repositories,__init__,seed_system_metadata,seed_rbac}.py` | M1 | append-only exports, seed `label_feedback` config, nâng `data_scientist` `dataset:update` → `PROJECT` |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_label_feedback_loop.py` | M1 | 1 Alembic head duy nhất, PG-compatible (`uq_active_feedback_job_per_dataset`) |
| create | `usfds-infra/src/usfds_infra/feedback/__init__.py` | M2 | exports |
| create | `usfds-infra/src/usfds_infra/feedback/duckdb_materializer.py` | M2 | `DuckDBLabelFeedbackMaterializer` (bounded DuckDB, 0 pandas, 4-group labeling + combine) |
| modify | `usfds-infra/src/usfds_infra/job_queue/{bullmq_queue,__init__}.py` | M2 | append-only `JOB_LABEL_FEEDBACK_SYNC`, `JOB_DATASET_COMBINE` |
| modify | `usfds-worker/src/usfds_worker/{handlers,main,testing}.py` | M2 | `handle_label_feedback_sync`, `handle_dataset_combine` trên `QUEUE_DATA_PIPELINE`; mở rộng `_TERMINAL_SYNC_JOB_NAMES`, `_sync_terminal_failed_job_to_db`, `worker.on("failed", ...)` cho `QUEUE_DATA_PIPELINE` & mô phỏng ở `InlineJobQueue` |
| create | `usfds-server/src/usfds_server/services/feedback_poller.py` | M3 | `LabelFeedbackPoller` (3-phase DB hygiene, tính `source_watermark` + `debounce_seconds` + `next_maturity_at`, `queue` `attempts=3` & `sync` mode) |
| create | `usfds-server/src/usfds_server/providers/feedback.py` | M3 | DI providers cho config service, sync service, materializer |
| modify | `usfds-server/src/usfds_server/{config,api,dependencies}.py` | M3 | append-only env vars, start/stop `LabelFeedbackPoller` trong lifespan, export repos/providers |
| modify | `usfds-server/src/usfds_server/providers/repos.py` | M3 | append-only repo getters (`get_system_config_repo`, `get_label_feedback_job_repo`) |
| modify | `usfds-server/src/usfds_server/routers/{system_metadata_router,dataset_router}.py` | M3 | policy GET/PUT, dataset `feedback-jobs` / `feedback-sync` / `promote-readiness` / `combine` |
| modify | `usfds-server/src/usfds_server/schemas/{system_metadata_api_schemas,dataset_api_schemas}.py` | M3 | Pydantic DTOs cho policy catalog/config, `LabelFeedbackJob`, promote, combine |
| modify | `deploy/.env.example` | M3 | append-only `USFDS_FEEDBACK_POLLER_ENABLED`, `USFDS_FEEDBACK_POLL_INTERVAL_SECONDS` |
| create | `usfds-web/src/hooks/useLabelFeedbackPolicy.ts` | M4 | React Query hook đọc/cập nhật chính sách phản hồi nhãn |
| modify | `usfds-web/src/hooks/index.ts` | M4 | append-only export `useLabelFeedbackPolicy` |
| create | `usfds-web/src/components/modules/data_management/LabelFeedbackPolicySection.tsx` | M4 | UI quản trị chính sách động theo `params_schema` từ registry |
| create | `usfds-web/src/components/modules/data_management/FeedbackReadinessBanner.tsx` | M4 | Banner trạng thái job phản hồi nhãn, breakdown 4 nhóm, lịch sử gần nhất, Sync Now & Promote |
| create | `usfds-web/src/components/modules/data_management/CombineDatasetsModal.tsx` | M4 | Modal gộp ≥ 2 `READY` datasets |
| modify | `usfds-web/src/types/{systemMetadata,dataset}.ts` | M4 | types mới (`LabelFeedbackJob`, policy config/catalog, combine) |
| modify | `usfds-web/src/api/{systemMetadataApi,datasetApi}.ts` | M4 | API methods cho policy, `feedback-jobs`, `feedback-sync`, promote, combine |
| modify | `usfds-web/src/hooks/{useDatasetList,useDatasetPipeline}.ts` | M4 | filter `purpose`/`readiness`, polling `refetchInterval` khi job `PENDING`/`RUNNING`, actions sync/promote/combine |
| modify | `usfds-web/src/components/modules/data_management/{SystemMetadataAdminTab,DatasetHubView,DataPipelineWorkspace,DatasetLineageExplorer}.tsx` | M4 | tích hợp UI policy, badges, filters, combine modal, readiness banner |
| modify | `usfds-web/src/components/modules/model/TrainingWizardView.tsx` | M4 | lọc chỉ cho chọn dataset `READY`, hiện badge nguồn |
| modify | `docs/arch/{01-context-and-runtime,02-data-and-lifecycle-flows,04-data-model-erd}.md`, `docs/arch/modules/{data-and-features,detection-and-rules,investigation-and-graph}.md`, `docs/features/detection/inference/suc-spec.md` | M5 | doc-sync theo `INV-015` + đồng bộ dòng 179 `inference/suc-spec.md` (đã được user duyệt sửa `docs/` kèm `[26-12-06]`) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (`docs_dashboard_architecture_review` chỉ sở hữu `DocsDashboardPage` / `docs_dashboard/**`; `custom_report_builder` chỉ sở hữu `custom_report*` / `insight_report*`) |
| C2 | Hot-spot files touched | `enums.py`, `models.py`, `repositories.py`, `database/__init__.py`, `seed_rbac.py`, `bullmq_queue.py`, `job_queue/__init__.py`, `api.py`, `dependencies.py`, `providers/repos.py`, `config.py`, `worker/main.py`, `deploy/.env.example`, `usfds-web/src/hooks/index.ts` (append-only) |
| C3 | Schema change | Yes: 1 Alembic revision mới thêm 3 cột vào `datasets` và tạo 2 bảng `system_configs`, `label_feedback_jobs` (kèm `uq_active_feedback_job_per_dataset`) |
| C4 | Public contract change | Yes (tương thích ngược / additive): mở rộng `DatasetResponse` (`latest_feedback_job` + metadata nguồn), thêm endpoint dưới `/api/v1/system-metadata/` và `/api/v1/datasets/`, thêm 2 job `QUEUE_DATA_PIPELINE`, nâng `data_scientist` `dataset:update` sang `PROJECT` → cập nhật `usfds-web` + các test RBAC liên quan trong cùng task |
| C5 | Shared UI shell change | No (không thêm route `App.tsx` hay mục `Sidebar.tsx`) |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Mọi endpoint mới đều bắt buộc `get_actor_context` hoặc `require_system_permission("system_metadata:manage")` (`INV-001`). Mọi endpoint `/datasets/{id}/{feedback-jobs,feedback-sync,promote-readiness}` và `/datasets/combine` kiểm tra `project_id` trước khi trả dữ liệu (anti-404-oracle, `INV-002`). `data_scientist` `dataset:update` nâng lên `PROJECT` (user đã phê duyệt) để thao tác trên `Dataset(INFERENCE)` của dự án; các quyền `archive`/`delete` vẫn giữ nguyên `OWN` (`INV-003`). |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Mọi đọc/ghi file đi qua `IFileStorage` (`open_local_path` / `upload_file`); upload inference vẫn tuân thủ staging presigned URL ở S3 mode, không đọc đường dẫn tùy ý từ client. |
| Principles (`P-01..P-04`) | Yes | **`P-01`:** Toàn bộ policy & ngưỡng phản hồi nhãn lưu trong `system_configs` chỉnh qua Admin UI; `USFDS_*` chỉ cho `poller_enabled` / `poll_interval_seconds`. **`P-02`:** `IUnflaggedLabelPolicy` và `IReadinessGatePolicy` là port + registry; thêm policy = thêm 1 class + 1 dòng đăng ký. **`P-03`:** Mọi thao tác DuckDB merge/relabel chạy trong background worker (`QUEUE_DATA_PIPELINE` / `asyncio.to_thread`), không chạy trong HTTP `resolve`/`reopen`. **`P-04`:** `ILabelFeedbackMaterializer` là port trong `usfds-core`; adapter `DuckDBLabelFeedbackMaterializer` nằm trong `usfds-infra` (0 import `duckdb` trong `usfds-core`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | 0 import `infra/sqlalchemy/fastapi` trong `usfds-core` (`INV-005`). 1 Alembic head duy nhất, render offline PostgreSQL SQL sạch, `schema_drift == []`, partial unique index `uq_active_feedback_job_per_dataset` dùng `sqlite_where`/`postgresql_where` (`INV-006`). `DuckDBLabelFeedbackMaterializer` dùng `create_utc_bounded_duckdb_connection()` và **0 `pandas`** (`INV-007`, `INV-016`, pass `test_architecture_guards.py`). |
| Queue / Archive / Concurrency (`INV-008,011`) | Yes | `JOB_LABEL_FEEDBACK_SYNC` và `JOB_DATASET_COMBINE` đồng bộ 1:1 ở `usfds-infra`, `usfds-worker/main.py`, `InlineJobQueue` (`test_worker_guards.py`). `LabelFeedbackPoller` và worker dùng 3-phase DB hygiene (`INV-008`), khóa đồng thời bằng `uq_active_feedback_job_per_dataset`, `planned_artifact_id` cố định cho retry an toàn, lỗi deterministic bọc `UnrecoverableError`, lỗi terminal đồng bộ qua `_sync_terminal_failed_job_to_db` (giải phóng lock). Mọi sync tạo `DatasetArtifact(MAPPED)` bất biến mới, không ghi đè hay hard-delete (`INV-011`). |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010`) | Yes | **`C1`:** Artifact `MAPPED` sinh từ feedback ghi đầy đủ `column_mapping`, `non_ml_columns`, `metadata_snapshot`, `column_semantic_types`; tra cột chỉ qua `resolve_canonical_column()` (`INV-010`). **`C2`:** Tuân thủ `output_paths = {"mapped": ...}` và `parent_artifact_id`. **`C4`:** Nhãn sinh ra chuẩn nhị phân `0/1`, dùng chung `label_normalization.py` cho `DATASET_FALLBACK`. **`INV-009`:** Tái nhập ở tầng `MAPPED`, luôn đi qua `SUC-05` Temporal Split trước khi fit cleanser/features (0 data leakage). |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `docs/arch/01-context-and-runtime.md` (jobs & poller), `02-data-and-lifecycle-flows.md` (closed-loop flow, `Dataset` readiness & `LabelFeedbackJob` state machines), `04-data-model-erd.md` (2 bảng mới `system_configs`, `label_feedback_jobs` — bắt buộc pass `test_every_orm_table_is_documented_in_arch_erd`), `modules/{data-and-features,detection-and-rules,investigation-and-graph}.md`, và dòng 179 `docs/features/detection/inference/suc-spec.md` trong M5 (đã được user duyệt). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_pluggable_feedback_policies_registry_and_evaluation` (`usfds-core/tests/test_label_feedback_policies.py`) | Built-in registries (`UNFLAGGED_POLICY_REGISTRY`, `READINESS_POLICY_REGISTRY`) + 1 custom policy đăng ký thêm | Evaluate cả 3 unflagged policies & 3 readiness policies (bao gồm Hard ML Gates: 0 fraud / thiếu lớp / dưới `min_labeled_rows`) và kiểm tra custom policy xuất hiện trong danh mục | Trả đúng quyết định `is_ready`, `failed_reasons`, và custom policy dùng được không cần sửa call site | ISS-070, P-01, P-02 |
| M1 | `test_inference_upload_auto_registers_inference_dataset_and_guards_fe_training` (`usfds-core/tests/test_label_feedback_sync.py`) | Project đã khóa `raw_schema` + 1 file inference không cột nhãn | Gọi `start_detection_job(input_file_path=...)`, sau đó thử gọi `execute_feature_engineering` và `TrainingOrchestrationService.prepare_and_dispatch` | Tự tạo `Dataset(purpose=INFERENCE, training_readiness=PENDING_LABELS)` + `RAW` artifact gắn vào `job.target_artifact_id`; FE và Training bị chặn `ResourceConflictError` khi chưa `READY`; `Dataset(TRAINING)` chạy backtest vẫn giữ `READY` | ISS-070, BR-PM-01, INV-011 |
| M1 | `test_label_feedback_migration_partial_index_and_rbac_project_scope` (`usfds-infra/tests/test_migrations.py`, `usfds-infra/tests/test_auth_repositories.py`) | DB ở revision trước migration | Chạy `init_db` + `seed_rbac` + `seed_system_metadata` + kiểm tra PostgreSQL offline SQL + thử chèn 2 dòng `label_feedback_jobs` cùng `dataset_id` ở `PENDING`/`RUNNING` vs nhiều dòng `COMPLETED`/`FAILED` | 1 head duy nhất, `schema_drift == []`, bảng cũ backfill `TRAINING`/`READY`, bảng `label_feedback_jobs` **không** có cột `attempt_count`, `uq_active_feedback_job_per_dataset` chặn 2 active job nhưng cho phép nhiều terminal job, `system_configs` có `label_feedback`, `data_scientist` có `dataset:update` `GrantScope.PROJECT`, pass ERD guard | ISS-070, INV-006, INV-003, INV-015 |
| M2 | `test_duckdb_materializer_handles_four_row_groups_reopen_and_fingerprint_dedup` (`usfds-infra/tests/test_duckdb_feedback_materializer.py`) | `Dataset(INFERENCE)` gồm dòng `ALLOW`, `FLAGGED_UNSENT`, `OPEN_CASE`, `RESOLVED_FRAUD`, `RESOLVED_LEGITIMATE` | (1) Sync lần 1 → kiểm tra `mapped.parquet` theo `planned_artifact_id`; (2) Sync lần 2 không đổi nhãn; (3) `Reopen` case fraud → resync; (4) `Re-resolve` thành legit → resync | (1) `FLAGGED_UNSENT` & `OPEN_CASE` bị loại, `VERIFIED` giữ `1/0`, `ALLOW` theo policy, `C1` snapshot đầy đủ, 0 pandas; (2) Fingerprint trùng kết thúc `SKIPPED`, không tạo artifact rác; (3) Case reopen bị loại ở bản `MAPPED` mới và artifact cũ giữ nguyên bất biến; (4) Nhãn mới đổi thành `0`, `relabeled == 1` | ISS-070, BR-IV-04, INV-007, INV-009, INV-011, INV-016 |
| M2 | `test_duckdb_combine_ready_datasets_dedups_by_event_id_preferring_verified` (`usfds-infra/tests/test_duckdb_feedback_materializer.py`) | 1 `Dataset(TRAINING, READY)` lịch sử + 1 `Dataset(INFERENCE, READY)` có `event_id` trùng nhưng đã đổi nhãn qua Investigation | Gọi `combine_datasets` qua `LabelFeedbackSyncService` & `handle_dataset_combine` | Tạo `Dataset(TRAINING, READY)` mới có `MAPPED` artifact qua `SUC-04`, tổng dòng đã khử trùng và `VERIFIED_CASE` thắng nhãn cũ | ISS-070, BR-IV-04, INV-007, INV-016 |
| M2 | `test_worker_guards_include_feedback_combine_and_terminal_failure_sync` (`usfds-worker/tests/test_worker_guards.py`) | Catalog job của `usfds-infra`, `usfds-worker/main.py`, `InlineJobQueue` + 1 `LabelFeedbackJob(RUNNING)` | Chạy guard 1:1 trên `QUEUE_DATA_PIPELINE`, chạy `handle_label_feedback_sync` (retry giữ cùng `planned_artifact_id`) & kích hoạt `_make_failed_listener` trên terminal vs non-terminal retry | Khớp 1:1; non-terminal retry giữ nguyên `RUNNING`; terminal failure cập nhật `LabelFeedbackJob.status = FAILED` & giải phóng `uq_active_feedback_job_per_dataset` cho job mới | ISS-070, INV-008 |
| M3 | `test_system_metadata_label_feedback_policy_api_rbac_and_watermark_change` (`usfds-server/tests/test_label_feedback_api.py`) | `system_admin` vs `data_scientist` vs unauthenticated + 1 `INFERENCE` dataset đã `COMPLETED` | Gọi `GET`/`PUT /api/v1/system-metadata/label-feedback-policy` với các role | Unauth `401`, DS `GET 200` / `PUT 403`, Admin `PUT 200` trả catalog động & làm `system_configs.updated_at` tăng khiến `source_watermark` đổi và poller tự tạo job sync mới; policy key sai trả `400` | ISS-070, P-01, P-02, INV-001, INV-003 |
| M3 | `test_feedback_poller_locks_handles_running_watermark_change_and_skips_repeat_failed` (`usfds-server/tests/test_label_feedback_api.py`) | Dataset `INFERENCE` có job `RUNNING` (`W1`) hoặc job gần nhất `FAILED` (`W1`) | (1) Đổi nhãn (`W2`) khi Job #1 (`W1`) đang `RUNNING` rồi cho Job #1 hoàn tất; (2) Job kết thúc `FAILED` tại `W2` và poller quét lại khi watermark chưa đổi; (3) Bấm `POST /feedback-sync` thủ công; (4) Bấm `POST /feedback-sync` khi đang có active job | (1) Poller chờ Job #1 xong mới sinh Job #2 cho `W2`; (2) Poller bỏ qua không lặp vô hạn khi `FAILED` cùng `W2`; (3) Manual `POST /feedback-sync` tạo job mới thành công; (4) Concurrent active job trả `409 Conflict` | ISS-070, INV-008 |
| M3 | `test_e2e_closed_loop_detection_investigate_poller_fe_train_and_combine` (`usfds-server/tests/test_label_feedback_api.py`) | Project có Model v1 `APPROVED` + `fraud_analyst` + `data_scientist` | Analyst upload file inference (`SUC-15`) → gửi Investigation → `Resolve` case → `LabelFeedbackPoller.poll_once()` (cả `sync` và `queue` mode) → `GET /datasets/{id}/feedback-jobs` → DS chạy `SUC-05` FE & `SUC-08` Train trên `Dataset(INFERENCE)` (+ `combine`, `promote-readiness`, cross-project `404`) | Hoàn tất trọn vòng lặp: `INFERENCE` dataset tự chuyển `READY`, lịch sử job trả về đầy đủ, DS (không phải owner) chạy được FE/Train (`PROJECT` scope), `Reopen` → poller tự resync ra artifact `MAPPED` mới, cross-project trả `404` | ISS-070, INV-002, INV-003, INV-008, INV-009 |
| M4 | `test_admin_label_feedback_policy_tab_renders_dynamic_options_and_saves` (`usfds-web/src/components/modules/data_management/SystemMetadata.test.tsx`) | Mock `GET/PUT /v1/system-metadata/label-feedback-policy` | Render `SystemMetadataAdminTab`, đổi policy & tham số, bấm Lưu | Dropdown hiển thị đúng options từ API, đổi policy cập nhật form tham số động, gọi `PUT` thành công | ISS-070, P-01, P-02 |
| M4 | `test_dataset_hub_and_workspace_feedback_badges_sync_promote_combine` (`usfds-web/src/components/modules/data_management/DatasetHubView.test.tsx`) | Mock danh sách có `TRAINING (READY)` và `INFERENCE (PENDING_LABELS / READY)` + `feedback-jobs` | Lọc tab `Inference` / `Chờ nhãn`, mở workspace xem `FeedbackReadinessBanner`, bấm Sync/Promote, và chọn 2 dataset `READY` bấm Combine | Badge & trạng thái khóa FE đúng, gọi đúng endpoint và cập nhật UI; `TrainingWizardView` chỉ cho chọn dataset `READY` | ISS-070, SUC-00, SUC-08 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
The agent ticks items as it works. This is the task's only to-do list (`TODO.md` is no longer used for new work).

- [x] **M1 — Core domain, pluggable policies, schema migration & RBAC** (`usfds-core`, `usfds-infra`): Hợp nhất `Dataset(TRAINING|INFERENCE)`, hệ thống policy pluggable + `system_configs` + `label_feedback_jobs` (không `attempt_count`, kèm `uq_active_feedback_job_per_dataset`), Alembic migration, nâng `dataset:update` → `PROJECT`.
  - [x] [tests] Viết trước các acceptance tests M1 (`test_label_feedback_policies.py`, `test_label_feedback_sync.py`, cập nhật `test_migrations.py` & `test_auth_repositories.py`); xác nhận fail đúng lý do
  - [x] [core] Thêm enums, mở rộng `Dataset`, tạo `entities/feedback.py`, `repositories/base_feedback_repo.py`, `services/feedback/{policies,ports,config_service,sync_service}.py`
  - [x] [core] Cập nhật `ingestion.py`, `data_management/service.py`, `training_service.py`, `inference_service.py` (guard readiness, auto-register inference dataset; không sửa `case_service.py`)
  - [x] [infra] Cập nhật `tables/dataset.py`, thêm `tables/feedback.py` (`SystemConfigModel`, `LabelFeedbackJobModel`), `repos/feedback.py`, cập nhật `repos/dataset.py`, `seed_system_metadata.py`, `seed_rbac.py`, cập nhật `04-data-model-erd.md` cho ERD guard, tạo 1 Alembic revision mới
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M2 — Bounded DuckDB materializer & BullMQ worker handlers** (`usfds-infra`, `usfds-worker`): Xử lý gán nhãn 4 nhóm, `planned_artifact_id` idempotent overwrite, `SKIPPED` fingerprint dedup, `Combine Datasets`, worker queue `QUEUE_DATA_PIPELINE`, và đồng bộ lỗi terminal BullMQ.
  - [x] [tests] Viết trước acceptance tests M2 (`test_duckdb_feedback_materializer.py`, cập nhật `test_worker_guards.py`)
  - [x] [infra] Cài `DuckDBLabelFeedbackMaterializer` (0 pandas, bounded DuckDB, `C1` + `SUC-04` validation) và thêm `JOB_LABEL_FEEDBACK_SYNC`, `JOB_DATASET_COMBINE` vào `bullmq_queue.py` & `job_queue/__init__.py`
  - [x] [worker] Thêm `handle_label_feedback_sync`, `handle_dataset_combine` vào `handlers.py`, `main.py`, `testing.py`; mở rộng `_TERMINAL_SYNC_JOB_NAMES` & `worker.on("failed", ...)` cho `QUEUE_DATA_PIPELINE`
  - [x] [verify] `./scripts/test.sh core infra worker`
- [x] **M3 — Server API, Background Poller & E2E closed-loop tests** (`usfds-server`): API cấu hình policy, `feedback-jobs`/đồng bộ/promote/combine, `LabelFeedbackPoller` 3-phase DB hygiene dựa trên `source_watermark`.
  - [x] [tests] Viết trước acceptance tests M3 (`test_label_feedback_api.py`, cập nhật assertion `dataset:update` trong `test_auth_and_rbac_api.py`)
  - [x] [server] Thêm `providers/feedback.py`, `services/feedback_poller.py`, wiring trong `api.py`, `config.py`, `dependencies.py`, `providers/repos.py`, `deploy/.env.example` (+ `on_before_dispatch` commit hook ở `providers/{detection,training}.py` & `dispatchers.py` để tránh pre-commit queue race)
  - [x] [server] Mở rộng `system_metadata_router.py`, `dataset_router.py` và các Pydantic schemas
  - [x] [verify] `./scripts/test.sh worker server`
- [x] **M4 — Web UI (System Metadata Policy, Dataset Hub/Workspace, Combine, Training Wizard)** (`usfds-web`): Giao diện quản trị policy động, lịch sử & trạng thái job phản hồi nhãn, nút Sync/Promote/Combine, lọc dataset `READY` ở Training.
  - [x] [tests] Viết trước vitest + MSW tests M4 (`SystemMetadata.test.tsx`, `DatasetHubView.test.tsx`, cập nhật `featureVisibilityModules.test.tsx`, + Blob.stream polyfill trong `src/test/setup.ts`)
  - [x] [web] Cập nhật types, API clients, hooks (`useLabelFeedbackPolicy`, `hooks/index.ts`, `useDatasetList`)
  - [x] [web] Thêm `LabelFeedbackPolicySection`, `FeedbackReadinessBanner`, `CombineDatasetsModal`; cập nhật `SystemMetadataAdminTab`, `DatasetHubView`, `DataPipelineWorkspace`, `DatasetLineageExplorer`, `TrainingWizardView`
  - [x] [verify] `./scripts/test.sh web` và `npm --prefix usfds-web run build && npm --prefix usfds-web run lint`
- [x] **M5 — Architecture doc-sync, full suite & adversarial review** (`docs/arch`, `docs/features`, all packages): Đồng bộ tài liệu kiến trúc (`INV-015`) & `inference/suc-spec.md:179`, chạy toàn bộ test suite và chạy `usfds-review`.
  - [x] [docs] Hoàn thiện `docs/arch/{01-context-and-runtime,02-data-and-lifecycle-flows,04-data-model-erd}.md`, `docs/arch/modules/{data-and-features,detection-and-rules,investigation-and-graph}.md`, và `docs/features/detection/inference/suc-spec.md:179` (kèm `[26-12-06]`)
  - [x] [verify] `./scripts/test.sh` (toàn bộ 5 packages + `cli` + `web` + `build` + `lint` + `test_architecture_guards.py` + `test_migrations.py` + `test_route_security_guard.py` + `test_worker_guards.py`)
  - [x] [review] Chạy `usfds-review` độc lập trên toàn bộ diff, xử lý mọi `BLOCKER` (4 blockers đã vá & re-verify), điền §7 Review Hotspots

Checkpoint log (the agent appends one line per finished milestone):
- [26-12-06] M1 done: `./scripts/test.sh core infra` passed (`core`: 296 passed / 15 skipped; `infra`: 78 passed; Alembic revision `7d903ab3c2fb` verified).
- [26-12-06] M2 done: `./scripts/test.sh core infra worker` passed (`core`: 296 passed / 15 skipped; `infra`: 80 passed; `worker`: 17 passed).
- [26-12-06] M3 done: `./scripts/test.sh worker server` passed (`worker`: 17 passed; `server`: 99 passed, including closed-loop E2E `[sync,queue]`, queue commit race fix, and `InlineJobQueue` retry dedup).
- [26-12-06] M4 done: `./scripts/test.sh web` passed (38 files / 138 tests), `tsc -b && vite build` passed, `oxlint` passed (0 errors).
- [26-12-06] M5 done: Docs synced (`[26-12-06]`), all 6 test suites verified (`core`: 296/15, `infra`: 80, `worker`: 17, `cli`: 5, `server`: 100, `web`: 38 files/138 tests + `vite build` + `oxlint` 0 errors); `usfds-review` returned **`PASS WITH NOTES`** after fixing 3+1 BLOCKERs.

## 7. Review hotspots (filled in after implementation)
1. `usfds-infra/src/usfds_infra/database/migrations/versions/7d903ab3c2fb_add_label_feedback_loop.py:21-140` & `usfds-infra/src/usfds_infra/database/seed_rbac.py:138-145` (M1): Backfill `TRAINING`/`READY`, partial unique index `uq_active_feedback_job_per_dataset` (`WHERE status IN ('PENDING', 'RUNNING')` trên PG & SQLite), và nâng `data_scientist` `dataset:update` lên `GrantScope.PROJECT` để FE/Train chạy trên `Dataset(INFERENCE)`. Được kiểm chứng bởi `test_migrations.py` và `test_auth_repositories.py`.
2. `usfds-server/src/usfds_server/routers/dataset_router.py:331-382,478-595` (M3/M5): Kiểm soát `dataset:read` scope + per-source `owner_id` và `src_ds.project_id` (`404` anti-oracle cả missing UUID lẫn cross-project) trên `/combine`, `/feedback-sync`, `/promote-readiness`; dọn lock `FAILED` + HTTP `503` khi `enqueue` lỗi. **[RISK từ `usfds-review`]:** `/combine` (`queue`) và `/feedback-sync` (`sync`) vẫn giữ `Depends(get_db)` qua lời gọi `enqueue_and_wait` / DuckDB thay vì 3-phase `session_scope`. Bao phủ bởi `test_label_feedback_api.py`.
3. `usfds-infra/src/usfds_infra/feedback/duckdb_materializer.py:84-146,281,298-303,475-479,634-650` (M2): Stream gán nhãn 4 nhóm (`0 pandas`) + hợp nhất `combine_mapped_artifacts`. **[RISK từ `usfds-review`]:** (a) `_fallback_label_parse_sql` viết riêng thay vì tái sử dụng `build_label_parse_sql`, dùng `TRY_CAST(... AS BIGINT)` với custom mapping và chuyển nhãn lỗi trong `dataset_fallback_only` thành `NULL` (`ALLOW_UNMATURED`) thay vì báo lỗi (`INV-010`/`C4`); (b) `_ts_parse_sql` chưa hỗ trợ `EPOCH_*`/`ISO8601`/custom `strftime` và ghi `timestamp` dạng `TIMESTAMP` thay vì `VARCHAR '%Y-%m-%d %H:%M:%S'`; (c) `combine_mapped_artifacts` xếp tie bằng `__src_idx DESC` thay vì `artifact_created_at DESC`. Bao phủ bởi `test_duckdb_feedback_materializer.py`.
4. `usfds-core/src/usfds_core/services/feedback/sync_service.py:548-606,723-734`, `usfds-infra/src/usfds_infra/database/repos/feedback.py:312-332`, & `usfds-server/src/usfds_server/services/feedback_poller.py:185-235` (M2/M3): 3-phase DB hygiene, `source_watermark`, debounce, skip terminal `FAILED` cùng watermark, `planned_artifact_id` idempotent khi BullMQ retry. **[RISK từ `usfds-review`]:** `compute_dataset_watermarks` tổng hợp `CaseModel` theo `project_id` nên cập nhật case ở dataset khác có thể kích hoạt poll sang dataset đã `MANUAL_PROMOTE` và `_finalize_job` cập nhật `training_readiness` ngay cả khi job kết thúc `SKIPPED` (`next_maturity_at=None` khi promote). Bao phủ bởi `test_label_feedback_sync.py` và `test_label_feedback_api.py`.
5. `usfds-infra/src/usfds_infra/job_queue/dispatchers.py:20-56` & `usfds-server/src/usfds_server/providers/{detection.py:49-53,training.py:90-95}` (M3): Hook `on_before_dispatch` (`sess.commit`) tránh race condition worker đọc DB trước khi FastAPI `get_db()` commit trong chế độ `queue`. Bao phủ bởi `test_label_feedback_api.py` (`[queue]`) và `test_insight_report_api.py`.
6. `usfds-web/src/components/modules/data_management/LabelFeedbackPolicySection.tsx:150-240` (M4): Form cấu hình chính sách động theo `params_schema` (hỗ trợ cả `integer`/`number` lẫn `int`/`float`, kiểm tra số trống ở client trước `PUT`). Bao phủ bởi `SystemMetadata.test.tsx`.


## 8. Open questions
- **Đã chốt (user xác nhận):**
  1. **Phạm vi gộp dữ liệu (`Combine Datasets`):** Đã chốt **gộp chung** vào task này.
  2. **Sửa đổi tài liệu `docs/`:** Đã duyệt cập nhật `docs/arch/*` (`INV-015`) và dòng `179` của `docs/features/detection/inference/suc-spec.md` kèm `[26-12-06]`.
  3. **Nhánh làm việc:** Triển khai trên git worktree/branch `task/label_feedback_loop`.
- **Chờ xác nhận cuối cùng để bắt đầu M1:** Xác nhận bản plan đã cập nhật với bảng `label_feedback_jobs` (append-only, không `attempt_count`, không write hook ở `CaseService`) trước khi tạo worktree `task/label_feedback_loop` và bắt đầu code.

## 9. Manual E2E verification (post-merge)
- [ ] Chạy Client–Server (`docker-compose`: PostgreSQL + BullMQ + RustFS S3 + `usfds-worker`): Admin mở `/admin` → tab Siêu dữ liệu hệ thống → đổi policy phản hồi nhãn (`assume_legit_after_maturity` / `maturity_days = 0`, `threshold_ratio = 0.8`) → Lưu.
- [ ] Đăng nhập `fraud_analyst`: chạy `DetectionJob` bằng cách upload file CSV không có cột nhãn → xác nhận xuất hiện `Dataset(INFERENCE, PENDING_LABELS)` trong Data Management → gửi 5 giao dịch gắn cờ sang Investigation → đóng 4/5 cases (gồm cả Fraud & Legitimate) → chờ `LabelFeedbackPoller` đẩy `JOB_LABEL_FEEDBACK_SYNC` sang `usfds-worker` (`label_feedback_jobs` chuyển `PENDING` → `RUNNING` → `COMPLETED`) → xác nhận dataset tự chuyển `READY` và sinh artifact `MAPPED` mới trên Lineage DAG.
- [ ] Mở lại (`Reopen`) 1 case đã đóng và đổi phán quyết ngược lại → chờ poller tự phát hiện thay đổi `source_watermark` và chạy job mới → xác nhận sinh artifact `MAPPED` thứ 2 bất biến (artifact cũ không bị ghi đè) với delta `relabeled = 1`.
- [ ] Đăng nhập `data_scientist`: chạy trực tiếp `SUC-05` Feature Engineering + `SUC-08` Training trên `Dataset(INFERENCE)` đã `READY` (kiểm chứng quyền `dataset:update` `PROJECT`) và thử gộp (`Combine`) với tập `TRAINING` gốc để huấn luyện mô hình mới.
