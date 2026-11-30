# Plan: Đưa model của `usfds-experiments` vào Model Registry dưới dạng built-in

> **Task ID:** `experiment_builtin_models` (= this file name) · **Issues:** ISS-068 (mới, tạo khi bắt đầu implement) · **Spec:** [`detection/training/suc-spec.md`](../docs/features/detection/training/suc-spec.md), [`docs/arch/modules/training-and-models.md`](../docs/arch/modules/training-and-models.md)
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Review (26-11-30)

## 1. Context (facts)
- `usfds-experiments` có 7 adapter (`usfds-experiments/src/usfds_experiments/models/__init__.py`). `xgboost`, `random_forest` đã là built-in; 5 model chưa có trong hệ thống: `ffnn` (`ffnn_model.py`), `cnn` (`cnn_model.py`, rolling behavioral matrix theo user × cửa sổ 1d…90d), `lstm` (`lstm_model.py`, sequence theo user, fallback `TabularLSTM`), `gnn_temporal`, `gnn_bipartite` (`gnn_models.py`, PyG `SAGEConv`/`GATConv`/`GCNConv`/`HeteroConv`). Code experiments dùng polars + torch (+ torch_geometric).
- Input của model là artifact `FEATURE_ENGINEERED` giữ nguyên `event_id`, `user_id`, `timestamp` (`INV-009`); trainer nhận workspace với `train.parquet`/`test.parquet` đầy đủ cột (`usfds-core/src/usfds_core/services/training/workspace.py:40-47`). Chuẩn hoá thuộc về từng model → CNN/LSTM/GNN **khớp kiến trúc**.
- Chỗ lệch duy nhất nằm ở cài đặt built-in hiện có:
  - `BuiltinModelTrainer.train` bỏ identifier trước khi fit (`builtin_trainer.py`, `_fit_and_transform_features`).
  - Nhánh chấm điểm `joblib` (`usfds-core/src/usfds_core/services/inference/executor.py:756-795`) chạy `run_feature_transformations` (bỏ cột non-ML) rồi `predict_proba(X)` từng dòng. Riêng nhánh plugin (`executor.py:262-356`) đã đưa nguyên DataFrame FE của batch (chỉ bỏ label) cho model.
- Built-in hardcode ở 3 nơi (trái `P-02`): seed `usfds-server/src/usfds_server/dependencies.py:34-79`, factory `usfds-core/src/usfds_core/services/training/models/trainer_factory.py:24-31`, `training_service.py:622`.
- Compute routing: `_extract_plugin_framework` chỉ đọc framework của `SCRIPT` (`training_service.py:136-146`); `ComputeSelectionPolicy` đã route token `pytorch`/`pyg` sang `dl-pytorch-gpu`/`dl-pyg-gpu` khi `plugin_framework` có giá trị (`compute_policy.py:41-43, 81-102`). Built-in DL hiện sẽ rơi về `tabular-sklearn` (image Modal không có torch, `usfds-infra/src/usfds_infra/compute/modal_images.py:13-20`).
- Remote chỉ upload tên file cố định; `model.joblib`, `metrics.json`, `eval_predictions.parquet`, `artifact_manifest.json` đã có (`routing_dispatcher.py:12-26`).
- `INV-016`: pandas bị cấm trong file mới; `PANDAS_IMPORT_ALLOWLIST` chỉ được thu nhỏ (`usfds-core/tests/test_architecture_guards.py:183-224`). `torch`/`torch-geometric` không có trong `usfds-core/pyproject.toml` lẫn venv test core; `deploy/Dockerfile.worker` cài `--only main`.

## 2. Goal, scope verdict & non-goals
- **Goal:** XGBoost/RF có tùy chọn `auto` xử lý mất cân bằng như experiments; 5 model `ffnn`, `cnn`, `lstm`, `gnn_temporal`, `gnn_bipartite` xuất hiện trong Model Registry như built-in global, train được (local/queue/remote) và chấm điểm được trong Detection; danh mục built-in có một nguồn duy nhất.
- **Scope:** OK (1 issue ISS-068, 4 milestone).
- **Non-goals / omitted:**
  - Không sửa `usfds-experiments` (giữ tái lập kết quả thesis); parity kiểm bằng E2E thủ công (§9).
  - Lịch sử khi chấm điểm = **chỉ trong batch**. Không lưu "history tail" từ tập train (user quyết định 26-11-30).
  - **Không có tập validation** (user quyết định 26-11-30): artifact đã tách sẵn train/test; model train số epoch cố định, không early stopping.
  - Không làm SHAP/explainability cho DL; không đổi UI (Training Wizard render form từ `hyperparameter_schema`, `TrainingWizardView.tsx:212-220`).
  - Không thêm guard `required_roles` trên UI; trainer fail-fast thay thế.
- **Assumptions:**
  - Dùng **pandas** cho dựng feature/sequence/graph (quyết định của user 26-11-30), gom vào **1 file** → +1 entry ngoại lệ trong allowlist `INV-016`, ghi nợ ISS-055.
  - `torch`, `torch-geometric` (PyG ≥ 2.3 thuần Python, không cần `torch-scatter`) là **extra tùy chọn** `usfds-core[dl]`, `[gnn]` + có trong dev group để `./scripts/test.sh core` chạy thật. Import torch lazy → không có torch thì phần còn lại vẫn chạy.
  - UUID cố định tiếp dãy `…0003`–`…0007`; seed idempotent theo `model_id` (DB cũ tự có thêm 5 model, RF/XGB không bị ghi đè).

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
Danh mục built-in một nguồn (`P-02`):
```mermaid
flowchart LR
    CAT["builtin_catalog.BUILTIN_MODEL_CATALOG"] --> SEED["server seed_builtin_models()"]
    CAT --> FAC["ModelTrainerFactory.create_trainer()"]
    CAT --> REG["TrainingService.register_builtin_model()"]
    CAT --> FW["TrainingService._extract_plugin_framework()"]
    FW --> POL["ComputeSelectionPolicy: pytorch to dl-pytorch-gpu, pyg to dl-pyg-gpu"]
    FAC -->|"importlib lazy"| TR["deep.trainers: FFNN / CNN / LSTM / GNNTemporal / GNNBipartite"]
```

Train → chấm điểm theo DataFrame (`frame_model_joblib`):
```mermaid
sequenceDiagram
    participant Exec as TrainingRunExecutor
    participant Tr as deep.trainers.*Trainer
    participant S3 as Storage
    participant Inf as BatchInferenceExecutor
    participant FM as FrameScoringModel (model.joblib)

    Exec->>Tr: train(workspace, target, hparams, non_ml_columns)
    Tr->>Tr: "load train/test FE (identifiers kept)"
    Tr->>Tr: "build features/sequence/graph (frame_features), fit network on train only, fixed epochs"
    Tr->>Tr: "score test with train history, write metrics.json + eval_predictions"
    Tr-->>Exec: "model.joblib = FrameScoringModel, artifact_format=frame_model_joblib"
    Exec->>S3: "upload + artifact_manifest.json (framework pytorch / pyg)"
    Inf->>S3: read manifest, model.joblib
    Inf->>FM: "predict_proba_frame(batch FE DataFrame, label dropped)"
    FM-->>Inf: "probs aligned to input rows"
    Inf->>Inf: "validate len + finite in [0,1], then hybrid rules decision"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Catalog | `BuiltinModelSpec(model_id, model_name, aliases, display_name, description, framework, trainer_ref "module:Class", default_hyperparameters, hyperparameter_schema, required_roles)`; `get_builtin_spec(name)` tra cả alias. RF/XGB giữ nguyên UUID + hyperparameter hiện tại; `BUILTIN_RANDOM_FOREST_ID`/`BUILTIN_XGBOOST_ID` vẫn export từ `dependencies.py` (tests đang dùng). | Thêm built-in sau này = thêm 1 entry. Lazy `importlib` để import factory không kéo torch. |
| Artifact (`C3`) | Giá trị mới `artifact_format="frame_model_joblib"`, `primary_artifact="model.joblib"`, `framework ∈ {pytorch, pyg}`. Object có `predict_proba_frame(df) -> np.ndarray` và tự chứa toàn bộ preprocessing (không ghi `preprocessor.joblib` riêng → inference không áp 2 lần). State dict lưu trên CPU. | Mở rộng `C3` bằng 1 format, các format cũ không đổi. |
| Inference | Nhánh mới trong `executor.py` giống nhánh plugin: áp `dataset_pipeline` nếu có, bỏ cột label, gọi `predict_proba_frame`, fail-fast nếu độ dài lệch hoặc giá trị không hữu hạn / ngoài [0,1]. In-process, không subprocess (code trong core, không phải user code → không cần sandbox `INV-004`). | Model thấy identifier + toàn batch. |
| XGBoost / RF | `scale_pos_weight="auto"` → `n_neg/n_pos` của train; `class_weight="auto"` → `"balanced"` nếu `n_neg/n_pos > 2` ngược lại `None`. Opt-in: default hyperparameters giữ nguyên; `hyperparameter_schema` thêm 2 tham số (enum). | Giống experiments; RF/XGB cũ không đổi kết quả. |
| Training | Trainer DL kế thừa `BaseTrainer`; chỉ có train/test, train số epoch cố định, không early stopping. Feature ngữ cảnh dựng trên train∪test sắp theo thời gian (chỉ dùng cột feature, không dùng label); loss/scaler chỉ fit trên train. Tách helper ghi `metrics.json`/`eval_predictions.parquet` từ `BuiltinModelTrainer._evaluate_and_save` để dùng lại `MetricEvaluator`. | Giống giao thức experiments; metrics cùng công thức `INV-013`. |
| Columns / labels | Role cột qua `resolve_canonical_column` (`INV-010`); label phải là {0,1} hữu hạn, sai thì `ValueError` (không ép về 0). Cột `non_ml_columns` bị loại khỏi vector tabular, lưu trong model để inference dùng lại. | `C4`. |
| Required roles | `cnn`, `gnn_temporal`, `gnn_bipartite` cần `user_id` + `timestamp` → thiếu thì `ValueError` tiếng Việt, run `FAILED`. `lstm` thiếu thì fallback `TabularLSTM`. | Giống `required_roles` của experiments. |
| pandas (`INV-016`) | Chỉ `deep/frame_features.py` import pandas (load parquet, rolling CNN, sequence LSTM, graph edges GNN); `networks.py`, `frame_models.py`, `trainers.py` không import pandas. +1 entry allowlist có comment `ISS-068 exception (user-approved 26-11-30), tracked in ISS-055`. | Ngoại lệ có chủ đích, giới hạn 1 file. |
| Compute (`P-03`) | `_extract_plugin_framework` trả `spec.framework` cho `BUILTIN` → policy route `ffnn/cnn/lstm` → `dl-pytorch-gpu`, `gnn_*` → `dl-pyg-gpu`, RF/XGB → `None` (giữ hành vi cũ). | Không đổi policy, chỉ cấp input. |
| Config / Deps | `usfds-core/pyproject.toml`: extras `dl = [torch]`, `gnn = [torch, torch-geometric]` + dev group; `poetry.lock` cập nhật. `deploy/Dockerfile.{worker,server}`: `pip install` torch CPU + torch-geometric. Không thêm env var. | Không thêm dependency bắt buộc. |
| API / RBAC / Schema | Không đổi endpoint, permission, schema DB. Built-in mới là `project_id IS NULL`, sửa bằng `model_builtin:manage` như hiện tại. | — |

### Edge cases, concurrency & failure handling
- Batch chỉ có 1 giao dịch/user: CNN/LSTM/GNN vẫn chấm được (cửa sổ/sequence/graph rỗng → feature 0, chuỗi độ dài 1). Ghi rõ trong description của model là chất lượng giảm khi batch ngắn.
- Timestamp null/không parse được: fail-fast (giống `to_epoch_seconds` của experiments), không ép về epoch 0.
- Thứ tự dòng: mọi `predict_proba_frame` trả xác suất theo đúng thứ tự dòng input (sequence/graph sort nội bộ rồi khôi phục chỉ số gốc).
- Thiếu torch / torch-geometric khi train hoặc chấm điểm: `RuntimeError` nêu rõ extra cần cài; training run `FAILED`, detection job `FAILED`, không crash worker.
- Train chỉ có 1 lớp: `ValueError` rõ ràng (cần đủ 2 lớp).
- Redelivery queue: trainer thuần hàm trên workspace, idempotent như built-in hiện tại (`INV-008`).
- Bộ nhớ: dựng feature bằng pandas trên toàn train∪test (giống built-in RF/XGB đang load cả file). Không làm OOM tệ hơn RF/XGB; DataLoader theo batch.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `usfds-core/src/usfds_core/services/training/models/builtin_catalog.py` | M1 | catalog + `get_builtin_spec` |
| create | `usfds-core/src/usfds_core/services/training/models/deep/__init__.py` | M1 | |
| create | `usfds-core/src/usfds_core/services/training/models/deep/frame_features.py` | M1–M3 | file duy nhất import pandas |
| create | `usfds-core/src/usfds_core/services/training/models/deep/networks.py` | M1–M3 | `TabularFFNN`, `FraudCNN2D`, `TransactionLSTM`, `TabularLSTM`, builder PyG (lazy) |
| create | `usfds-core/src/usfds_core/services/training/models/deep/frame_models.py` | M1–M3 | `FrameScoringModel` + 5 model |
| create | `usfds-core/src/usfds_core/services/training/models/deep/trainers.py` | M1–M3 | 5 trainer |
| create | `usfds-core/tests/training/test_builtin_catalog.py` | M1 | |
| create | `usfds-core/tests/training/test_deep_builtin_trainers.py` | M1–M3 | |
| create | `usfds-core/tests/test_frame_model_inference.py` | M1 | |
| create | `docs/issues/11-30-2026.md` | M1 | ISS-068 |
| modify | `usfds-core/src/usfds_core/services/training/models/trainer_factory.py` | M1 | nhánh BUILTIN dùng catalog |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | `register_builtin_model`, `_extract_plugin_framework` |
| modify | `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py` | M1, M4 | tách helper ghi metrics; `auto` imbalance (M4) |
| modify | `usfds-core/tests/training/test_builtin_trainer.py` | M4 | append test `auto` |
| modify | `usfds-core/src/usfds_core/services/inference/executor.py` | M1 | nhánh `frame_model_joblib` |
| modify | `usfds-core/tests/test_architecture_guards.py` | M1 | +1 entry allowlist pandas |
| modify | `usfds-core/pyproject.toml`, `usfds-core/poetry.lock` | M1 | extras + dev group |
| modify | `usfds-server/src/usfds_server/dependencies.py` | M4 | hot-spot: thân `seed_builtin_models` lặp catalog; giữ 2 hằng UUID |
| modify | `usfds-server/tests/test_training_api.py` | M4 | append test |
| modify | `deploy/Dockerfile.worker`, `deploy/Dockerfile.server` | M4 | cài torch CPU + torch-geometric |
| modify | `docs/arch/modules/training-and-models.md`, `docs/arch/02-data-and-lifecycle-flows.md` | M4 | danh sách BUILTIN, `C3` format mới (`INV-015`) |
| modify | `docs/issues/README.md`, `.plan/BOARD.md` | PR time | process files |
| migration | — | — | không đổi schema |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No. `pluggable_graph_engine_and_age` / `pluggable_olap_engine_and_clickhouse` (Review) sở hữu `usfds-infra/{graph,analytics}/**`, không chạm training/inference. `docs_dashboard_architecture_review` (In progress) chỉ web docs. |
| C2 | Hot-spot files touched | `usfds-server/src/usfds_server/dependencies.py` (chỉ sửa thân `seed_builtin_models`, không động phần khác) |
| C3 | Schema change | No |
| C4 | Public contract change | Yes (bổ sung): `C3` thêm `artifact_format="frame_model_joblib"` → consumer: `BatchInferenceExecutor` (sửa trong task). REST không đổi; `GET /v1/training/models` trả thêm 5 bản ghi. |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | No | Built-in mới global `project_id IS NULL`, dùng lại luật `model_builtin:manage` sẵn có. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes (nhẹ) | Trainer chỉ đọc/ghi workspace; remote vẫn dùng presigned URL với tên file sẵn có. Code model nằm trong core (không phải user code) → chạy in-process như RF/XGB. |
| Principles (`P-NN`) | Yes | `P-02`: catalog một nguồn thay 3 chỗ hardcode. `P-03`: training vẫn là job tự chứa, route GPU qua policy. `P-04`: không thêm engine vào core (torch/PyG là thư viện ML ở ranh giới fit/predict, lazy import). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | `INV-005`: trainer không chạm DB. `INV-016`: **ngoại lệ có chủ đích** +1 file pandas (`deep/frame_features.py`), các file còn lại không import pandas; ghi nợ ISS-055. Không đổi schema. |
| Queue / Delete / Concurrency (`INV-008,011,012`) | No | Không đổi payload job; trainer idempotent. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | `C3` thêm 1 format, format cũ giữ nguyên. `INV-009`: scaler/loss chỉ fit trên train, label không dùng để dựng feature, non-ML loại khỏi vector. `INV-010`/`C4`: role qua `resolve_canonical_column`, label fail-fast. `INV-013`: metrics qua `MetricEvaluator` chung; quyết định hybrid không đổi. |
| Architecture Doc-Sync (`INV-015`) | Yes | `modules/training-and-models.md` (§1 danh sách BUILTIN, §3 `C3` format mới, catalog), `02-data-and-lifecycle-flows.md` (`C3`). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_catalog_is_single_source_for_factory_and_registration` (`usfds-core/tests/training/test_builtin_catalog.py`) | catalog 7 entry | gọi factory + `register_builtin_model` với mọi name/alias; với tên lạ | trả đúng trainer class / tạo Model; tên lạ → `ValueError` | ISS-068, `P-02` |
| M1 | `test_importing_catalog_and_factory_does_not_import_torch` (cùng file) | subprocess sạch | import factory + catalog | `torch` không có trong `sys.modules` | ISS-068 |
| M1 | `test_compute_policy_routes_deep_builtins_to_dl_profiles` (cùng file) | Model BUILTIN `ffnn`, `gnn_temporal`, `random_forest` | `resolve(auto)` | `dl-pytorch-gpu` / `dl-pyg-gpu` / `tabular-sklearn` (không đổi) | `P-03` |
| M1 | `test_ffnn_builtin_writes_frame_model_artifact_and_metrics` (`usfds-core/tests/training/test_deep_builtin_trainers.py`) | parquet FE tổng hợp (có `user_id`, `timestamp`, cột chuỗi) | `TrainingRunExecutor.run` model `ffnn` | `model.joblib`, manifest `artifact_format=frame_model_joblib`, `framework=pytorch`, `metrics.json` theo `MetricEvaluator` | ISS-068, `C3` |
| M1 | `test_deep_trainer_fits_preprocessing_on_train_only` (cùng file) | test chứa giá trị cực lớn | train `ffnn` | thống kê scaler chỉ từ train | `INV-009` |
| M1 | `test_deep_trainer_rejects_non_binary_labels` (cùng file) | label chứa `2` / null | train | `ValueError`, không ép về 0 | `INV-010` |
| M1 | `test_frame_model_inference_receives_identifiers_without_label` (`usfds-core/tests/test_frame_model_inference.py`) | artifact `frame_model_joblib` là model giả ghi lại input | `BatchInferenceExecutor.run` | model nhận `user_id`, `timestamp`, không có label; xác suất đúng thứ tự dòng | ISS-068 |
| M1 | `test_frame_model_inference_fails_on_invalid_probabilities` (cùng file) | model giả trả NaN / sai độ dài | run | job `is_success=False`, lỗi rõ ràng | ISS-068 |
| M1 | `test_pandas_imports_limited_to_allowlist` (có sẵn) | +1 entry | chạy guard | xanh; không file DL nào khác import pandas | `INV-016` |
| M2 | `test_cnn_requires_user_and_timestamp` | FE không có `user_id` | train `cnn` | `ValueError` tiếng Việt | ISS-068 |
| M2 | `test_cnn_rolling_features_are_causal` | 1 user, 3 giao dịch | dựng feature rồi thêm giao dịch tương lai | feature của dòng cũ không đổi | `INV-009` |
| M2 | `test_lstm_sequence_scores_restore_input_row_order` | batch xáo trộn nhiều user | `predict_proba_frame` | kết quả = chấm điểm từng dòng sau khi sort rồi map lại | ISS-068 |
| M2 | `test_lstm_falls_back_to_tabular_without_user_timestamp` | FE không có `user_id` | train + chấm điểm | thành công bằng `TabularLSTM` | ISS-068 |
| M2 | `test_cnn_and_lstm_train_then_batch_inference_end_to_end` | FE tổng hợp | train → `BatchInferenceExecutor` | xác suất hữu hạn ∈ [0,1], đủ số dòng | ISS-068 |
| M3 | `test_temporal_graph_edges_only_point_forward_in_time` | 1 user, 4 giao dịch | dựng edge | mọi edge src.time ≤ dst.time, ≤ `max_prev_k` | `INV-009` |
| M3 | `test_bipartite_graph_has_no_future_edges` | train + test | dựng graph cho train | không edge nào tới giao dịch test | `INV-009` |
| M3 | `test_gnn_models_train_then_batch_inference_end_to_end` | FE tổng hợp | train `gnn_temporal` (graphsage) + `gnn_bipartite` → inference | thành công, manifest `framework=pyg` | ISS-068 |
| M4 | `test_xgboost_auto_scale_pos_weight_uses_train_imbalance_ratio` (`usfds-core/tests/training/test_builtin_trainer.py`) | train 90 âm / 10 dương | train `xgboost` với `scale_pos_weight="auto"` | `model.scale_pos_weight == 9.0` | ISS-068 |
| M4 | `test_random_forest_auto_class_weight_balanced_when_imbalanced` (cùng file) | train 90 âm / 10 dương; và 50/50 | `class_weight="auto"` | `"balanced"`; và `None` | ISS-068 |
| M4 | `test_seed_registers_full_builtin_catalog_idempotently` (`usfds-server/tests/test_training_api.py`) | DB mới | seed 2 lần, `GET /v1/training/models` | đúng 7 BUILTIN, không trùng; RF/XGB giữ UUID `…0001/…0002` | ISS-068 |
| M4 | `test_train_ffnn_builtin_via_api_completes` (cùng file) | project + artifact FE | `POST` training run `ffnn` (local) | run `COMPLETED`, version `CANDIDATE` | ISS-068 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Catalog + contract `frame_model_joblib` + FFNN** (core): catalog một nguồn, nhánh inference mới, FFNN train/chấm điểm được.
  - [x] [docs] Tạo `docs/issues/11-30-2026.md` (ISS-068)
  - [x] [tests] Viết test M1 ở §5; xác nhận fail đúng lý do
  - [x] [core] `pyproject.toml` extras `dl`/`gnn` + dev group; `poetry lock`
  - [x] [core] `builtin_catalog.py` (7 spec; RF/XGB giữ nguyên hyperparameter hiện tại)
  - [x] [core] `trainer_factory.py`, `training_service.py` (`register_builtin_model`, `_extract_plugin_framework`) dùng catalog
  - [x] [core] `deep/frame_features.py` (load, role, label, tabular preprocessing), `deep/networks.py` (`TabularFFNN`), `deep/frame_models.py` (`FrameScoringModel`, `FFNNFrameModel`), `deep/trainers.py` (`FFNNTrainer`)
  - [x] [core] Tách helper ghi metrics trong `builtin_trainer.py`
  - [x] [core] Nhánh `frame_model_joblib` trong `inference/executor.py`
  - [x] [tests] +1 entry `PANDAS_IMPORT_ALLOWLIST` có comment
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — CNN + LSTM** (core)
  - [x] [tests] Viết test M2
  - [x] [core] Rolling behavioral matrix + sequence builder trong `frame_features.py`; `FraudCNN2D`, `TransactionLSTM`, `TabularLSTM`; frame model + trainer
  - [x] [verify] `./scripts/test.sh core`
- [x] **M3 — GNN temporal + bipartite** (core)
  - [x] [tests] Viết test M3
  - [x] [core] Graph builder trong `frame_features.py`; builder PyG lazy (`graphsage`/`gat`/`gcn`, `HeteroConv`); frame model + trainer
  - [x] [verify] `./scripts/test.sh core`
- [x] **M4 — XGB/RF auto, seed, deploy, docs** (core, server, deploy, docs)
  - [x] [tests] Viết test M4
  - [x] [core] `auto` cho `scale_pos_weight` / `class_weight` trong `builtin_trainer.py`; schema trong catalog
  - [x] [server] `seed_builtin_models` lặp catalog
  - [x] [infra] `deploy/Dockerfile.{worker,server}` cài torch CPU + torch-geometric
  - [x] [docs] `docs/arch/modules/training-and-models.md`, `02-data-and-lifecycle-flows.md` (`[26-11-30]`)
  - [x] [verify] `./scripts/test.sh core infra server worker web`; `usfds-review`

Checkpoint log (the agent appends one line per finished milestone):
- 26-11-30 M1 done: core `258 passed, 15 skipped`; notes: catalog thêm M2/M3 entries theo milestone; `validate_probabilities` đặt trong `frame_models.py` để inference không import trainer; `import_torch()` trên macOS nạp xgboost trước torch + `set_num_threads(1)` (workaround SIGSEGV từ experiments).
- 26-11-30 M2 done: core `264 passed, 15 skipped`; notes: CNN chấm test với train làm history (giống experiments), LSTM không dùng history (giống experiments: sequence chỉ trong split); sửa lỗi epoch của cột datetime64 trong `to_epoch_seconds` (test causal bắt được); 100k dòng dựng behavior matrix ~0.8 s.
- 26-11-30 M3 done: core `274 passed, 15 skipped`; notes: GNN `pos_weight=auto` = sqrt(n_neg/n_pos) như experiments; edge temporal giữ điều kiện thời gian + split (history → batch) thay cho so sánh chỉ số dòng của experiments (tương đương khi dữ liệu sort theo thời gian, đúng với batch thứ tự tùy ý); user profile bipartite lấy từ history khi có, ngược lại từ chính batch; full-batch, số epoch cố định, bỏ ReduceLROnPlateau (cần val).
- 26-11-30 M4 done: core `277 passed, 15 skipped`, infra `63 passed`, server `80 passed`, worker `14 passed`, web `120 passed`; notes: test server có sẵn `test_training_router_builtin_and_plugin_models_lifecycle` đổi assert số model `3` → `len(BUILTIN_MODEL_CATALOG) + 1`; thêm torch vào dev group của server (test FFNN qua API); lock infra/worker chỉ thêm metadata extras; cập nhật thêm `03-system-invariants.md` (ghi ngoại lệ INV-016). Sau review: import torch qua `networks` trước khi unpickle frame model, prefix sum theo từng user (độ chính xác std), fail-fast khi batch thiếu cột vai trò, chuẩn hoá khoá user `123.0`→`123`, `online_inference` fail-fast với frame model (`TODO: ISS-068`).

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/inference/executor.py:761-781` (M1): nhánh `frame_model_joblib` — bỏ label theo alias, áp `dataset_pipeline`, validate xác suất; sai ở đây = điểm sai cho cả batch Detection.
- `usfds-core/src/usfds_core/services/training/models/deep/trainers.py:77-114` (M1–M3): template train; metrics test được tính với `history=train_x` (CNN/GNN thấy lịch sử train) trong khi Detection chỉ có batch → PR-AUC trong registry có thể lạc quan hơn thực tế cho CNN/GNN (review RISK, cần quyết định §8).
- `usfds-core/src/usfds_core/services/training/models/deep/frame_features.py:318-399` (M2): rolling `[t-w, t)` + two-pointer distinct + prefix sum theo user; đã đối chiếu brute-force trong review.
- `usfds-core/src/usfds_core/services/training/models/deep/frame_features.py:401-470` (M3): edge temporal (thời gian + split thay cho chỉ số dòng) và user profile bipartite (history nếu có, ngược lại từ batch).
- `usfds-core/src/usfds_core/services/training/models/builtin_trainer.py:77-83, 390-398, 434-437` (M4): `auto` imbalance; chuỗi số (`"2.5"`) được ép float, chuỗi khác `auto` không phải số → lỗi.
- `usfds-server/src/usfds_server/dependencies.py:35-58` (M4): seed chỉ chèn bản ghi thiếu → DB cũ giữ schema RF/XGB cũ, không thấy tùy chọn `auto` trên UI (review RISK, §8).

## 8. Open questions
- Đã trả lời 26-11-30: (1) không lưu history tail; (2) có thêm `auto` cho XGB/RF; (3) có thêm torch + torch-geometric vào dev group core; không dùng tập validation.
- (Sau review) Metrics eval của CNN/GNN có nên tính với `history=None` để khớp Detection (chỉ trong batch) thay vì giống experiments không?
- (Sau review) Seed có nên cập nhật `hyperparameter_schema`/`description` của built-in hệ thống trên DB cũ không?

## 9. Manual E2E verification (post-merge)
- [ ] Parity: chạy cùng dataset (`e-commerce-fraud`) qua `usfds-experiments` và qua hệ thống cho `ffnn`, `cnn`, `lstm`, `gnn_temporal`; PR-AUC chênh lệch ≤ 0.02.
- [ ] Remote Modal: train `ffnn` (`dl-pytorch-gpu`) và `gnn_bipartite` (`dl-pyg-gpu`) với `compute_target=auto`, run `COMPLETED`, artifact tải về chấm điểm được.
- [ ] Queue mode trên PostgreSQL + BullMQ: train `lstm` qua worker image mới, rồi Detection job dùng version `APPROVED`.
