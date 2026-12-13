# Plan: Cô lập Compute khỏi OLTP & Chuẩn hóa 3-Phase DB Hygiene cho Worker (`ISS-076`)

> **Task ID:** `worker_compute_oltp_isolation` · **Issues:** ISS-076 (tách từ ISS-056) · **Spec:** `docs/arch/01-context-and-runtime.md`, `docs/arch/02-data-and-lifecycle-flows.md`, `docs/arch/03-system-invariants.md`, `.plan/remote_compute_multi_workload.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Done (26-12-13)

## 1. Context (facts)
- `usfds-worker/src/usfds_worker/main.py:76-99` đăng ký 13 BullMQ jobs trên 4 queues (`usfds-training`, `usfds-batch-inference`, `usfds-data-pipeline`, `usfds-analytics`) và `main.py:173-249` (`_sync_terminal_failed_job_to_db`) đồng bộ trạng thái `FAILED` cho 4 async jobs (`training_run`, `batch_inference`, `source_ingestion`, `label_feedback_sync`).
- Trong `usfds-worker/src/usfds_worker/handlers.py`, **8/13 handler** đang giữ 1 OLTP session (`with ctx.session_factory()`) mở xuyên suốt lúc chạy compute nặng / đọc S3 / truy vấn OLAP: `handle_training_run` (`handlers.py:172-215`), `handle_batch_inference` (`handlers.py:218-274`), `handle_dataset_ingestion` (`handlers.py:346-377`), `handle_schema_mapping` (`handlers.py:401-418`), `handle_feature_engineering` (`handlers.py:421-438`), `handle_plugin_dry_run` (`handlers.py:441-482`), `handle_rule_backtest` (`handlers.py:485-532`), và `handle_insight_report` (`handlers.py:545-579`). Mới chỉ có 5/13 handler áp dụng multi-phase DB hygiene (`handle_source_ingestion:380-398`, `handle_graph_sync:582-668`, `handle_olap_sync:671-827`, `handle_label_feedback_sync:848-898`, `handle_dataset_combine:901-927`).
- **4/9 compute services** vẫn trộn lẫn trực tiếp OLTP repositories (`repo.get` / `repo.save`) với compute nặng và tự sinh `uuid4()` giữa chừng (chặn khả năng cấp trước output key/presigned URL cho external worker):
  - `DatasetIngestionService.import_dataset` (`usfds-core/src/usfds_core/services/data_management/ingestion.py:66-344`)
  - `DataMappingService.map_dataset` (`usfds-core/src/usfds_core/services/data_management/mapping.py:147-459`)
  - `DataManagementService.execute_feature_engineering` (`usfds-core/src/usfds_core/services/data_management/service.py:313-459` — trong khi `FeatureEngineeringExecutionService` tại `usfds-core/src/usfds_core/services/preprocessing/feature_engineering_service.py:33-90` đã không phụ thuộc repo nhưng trả `DatasetArtifact` trực tiếp)
  - `ModelPluginRegistrationService.register_from_directory` (`usfds-core/src/usfds_core/services/training/plugins/register.py:170-219`)
- `InferenceService.handle_job_completion` (`usfds-core/src/usfds_core/services/inference/inference_service.py:481-490`) chạy `ProjectWarehouse.write_job_facts` (`usfds-core/src/usfds_core/services/warehouse/project_warehouse.py:130-153`, đọc `predictions.parquet` từ S3 bằng DuckDB rồi ghi `warehouse/.../job_{id}.parquet`) **ngay bên trong transaction OLTP** sau `detection_job_repo.save(job)`, dù `BatchInferenceExecutor.run` (`usfds-core/src/usfds_core/services/inference/executor.py:835-842`) đã tạo sẵn file local `workspace.output_predictions_path`.
- `execute_ingestion_run` (`usfds-infra/src/usfds_infra/ingestion/runner.py:183-214`) chạy `DatasetIngestionService.import_dataset()` bên trong OLTP session ở Phase 3 nhánh `PULL` (`complete_pull_run`) và toàn bộ nhánh `PUSH_API` (`process_push_run`).
- `InsightReportService._open_engine` (`usfds-core/src/usfds_core/services/insight_report/service.py:216-257`) thực tế đã gom xong toàn bộ dữ liệu OLTP trước khi mở session DuckDB/ClickHouse (`SqlInsightEngine` không chạm OLTP), nhưng `handle_insight_report` (`handlers.py:560-575`) vẫn bọc chung trong 1 OLTP session.
- Các nơi chạy subprocess cho code người dùng (`usfds-core/src/usfds_core/services/training/plugins/validator.py:318,406`, `usfds-core/src/usfds_core/services/training/models/script_trainer.py:182`, `usfds-core/src/usfds_core/services/features/script_runner.py:188`) gọi `subprocess.run()` mà không truyền `env=...`, khiến code người dùng kế thừa toàn bộ `os.environ` của worker (gồm `USFDS_DB_URL`, `USFDS_S3_SECRET_KEY`, `USFDS_CREDENTIALS_ENCRYPTION_KEY`, `USFDS_JWT_SECRET`).
- Tier-1 guard `INV-005` (`usfds-core/tests/test_architecture_guards.py:83-96`) mới kiểm tra 2 executor (`training/executor.py`, `inference/executor.py`); `usfds-worker/src/usfds_worker/handlers.py:12,157-166` vẫn `import pandas` chỉ để phục vụ `handle_rule_backtest` (nằm trong `PANDAS_IMPORT_ALLOWLIST` tại `test_architecture_guards.py:224`).

## 2. Goal, scope verdict & non-goals
- **Goal:** Tách toàn bộ 9 compute job sang Pure DB-free Compute Executors (`Input DTO + IFileStorage -> Result DTO`, cấp trước output ID/path, 0 OLTP) để dùng chung cho cả internal worker (`usfds-worker`) lẫn external worker (Modal/K8s ở Giai đoạn 2); áp dụng strict 3-phase DB hygiene (`INV-008`) cho toàn bộ 13/13 handler trong `usfds-worker` (gồm cả 4 job nội bộ `source_ingestion`, `graph_sync`, `olap_sync`, `insight_report`); bỏ `pandas` khỏi `handlers.py`; sanitize `env` cho mọi subprocess chạy user code; và khóa bằng Tier-1 automated guards (`INV-005`, `INV-008`, `INV-016`).
- **Scope:** OK (đã tách gọn phần nền tảng Compute–OLTP Isolation thành `ISS-076`, giữ phần remote offload / API compute ở `ISS-056`).
- **Non-goals / omitted:**
  - Không tổng quát hóa `IRemoteComputeProvider` / Modal / K8s offload hay thêm UI chọn compute target (giữ nguyên ở `ISS-056` / `.plan/remote_compute_multi_workload.md` cho Giai đoạn 2).
  - Không cấm OLTP ở internal worker (`usfds-worker`) cho 9 compute job: theo Mô hình A đã chốt, internal worker thuộc vùng tin cậy nội bộ nên được mở short OLTP session ở Phase 1 & Phase 3, **không** thêm `QueueResultPoller` trên server, **không** đổi 4 BullMQ queues hay `deploy/docker-compose.yml`.
  - Không thêm streaming cho `PresignedUrlStorage` (để sang Giai đoạn 2 `ISS-056`).
  - Không đổi DB schema (không tạo Alembic migration), không đổi public REST API contract, không sửa `usfds-web`.
  - Không migrate `pandas` legacy bên trong `FeatureEngineeringExecutionService`, `RuleExecutor`, `BatchInferenceExecutor` (thuộc `ISS-055`).
- **Assumptions:**
  - Thống nhất khái niệm: **Internal worker** = `usfds-worker` (triển khai nội bộ, nghe BullMQ, được mở short OLTP session ở Phase 1 & Phase 3); **External worker** = remote compute dịch vụ ngoài như Modal/K8s (chỉ chạy Phase 2 Pure Compute Executor với `PresignedUrlStorage`, 0 OLTP).
  - 4 job nội bộ (`source_ingestion`, `graph_sync`, `olap_sync`, `insight_report`) không bao giờ đưa ra external worker vì Phase 2 cần kết nối tài nguyên/credential mạng nội bộ (DB/S3 ngân hàng, Apache AGE, ClickHouse).

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

```mermaid
flowchart LR
    subgraph C9["9 Compute Jobs -> Pure Phase-2 Executors (Internal + External)"]
        J1["training_run -> TrainingRunExecutor"]
        J2["batch_inference -> BatchInferenceExecutor (+ ProjectWarehouse)"]
        J3["rule_backtest -> RuleExecutor.backtest_from_storage"]
        J4["dataset_ingestion -> DataIngestionExecutor"]
        J5["schema_mapping -> SchemaMappingExecutor"]
        J6["feature_engineering -> FeatureEngineeringExecutor"]
        J7["plugin_dry_run -> PluginDryRunExecutor"]
        J8["label_feedback_sync & dataset_combine -> DuckDBLabelFeedbackMaterializer"]
    end

    subgraph I4["4 Internal Jobs -> Internal Worker Only (3-Phase INV-008)"]
        I1["source_ingestion (PullExecutor + DataIngestionExecutor)"]
        I2["graph_sync (GraphSyncService + IGraphEngineProvider)"]
        I3["olap_sync (OlapSyncService + IAnalyticEngineProvider)"]
        I4_node["insight_report (2-Phase: OLTP Snapshot -> OLAP Engine)"]
    end
```

```mermaid
sequenceDiagram
    participant CP as "Internal Worker Handler (hoặc Server ở Giai đoạn 2)"
    participant DB as "OLTP DB (Short Session)"
    participant EX as "Phase 2: Pure Executor (Internal / External)"
    participant ST as "IFileStorage / PresignedUrlStorage"

    CP->>DB: "Phase 1: Validate, mark RUNNING, cấp trước planned_id & output_paths"
    DB-->>CP: "Trả Input DTO (đóng OLTP session)"
    CP->>EX: "Phase 2: Chạy Compute / DuckDB / ML / Warehouse (0 OLTP)"
    EX->>ST: "Đọc input & ghi output trực tiếp theo planned paths"
    EX-->>CP: "Trả Result DTO (không xóa staged upload)"
    CP->>DB: "Phase 3: Mở short session, kiểm tra race/schema lock, commit & dọn staging"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Pure Compute Executor Contract (9 jobs) | Chuẩn hóa đủ 9 Pure Executor trong `usfds-core` (`TrainingRunExecutor`, `BatchInferenceExecutor`, `RuleExecutor.backtest_from_storage`, `DataIngestionExecutor`, `SchemaMappingExecutor`, `FeatureEngineeringExecutor`, `PluginDryRunExecutor`) + `DuckDBLabelFeedbackMaterializer` (2 jobs) ở `usfds-infra`. Đầu vào là serializable Input DTO chứa sẵn `planned_*_id` & `output_paths`; đầu ra là serializable Result DTO; chỉ tương tác `IFileStorage`, **0 repo/session**, không tự xóa staged upload. | Tương thích trực tiếp với `PresignedUrlStorage` cho external worker ở Giai đoạn 2 (`ISS-056`), đồng thời cắt đứt mọi giữ OLTP session trong Phase 2 ở internal worker. |
| `BatchInference` & `ProjectWarehouse` (`C5`) | Bổ sung các trường optional tương thích ngược vào `BatchInferencePayload` (`job_name`, `job_created_at`, `label_value_mapping`, `warehouse_fact_path`) và `BatchInferenceResult` (`warehouse_facts_written: bool = False`). Bổ sung `ProjectWarehouse.write_job_facts_from_local_path(...)` để `BatchInferenceExecutor` ghi thẳng `warehouse/{project_id}/fact_transactions/job_{job_id}.parquet` từ `workspace.output_predictions_path` ở cuối Phase 2 (bọc `try/except` non-blocking). `InferenceService.handle_job_completion` bỏ qua `write_job_facts` trong OLTP transaction nếu `result.warehouse_facts_written` đã `True` (và trong `handle_batch_inference`, fallback chỉ chạy post-commit ngoài session nếu `False`). | Tránh tải `predictions.parquet` 2 lần từ S3, bỏ DuckDB compute khỏi OLTP transaction của Phase 3, sẵn sàng để external worker ghi fact qua presigned PUT URL. |
| `DatasetIngestion` & `SourceIngestion` 3-Phase | Tách `DatasetIngestionService` thành `prepare_import` → `DataIngestionExecutor.execute` → `finalize_import` (giữ `import_dataset` là wrapper 3-phase cho các caller cũ). Thêm `get_by_id_for_update()` vào `IProjectRepository` / `SqliteProjectRepository` (`with_for_update()` trên PostgreSQL, `get()` trên SQLite theo `INV-006`) / `InMemoryProjectRepository`. Tái sử dụng đúng 3 pha này trong `execute_ingestion_run` (`usfds-infra/src/usfds_infra/ingestion/runner.py`) cho cả `PULL` Phase 3 và `PUSH_API`. | Giúp cả `dataset_ingestion` lẫn `source_ingestion` đạt **100% 3-phase DB hygiene** (`INV-008`), không mở OLTP session trong lúc DuckDB profile/filter file. |
| `SchemaMapping`, `FeatureEngineering`, `PluginDryRun`, `RuleBacktest` | - `DataMappingService`: `prepare_mapping` → `SchemaMappingExecutor.execute` → `finalize_mapping` (giữ `map_dataset` wrapper).<br>- `DataManagementService`: `prepare_feature_engineering` (resolve DAG `FeatureSet`/`Feature` & `planned_artifact_id`) → `FeatureEngineeringExecutor.execute` (`preprocessing/executor.py`, không `import pandas`, ủy quyền `FeatureEngineeringExecutionService` để giữ nguyên pickle path) → `finalize_feature_engineering` (lưu artifact + bảng link; giữ `execute_feature_engineering` wrapper).<br>- `ModelPluginRegistrationService` & `TrainingOrchestrationService`: `prepare_plugin_registration` → `PluginDryRunExecutor.execute` (`training/plugins/executor.py`, đóng gói & upload `models/{planned_model_id}/plugin_source.zip`, không xóa staging) → `finalize_plugin_registration` (lưu `Model` + `cleanup_staged_upload`; giữ `register_plugged_model` wrapper).<br>- `RuleExecutor`: thêm `RuleBacktestPayload` + `RuleExecutor.backtest_from_storage(payload, file_storage)` trong `rule_engine/executor.py`; `handle_rule_backtest` đọc path trong Phase 1, đóng session, chạy Phase 2 → gỡ `import pandas` khỏi `handlers.py`. | Gom toàn bộ logic đọc/ghi DB vào Phase 1/3, giữ nguyên hành vi API/tests hiện hữu qua các wrapper tương thích ngược. |
| `InsightReport` 2-Phase | Thêm `InsightReportService.prepare_query_context(...)` / `execute_prepared_report(...)` và `prepare_sar_context(...)` / `build_sar_from_context(...)` (cho `export` SAR). `handle_insight_report` lấy toàn bộ snapshot OLTP trong Phase 1, đóng session, rồi mới chạy DuckDB/ClickHouse + `ComplianceReportBuilder` ở Phase 2. | `SqlInsightEngine` vốn không dùng OLTP repo; tách 2 pha giúp `insight_report` không giữ OLTP connection suốt lúc query OLAP. |
| Subprocess Env Sanitization (`INV-004`) | Tạo `build_sanitized_subprocess_env()` trong `usfds-core/src/usfds_core/services/sandbox_env.py`: dùng cơ chế allowlist các biến runtime an toàn (`PATH`, `PYTHONPATH`, `VIRTUAL_ENV`, `CONDA_PREFIX`, `HOME`, `TMPDIR`, `TEMP`, `TMP`, `LANG`, `LC_*`, `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `SYSTEMROOT`, `COMSPEC`, `PATHEXT`), loại bỏ toàn bộ `USFDS_*`, `POSTGRES_*`, `RUSTFS_*`, `MODAL_*`, `AWS_*`, `CLICKHOUSE_*`, `*_SECRET*`, `*_KEY*`, `*_TOKEN*`, `*_PASSWORD*`. Áp dụng trong `plugins/validator.py`, `models/script_trainer.py`, `features/script_runner.py`. | Ngăn user code (`SCRIPT` plugin / `PYTHON_CODE` feature) đọc trộm `USFDS_DB_URL` hoặc secret từ `os.environ` khi chạy trên internal worker. |
| API / Schema / Config | `—` (không đổi REST endpoint, không đổi DB schema / Alembic, không thêm biến `USFDS_*`). | Giữ nguyên public contract và deployment stack. |

### Edge cases, concurrency & failure handling
- **Race condition khóa `project.raw_schema` trong `dataset_ingestion`:** Nếu 2 job cùng nạp dataset đầu tiên vào 1 project có `is_schema_locked=False` chạy Phase 2 song song, ở Phase 3 `finalize_import` gọi `project_repo.get_by_id_for_update(project_id)`:
  - Nếu `project.is_schema_locked` đã chuyển thành `True` trong lúc Phase 2 đang chạy: kiểm tra tương thích giữa `extracted_schema` của Phase 2 với `project.raw_schema` hiện tại. Nếu **hợp lệ và không có cột thừa chưa strip** (`not extra_columns`), vẫn commit `Dataset` + `RAW` artifact mà **không ghi đè** `project.raw_schema` / `base_dataset_id`; ngược lại (lệch schema hoặc có cột thừa cần strip nhưng Phase 2 chưa strip), xóa file `storage_dest` đã upload và raise `ResourceConflictError` (`409`).
- **Dọn staged upload & orphan artifact:** Phase 2 (`DataIngestionExecutor`, `PluginDryRunExecutor`) tuyệt đối **không** gọi `cleanup_staged_upload` (để tương thích `PresignedUrlStorage` vốn không hỗ trợ `delete` và đảm bảo an toàn retry). Chỉ Phase 3 mới xóa staging sau khi commit, hoặc dọn `storage_dest` mới upload nếu Phase 3 thất bại / conflict.
- **`training_run` & `batch_inference` failure recovery (3-phase):** Phase 1 mở short session chuyển `PENDING -> RUNNING` và commit rồi đóng. Phase 2 chạy `executor.run(payload)` không có DB session; giữ `notifier=None` trong worker để Phase 2 trả `TrainingRunResult`/`BatchInferenceResult` về handler. Dù `result.is_success == False` hay Phase 2 raise exception, Phase 3 mở session mới ghi kết quả (`handle_training_completion` / `handle_job_completion` hoặc đánh dấu `FAILED`) rồi commit. `_sync_terminal_failed_job_to_db` (`main.py:173-249`) giữ nguyên để xử lý worker crash/OOM/stalled.
- **Tương thích `joblib` pickle (`INV-009`):** Giữ nguyên vị trí class `CompiledFeaturePipeline`, `StandardDataCleanser`, `CreditCardFeatureEngineer`, `VelocityFeatureEngineer`; `FeatureEngineeringExecutor` chỉ bọc ngoài `FeatureEngineeringExecutionService` để làm hợp đồng DTO sạch.
- **SQLite vs PostgreSQL (`INV-006`) & No new `pandas` (`INV-016`):** `SqliteProjectRepository.get_by_id_for_update` chỉ gắn `.with_for_update()` khi dialect không phải `"sqlite"` (giống `SqliteTrainingRunRepository.get_by_id_for_update` tại `usfds-infra/src/usfds_infra/database/repos/model.py:490`). Không có file mới nào import `pandas` hay `duckdb` trực tiếp; gỡ `usfds-worker/src/usfds_worker/handlers.py` khỏi `PANDAS_IMPORT_ALLOWLIST` trong cùng PR.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `usfds-core/src/usfds_core/services/sandbox_env.py` | M1 | Allowlist env sanitizer cho user-code subprocess |
| create | `usfds-core/src/usfds_core/domain/schemas/compute_payloads.py` | M1 | Input/Result DTOs cho DataIngestion, SchemaMapping, FeatureEngineering, PluginDryRun, RuleBacktest |
| create | `usfds-core/src/usfds_core/services/data_management/executor.py` | M1 | `DataIngestionExecutor` & `SchemaMappingExecutor` (0 repo, 0 session) |
| create | `usfds-core/src/usfds_core/services/preprocessing/executor.py` | M1 | `FeatureEngineeringExecutor` (0 repo, 0 pandas import) |
| create | `usfds-core/src/usfds_core/services/training/plugins/executor.py` | M1 | `PluginDryRunExecutor` (0 repo, không xóa staging) |
| modify | `usfds-core/src/usfds_core/domain/schemas/inference_payload.py` | M1 | Thêm optional warehouse context fields & `warehouse_facts_written` |
| modify | `usfds-core/src/usfds_core/services/warehouse/project_warehouse.py` | M1 | Thêm `write_job_facts_from_local_path` |
| modify | `usfds-core/src/usfds_core/services/inference/executor.py` | M1 | Ghi warehouse fact non-blocking cuối Phase 2 từ local temp parquet |
| modify | `usfds-core/src/usfds_core/services/rule_engine/executor.py` | M1 | Thêm `backtest_from_storage(payload, file_storage)` |
| modify | `usfds-core/src/usfds_core/services/training/plugins/validator.py` | M1 | Áp dụng `build_sanitized_subprocess_env()` cho `subprocess.run` |
| modify | `usfds-core/src/usfds_core/services/training/models/script_trainer.py` | M1 | Áp dụng `build_sanitized_subprocess_env()` cho `subprocess.run` |
| modify | `usfds-core/src/usfds_core/services/features/script_runner.py` | M1 | Áp dụng `build_sanitized_subprocess_env()` cho `subprocess.run` |
| modify | `usfds-core/src/usfds_core/repositories/base_project_repo.py` | M1 | Thêm `get_by_id_for_update` |
| modify | `usfds-core/src/usfds_core/repositories/in_memory_repos.py` | M1 | Implement `get_by_id_for_update` |
| modify | `usfds-infra/src/usfds_infra/database/repos/project.py` | M1 | Implement `get_by_id_for_update` tương thích PG/SQLite |
| create | `usfds-core/tests/test_compute_executors.py` | M1 | Acceptance tests M1 (và bổ sung tests M2 cho core services) |
| modify | `usfds-core/src/usfds_core/services/data_management/ingestion.py` | M2 | Tách `prepare_import` / `finalize_import` + kiểm tra race `raw_schema` + giữ wrapper `import_dataset` |
| modify | `usfds-core/src/usfds_core/services/data_management/mapping.py` | M2 | Tách `prepare_mapping` / `finalize_mapping` + giữ wrapper `map_dataset` |
| modify | `usfds-core/src/usfds_core/services/data_management/service.py` | M2 | Tách `prepare_feature_engineering` / `finalize_feature_engineering` (+ wrapper `import_dataset`/`map_schema`/`execute_feature_engineering`) |
| modify | `usfds-core/src/usfds_core/services/training/plugins/register.py` | M2 | Hỗ trợ `prepare_plugin_registration` / `finalize_plugin_registration` (+ wrapper) |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M2 | Tách 3-phase `prepare_plugin_registration` / `finalize_plugin_registration` |
| modify | `usfds-core/src/usfds_core/services/inference/inference_service.py` | M2 | Truyền thêm `warehouse_fact_path` & metadata vào `BatchInferencePayload`; bỏ ghi warehouse trong OLTP transaction nếu Phase 2 đã ghi |
| modify | `usfds-core/src/usfds_core/services/insight_report/service.py` | M2 | Tách `prepare_query_context` / `execute_prepared_report` (và SAR context cho `export`) |
| modify | `usfds-core/src/usfds_core/services/data_management/source_ingestion_service.py` | M2 | Cho `PULL` Phase 3 & `PUSH_API` hỗ trợ tách 3-phase `DataIngestionExecutor` |
| modify | `usfds-infra/src/usfds_infra/ingestion/runner.py` | M2 | Áp dụng strict 3-phase không giữ OLTP session qua `DataIngestionExecutor` cho cả `PULL` và `PUSH_API` |
| create | `usfds-infra/tests/test_ingestion_runner_hygiene.py` | M2 | Acceptance test hygiene cho `source_ingestion` (`PULL` & `PUSH_API`) |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M3 | Chuyển toàn bộ 8 handler còn lại sang 2/3-phase DB hygiene + xóa `import pandas` |
| modify | `usfds-worker/tests/test_handlers.py` | M3 | Bổ sung/cập nhật acceptance tests E2E cho các worker handlers |
| modify | `usfds-core/tests/test_architecture_guards.py` | M4 | Mở rộng AST guard `INV-005` cho cả 9 Pure Executors; xóa `handlers.py` khỏi `PANDAS_IMPORT_ALLOWLIST` |
| modify | `usfds-worker/tests/test_worker_guards.py` | M4 | Thêm guard kiểm chứng 13/13 handler không giữ OLTP session trong Phase 2 |
| modify | `docs/arch/01-context-and-runtime.md` | M4 | Cập nhật `[26-12-13]` về Pure Executors & 3-phase DB hygiene cho 13/13 worker jobs (`INV-015`, chờ user duyệt) |
| modify | `docs/arch/02-data-and-lifecycle-flows.md` | M4 | Cập nhật `[26-12-13]` về `C5` warehouse write ở Phase 2 & DB-free executors (`INV-015`, chờ user duyệt) |
| modify | `docs/arch/03-system-invariants.md` | M4 | Cập nhật `[26-12-13]` phạm vi `INV-004`/`INV-005`/`INV-008` (chờ user duyệt) |
| migration | `—` | — | Không đổi schema DB |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | Yes: `ISS-056` / `.plan/remote_compute_multi_workload.md` (Draft, chưa chạy) |
| C1 | Modified files owned by in-progress task? | No (task đang `In progress` duy nhất là `docs_dashboard_architecture_review` trên `usfds-web/src/**`, không trùng file nào) |
| C2 | Hot-spot files touched | `—` (`bullmq_queue.py`, `usfds-worker/main.py`, `api.py`, `models.py` giữ nguyên) |
| C3 | Schema change | No |
| C4 | Public contract change | No breaking change: `BatchInferencePayload` & `BatchInferenceResult` chỉ thêm field optional có giá trị mặc định |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Giữ nguyên re-check ACTIVE & `dataset:create` / `detection:create` cho `owner_validator` trong `source_ingestion`; giữ nguyên `_require_writable_project` và check `project_id` trong mọi service `prepare_*`. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Sanitize `env` cho mọi subprocess user code (`SCRIPT` plugin, `PYTHON_CODE` feature) để chặn rò rỉ `USFDS_DB_URL`/secrets; Pure Executors dùng pre-planned output keys tương thích `PresignedUrlStorage` và không giữ DB/S3 credentials. |
| Principles (`P-NN`) | Yes | Thúc đẩy `P-03` (Compute-isolated workloads) & `P-04` (Dependency inversion): tách 9 compute job thành Pure DB-free Executors trong `usfds-core`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | Mở rộng `INV-005` AST guard cho tất cả Pure Executors (0 repo/SQLAlchemy import); `get_by_id_for_update` kiểm tra dialect tương thích PostgreSQL/SQLite (`INV-006`); giữ bounded DuckDB (`INV-007`); không file mới nào import `pandas` và gỡ `handlers.py` khỏi `PANDAS_IMPORT_ALLOWLIST` (`INV-016`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Áp dụng strict 2/3-phase DB hygiene cho toàn bộ 13/13 worker handlers (0 OLTP session trong Phase 2, có automated runtime guard); giữ nguyên terminal failure sync & retry semantics; xử lý race khóa `project.raw_schema` bằng `get_by_id_for_update` ở Phase 3; không chạm archive-only delete (`INV-011`). |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Bảo toàn `C1` (non_ml_columns & metadata snapshot), `C2` (`output_paths` & `parent_artifact_id`), `C3` (model manifest & companions), `C4` (label mapping), `C5` (`ProjectWarehouse.write_job_facts_from_local_path` ghi cùng DDL & path trong Phase 2 non-blocking), và giữ nguyên module path của các class được pickle (`INV-009`). |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `docs/arch/01-context-and-runtime.md`, `docs/arch/02-data-and-lifecycle-flows.md`, `docs/arch/03-system-invariants.md` ở M4 với tag `[26-12-13]` (sau khi người dùng duyệt). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_data_ingestion_and_schema_mapping_executors_run_over_presigned_storage_without_db` (`usfds-core/tests/test_compute_executors.py`) | Staged CSV và mapped output trên `PresignedUrlStorage` (0 DB repo, không hỗ trợ `delete`) | Chạy `DataIngestionExecutor.execute(plan)` rồi `SchemaMappingExecutor.execute(plan)` | Tạo raw/mapped Parquet qua PUT URL, trả metadata/validation report đầy đủ và giữ nguyên staged input (không gọi `delete`) | ISS-076 / P-03 / INV-004 |
| M1 | `test_feature_engineering_plugin_dry_run_and_rule_backtest_executors_run_without_db` (`usfds-core/tests/test_compute_executors.py`) | Mapped Parquet, plugin ZIP hợp lệ, và `RuleBacktestPayload` trên `IFileStorage` (0 DB) | Chạy `FeatureEngineeringExecutor.execute`, `PluginDryRunExecutor.execute`, và `RuleExecutor().backtest_from_storage` | Trả Result DTO đầy đủ + upload artifacts/plugin zip qua `IFileStorage`, 0 truy vấn DB, 0 lỗi serialization | ISS-076 / P-03 / INV-005 |
| M1 | `test_batch_inference_executor_writes_warehouse_facts_in_phase2_non_blocking` (`usfds-core/tests/test_compute_executors.py`) | `BatchInferencePayload` có `warehouse_fact_path` (1 case thành công và 1 case giả lập lỗi ghi warehouse) | Chạy `BatchInferenceExecutor.run(payload)` | Case 1 ghi được `fact_transactions/job_{id}.parquet` và trả `warehouse_facts_written=True`; case 2 không làm job fail và trả `warehouse_facts_written=False` | ISS-076 / C5 / INV-008 |
| M1 | `test_user_code_subprocess_env_strips_usfds_secrets` (`usfds-core/tests/test_compute_executors.py`) | `os.environ` chứa `USFDS_DB_URL`, `USFDS_S3_SECRET_KEY`, `USFDS_CREDENTIALS_ENCRYPTION_KEY`, `POSTGRES_PASSWORD` | Chạy `build_sanitized_subprocess_env()` và thực thi script plugin / feature | Subprocess không nhìn thấy bất kỳ biến secret nào nhưng vẫn chạy được Python/numpy/sklearn bình thường | ISS-076 / INV-004 |
| M2 | `test_dataset_ingestion_finalize_handles_concurrent_raw_schema_lock_race` (`usfds-core/tests/test_compute_executors.py`) | Project ban đầu `is_schema_locked=False`, 2 tác vụ chạy Phase 1 & Phase 2 song song; tác vụ A commit khóa `raw_schema` trước | Tác vụ B chạy `finalize_import`: (a) schema khớp hoàn toàn, (b) schema lệch hoặc có extra column chưa strip | Trường hợp (a) vẫn commit `Dataset` B mà không ghi đè `raw_schema`; trường hợp (b) raise `ResourceConflictError` và xóa file raw orphan của B trên storage | ISS-076 / INV-008 |
| M2 | `test_source_ingestion_pull_and_push_hold_no_db_session_during_duckdb_import` (`usfds-infra/tests/test_ingestion_runner_hygiene.py`) | `IngestionRun` loại `PULL` và `PUSH_API` kèm spy đếm active DB sessions | Chạy `execute_ingestion_run(...)` | Tại thời điểm `PullExecutor.execute` và `DataIngestionExecutor.execute` chạy, số OLTP session đang mở bằng `0` | ISS-076 / INV-008 |
| M2 | `test_insight_report_service_separates_oltp_prepare_from_olap_execution` (`usfds-core/tests/test_compute_executors.py`) | Project có `DetectionJob` COMPLETED, `Case`, `Rule` trong repo | Gọi `prepare_query_context` / `prepare_sar_context`, xóa repo reference, rồi gọi `execute_prepared_report` / `build_sar_from_context` | Tạo đủ overview / effectiveness / patterns / custom_query / export bytes mà không đụng bất kỳ repo OLTP nào ở bước thực thi | ISS-076 / INV-008 |
| M3 | `test_worker_handlers_preserve_end_to_end_behavior_across_all_13_jobs` (`usfds-worker/tests/test_handlers.py`) | Fixtures DB + S3/LocalStorage cho `training_run`, `batch_inference` (kèm warehouse), `dataset_ingestion`, `schema_mapping`, `feature_engineering`, `plugin_dry_run`, `rule_backtest`, `insight_report` | Gọi trực tiếp các handler trong `handlers.py` (kèm case failure Phase 2 của `training_run` & `batch_inference`) | Kết quả DB/S3 khớp hành vi hiện tại 100%; lỗi Phase 2 chuyển trạng thái DB sang `FAILED` qua short session Phase 3 | ISS-076 / INV-008 |
| M4 | `test_all_9_compute_executors_have_zero_repository_or_sqlalchemy_imports` (`usfds-core/tests/test_architecture_guards.py`) | AST scan toàn bộ các file Pure Compute Executor + `duckdb_materializer.py` | Chạy `test_architecture_guards.py` | 0 import `usfds_core.repositories`, `sqlalchemy`, `usfds_infra.database`; `handlers.py` biến mất khỏi `PANDAS_IMPORT_ALLOWLIST` | ISS-076 / INV-005 / INV-016 |
| M4 | `test_all_13_worker_handlers_hold_zero_oltp_sessions_during_phase2` (`usfds-worker/tests/test_worker_guards.py`) | Spy `session_factory` theo dõi thời điểm session mở/đóng cho cả 13 handler | Chạy từng handler qua Phase 2 hook/spy | 13/13 handler đều có `active_oltp_sessions == 0` trong toàn bộ Phase 2 compute / external I/O | ISS-076 / INV-008 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
The agent ticks items as it works. This is the task's only to-do list (`TODO.md` is no longer used for new work).

- [x] **M1 — Pure DB-free Compute Executors & Subprocess Sandbox Hardening** (`usfds-core`, `usfds-infra`): Đủ 9 Pure Compute Executors (0 repo/session, tương thích `PresignedUrlStorage`), `BatchInference` ghi warehouse trong Phase 2, và subprocess env sanitization.
  - [x] [tests] Viết 4 acceptance tests M1 trong `usfds-core/tests/test_compute_executors.py`; xác nhận fail trước khi sửa code
  - [x] [core] Tạo `sandbox_env.py` và áp dụng vào `plugins/validator.py`, `models/script_trainer.py`, `features/script_runner.py`
  - [x] [core] Tạo `compute_payloads.py`, `data_management/executor.py`, `preprocessing/executor.py`, `training/plugins/executor.py`; cập nhật `rule_engine/executor.py` (`backtest_from_storage`)
  - [x] [core] Cập nhật `inference_payload.py`, `project_warehouse.py` (`write_job_facts_from_local_path`), `inference/executor.py` (ghi warehouse cuối Phase 2)
  - [x] [core+infra] Thêm `get_by_id_for_update` trên `IProjectRepository`, `InMemoryProjectRepository`, `SqliteProjectRepository`
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M2 — 3-Phase Service Refactor & Source/Insight DB Hygiene** (`usfds-core`, `usfds-infra`): Tách `prepare -> Phase 2 -> finalize` cho tất cả compute services, `InsightReportService` 2-phase, và `execute_ingestion_run` 4-phase sạch hoàn toàn.
  - [x] [tests] Viết 3 acceptance tests M2 trong `usfds-core/tests/test_compute_executors.py` và `usfds-infra/tests/test_ingestion_runner_hygiene.py`
  - [x] [core] Tách 3-phase cho `ingestion.py` (kèm race lock `raw_schema`), `mapping.py`, `service.py`, `plugins/register.py`, `training_service.py` (giữ backward-compat wrappers)
  - [x] [core] Cập nhật `inference_service.py` (truyền warehouse info vào payload & skip ghi warehouse nếu Phase 2 đã ghi) và `insight_report/service.py` (`prepare_query_context` / `execute_prepared_report`)
  - [x] [core+infra] Cập nhật `source_ingestion_service.py` & `usfds_infra/ingestion/runner.py` để cả `PULL` và `PUSH_API` chạy `DataIngestionExecutor` ngoài OLTP session
  - [x] [verify] `./scripts/test.sh core infra server`
- [x] **M3 — Refactor toàn bộ 8 Worker Handlers còn lại & bỏ `pandas` khỏi `handlers.py`** (`usfds-worker`): Cả 13/13 handler áp strict 2/3-phase DB hygiene.
  - [x] [tests] Viết/bổ sung acceptance tests M3 trong `usfds-worker/tests/test_handlers.py`
  - [x] [worker] Refactor `handle_training_run`, `handle_batch_inference`, `handle_dataset_ingestion`, `handle_schema_mapping`, `handle_feature_engineering`, `handle_plugin_dry_run`, `handle_rule_backtest`, `handle_insight_report` theo 2/3-phase hygiene; xóa `_load_artifact_dataframe` & `import pandas` khỏi `handlers.py`
  - [x] [verify] `./scripts/test.sh worker`
- [x] **M4 — Tier-1 Guards, Full Verification, Doc-Sync & Adversarial Review** (`usfds-core`, `usfds-worker`, `docs/arch/`): Khóa cứng bất biến `INV-005`, `INV-008`, `INV-016`, đồng bộ tài liệu kiến trúc và chạy toàn bộ suite.
  - [x] [tests] Mở rộng `usfds-core/tests/test_architecture_guards.py` (check 9 Pure Executors + gỡ `handlers.py` khỏi `PANDAS_IMPORT_ALLOWLIST`) và thêm runtime session spy guard cho 13/13 handlers trong `usfds-worker/tests/test_worker_guards.py`
  - [x] [docs] Cập nhật `docs/arch/01-context-and-runtime.md`, `docs/arch/02-data-and-lifecycle-flows.md`, `docs/arch/03-system-invariants.md` (`[26-12-13]`) và cập nhật trạng thái `ISS-076` / `.plan/BOARD.md` khi merge
  - [x] [verify] `./scripts/test.sh` toàn bộ packages + chạy `usfds-review` kiểm tra diff trước Final Report

Checkpoint log (the agent appends one line per finished milestone):
- **M1 (2026-12-13):** Pure DB-free executors (`DataIngestionExecutor`, `SchemaMappingExecutor`, `FeatureEngineeringExecutor`, `PluginDryRunExecutor`, `RuleExecutor.backtest_from_storage`), Phase 2 warehouse facts (`BatchInferenceExecutor` / `ProjectWarehouse`), allowlist subprocess env sanitization (`sandbox_env.py`), and `get_by_id_for_update` on project repos verified (`./scripts/test.sh core infra`: core 322 passed / 15 skipped, infra 108 passed).
- **M2 (2026-12-13):** 3-phase `prepare -> execute -> finalize` service refactors (`DatasetIngestionService` with `raw_schema` `FOR UPDATE` race lock, `SchemaMappingService`, `FeatureEngineeringService`, `ModelPluginRegistrationService`, `TrainingOrchestrationService`), `InferenceService` warehouse payload/flag handoff, `InsightReportService` 2-phase OLTP prepare vs OLAP execution, and `SourceIngestionService`/`runner.py` 0-session DuckDB execution for both `PULL` and `PUSH_API` verified (`./scripts/test.sh core infra server`: core 324 passed / 15 skipped, infra 109 passed, server 113 passed).
- **M3 (2026-12-13):** Refactored remaining 8 handlers in `usfds-worker/src/usfds_worker/handlers.py` to 2/3-phase DB hygiene (0 OLTP sessions in Phase 2, post-commit staging cleanup, orphan cleanup on Phase 3 failure), removed `pandas`/`_load_artifact_dataframe` from `handlers.py` and `PANDAS_IMPORT_ALLOWLIST`, added E2E M3 handler tests, verified (`./scripts/test.sh worker core`: worker 19 passed, core 324 passed / 15 skipped).
- **M4 (2026-12-13):** Added 9-executor AST guard (`test_all_9_compute_executors_have_zero_repository_or_sqlalchemy_imports`), 13/13 handler Phase 2 zero-session spy guard (`test_all_13_worker_handlers_hold_zero_oltp_sessions_during_phase2`), `[26-12-13]` doc-sync in `docs/arch/01..03.md`, full verification (`./scripts/test.sh core infra`: core 325 passed / 15 skipped, infra 109 passed; `./scripts/test.sh server worker`: server 113 passed, worker 20 passed), and independent `usfds-review` (`PASS WITH NOTES`, 0 BLOCKERs).

## 7. Review hotspots (filled in after implementation)
- **Adversarial Review (`usfds-review`):** **PASS WITH NOTES** (0 `BLOCKER`s, 4 `RISK`s, 3 `NIT`s):
  - **Hotspots lõi cần rà soát kỹ khi merge:**
    1. `usfds-worker/src/usfds_worker/handlers.py` (toàn bộ 13/13 handlers 2/3-phase hygiene, Phase 2 zero-session, `allow_inline_warehouse_write=False` + post-commit warehouse fallback, orphan & post-commit staging cleanup, 0 `pandas`).
    2. `usfds-core/src/usfds_core/services/data_management/{executor.py,ingestion.py,mapping.py,service.py}` + `usfds-infra/src/usfds_infra/database/repos/project.py` (`get_by_id_for_update` khóa race `Project.raw_schema`, 3-phase `prepare -> execute -> finalize`).
    3. `usfds-core/src/usfds_core/services/inference/{executor.py,inference_service.py}` + `warehouse/project_warehouse.py` (Phase 2 `write_job_facts_from_local_path` & `C5` contract).
    4. `usfds-core/src/usfds_core/services/insight_report/service.py` + `usfds-infra/src/usfds_infra/ingestion/runner.py` (`PreparedInsightContext`/`PreparedSarContext` 2-phase; `PULL` & `PUSH_API` 0-session DuckDB ingestion).
    5. `usfds-core/src/usfds_core/services/sandbox_env.py` + `usfds-core/tests/test_architecture_guards.py` + `usfds-worker/tests/test_worker_guards.py`.
  - **Các RISK không chặn (`non-blocking`, theo dõi hoặc hardening sau):**
    - **[RISK] `runner.py:232-244` & `source_ingestion_service.py:730-743` (`INV-008` / `C5`):** Nếu `complete_import_run` trả về sớm khi `run.status != RUNNING` hoặc `session.commit()` ở Phase 3 lỗi, `import_result.storage_dest` từ Phase 2b có thể còn orphan và run không tự chuyển `FAILED` ở session mới.
    - **[RISK] `data_management/executor.py:622-640` (`INV-007` / `INV-008`):** `SchemaMappingExecutor.execute` upload `tmp_mapped` trước khi chạy `validate_duckdb`, chưa có `except` xóa `storage_path` nếu validation sau upload thất bại.
    - **[RISK] `ingestion.py` & `schema_validator.py:385-396` (`INV-006` / `C5`):** Dưới lock `FOR UPDATE`, `validate_extracted_schema` kiểm tra schema ở mức metadata (khắt khe hơn `validate_duckdb_view` với cột `BOOLEAN` / toàn NULL khi 2 import đầu tiên race); ngoài ra `handle_schema_mapping` / `handle_feature_engineering` Phase 3 chưa re-check nếu project/dataset bị archive xen giữa Phase 2.
    - **[RISK] `training/executor.py:134-253` (`INV-008`):** `TrainingRunExecutor.run` upload các artifact tuần tự; nếu lỗi giữa chừng chỉ dọn workspace local, chưa xóa các file đã upload một phần dưới `models/{model_id}/runs/{run_id}/`.
  - **Coverage & Doc-Sync notes:** Chưa có test riêng cho `handle_batch_inference` Phase 2 exception / Phase 3 orphan cleanup trong `test_handlers.py`, chưa test `runner.py` Phase 3 commit exception; `docs/arch/modules/detection-and-rules.md:35` & `docs/arch/modules/data-and-features.md:46` có thể bổ sung mô tả `C5` Phase 2 / `executor.py` trong đợt doc-sync tiếp theo.

## 8. Open questions
—

## 9. Manual E2E verification (post-merge)
- [ ] Chạy 2 request `dataset_ingestion` đầu tiên vào cùng 1 project chưa khóa `raw_schema` song song trên stack PostgreSQL + RustFS + `usfds-worker` để xác nhận khóa `SELECT ... FOR UPDATE` ở `finalize_import` xử lý đúng race (1 khớp schema được commit, 1 lệch schema bị reject `409` và dọn sạch file orphan).
- [ ] Chạy `batch_inference`, `source_ingestion` (`PULL`), và `insight_report` trên queue thật và theo dõi `pg_stat_activity` của PostgreSQL để xác nhận không có session `idle in transaction` nào kéo dài suốt thời gian chạy compute/S3/DuckDB/extract.
