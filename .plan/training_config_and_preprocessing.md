# Plan: Training Config, Per-Run Preprocessing & Hyperparameters

> **Task ID:** `training_config_and_preprocessing` · **Issues:** ISS-077 · **Spec:** `docs/features/detection/training/suc-spec.md`
> **Conflict verdict:** PARALLEL-SAFE (Đợt 1 song song với `detection_decision_engine`) · **Status:** Approved (26-12-18)

## 1. Context (facts)
- `BuiltinModelTrainer._fit_and_transform_features` (`usfds-core/src/usfds_core/services/training/models/builtin_trainer.py:192-265`) và `TabularEncoder` (`usfds-core/src/usfds_core/services/training/models/deep/frame_features.py:135-192`) đang đóng cứng `SimpleImputer(median) + StandardScaler + OneHotEncoder(max_categories=32)`, bỏ qua 5 nhóm kỹ thuật tiền xử lý vốn đã có sẵn trong `PreprocessingPipelineBuilder` (`usfds-core/src/usfds_core/services/preprocessing/pipeline_builder.py:38-163`).
- `BUILTIN_MODEL_CATALOG` (`usfds-core/src/usfds_core/services/training/models/builtin_catalog.py:49-215`) mới khai báo tập siêu tham số tối thiểu cho 7 built-in models và chưa có cấu hình validation split / early stopping.
- `TrainingRunConfig` (`usfds-core/src/usfds_core/domain/schemas/training_config.py:6-18`), `TrainingRunPayload` (`usfds-core/src/usfds_core/domain/schemas/training_payload.py:6-25`), `TrainingRun` (`usfds-core/src/usfds_core/domain/entities/model.py:60-90`) và bảng `training_runs` (`usfds-infra/src/usfds_infra/database/tables/model.py:96-142`) chưa có trường `preprocessing_config` và `selected_features`.
- `BASE_TRAINING_DEPS` (`usfds-infra/src/usfds_infra/compute/modal_images.py:4-11`) chưa cài `imbalanced-learn` và `category-encoders` cho container Modal khi chạy resampling hoặc binary encoding từ xa.
- `TrainingWizardView.tsx` (`usfds-web/src/components/modules/model/TrainingWizardView.tsx:42-250`) chưa có UI chọn tiền xử lý, feature ablation hay phân nhóm siêu tham số Cơ bản/Nâng cao; nút Clone ở `TrainingRunDetailView.tsx:184-187` mới truyền `modelId` và `artifactId`, làm mất toàn bộ config cũ.

## 2. Goal, scope verdict & non-goals
- **Goal:** Cho phép cấu hình đầy đủ 5 nhóm tiền xử lý, feature ablation, siêu tham số Cơ bản/Nâng cao, temporal-tail validation + early stopping và Clone toàn phần theo từng `TrainingRun`, lưu bất biến trên DB và đóng gói chuẩn Contract `C3` để inference tự động khớp 100%.
- **Scope:** OK
- **Non-goals / omitted:**
  - Không làm AutoML / Optuna (`ISS-039`), không làm batch runner chạy nhiều seed/grid search trong một bấm.
  - Không mở lại bước `PRE_PROCESSED` trong UI Data Management (giữ nguyên kiến trúc 2 tầng `INV-009`).
  - Không sửa `usfds-experiments/` và không can thiệp logic nội bộ của `SCRIPT` plugin (chỉ truyền `preprocessing_config` và `selected_features` vào `workspace/config.json`).
- **Assumptions:**
  - Contract `TrainingRunResponse.preprocessing_config` và `TrainingRunResponse.selected_features` được khóa tên trường chính xác để Task `model_comparison` (`ISS-078`, Đợt 2) sử dụng trực tiếp.
  - `category-encoders` và `imbalanced-learn` đã có sẵn trong `usfds-core/pyproject.toml:15-16`.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
flowchart LR
    FE["FEATURE_ENGINEERED\n(train / test parquet)"] --> ABL["Feature Subset\n(selected_features)"]
    ABL --> VAL["Temporal-Tail Val Split\n(optional val_ratio)"]
    VAL --> FIT["Train-only Preprocessing\n(Impute + Clip -> Scale + Encode -> DimRed)"]
    FIT --> RES["Train-only Resampling\n(tabular & FFNN only)"]
    RES --> MOD["Estimator Fit\n(Basic/Adv Hyperparams + EarlyStopping)"]
    MOD --> C3["Bundle C3\n(model + transform-only preprocessor)"]
    C3 --> INF["BatchInferenceExecutor\n(exact transform parity)"]
```

```mermaid
sequenceDiagram
    participant UI as TrainingWizardView
    participant API as "training_router.py"
    participant SVC as TrainingOrchestrationService
    participant DISP as "Worker / Modal"
    participant EXEC as TrainingRunExecutor
    UI->>API: "POST /api/v1/training/runs (preprocessing_config, selected_features, hyperparams)"
    API->>SVC: "prepare_and_dispatch()"
    SVC->>SVC: "Validate resampling vs model & save TrainingRun"
    SVC->>DISP: "TrainingRunPayload"
    DISP->>EXEC: "run(payload)"
    EXEC-->>SVC: "TrainingRunResult (metrics + preprocessor.joblib / FrameModel)"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Schema DTO | `TrainingPreprocessingConfig` trong `usfds-core/src/usfds_core/domain/schemas/training_config.py` gồm 6 khối: `imputation` (`numeric_strategy`: `median`/`mean`/`constant`, `categorical_strategy`: `most_frequent`/`constant`, fill values), `outlier_clipping` (`enabled`, `lower_percentile`, `upper_percentile`), `scaler` (`none`/`standard`/`minmax`/`robust`/`log1p`), `categorical_encoder` (`one_hot`/`ordinal`/`binary`, `max_categories >= 2`), `dim_reduction` (`none`/`pca`/`select_k_best_mi`/`select_k_best_f2`/`rfe`, `n_components`, `k_features`), `resampling` (`none`/`smote`/`adasyn`/`random_undersampling`/`tomek_links`/`smote_tomek`/`smote_enn`, `sampling_strategy`, `random_state`), `validation` (`val_ratio` in `[0.0, 0.4]`, `early_stopping_patience`). | Bao phủ đầy đủ 5 nhóm tiền xử lý + early stopping trong một DTO có default an toàn (`None` -> tương thích 100% run cũ). |
| Anti-leakage & Model-owned Prep (`INV-009`, `C3`) | Tạo `usfds-core/src/usfds_core/services/training/preprocessing_builder.py` (0 `pandas` import — thuần NumPy/sklearn/imblearn) dùng chung cho `BuiltinModelTrainer` và `TabularEncoder`: `fit_and_transform(X_train_num, X_train_cat, y_train, ...)` trả về `(transform_only_pipeline, X_train_arr, y_train_res, summary)`. `PercentileClipper` và `SignedLog1pTransformer` nằm ở module level để `joblib` pickle/unpickle an toàn trong `BatchInferenceExecutor`. Bước Resampling chỉ chạy lúc `fit` trên train split, không bao giờ nằm trong `transform_only_pipeline`. | Bảo đảm `preprocessor.joblib` và `FrameScoringModel` dùng đúng cùng 1 pipeline transform lúc test & batch inference mà không vi phạm `INV-016`. |
| Sequence/Graph Guard | Với `cnn`, `lstm`, `gnn_temporal`, `gnn_bipartite`: chặn `resampling.method != "none"` (HTTP `400` ở `prepare_and_dispatch` + khóa và giải thích trên UI) vì oversampling phá vỡ đồ thị và chuỗi thời gian của user. Feature ablation (`selected_features`) chỉ lọc cột đầu vào bảng (`TabularEncoder`), giữ nguyên cột ngữ cảnh (`user_id`, `timestamp`, `amount`, ...) cho `FrameRoles`. | Bảo toàn tính đúng đắn học thuật cho mô hình hành vi/chuỗi/đồ thị. |
| Expanded Catalog & Validation | Mở rộng `BUILTIN_MODEL_CATALOG` (`builtin_catalog.py`) với metadata `ui_group: "basic" \| "advanced"`, `training_capabilities` (`supports_builtin_preprocessing`, `supports_resampling`, `supports_early_stopping`, `resampling_disabled_reason`), và `default_preprocessing_config` (VD: `scaler="none"` cho RF/XGBoost; `scaler="standard"` cho Deep/GNN) cho cả 7 models: `random_forest` (`min_samples_split`, `min_samples_leaf`, `max_features`, `criterion`, `bootstrap`), `xgboost` (`subsample`, `colsample_bytree`, `min_child_weight`, `gamma`, `reg_alpha`, `reg_lambda`, `max_delta_step`), `ffnn`/`cnn`/`lstm`/`gnn_temporal`/`gnn_bipartite` (`activation`, `use_batch_norm`, `optimizer`, `bidirectional`, `heads`, `aggr`, v.v.). Temporal-tail validation (`val_ratio > 0`) cắt phần đuôi theo thời gian của tập train cho `xgboost` (`eval_set` + `early_stopping_rounds`) và các mạng PyTorch/PyG (`val_loss` early stopping + restore best state). | Cho phép chạy thực nghiệm khóa luận có kiểm soát overfitting trực tiếp trên hệ thống và UI tự bật/khóa capability theo từng model (`P-02`). |
| API / RBAC | `POST /api/v1/training/runs`: thêm `preprocessing_config` và `selected_features` vào `StartTrainingRunRequest` (`training:create`). `GET /api/v1/training/models`: enrich `ModelResponse` với `training_capabilities` & `default_preprocessing_config` từ `BUILTIN_MODEL_CATALOG` (và đồng bộ `seed_builtin_models` trong `dependencies.py` khi startup). `GET /api/v1/training/runs` & `GET /api/v1/training/runs/{run_id}`: trả thêm `preprocessing_config` và `selected_features` trên `TrainingRunResponse` (hợp đồng cố định cho `ISS-078`). Thêm `GET /api/v1/training/artifacts/{artifact_id}/columns` (`training:create`, kiểm tra `project_id` qua `INV-002`) dùng helper bounded DuckDB `DESCRIBE` trong `duckdb_io.py` (`P-04`, `INV-007`) để UI lấy danh sách cột ML cho Feature Ablation. | Tôn trọng `INV-001..003`, `P-04` và `INV-007` (không đọc cả Parquet vào API). |
| Data / Schema | 1 Alembic migration thêm 2 cột JSON nullable `preprocessing_config` và `selected_features` vào `training_runs` (`usfds-infra/src/usfds_infra/database/tables/model.py`). | Giữ tương thích ngược cho toàn bộ run cũ (`NULL`). |
| Compute / Modal | Bổ sung `"imbalanced-learn>=0.12.0"` và `"category-encoders>=2.6.0"` vào `BASE_TRAINING_DEPS` trong `usfds-infra/src/usfds_infra/compute/modal_images.py:4-11`. | Tránh lỗi `ModuleNotFoundError` khi chạy SMOTE/BinaryEncoder trên Modal. |
| Web UI | `TrainingWizardView.tsx`: thêm mục Tiền xử lý (5 nhóm + Validation/Early Stopping + khóa Resampling cho CNN/LSTM/GNN), Feature Ablation (checkbox chọn cột), siêu tham số 2 tab/nhóm Cơ bản & Nâng cao (vẫn giữ JSON mode), và hỗ trợ `?cloneFromRunId=<id>` để nạp lại đủ model + artifact + features + preprocessing + hyperparams. `TrainingRunDetailView.tsx`: hiển thị tóm tắt `preprocessing_config` & `selected_features`, nút Clone truyền `cloneFromRunId`. | Phục vụ trực tiếp luồng thử nghiệm lặp lại trên UI. |

### Edge cases, concurrency & failure handling
- **Tương thích ngược (`C3`):** Các `TrainingRun` cũ (`preprocessing_config=None`, `selected_features=None`) dùng hành vi mặc định (`median + standard + one_hot(32)`). `BatchInferenceExecutor` tiếp tục chạy `preprocessor.joblib` và `FrameScoringModel` mà không cần sửa logic inference cũ (chỉ đảm bảo mọi transformer mới như `PercentileClipper`, `SignedLog1pTransformer`, `TargetColumnSelector` nằm ở top-level module trong `usfds_core.services.training.preprocessing_builder` để pickle/unpickle được ở cả Worker và Server).
- **Resampling thiểu số quá ít:** Nếu số mẫu dương `n_pos < 2`, báo `ValueError` tiếng Việt rõ ràng; nếu `2 <= n_pos <= k_neighbors`, tự động hạ `k_neighbors = max(1, n_pos - 1)` cho `SMOTE`/`ADASYN` để không crash.
- **Giảm chiều vượt số cột:** `n_components` (PCA) và `k_features` (SelectKBest/RFE) được kẹp `min(requested, actual_feature_count)` trước khi fit và ghi giá trị thực tế vào `custom_metrics["preprocessing_summary"]`.
- **Log1p với giá trị âm:** `SignedLog1pTransformer` tính `np.sign(x) * np.log1p(np.abs(x))` thay vì `np.log1p(x)` thuần để tránh sinh `NaN` ở dữ liệu âm.
- **Validation split lỗi biên:** Nếu `val_ratio > 0` nhưng tập train không đủ dòng hoặc tập val chỉ có 1 lớp khi dùng metric theo lớp, fallback an toàn sang early stopping theo `val_loss` (PyTorch/PyG) / `logloss` (XGBoost) hoặc raise `ValueError` trước khi train nếu tập train còn lại < 2 lớp.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `usfds-core/src/usfds_core/services/training/preprocessing_builder.py` | M1 | Pure NumPy/sklearn/imblearn/ce builder + picklable transformers (0 pandas) |
| modify | `usfds-core/src/usfds_core/domain/schemas/training_config.py` | M1 | Thêm `TrainingPreprocessingConfig` & sub-configs |
| modify | `usfds-core/src/usfds_core/domain/schemas/training_payload.py` | M1 | Thêm `preprocessing_config`, `selected_features` vào `TrainingRunPayload` |
| modify | `usfds-core/src/usfds_core/domain/entities/model.py` | M1 | Thêm `preprocessing_config`, `selected_features` vào `TrainingRun` |
| modify | `usfds-core/src/usfds_core/services/training/models/builtin_catalog.py` | M1 | Mở rộng Basic/Advanced hyperparams cho 7 built-in models |
| modify | `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py` | M1 | Tích hợp `preprocessing_builder`, `selected_features`, XGBoost validation/early stopping |
| modify | `usfds-core/src/usfds_core/services/training/models/deep/frame_features.py` | M1 | Cập nhật `TabularEncoder` + helper `split_train_val` theo thời gian |
| modify | `usfds-core/src/usfds_core/services/training/models/deep/networks.py` | M1 | Hỗ trợ activation/batchnorm/optimizer/bidirectional/heads/aggr + early stopping |
| modify | `usfds-core/src/usfds_core/services/training/models/deep/frame_models.py` | M1 | Lưu `net_kwargs` mở rộng trong `FrameScoringModel` để inference khớp |
| modify | `usfds-core/src/usfds_core/services/training/models/deep/trainers.py` | M1 | Truyền `preprocessing_config`, `selected_features`, validation/early stopping |
| modify | `usfds-core/src/usfds_core/services/training/executor.py` | M1 | Truyền `preprocessing_config` & `selected_features` tới `trainer.train(...)` |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | Validate resampling/ablation qua `resolve_model_training_metadata`, lưu `TrainingRun`, build `TrainingRunPayload` |
| modify | `usfds-core/src/usfds_core/services/data_management/duckdb_io.py` | M1 | Thêm `inspect_parquet_columns` (bounded DuckDB `DESCRIBE`, tái sử dụng allowlist `P-04`) |
| modify | `usfds-infra/src/usfds_infra/database/tables/model.py` | M2 | Thêm `preprocessing_config`, `selected_features` trên `TrainingRunModel` |
| modify | `usfds-infra/src/usfds_infra/database/repos/model.py` | M2 | Map 2 cột mới trong `SqliteTrainingRunRepository` |
| modify | `usfds-infra/src/usfds_infra/compute/modal_images.py` | M2 | Thêm `imbalanced-learn`, `category-encoders` vào `BASE_TRAINING_DEPS` |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_training_preprocessing_config.py` | M2 | 1 Alembic rev (one head) |
| modify | `usfds-server/src/usfds_server/dependencies.py` | M3 | Đồng bộ `hyperparameter_schema` & `default_hyperparameters` trong `seed_builtin_models` (append/sync) |
| modify | `usfds-server/src/usfds_server/schemas/training_api_schemas.py` | M3 | Mở rộng `StartTrainingRunRequest`, `ModelResponse`, `TrainingRunResponse`, thêm `ArtifactColumnsResponse` |
| modify | `usfds-server/src/usfds_server/routers/training_router.py` | M3 | Map 2 field mới + endpoint `GET /artifacts/{artifact_id}/columns` |
| modify | `usfds-web/src/types/model.ts` | M4 | Thêm types `TrainingPreprocessingConfig`, `selected_features`, `ui_group` |
| modify | `usfds-web/src/api/trainingApi.ts` | M4 | Cập nhật `startTrainingRun` + `getArtifactColumns` |
| create | `usfds-web/src/components/modules/model/TrainingPreprocessingSection.tsx` | M4 | UI 5 nhóm tiền xử lý, khóa resampling cho CNN/LSTM/GNN, Feature Ablation |
| modify | `usfds-web/src/components/modules/model/TrainingWizardView.tsx` | M4 | Tích hợp tiền xử lý, Basic/Advanced hyperparams, Clone từ `cloneFromRunId` |
| modify | `usfds-web/src/components/modules/model/TrainingRunDetailView.tsx` | M4 | Hiển thị config tiền xử lý + truyền `cloneFromRunId` khi bấm Clone |
| modify | `usfds-web/src/components/modules/model/index.ts` | M4 | Append-only export `TrainingPreprocessingSection` |
| modify | `docs/arch/04-data-model-erd.md` | M5 | Ghi chú 2 cột mới trên `training_runs` (chỉ khi sửa docs được duyệt ở PR) |
| modify | `docs/arch/modules/training-and-models.md` | M5 | Cập nhật mô tả per-run preprocessing & `C3` parity (ở PR) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | Yes: `model_comparison` (`ISS-078`, Đợt 2) đọc `preprocessing_config` và `selected_features` từ `TrainingRunResponse` |
| C1 | Modified files owned by in-progress task? | No (không trùng với `docs_dashboard_architecture_review` hoặc `detection_decision_engine`) |
| C2 | Hot-spot files touched | `usfds-web/src/components/modules/model/index.ts` (append-only) |
| C3 | Schema change | Yes: thêm 2 cột JSON nullable trên `training_runs` (1 Alembic revision) |
| C4 | Public contract change | Yes (additive optional): `StartTrainingRunRequest`, `TrainingRunResponse`, `TrainingRunPayload` |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Endpoint mới `GET /api/v1/training/artifacts/{artifact_id}/columns` dùng `get_actor_context` + `require_project_permission(..., "training:create")` và kiểm tra `dataset.project_id == project_id` trước khi đọc Parquet (`INV-002`). |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Remote compute chỉ nhận `TrainingRunPayload` + presigned URLs (`PresignedUrlStorage`); không truyền DB/S3 creds. |
| Principles (`P-NN`) | Yes | `P-02`: thêm tùy chọn thông qua registry/mapping trong `preprocessing_builder.py` và `BUILTIN_MODEL_CATALOG`, không `if/else` rải rác. `P-03`: toàn bộ fit/transform/resample chạy trong `TrainingRunExecutor` (DB-free), API chỉ đọc schema cột qua bounded DuckDB `DESCRIBE`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | `preprocessing_builder.py` hoàn toàn **0 pandas** (`INV-016`), không thêm entry vào `PANDAS_IMPORT_ALLOWLIST`. `TrainingRunExecutor` giữ 0 DB import (`INV-005`). Cột mới dùng SQLAlchemy `JSON` tương thích PostgreSQL (`INV-006`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | No | Giữ nguyên trạng thái `TrainingRunStatus` và archive-only lifecycle (`INV-011`). |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | `C1`/`INV-009`: `non_ml_columns` tiếp tục bị loại khỏi feature matrix và không bao giờ fit preprocessing trên tập test; validation split lấy phần đuôi theo thời gian của riêng tập train. `C3`: `preprocessor.joblib` và `FrameScoringModel` giữ đầy đủ transformer đã fit + cột đã chọn để inference khớp tuyệt đối. |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `docs/arch/04-data-model-erd.md` và `docs/arch/modules/training-and-models.md` trong M5 (khi merge PR). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_preprocessing_builder_supports_all_5_groups_and_inference_parity` (`usfds-core/tests/test_training_preprocessing.py`) | Mảng train/test có missing, outlier, categorical và mất cân bằng lớp | Fit với `outlier_clipping + robust + binary + pca + smote` rồi transform tập test | Resampling chỉ đổi số lượng mẫu train, `preprocessor` transform test cho cùng chiều đặc trưng và không có NaN/Inf | ISS-077, INV-009 |
| M1 | `test_sequence_and_graph_models_reject_resampling` (`usfds-core/tests/test_training_preprocessing.py`) | Model là `cnn`, `lstm`, `gnn_temporal`, hoặc `gnn_bipartite` | Gọi `prepare_and_dispatch` với `resampling.method="smote"` | Raise `ValueError` rõ ràng trước khi tạo/dispatch job | ISS-077 |
| M1 | `test_feature_ablation_and_early_stopping_in_training_executor` (`usfds-core/tests/test_training_preprocessing.py`) | Dataset `FEATURE_ENGINEERED` có 6 feature + `user_id`/`timestamp` | Chạy `TrainingRunExecutor` với `selected_features` (2 cột), `val_ratio=0.2`, `early_stopping_patience=3` cho `xgboost` & `ffnn`, sau đó chấm điểm qua `BatchInferenceExecutor` | Mô hình chỉ dùng 2 cột đã chọn, `preprocessor.joblib` / `FrameScoringModel` khớp khi inference | ISS-077, C3 |
| M2 | `test_training_run_preprocessing_roundtrip_and_modal_deps` (`usfds-infra/tests/test_model_repo.py`) | Alembic head mới nhất | Lưu `TrainingRun` với `preprocessing_config` + `selected_features` và kiểm tra `get_profile_dependencies("tabular-sklearn")` | Đọc lại nguyên vẹn 2 field JSON; `BASE_TRAINING_DEPS` chứa `imbalanced-learn` và `category-encoders` | ISS-077, INV-006 |
| M3 | `test_training_api_persists_preprocessing_and_guards_columns_endpoint` (`usfds-server/tests/test_training_api.py`) | 2 project khác nhau và 1 `FEATURE_ENGINEERED` artifact | `POST /api/v1/training/runs` kèm `preprocessing_config` + `selected_features`; gọi `/artifacts/{id}/columns` sai `project_id` | Run trả về đủ config; truy cập chéo project trả `404` (`INV-002`) | ISS-077, INV-002 |
| M4 | `test_training_wizard_preprocessing_resampling_lock_and_clone` (`usfds-web/src/components/modules/model/TrainingWizardView.test.tsx`) | Render `TrainingWizardView` với mock catalog & `?cloneFromRunId=...` | Chọn `gnn_temporal` và mở từ Clone URL | Resampling bị khóa kèm giải thích; state được prefill đầy đủ `preprocessing_config`, `selected_features` và `hyperparameters` | ISS-077 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Core preprocessing builder, catalog & early stopping** (`usfds-core`):
  - [x] [tests] Viết test M1 trong `usfds-core/tests/test_training_preprocessing.py` và chạy xác nhận fail đúng lý do
  - [x] [core] Tạo `preprocessing_builder.py` (0 pandas), mở rộng `training_config.py`, `training_payload.py`, `model.py`
  - [x] [core] Mở rộng `builtin_catalog.py` (7 models, Basic/Advanced) và nối vào `builtin_trainer.py`, `deep/*`, `executor.py`, `training_service.py`
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Persistence, Alembic migration & Modal deps** (`usfds-infra`):
  - [x] [tests] Viết test M2 trong `usfds-infra/tests/test_model_repo.py`
  - [x] [infra] Tạo 1 Alembic migration cho `training_runs`, cập nhật ORM + `SqliteTrainingRunRepository` + `modal_images.py`
  - [x] [verify] `./scripts/test.sh infra`
- [x] **M3 — Server API & artifact columns endpoint** (`usfds-server`):
  - [x] [tests] Viết test M3 trong `usfds-server/tests/test_training_api.py`
  - [x] [server] Cập nhật `dependencies.py`, `training_api_schemas.py` & `training_router.py`
  - [x] [verify] `./scripts/test.sh server worker`
- [x] **M4 — Web Training Wizard & Detail Clone** (`usfds-web`):
  - [x] [tests] Viết test M4 trong `TrainingWizardView.test.tsx` & `TrainingRunDetailView.test.tsx`
  - [x] [web] Tạo `TrainingPreprocessingSection.tsx`, cập nhật `TrainingWizardView.tsx`, `TrainingRunDetailView.tsx`, `trainingApi.ts`, `types/model.ts`
  - [x] [verify] `./scripts/test.sh web`
- [x] **M5 — Doc sync & full regression** (`docs/arch`, all packages):
  - [x] [docs] Cập nhật `docs/arch/04-data-model-erd.md` và `docs/arch/modules/training-and-models.md`
  - [x] [verify] Chạy full `./scripts/test.sh` và `usfds-review` trước Final Report

Checkpoint log:
- 26-12-18 M1 done: 332 passed, 15 skipped in 89.48s (`./scripts/test.sh core`); notes: made `category_encoders` and `imblearn` lazy imports in `preprocessing_builder.py` to preserve `test_importing_training_executor_does_not_load_heavy_unrelated_deps`
- 26-12-18 M2 done: 117 passed in 44.72s (`./scripts/test.sh infra`); notes: Alembic rev `25b0ae96afa9` (down_revision `041f9d7ba7b1`) with idempotent `existing_cols` check for legacy `create_all` DBs
- 26-12-18 M3 done: 119 passed (`server`) and 26 passed (`worker`) (`./scripts/test.sh server worker`); notes: `GET /api/v1/training/artifacts/{artifact_id}/columns`, `ModelResponse.training_capabilities`/`default_preprocessing_config`, `TrainingRunResponse` contract additive & green
- 26-12-18 M4 done: 41 files / 149 tests passed (`./scripts/test.sh web`, pretest layering & theme guards passed); notes: added `TrainingPreprocessingSection.tsx`, Basic/Advanced hyperparams, Feature Ablation selector, resampling lock for sequence/graph models, and `cloneFromRunId` prefill
- 26-12-18 M5 done: `./scripts/test.sh` PASS across all 6 packages (`core` 332 passed / 15 skipped, `infra` 117 passed, `server` 119 passed, `worker` 26 passed, `cli` 5 passed, `web` 41 files / 149 tests + 3 pretest passed), `npm run build` exit 0, `npm run lint` 0 errors; `usfds-review` verdict `APPROVE_WITH_NOTES` (3 minor fixes applied & re-verified)

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/training/preprocessing_builder.py` — 5-group train-only preprocessing (`NumericCoercer`, `CategoricalNormalizer` with `keep_empty_features=True`, `PercentileClipper`, `SignedLog1pTransformer`, `TabularModelPreprocessor`, `_apply_resampling`, zero pandas `INV-016`).
- `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py` & `deep/{frame_features,frame_models,networks,trainers}.py` — `_split_temporal_tail` / `split_train_val_frames` gated by `early_stopping_patience`, XGBoost/PyTorch/PyG early stopping, `C3` inference parity (`preprocessor.joblib` & `FrameScoringModel`).
- `usfds-infra/src/usfds_infra/database/migrations/versions/25b0ae96afa9_add_training_preprocessing_config.py` — single Alembic head adding nullable `preprocessing_config` and `selected_features` JSON columns on `training_runs` (`INV-006`).
- `usfds-server/src/usfds_server/routers/training_router.py` — `GET /api/v1/training/artifacts/{artifact_id}/columns` (`INV-002` project ownership + bounded DuckDB `DESCRIBE`) and `ModelResponse` / `TrainingRunResponse` contract (`ISS-078`).
- `usfds-web/src/components/modules/model/{TrainingPreprocessingSection,TrainingWizardView,TrainingRunDetailView}.tsx` — 5-group config UI, resampling lock for sequence/graph models, Feature Ablation selector, and `cloneFromRunId` run cloning.

## 8. Open questions
- —

## 9. Manual E2E verification (post-merge)
- [ ] Chạy local training trên dataset thực tế với `outlier_clipping + robust + binary + pca + smote` (RandomForest/XGBoost) rồi chạy Batch Inference để xác nhận điểm số & schema khớp.
- [ ] Chạy remote training trên Modal với `SMOTE` / `BinaryEncoder` để xác nhận container build và thực thi thành công với `imbalanced-learn` + `category-encoders`.
- [ ] Test tính năng Clone từ `TrainingRunDetailView` sang `TrainingWizardView` với cấu hình tùy chỉnh.
