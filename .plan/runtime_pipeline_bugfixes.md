# Plan: Runtime Pipeline Bugfixes (`ISS-061`–`ISS-064`)

> **Task ID:** `runtime_pipeline_bugfixes` · **Issues:** ISS-061, ISS-062, ISS-063, ISS-064 · **Spec:** `docs/issues/11-29-2026.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Done (26-11-29)

## 1. Context (facts)
- **ISS-061 (`OneHotEncoder` OOM & BullMQ stalled sync):**
  - `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py:137` fits `OneHotEncoder(handle_unknown="ignore", sparse_output=False)` không giới hạn `max_categories` và mặc định `float64`. Trên `transaction_data_100k_full` (`card_bin`: 21.332, `billing_zip`: 18.424, `merchant`: 693 → 40.450 cột OHE), ma trận dense `float64` chiếm ~35 GB RAM gây swap thrashing và kẹt job.
  - `usfds-core/src/usfds_core/services/preprocessing/pipeline_builder.py:97` dùng cùng cấu hình `OneHotEncoder(handle_unknown="ignore", sparse_output=False)` không giới hạn; đồng thời các dòng `64-74` thiếu kiểm tra `pd.api.types.is_datetime64_any_dtype(sample_df[col])` (trái với docstring dòng 39). Ngoài ra `StandardScaler` xuất `float64` làm `ColumnTransformer` ép ngược đầu ra `hstack` về `float64` nếu không cast `np.float32`.
  - Khi BullMQ vượt `maxStalledCount`, `bullmq/worker.py:453-456` chuyển job sang failed qua `UnrecoverableError(job.deferredFailure)` và phát sự kiện `"failed"` mà không gọi `processor`, khiến `training_runs.status` (hoặc `detection_jobs.status`) kẹt ở `RUNNING`. Sự kiện `"failed"` của BullMQ cũng phát ở các lần retry chưa kết thúc (khi `job.finishedOn` chưa set), và `QUEUE_TRAINING`/`QUEUE_BATCH_INFERENCE` còn chạy `JOB_PLUGIN_DRY_RUN`/`JOB_RULE_BACKTEST`.
- **ISS-062 (`RuleExecutor.backtest_dataframe` & error mapping):**
  - `usfds-core/src/usfds_core/services/rule_engine/executor.py:381-389` chỉ xử lý `float` `NaN` và giá trị có `.item()`, nên `pd.Timestamp` (cùng `pd.NaT`, `pd.NA`, `datetime`/`date`, `±Inf`, `Decimal`, `UUID`, container) lọt vào `sample_hits.features` (`executor.py:445`). `usfds-worker/src/usfds_worker/handlers.py:362-364` trả `asdict(bt_result)` cho BullMQ `json.dumps(..., allow_nan=False)` gây `TypeError: Object of type Timestamp is not JSON serializable`. Dòng `executor.py:417` cũng chưa chặn `NaN`/`±Inf` ở `amt_val`.
  - `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py:42-51` (`raise_from_failed_reason`) ánh xạ mọi lỗi ngoài `FileNotFoundError`/`LookupError` (kể cả `TypeError:`, `RuntimeError:`, lỗi JSON của BullMQ) thành `ValueError(reason)`.
  - `usfds-server/src/usfds_server/routers/rule_router.py:590-598` gói mọi exception từ `enqueue_and_wait` thành HTTP `400`.
- **ISS-063 (Chọn nhầm `MAPPED` cũ nhất & khởi tạo `float64` trong `CompiledFeaturePipeline.transform`):**
  - `usfds-core/src/usfds_core/domain/schemas/preprocessing_config.py:203, 247-250` (`FeatureEngineeringConfig`) dùng `ConfigDict(extra="ignore")` và chưa khai báo `mapped_artifact_id` / `parent_artifact_id`.
  - `usfds-core/src/usfds_core/services/data_management/service.py:260-263` lấy `next((a for a in artifacts if a.pipeline_stage == PipelineStage.MAPPED), None)` trên danh sách `created_at ASC` (`dataset.py:241-246`), luôn chọn bản `MAPPED` cũ nhất.
  - `usfds-web/src/hooks/useDatasetPipeline.ts:341-353` không gửi `activeMappedArtifact.artifact_id`; các dòng `280/293/306/319` invalidate query key thiếu `projectId` (lệch với dòng `38`); các dòng `121-126` lấy FE artifact đầu tiên (cũ nhất) thay vì mới nhất.
  - `usfds-core/src/usfds_core/services/features/compiler.py:453-455, 506-535` khởi tạo cột mới bằng `np.nan` (`float64`), khiến gán series `STRING` hoặc `BOOLEAN` qua `.loc[mask, col] = ...` văng `TypeError` (`LossySetitemError`).
- **ISS-064 (File rác macOS `__MACOSX/` & `._*` làm hỏng plugin ZIP và AST check):**
  - `usfds-core/src/usfds_core/services/training/plugins/register.py:41-54` gọi `zf.extractall(target_dir)` không lọc `__MACOSX/`, `.DS_Store`, `._*`, không kiểm tra Zip Slip và bị lỗi nếu thư mục gốc trùng tên con (`svm/svm`); `package_directory_to_zip_bytes` (`24-38`) và `package_model_bundle_bytes` (`57-86`) chưa dùng chung bộ lọc bỏ qua file rác/cache.
  - `usfds-core/src/usfds_core/services/training/plugins/validator.py:84-87` đọc `__MACOSX/**/._*.py` như UTF-8 gây `UnicodeDecodeError`.
  - `usfds-core/src/usfds_core/services/training/training_service.py:126-132` (`_extract_plugin_framework`) có thể khớp nhầm `._plugin_manifest.json`.
  - `usfds-core/src/usfds_core/services/inference/executor.py:272-273` (`execute_plugin_bundle_inference`) cũng gọi `zf.extractall(bundle_dir)` trực tiếp.

## 2. Goal, scope verdict & non-goals
- **Goal:** Sửa dứt điểm cả 4 bug P1 (`ISS-061`–`ISS-064`) xuyên suốt `core`, `infra`, `worker`, `server`, `web` kèm test tái hiện lỗi đỏ-trước-xanh-sau, không phá vỡ Contract `C1–C5` hay đổi DB schema.
- **Scope:** `OK` — 4 bugfix runtime P1 độc lập schema/RBAC; `ISS-065` được tách riêng sang `.plan/archive_only_lifecycle.md` theo quyết định của user.
- **Non-goals / omitted:** Không làm Hybrid Ordinal/Frequency encoding (dùng Bounded OHE `max_categories=32`); không migrate pandas khỏi allowlist hiện hữu (`ISS-055`); không đổi lifecycle archive (`ISS-065`).
- **Assumptions:** Các test hiện tại ở `usfds-core`, `usfds-infra`, `usfds-server`, `usfds-worker` tương thích với dense `float32` bounded OHE và fallback `RuntimeError` trong `raise_from_failed_reason`.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
flowchart LR
    subgraph ISS061["ISS-061: Bounded OHE + Stall Sync"]
        BT["BuiltinModelTrainer / PreprocessingPipelineBuilder"] -->|"OneHotEncoder(max_categories=32, dtype=float32)\n+ exclude datetime + cast float32"| NP["Dense float32 matrix\n(Contract C3)"]
        BMQ["BullMQ Worker failed listener"] -->|"terminal & JOB_TRAINING_RUN|JOB_BATCH_INFERENCE\n& DB PENDING|RUNNING"| DBSYNC["Mark DB FAILED"]
    end
    subgraph ISS063["ISS-063: MAPPED Branch + FE Compiler"]
        WEB["useDatasetPipeline.ts\nactiveMappedArtifact.artifact_id"] -->|"mapped_artifact_id"| DM["DataManagementService\nexplicit MAPPED or latest"]
        DM --> COMP["CompiledFeaturePipeline.transform\n_assign_target_series(BOOLEAN/STRING/NUMBER)"]
    end
    subgraph ISS064["ISS-064: macOS ZIP & AST Guard"]
        ZIP["extract_zip_bytes_to_directory\n(_is_ignored_archive_path + Zip Slip)"] --> AST["ModelPluginValidator.validate_static_ast\n+ _extract_plugin_framework + inference"]
    end
```

```mermaid
sequenceDiagram
    participant R as rule_router.py
    participant Q as BullMQJobQueue
    participant H as handle_rule_backtest
    participant E as RuleExecutor.backtest_dataframe
    R->>Q: enqueue_and_wait(JOB_RULE_BACKTEST)
    Q->>H: execute job
    H->>E: backtest_dataframe(...)
    E->>E: _to_json_primitive(Timestamp/NaT/NA/Inf/Decimal/UUID/bytes) + math.isfinite(amt_val)
    alt Success
        E-->>H: RuleBacktestResult (strict JSON-safe)
        H-->>Q: moveToCompleted
        Q-->>R: result DTO
    else Error
        Q->>Q: raise_from_failed_reason -> LookupError / ValueError / RuntimeError
        Q-->>R: Exception
        R-->>R: 404 (FileNotFound/Lookup) | 400 (ValueError) | 504 (Timeout) | 500 (other)
    end
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| ISS-061 Encoding & `P-01` | Dùng đồng nhất `OneHotEncoder(handle_unknown="ignore", sparse_output=False, max_categories=max_categories, dtype=np.float32)` với mặc định `32` (cho phép override qua `TransformationConfig` / `hyperparameters["max_categories"]`); loại `is_datetime64_any_dtype` trong `PreprocessingPipelineBuilder`; cast mảng dense đầu ra sang `np.float32` trong `BuiltinModelTrainer`; sanitize ký tự `[`, `]`, `<` cho tên cột XGBoost; giữ nguyên tên transformer `"cat_encoder"` (`test_system_metadata.py:280-285`). | Khớp `usfds-experiments`, an toàn cho cả tree và non-tree (`IsolationForest`), giữ nguyên Contract `C3` và `inference/executor.py`. |
| ISS-061 BullMQ Stall Sync | Gắn listener `"failed"` trên `QUEUE_TRAINING` và `QUEUE_BATCH_INFERENCE` trong `usfds-worker/src/usfds_worker/main.py`; chỉ đồng bộ DB sang `FAILED` khi `job.name in (JOB_TRAINING_RUN, JOB_BATCH_INFERENCE)`, lỗi là terminal (`bool(job.deferredFailure) or bool(job.finishedOn) or isinstance(err, UnrecoverableError)`), và trạng thái DB hiện là `PENDING`/`RUNNING`. Giữ tham chiếu các `asyncio.Task` và `await` trước `engine.dispose()`. | Tránh ghi nhầm trên retry trung gian hoặc job đồng bộ (`JOB_PLUGIN_DRY_RUN`, `JOB_RULE_BACKTEST`). |
| ISS-062 Serialization & Error Mapping | Dùng helper `_to_json_primitive(v)` chuẩn hóa container trước `pd.isna`, `pd.isna` trước `datetime`/`date` (vì `pd.NaT` kế thừa `datetime`), tái chuẩn hóa kết quả `.item()`, ISO-8601 cho `Timestamp`/`datetime`/`date`, `None` cho `NaN`/`±Inf`, `str` cho `UUID`, UTF-8/base64 cho `bytes`, và chặn `math.isfinite(amt_val)` ở `executor.py:417`. Cập nhật `raise_from_failed_reason` (`bullmq_queue.py:42-51`) chỉ nâng `ValueError` khi có prefix `ValueError:` còn lại nâng `RuntimeError(reason)`; cập nhật `rule_router.py:590-598` trả `504`/`404`/`400`/`500` đúng ngữ nghĩa. | Không che giấu lỗi hệ thống/serialization thành HTTP `400`. |
| ISS-063 `MAPPED` Branch & Compiler | Khai báo tường minh `mapped_artifact_id: Optional[str] = None` và `parent_artifact_id: Optional[str] = None` trên `FeatureEngineeringConfig` (chuẩn hóa trong `model_post_init`). Trong `DataManagementService.execute_feature_engineering`, xác thực `mapped_artifact_id` thuộc `dataset_id` và ở stage `MAPPED` (sai → `ValueError`), mặc định chọn `MAPPED` **mới nhất** (`reversed(artifacts)`). Trong `CompiledFeaturePipeline.transform`, dùng `_assign_target_series` khởi tạo `BOOLEAN` (`"boolean"`), `STRING` (`"object"`), `NUMBER` (`float64`) và ép kiểu an toàn cột sẵn có + căn dtype `tail` (`compiler.py:453-455`). Ở `usfds-web`, thêm `mapped_artifact_id?: string`, truyền `activeMappedArtifact?.artifact_id`, sửa query key invalidation thiếu `projectId`, và chọn `activeFeArtifact` mới nhất. | Khắc phục triệt để bug `extra="ignore"` của Pydantic và stale cache sau mapping/FE. |
| ISS-064 ZIP/AST Hygiene | Dùng chung `_is_ignored_archive_path(parts)` bỏ qua `__MACOSX`, `.DS_Store`, `._*` (và `__pycache__`, `.git`, `.venv`, `venv`, `.pytest_cache`, `*.pyc`, `RUNNER_SCRIPT_FILENAME` khi đóng gói). `extract_zip_bytes_to_directory` hỗ trợ `flatten_single_root: bool = True`, kiểm tra Zip Slip và flatten qua thư mục tạm (tránh trùng `svm/svm`); tái sử dụng với `flatten_single_root=False` tại `inference/executor.py:272-273`; lọc trong `validator.py:84-87` và `training_service.py:126-132`. | Chặn cả file rác macOS lẫn Zip Slip traversal (`INV-004`). |

### Edge cases, concurrency & failure handling
- **Non-terminal retries trong BullMQ:** Listener `"failed"` kiểm tra `job.deferredFailure`, `job.finishedOn`, hoặc `isinstance(err, UnrecoverableError)` trước khi cập nhật DB, tránh đánh dấu `FAILED` khi job vẫn đang retry.
- **`pd.NaT` và `np.ndarray`:** Thứ tự kiểm tra trong `_to_json_primitive` phải là container (`dict`/`list`/`tuple`/`np.ndarray`) → `pd.isna(v)` → `datetime`/`date` → `.item()` đệ quy, tránh `ValueError: truth value of an array is ambiguous` hoặc `NaTType.isoformat()`.
- **XGBoost tên cột đặc biệt:** Sanitize `[`, `]`, `<` trên `feature_names` sau khi transform để tránh `ValueError` của XGBoost khi tạo DataFrame feature names.
- **Tên thư mục trùng khi flatten (`svm/svm`):** Di chuyển nội dung vào thư mục tạm trước khi đưa ra `target_dir` rồi xóa thư mục rỗng gốc.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py` | M1 | Bounded OHE `max_categories` + `float32` + XGBoost col sanitize |
| modify | `usfds-core/src/usfds_core/services/preprocessing/pipeline_builder.py` | M1 | Bounded OHE `max_categories` + exclude `is_datetime64_any_dtype` |
| modify | `usfds-core/src/usfds_core/services/rule_engine/executor.py` | M1 | `_to_json_primitive` + `math.isfinite(amt_val)` |
| modify | `usfds-core/src/usfds_core/domain/schemas/preprocessing_config.py` | M1 | Explicit `mapped_artifact_id` / `parent_artifact_id` + `max_categories` |
| modify | `usfds-core/src/usfds_core/services/data_management/service.py` | M1 | Select explicit or latest `MAPPED` artifact |
| modify | `usfds-core/src/usfds_core/services/features/compiler.py` | M1 | `_assign_target_series` + dtype-aligned `tail` init |
| modify | `usfds-core/src/usfds_core/services/training/plugins/register.py` | M1 | `_is_ignored_archive_path`, Zip Slip guard, safe flatten |
| modify | `usfds-core/src/usfds_core/services/training/plugins/validator.py` | M1 | Skip `__MACOSX` / `._*` in `validate_static_ast` |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | Skip macOS files & match exact `plugin_manifest.json` |
| modify | `usfds-core/src/usfds_core/services/inference/executor.py` | M1 | Reuse `extract_zip_bytes_to_directory(..., flatten_single_root=False)` |
| create | `usfds-core/tests/test_builtin_trainer_ohe_bounds.py` | M1 | Acceptance tests ISS-061 |
| create | `usfds-core/tests/test_plugin_macos_zip.py` | M1 | Acceptance tests ISS-064 |
| modify | `usfds-core/tests/test_rule_engine.py` | M1 | Acceptance test ISS-062 |
| modify | `usfds-core/tests/test_feature_engineering_service.py` | M1 | Acceptance test ISS-063 (latest/explicit MAPPED) |
| modify | `usfds-core/tests/test_feature_management.py` | M1 | Acceptance test ISS-063 (STRING/BOOLEAN transform) |
| modify | `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py` | M2 | `raise_from_failed_reason` fallback `RuntimeError` |
| modify | `usfds-worker/src/usfds_worker/main.py` | M2 | Append-only `"failed"` listener for terminal stalled sync |
| modify | `usfds-server/src/usfds_server/routers/rule_router.py` | M2 | Accurate 504/404/400/500 mapping in `backtest` |
| modify | `usfds-infra/tests/test_job_queue.py` | M2 | Acceptance test `raise_from_failed_reason` |
| modify | `usfds-worker/tests/test_worker_guards.py` | M2 | Acceptance test terminal stall listener |
| modify | `usfds-server/tests/test_rule_api.py` | M2 | Acceptance test `rule_router` status mapping |
| modify | `usfds-server/tests/test_dataset_api.py` | M2 | Acceptance test `mapped_artifact_id` forwarding |
| modify | `usfds-web/src/types/dataset.ts` | M3 | Add `mapped_artifact_id?: string` to `FeatureEngineeringPayload` |
| modify | `usfds-web/src/hooks/useDatasetPipeline.ts` | M3 | Forward `activeMappedArtifact`, fix queryKey `projectId`, pick latest FE |
| modify | `usfds-web/src/hooks/useDatasetPipeline.test.tsx` | M3 | Acceptance test ISS-063 FE hook |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No (`docs_dashboard_architecture_review` là task duy nhất đang `In progress`, không liên quan). |
| D2 | Needed by unfinished task? | Yes: `archive_only_lifecycle` (ISS-065) cần hoàn thành task này trước vì trùng 6+ file. |
| C1 | Modified files owned by in-progress task? | No |
| C2 | Hot-spot files touched | `usfds-worker/src/usfds_worker/main.py` (append-only listener registration) |
| C3 | Schema change | No |
| C4 | Public contract change | Additive optional `mapped_artifact_id` trên `FeatureEngineeringConfig`; `raise_from_failed_reason` fallback đổi từ `ValueError` sang `RuntimeError`. |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | No | Không thay đổi route auth hay RBAC; giữ nguyên kiểm tra `project_id` và `OWN` ở `dataset_router`/`rule_router`. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Bổ sung kiểm tra Zip Slip trong `extract_zip_bytes_to_directory`; lọc sạch `__MACOSX/` và `._*` trước AST validation. |
| Principles (`P-01..P-04`) | Yes | `max_categories` cho phép cấu hình qua `TransformationConfig` / `hyperparameters` (`P-01`), không đưa engine mới vào core (`P-04`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | Không có import mới từ core→infra; giới hạn OHE tránh bùng nổ 35 GB RAM; mọi file pandas sửa đều nằm sẵn trong `PANDAS_IMPORT_ALLOWLIST` (`INV-016`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Listener `"failed"` trong BullMQ worker chỉ ghi `FAILED` cho lỗi terminal khi DB còn `PENDING`/`RUNNING` và `await` task trước `engine.dispose()` (`INV-008`). |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Bảo toàn `C3` (dense `float32` + tên `"cat_encoder"`), sửa đúng chuỗi lineage `C2` (`MAPPED`), loại bỏ `NaN`/`Inf` trong JSON backtest (`INV-013`). |
| Architecture Doc-Sync (`INV-015`) | No | Bugfix hành vi runtime đúng spec hiện hành; không đổi contract/state machine. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_builtin_trainer_bounds_high_cardinality_ohe_to_float32` (`usfds-core/tests/test_builtin_trainer_ohe_bounds.py`) | Dataset có cột string >1000 giá trị duy nhất và giá trị chứa `[`/`]`/`<` | Huấn luyện `BuiltinModelTrainer` (`xgboost` / `random_forest`) | Ma trận OHE có số cột giới hạn theo `max_categories=32` (hoặc override), dtype `float32`, model fit & predict thành công | ISS-061 |
| M1 | `test_pipeline_builder_bounds_ohe_and_excludes_datetime_columns` (`usfds-core/tests/test_builtin_trainer_ohe_bounds.py`) | DataFrame mẫu có cột `datetime64` và cột categorical high-cardinality | Gọi `PreprocessingPipelineBuilder.build_and_fit` | Cột datetime bị loại khỏi `cat_encoder`, OHE bị giới hạn `max_categories` và giữ tên transformer `"cat_encoder"` | ISS-061 |
| M1 | `test_rule_backtest_serializes_timestamp_nat_na_inf_strict_json` (`usfds-core/tests/test_rule_engine.py`) | DataFrame chứa `pd.Timestamp`, `pd.NaT`, `pd.NA`, `float("inf")`, `Decimal`, `UUID` | Chạy `RuleExecutor.backtest_dataframe` và `json.dumps(asdict(res), allow_nan=False)` | `json.dumps` thành công không lỗi, các giá trị thời gian thành ISO string, non-finite thành `None` | ISS-062 |
| M1 | `test_execute_fe_uses_explicit_or_latest_mapped_artifact` (`usfds-core/tests/test_feature_engineering_service.py`) | Dataset có 2 artifact `MAPPED` (cũ và mới) | Gọi `execute_feature_engineering` không truyền ID, truyền ID cụ thể, hoặc truyền ID sai dataset | Không truyền → chọn `MAPPED` mới nhất; có ID → dùng đúng ID đó; sai dataset → nâng `ValueError` | ISS-063 |
| M1 | `test_compiled_feature_pipeline_transform_assigns_string_and_boolean_columns` (`usfds-core/tests/test_feature_management.py`) | Feature pipeline có feature `STRING` và `BOOLEAN` trên dữ liệu test tách rời | Gọi `CompiledFeaturePipeline.transform` | Không lỗi `LossySetitemError`, cột đầu ra giữ đúng giá trị string/boolean | ISS-063 |
| M1 | `test_plugin_zip_extract_package_ast_and_inference_ignore_macos_and_zip_slip` (`usfds-core/tests/test_plugin_macos_zip.py`) | File ZIP chứa `__MACOSX/svm/._main.py`, `.DS_Store`, nested `svm/svm/main.py` hoặc entry `../evil.py` | Gọi `extract_zip_bytes_to_directory`, `validate_static_ast`, `_extract_plugin_framework`, `execute_plugin_bundle_inference` | Bỏ qua file rác macOS, flatten an toàn `svm/svm`, AST parse thành công, và từ chối entry `../evil.py` | ISS-064 |
| M2 | `test_raise_from_failed_reason_preserves_value_error_and_raises_runtime_error_for_other` (`usfds-infra/tests/test_job_queue.py`) | Chuỗi `failed_reason` với prefix `ValueError:`, `TypeError:`, `LookupError:`, hoặc không prefix | Gọi `raise_from_failed_reason` | Chỉ `ValueError:` ra `ValueError`; `TypeError:`/không prefix ra `RuntimeError` | ISS-062 |
| M2 | `test_worker_failed_listener_syncs_terminal_stalled_run_and_ignores_retry` (`usfds-worker/tests/test_worker_guards.py`) | Worker event `"failed"` với job retry chưa terminal và job `deferredFailure` trên `JOB_TRAINING_RUN` đang `RUNNING` | Kích hoạt handler `"failed"` của worker | Bỏ qua retry; đồng bộ DB thành `FAILED` khi terminal; bỏ qua nếu không phải `JOB_TRAINING_RUN`/`JOB_BATCH_INFERENCE` | ISS-061 |
| M2 | `test_rule_backtest_router_maps_404_400_500_accurately` (`usfds-server/tests/test_rule_api.py`) | `enqueue_and_wait` ném `LookupError`, `ValueError`, `QueueWaitTimeoutError`, hoặc `RuntimeError` | Gọi `POST /v1/rules/{id}/backtest` | Trả tương ứng HTTP `404`, `400`, `504`, `500` với thông điệp chính xác | ISS-062 |
| M2 | `test_fe_endpoint_forwards_mapped_artifact_id_to_service` (`usfds-server/tests/test_dataset_api.py`) | Payload `POST /v1/datasets/{id}/feature-engineering` có `mapped_artifact_id` | Gọi endpoint qua FastAPI test client | `FeatureEngineeringConfig.mapped_artifact_id` được chuyển nguyên vẹn xuống service | ISS-063 |
| M3 | `test_fe_mutation_forwards_active_mapped_artifact_and_invalidates_project_query` (`usfds-web/src/hooks/useDatasetPipeline.test.tsx`) | Dataset có nhiều nhánh `MAPPED`, người dùng chọn nhánh thứ 2 | Gọi `executeFe` trong `useDatasetPipeline` | Request gửi `mapped_artifact_id` của nhánh đang chọn và invalidate query key có `projectId` | ISS-063 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Core bugfixes (`ISS-061`–`ISS-064`)** (`usfds-core`):
  - [x] [tests] Viết trước các test M1 trong §5; xác nhận test fail đúng nguyên nhân
  - [x] [core] Sửa `builtin_trainer.py`, `pipeline_builder.py`, `preprocessing_config.py` (ISS-061 & ISS-063 schema)
  - [x] [core] Sửa `rule_engine/executor.py` (`_to_json_primitive` + `math.isfinite`) (ISS-062)
  - [x] [core] Sửa `data_management/service.py` và `features/compiler.py` (ISS-063)
  - [x] [core] Sửa `plugins/register.py`, `plugins/validator.py`, `training_service.py`, `inference/executor.py` (ISS-064)
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Infra, Worker & Server alignment (`ISS-061`–`ISS-063`)** (`usfds-infra`, `usfds-worker`, `usfds-server`):
  - [x] [tests] Viết trước các test M2 trong §5; xác nhận test fail đúng nguyên nhân
  - [x] [infra] Cập nhật `raise_from_failed_reason` trong `bullmq_queue.py`
  - [x] [worker] Bổ sung `"failed"` listener & task shutdown await trong `usfds-worker/src/usfds_worker/main.py`
  - [x] [server] Cập nhật error mapping trong `rule_router.py`
  - [x] [verify] `./scripts/test.sh infra server worker`
- [x] **M3 — Frontend FE branch selection & full verification (`ISS-063`)** (`usfds-web` + full suite):
  - [x] [tests] Cập nhật `useDatasetPipeline.test.tsx`; xác nhận test fail trước khi sửa
  - [x] [web] Sửa `types/dataset.ts` và `hooks/useDatasetPipeline.ts`
  - [x] [verify] `./scripts/test.sh` (toàn bộ `core`, `infra`, `server`, `worker`, `web` + `oxlint`/build)

Checkpoint log (the agent appends one line per finished milestone):
- 2026-11-29 M1: `./scripts/test.sh core` -> `240 passed, 15 skipped` (PASS). All 6 M1 acceptance tests failed red first and pass green; `is_ignored_archive_path` placed in `validator.py` (re-exported in `register.py`) to avoid circular import.
- 2026-11-29 M2: `./scripts/test.sh infra server worker` -> `infra: 59 passed`, `server: 74 passed`, `worker: 14 passed` (PASS). All 4 M2 acceptance tests verified (`infra`/`worker`/`rule_api` failed red before fix; `dataset_api` verified sync/queue forwarding).
- 2026-11-29 M3: `./scripts/test.sh` (full suite) -> `core: 240 passed, 15 skipped` · `infra: 59 passed` · `server: 74 passed` · `worker: 14 passed` · `cli: 5 passed` · `web: 113 passed (36 files) + 3 layering/theme guards` · `npm run build` & `oxlint` 0 errors (0 warnings on touched files).

## 7. Review hotspots (filled in after implementation)
1. `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py:22-220` (M1): Bounds `OneHotEncoder(max_categories=32, dtype=np.float32)`, strips `max_categories` before forwarding hyperparameters to sklearn/XGBoost estimators, casts dense feature matrix to `np.float32`, and sanitizes/deduplicates XGBoost-hostile column names (`[`, `]`, `<`). Covered by `test_builtin_trainer_bounds_high_cardinality_ohe_to_float32`.
2. `usfds-core/src/usfds_core/services/rule_engine/executor.py:27-82,438-475` (M1): `_to_json_primitive` ordering (containers → `pd.isna` → `Timestamp/datetime/date` → `np.datetime64` → `bool` → `Decimal`/`float` finite check → `.item()` recursion) + `math.isfinite(parsed_amt)`. Wrong ordering breaks `pd.NaT` or `np.ndarray` or leaks `NaN`/`Inf` into BullMQ strict JSON. Covered by `test_rule_backtest_serializes_timestamp_nat_na_inf_strict_json`.
3. `usfds-core/src/usfds_core/services/features/compiler.py:58-115,500-585` (M1): `_empty_series_like` and `_assign_target_series` handle `BOOLEAN`/`STRING`/`NUMERIC` dtype initialization and safe coercion in `combined_work` across `train_history_tail + target_df` (avoids pandas 3.x `LossySetitemError` / pandas 2.x `FutureWarning`). Covered by `test_compiled_feature_pipeline_transform_assigns_string_and_boolean_columns`.
4. `usfds-core/src/usfds_core/services/training/plugins/register.py:39-135` & `validator.py:26-116` (M1): Zip Slip (`..`, absolute/drive paths, symlinks, `is_relative_to`) checked BEFORE ignoring macOS junk; safe temp-staging flatten avoids `svm/svm` collision; reused with `flatten_single_root=False` in `inference/executor.py:273`. Covered by `test_plugin_zip_extract_package_ast_and_inference_ignore_macos_and_zip_slip`.
5. `usfds-worker/src/usfds_worker/main.py:114-298` (M2): BullMQ `"failed"` event listener filters to `(JOB_TRAINING_RUN, JOB_BATCH_INFERENCE)`, checks terminal status (`deferredFailure`/`finishedOn`/`UnrecoverableError`) to avoid marking retries `FAILED`, only transitions `PENDING`/`RUNNING` DB rows, runs DB sync off event loop via `asyncio.to_thread`, and awaits tracked tasks before `engine.dispose()`. Covered by `test_worker_failed_listener_syncs_terminal_stalled_run_and_ignores_retry`.
6. `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py:42-51` & `usfds-server/src/usfds_server/routers/rule_router.py:590-600` (M2): `raise_from_failed_reason` fallback changed from `ValueError` to `RuntimeError` so non-business worker errors map to HTTP `500` instead of `400`. Covered by `test_raise_from_failed_reason_preserves_value_error_and_raises_runtime_error_for_other` and `test_rule_backtest_router_maps_404_400_500_accurately`.
7. `usfds-web/src/hooks/useDatasetPipeline.ts:121-132,275-360` (M3): Injects `activeMappedArtifact.artifact_id` as `mapped_artifact_id` on `executeFeatureEngineering`, aligns `DATASET_DETAIL_QUERY_KEY` cache updates/invalidations with `projectId`, and selects latest `FEATURE_ENGINEERED` artifact by `created_at`. Covered by `test_fe_mutation_forwards_active_mapped_artifact_and_invalidates_project_query`.

## 8. Open questions
- —

## 9. Manual E2E verification (post-merge)
- [ ] Chạy training `xgboost` và `random_forest` trên `transaction_data_100k_full` với Postgres + BullMQ + S3 thật, xác nhận RAM ổn định không swap/stall (`ISS-061`).
- [ ] Chạy `rule_backtest` trên dataset có cột `timestamp` qua worker BullMQ thật, xác nhận trả kết quả bình thường không lỗi JSON (`ISS-062`).
- [ ] Tạo nhánh `MAPPED` thứ 2 trên UI và chạy Feature Engineering gồm feature `STRING`/`BOOLEAN`, xác nhận chạy đúng trên nhánh mới chọn (`ISS-063`).
- [ ] Upload plugin `svm.zip` nén từ macOS Finder (có `__MACOSX/` và `._*`), xác nhận đăng ký và training thành công (`ISS-064`).
