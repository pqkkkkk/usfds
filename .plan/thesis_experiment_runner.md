# Plan: Tích hợp môi trường thực nghiệm đa nền tảng (`usfds-experiments`) vào monorepo USFDS

> **Task ID:** `thesis_experiment_runner` (= `.plan/thesis_experiment_runner.md`) · **Issues:** `ISS-060` (tạo mới trong `docs/issues/`, liên kết Notion `thesis-exp` `ISS-001`) · **Spec:** [Notion Agent Context (thesis-exp)](https://app.notion.com/p/422b99c6a950803ea8d7cc1a6d3c1685) · [Notion Experiment Board](https://app.notion.com/p/422b99c6a9508101a346dcd96dab0853) · [Notion ISS-001](https://app.notion.com/p/422b99c6a95081dc9e5cf31000be7388)
> **Conflict verdict:** `PARALLEL-SAFE` · **Status:** Done (26-11-29)

## 1. Context (facts)
- **Issue ID & Board hiện tại:** `docs/issues/README.md:87-92` đã cấp đến `ISS-059` (`ISS-054` thuộc `arch_docs_principles_english`), nên ID trống tiếp theo là `ISS-060`. Trên `.plan/BOARD.md:37`, chỉ có `docs_dashboard_architecture_review` đang `In progress (M1)` và chỉ sở hữu file trong `usfds-web/`.
- **Khoảng trống trong `usfds-core`:**
  - `usfds-core/src/usfds_core/domain/schemas/preprocessing_config.py:118-124` đã có `SplitConfig.val_size: Optional[float] = None`, nhưng `usfds-core/src/usfds_core/services/preprocessing/splitters/temporal_splitter.py:12-46` mới chỉ có `split_train_test()` (2 tập), chưa có `split_train_val_test()` (3 tập theo thời gian cho early stopping DL/GNN và threshold tuning không leakage — Notion `ISS-008`).
  - `usfds-core/src/usfds_core/services/training/evaluators/metric_evaluator.py:21-106` đã tính bộ metric chuẩn (`pr_auc`, `roc_auc`, `f1_score`, `f2_score`, `threshold_tuning_grid`, `recommended_thresholds`, `roc_curve`, `pr_curve`, `_sanitize_for_json`); việc bổ sung các metric mới đang được triển khai ở workstream khác nên `usfds-experiments` gọi thẳng `MetricEvaluator.evaluate()` và không sửa `metric_evaluator.py`.
  - `usfds-core/src/usfds_core/domain/schemas/system_metadata.py:15-68,388-502` đã có sẵn `resolve_canonical_column()` và `build_non_ml_columns()` phủ sẵn alias của cả 3 bộ dữ liệu mục tiêu (`e-commerce-fraud`, `ieee-cis` gồm `TransactionDT`/`TransactionAmt`/`card1`/`isFraud`, `creditcard-ulb` gồm `Time`/`Amount`/`Class`).
- **Đồ thị import của `usfds-core` khi cài trên Colab (`--no-deps`):**
  - `usfds-core/src/usfds_core/services/training/__init__.py:1-70` chỉ kéo theo `pydantic`, `numpy`, `pandas`, `scikit-learn`, `joblib`, `xgboost` (không import `duckdb`, `ladybug`, `shap`).
  - `usfds-core/src/usfds_core/services/preprocessing/__init__.py:1-35` kéo thêm `category_encoders` (`transformations/encoders.py:2`, `pipeline_builder.py:2`) và `imbalanced-learn` (`resampling/factory.py:2-4`, `pipeline_builder.py:3`), vẫn không import `duckdb`, `ladybug`, `shap`.
  - `usfds-core/src/usfds_core/` không dùng cú pháp chỉ có ở Python 3.12 (`type X = ...`), nên `pip install --no-deps --ignore-requires-python -e usfds-core` chạy an toàn ngay cả nếu Colab dùng Python 3.11.
- **Lỗ hổng kỹ thuật trong repo cũ `/Users/pqkkkkk/hcmus/thesis/research/ccfd-models/` cần xử lý khi port:**
  - `ccfd-models/xgboost.py:18-30` phải hack `sys.path` do trùng tên file với thư viện `xgboost`; 5 script `xgboost.py`, `random_forest.py`, `feed_forward_nn.py`, `cnn.py`, `lstm.py` đều chỉ tách 2 tập `train/test` (không có `val`), lặp lại hàm `evaluate_predictions` / `detect_column` và giả định đầu vào không có NaN/categorical (`feed_forward_nn.py:435`).
  - `ccfd-models/lstm.py:260-280,750-771`: ở chế độ chuỗi người dùng (`is_sequence_mode=True`), `build_user_sequences()` nhóm theo `user_id` nên vector `y_proba` đầu ra bị **xáo trộn thứ tự hàng** so với `test_file`, phá vỡ đối chiếu theo hàng với các model khác khi làm `ISS-008`/`ISS-009`.
  - `ccfd-models/cnn.py:175,697-698`: dùng `pl.DataFrame.rolling(period="1d")` đòi cột thời gian kiểu `Datetime` (lỗi trên epoch số của `ieee-cis`/`creditcard-ulb`) và ném `ValueError` khi thiếu `user_id` (`creditcard-ulb`).
  - `ccfd-models/gnn/build_graphs.py:82-151,257-290`: (1) hardcode hoàn toàn schema của `e-commerce-fraud-detection` (không chạy được trên `ieee-cis`); (2) **data leakage** khi fit `OneHotEncoder` (`line 145`) và `user_scaler` (`line 264`) trên toàn bộ dataset; (3) **transductive temporal leakage** trên `bipartite_graph` khi nạp cạnh `user <-> transaction` của cả `val`/`test` trong lúc train (`train_bipartite.py:188`); (4) cắt 70/10/20 lệch với 5 model kia và không set random seed (`train_bipartite.py`, `train_temporal.py`).
- **Tương thích `INV-016` (No pandas):** `usfds-core/tests/test_architecture_guards.py:177-225` chỉ quét `usfds-{core,infra,server,worker}/src`, và `temporal_splitter.py` đã nằm trong `PANDAS_IMPORT_ALLOWLIST` (`line 212`). Thêm method vào `temporal_splitter.py` không thêm file mới vào allowlist.
- **Vệ sinh repo:** `.gitmodules:1-3` đã gắn `ccfd-sample-datasets`, nhưng `.gitignore` chưa có rule chặn dataset/checkpoint nặng của `usfds-experiments/`.

## 2. Goal, scope verdict & non-goals
- **Goal:** Xây dựng package độc lập `usfds-experiments/` trong monorepo `usfds` tái sử dụng `TemporalDataSplitter`, `MetricEvaluator` và `resolve_canonical_column()` từ `usfds-core`, chuẩn hóa giao thức chống leakage (3 tập `train/val/test`, fixed `seed=42`, chuẩn `metrics.json` qua `MetricEvaluator.evaluate()` và ngưỡng tối ưu trên `val`), và port toàn bộ 7 họ mô hình (`XGBoost`, `RandomForest`, `FFNN`, `CNN`, `LSTM`, `GNN-Bipartite`, `GNN-Temporal`) để chạy thống nhất trên **Local** và **Google Colab CLI** bằng 1 lệnh (`python -m usfds_experiments.run --exp ...`).
- **Scope:** `OK` — 1 task khép kín gồm 3 milestone tuyến tính (`usfds-core` mở rộng không breaking → khung runner/env/data/colab bootstrap → port & sửa lỗi 7 model adapter + smoke tests).
- **Non-goals / omitted:**
  - Không thay đổi REST API (`usfds-server`), DB schema (`usfds-infra`), BullMQ worker (`usfds-worker`), hay UI (`usfds-web`).
  - Không triển khai cấu hình chi tiết hay chạy GPU thực nghiệm cho `ISS-002..ISS-010` trên Notion trong task này (chỉ dựng khung + `iss-001_protocol_smoke.yaml`).
  - Không sửa `./scripts/test.sh` để ép môi trường CI backend phải cài `torch`/`torch_geometric`; test của `usfds-experiments` chạy độc lập bằng `pytest usfds-experiments/tests`.
  - Không sửa `MetricEvaluator` hoặc viết thêm logic tính metric chưa hỗ trợ (do đang được triển khai ở workstream khác); `usfds-experiments` gọi trực tiếp `MetricEvaluator.evaluate()`.
  - Không triển khai `Autoencoder` (`ISS-010` trên Notion, P2) trong đợt này.
- **Assumptions:**
  - Tên package top-level là `usfds-experiments/` (nhất quán quy ước `usfds-*` trong `README.md:12`).
  - Dataset thực nghiệm (`.parquet` hoặc `.csv`) nằm ở `CCFD_DATA_DIR` (Local) hoặc Google Drive rồi `rsync` sang `/content/data` (Colab CLI).
  - Các quyết định đã chốt: tạo `ISS-060` trong `docs/issues/` (liên kết Notion `ISS-001`); `cnn` (`FraudCNN2D`) khai báo `required_roles = {"user_id", "timestamp"}` và bỏ qua (`skipped_reason: missing user_id`) trên dataset không có `user_id` như `creditcard-ulb`; Colab CLI mặc định sync kết quả sang Google Drive (`CCFD_DRIVE_SYNC_DIR`); mở rộng 26-11-29: Drive cũng là nguồn dataset mặc định (`CCFD_DRIVE_DATA_DIR`), tự `drivemount`, `--resume` khôi phục kết quả từ Drive.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
flowchart LR
    Boot["bootstrap_colab.sh / Local venv"] --> Env["env.py (Auto-detect Local vs Colab)"]
    Env --> Profiles["configs/env/{local,colab}.yaml"]
    ExpCfg["configs/exp/iss-NNN.yaml"] --> Runner["usfds_experiments.run (--resume, --smoke)"]
    Profiles --> Runner
    Runner --> Data["data.py + splits.py (resolve_canonical_column + TemporalDataSplitter)"]
    Data --> Reg["MODEL_REGISTRY (P-02: xgb, rf, ffnn, cnn, lstm, gnn_bipartite, gnn_temporal)"]
    Reg --> Eval["usfds-core: MetricEvaluator.evaluate()"]
    Eval --> Out["outputs/iss-NNN/run_key/ (metrics.json, val_probs.npy, test_probs.npy)"]
```

```mermaid
flowchart LR
    Raw["Raw CSV / Parquet"] --> Split["TemporalDataSplitter.split_train_val_test() (70/15/15)"]
    Split --> Tr["Train (fit imputer, scaler, OHE, user profile, model)"]
    Split --> Va["Val (early stopping + tune threshold t* only)"]
    Split --> Te["Test (strictly held-out evaluation)"]
    Tr -->|"fit only"| Pipe["Train-only transformers & train-only GNN edges"]
    Pipe -->|"transform / inductive eval"| Va
    Pipe -->|"transform / inductive eval"| Te
    Va -->|"t* (best_f1, best_f2)"| EvalTest["Evaluate Test @0.5 and @t* via MetricEvaluator"]
    Te --> EvalTest
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Core API (`usfds-core`) | Thêm `TemporalDataSplitter.split_train_val_test(df)` dùng `SplitConfig.val_size` (validate `test_size >= 0`, `val_size >= 0`, `test_size + val_size < 1.0`, dùng stable `mergesort` và `val_end = int(n * round(1 - test_size, 12))` để tập `test` khớp 100% với `split_train_test()`). Không sửa `MetricEvaluator` (tái sử dụng trực tiếp `MetricEvaluator.evaluate()` hiện có; các metric mở rộng sẽ tự kế thừa khi workstream metrics merge). | 100% tương thích ngược với `usfds-core`, `usfds-server`, `usfds-worker`, `usfds-web`, không xung đột với workstream metrics. Không vi phạm `INV-016` (không thêm file pandas mới). |
| Model Adapter Contract (`P-02`) | Protocol `ModelAdapter` + `MODEL_REGISTRY` (không `if/else` ở `run.py`). Mỗi adapter khai báo `name`, `required_roles: frozenset[str]` (vd `{"user_id", "timestamp"}` cho `cnn`, `gnn_bipartite`, `gnn_temporal`) và cài `run_experiment(train_file, val_file, test_file, artifact_dir, schema, hyperparameters, device, seed) -> ExperimentPrediction` (`val_prob`, `test_prob`, `train_time_sec`, `infer_latency_ms`, `extra_meta`). Khi dataset thiếu cột bắt buộc, runner ghi nhận `status: skipped` + `skipped_reason` thay vì crash. | Căn chỉnh với contract `custom-models/*/main.py:18-60`; tách hoàn toàn model khỏi IO/evaluator; kiểm tra tương thích dataset–model tự động trước khi train. |
| Canonical Data & Anti-Leakage | `data.py` dùng `resolve_canonical_column()` + `build_non_ml_columns()` (`INV-010`) để nhận diện `event_id`, `timestamp`, `amount`, `user_id`, `label` trên cả 3 bộ dữ liệu. Mọi imputer/scaler/OHE (`models/preprocessing.py`) chỉ `fit` trên `train` (xử lý NaN và high-cardinality categorical của `ieee-cis`). | Xóa bỏ hoàn toàn lặp code `detect_column` và lỗi NaN/schema hardcoding của `ccfd-models`. |
| Sửa lỗi cốt lõi từ `ccfd-models` | - **XGBoost:** đổi tên thành `xgb_model.py`, bỏ hack `sys.path`.<br>- **LSTM:** gắn `__orig_idx` trước khi nhóm chuỗi người dùng và ánh xạ `val_prob`/`test_prob` về đúng thứ tự hàng gốc.<br>- **CNN:** chuyển epoch số sang `Datetime` nội bộ cho rolling window 8×8; fit scaler chỉ trên `train` (chống leakage từ `val`/`test`).<br>- **GNN-Bipartite:** xây cạnh theo chế độ **temporal-safe inductive** (train chỉ dùng cạnh `train`; val dùng `train+val`; test dùng `train+val+test`); đặc trưng node `user` tổng hợp **chỉ từ `train`** (không hardcode cột e-commerce). | Sửa triệt để 4 lỗi làm sai lệch kết quả/leakage trong repo cũ; bảo đảm `val_probs.npy` & `test_probs.npy` của cả 7 model căn chỉnh 1-1 theo hàng cho `ISS-008`/`ISS-009`. |
| Dependency & Env Isolation | `usfds-experiments/pyproject.toml` (Local) + `requirements-colab.txt` (Colab: gồm `polars`, `pyyaml`, `pydantic`, `category-encoders`, `imbalanced-learn`, `xgboost`, `scikit-learn`, `joblib`, **không** chứa `torch`). `bootstrap_colab.sh` cài `pip install --no-deps --ignore-requires-python -e usfds-core` + `torch_geometric` khớp bản Torch sẵn có của Colab. Biến môi trường: `CCFD_ENV` (`auto\|local\|colab`), `CCFD_DATA_DIR`, `CCFD_OUTPUT_DIR`, `CCFD_DRIVE_SYNC_DIR`. | Không cài đè CUDA Torch trên Colab; không kéo `duckdb`/`ladybug`/`shap`/`pyarrow>=26`; tránh lỗi `ModuleNotFoundError: category_encoders` do `preprocessing/__init__.py` eager-import. |
| Output Schema (`metrics.json`) | Mỗi run xuất `metrics.json` (gồm `test_default_05`, `test_val_tuned_f1`, `test_val_tuned_f2`, `val_thresholds` từ `MetricEvaluator.evaluate()`, cùng `train_time_sec`, `infer_latency_ms`, `seed`, `dataset`, `model`, `git_commit`), `config_resolved.yaml`, `val_probs.npy`, `test_probs.npy`. | Tái sử dụng trọn bộ metric của `usfds-core` (tự động hưởng metric mới từ workstream khác) và phục vụ trực tiếp `ISS-008`/`ISS-009` không cần train lại. |
| Git Hygiene | `.gitignore` chặn `usfds-experiments/dataset/`, `usfds-experiments/outputs/**/*.pt`, `*.joblib`, `*.npy`, `*.parquet`, `*.csv`. Chỉ commit `configs/`, `metrics.json`, `config_resolved.yaml`, báo cáo `.md`/`.png`. | Giữ monorepo `usfds` nhẹ. |

### Edge cases, concurrency & failure handling
- **Colab timeout / ngắt phiên:** Runner ghi nguyên tử (`metrics.json.tmp` → `os.replace`) ngay sau mỗi cặp `(dataset, model, variant)` và hỗ trợ `--resume` (bỏ qua cặp đã có `metrics.json` hợp lệ) + tự copy kết quả sang `CCFD_DRIVE_SYNC_DIR` nếu biến được cấu hình.
- **Tập `val` hoặc `test` chỉ có 1 lớp (ví dụ smoke data siêu nhỏ):** `MetricEvaluator.evaluate()` trả `roc_auc=None, pr_auc=None` và đi qua `_sanitize_for_json()` đảm bảo RFC 8259 JSON (`allow_nan=False`), không crash.
- **IEEE-CIS bộ nhớ lớn (590k hàng × 430 cột) trên Colab T4 (16 GB VRAM):** `models/preprocessing.py` dùng `float32`, cap `max_categories` cho OHE (mặc định 32 hoặc ordinal encoding cho cây), và GNN hỗ trợ tùy chọn `amp` + cấu hình `neighbor_batch_size` (fallback sang `NeighborLoader` khi số node vượt ngưỡng `full_batch_max_nodes`) để tránh OOM.
- **Thiếu `torch_geometric` trên môi trường Local tối giản:** `gnn_models.py` lazy-import `torch_geometric` bên trong hàm chạy/khởi tạo model (không crash khi import package hoặc chạy 5 model còn lại); test M3 tự skip nhánh GNN với lý do rõ nếu chưa cài `torch_geometric`, hoặc chạy đầy đủ nếu có.
- **I/O nghẽn trên Google Drive FUSE:** `bootstrap_colab.sh` `rsync` file dữ liệu từ Drive sang `/content/data` (SSD cục bộ) trước khi chạy runner.
- **`SplitConfig` không hợp lệ:** `split_train_val_test()` kiểm tra `test_size < 0`, `val_size < 0`, hoặc `test_size + val_size >= 1.0` → fail-fast `ValueError`.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/services/preprocessing/splitters/temporal_splitter.py` | M1 | Thêm `split_train_val_test()` (stable sort, fail-fast validation); giữ nguyên `split_train_test()` |
| modify | `usfds-core/tests/test_splitters.py` | M1 | Thêm acceptance tests 3-way split & validation |
| create | `usfds-experiments/pyproject.toml` | M2 | Package metadata & dependencies tách biệt cho Local |
| create | `usfds-experiments/requirements-colab.txt` | M2 | Gói nhẹ cho Colab CLI (gồm `category-encoders`, `imbalanced-learn`, `polars`, `pyyaml`, không `torch`) |
| create | `usfds-experiments/scripts/bootstrap_colab.sh` | M2 | Sparse-checkout + `pip install --no-deps --ignore-requires-python -e usfds-core` + PyG wheel khớp Torch + `rsync` dữ liệu |
| create | `usfds-experiments/configs/env/local.yaml` | M2 | Profile phần cứng & đường dẫn Local |
| create | `usfds-experiments/configs/env/colab.yaml` | M2 | Profile phần cứng & đường dẫn Colab CLI |
| create | `usfds-experiments/configs/exp/iss-001_protocol_smoke.yaml` | M2 | Config mẫu kiểm chứng giao thức `ISS-001` |
| create | `usfds-experiments/src/usfds_experiments/__init__.py` | M2 | Package init |
| create | `usfds-experiments/src/usfds_experiments/env.py` | M2 | Auto-detect `local`/`colab`, merge YAML, resolve paths & device (`cuda`/`mps`/`cpu`) |
| create | `usfds-experiments/src/usfds_experiments/seed.py` | M2 | Pin `seed=42` (`random`, `numpy`, `torch` nếu có, env `PYTHONHASHSEED`) |
| create | `usfds-experiments/src/usfds_experiments/data.py` | M2 | Canonical schema resolution (`resolve_canonical_column`) + load CSV/Parquet bằng Polars |
| create | `usfds-experiments/src/usfds_experiments/splits.py` | M2 | Wrapper tạo & cache 3 file `train/val/test.parquet` dùng `TemporalDataSplitter.split_train_val_test()` |
| create | `usfds-experiments/src/usfds_experiments/run.py` | M2 | Unified CLI runner (`--exp`, `--env`, `--resume`, `--smoke`), val-threshold tuning, gọi `MetricEvaluator`, atomic write & Drive sync |
| create | `usfds-experiments/tests/test_runner_and_env.py` | M2 | Unit/smoke tests cho env detect, config merge, canonical schema, `--resume`, output schema `metrics.json` |
| modify | `.gitignore` | M2 | Append rule chặn dataset/artifact nặng trong `usfds-experiments/` |
| create | `usfds-experiments/src/usfds_experiments/models/__init__.py` | M3 | Export `MODEL_REGISTRY`, `get_model_adapter`, `ExperimentPrediction` |
| create | `usfds-experiments/src/usfds_experiments/models/base.py` | M3 | Protocol `ModelAdapter`, `ExperimentPrediction`, `DatasetSchema`, registry (`P-02`) |
| create | `usfds-experiments/src/usfds_experiments/models/preprocessing.py` | M3 | Train-only tabular preprocessor (NaN median imputation, float32 scaling, capped OHE/ordinal, loại `NON_ML_COLUMNS`) |
| create | `usfds-experiments/src/usfds_experiments/models/xgb_model.py` | M3 | Port từ `ccfd-models/xgboost.py` (bỏ hack `sys.path`, thêm early stopping trên `val`) |
| create | `usfds-experiments/src/usfds_experiments/models/rf_model.py` | M3 | Port từ `ccfd-models/random_forest.py` (train-only imputer/encoder) |
| create | `usfds-experiments/src/usfds_experiments/models/ffnn_model.py` | M3 | Port từ `ccfd-models/feed_forward_nn.py` (thêm val early stopping + AMP) |
| create | `usfds-experiments/src/usfds_experiments/models/cnn_model.py` | M3 | Port từ `ccfd-models/cnn.py` (3-way anti-leakage rolling 8×8, hỗ trợ numeric timestamp; khai báo `required_roles={"user_id", "timestamp"}` để runner tự bỏ qua với `skipped_reason` khi thiếu `user_id`) |
| create | `usfds-experiments/src/usfds_experiments/models/lstm_model.py` | M3 | Port từ `ccfd-models/lstm.py` (khôi phục đúng thứ tự hàng gốc qua `__orig_idx`, val early stopping, giữ `TabularLSTM` fallback) |
| create | `usfds-experiments/src/usfds_experiments/models/gnn_models.py` | M3 | Port `gnn_temporal` & `gnn_bipartite` từ `ccfd-models/gnn/` (schema-agnostic, train-only scaler/OHE/user profile, inductive temporal-safe edges, lazy PyG import) |
| create | `usfds-experiments/tests/test_model_adapters_smoke.py` | M3 | Smoke tests trên dữ liệu tổng hợp (kiểm tra đủ 7 adapter, thứ tự hàng LSTM, chống leakage GNN bipartite) |
| modify | `docs/arch/01-context-and-runtime.md` | M3 | `[YY-MM-DD]` Thêm 1 dòng ghi chú `usfds-experiments` là offline CLI ngoài phạm vi runtime API/Worker (`INV-015`, chỉ sửa sau khi user duyệt plan) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (`docs_dashboard_architecture_review` đang `In progress (M1)` chỉ sở hữu `usfds-web/**`) |
| C2 | Hot-spot files touched | `—` (không chạm hot-spot file nào) |
| C3 | Schema change | No |
| C4 | Public contract change | No (chỉ thêm method mới `TemporalDataSplitter.split_train_val_test()`; không chạm `MetricEvaluator` nên không xung đột với workstream metrics `ISS-038`) |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | No | N/A — không thêm/sửa FastAPI route hay RBAC |
| File I/O / Sandbox / Remote Creds (`INV-004`) | No | N/A — offline CLI runner, không chạy trong API/Worker |
| Principles (`P-NN`) | Yes (`P-01`, `P-02`, `P-03`, `P-04`) | `P-01`: tham số thực nghiệm & ngưỡng nằm trong YAML config, không hardcode trong code model. `P-02`: 7 model đăng ký qua `ModelAdapter` + `MODEL_REGISTRY`, không `if/else` tại `run.py`. `P-03`: workload thực nghiệm hoàn toàn tách khỏi API/Worker với dependency riêng. `P-04`: `usfds-core` không phụ thuộc bất kỳ thư viện/module nào của `usfds-experiments`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes (`INV-005`, `INV-016`) | `INV-005`: chiều phụ thuộc 1 chiều `usfds-experiments → usfds-core`; `usfds-core` không import `usfds_experiments`, `torch`, `polars`. `INV-016`: `temporal_splitter.py` đã nằm sẵn trong `PANDAS_IMPORT_ALLOWLIST` (`test_architecture_guards.py:212`); không thêm file pandas mới trong `usfds-{core,infra,server,worker}/src`; `usfds-experiments` dùng Polars + NumPy cho đọc/xử lý dữ liệu. Chạy `./scripts/test.sh core` để xác nhận toàn bộ architecture guards xanh. |
| Queue / Delete / Concurrency (`INV-008,011,012`) | No | N/A — không chạm BullMQ, DB deletion hay optimistic locking |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes (`INV-009`, `INV-010`, `INV-013`) | `INV-009`: `split_train_val_test()` sort theo `timestamp` trước khi cắt và giữ toàn bộ cột; mọi imputer/scaler/OHE/user-profile/bipartite-train-edge chỉ fit trên `train`; ngưỡng tối ưu chỉ chọn trên `val`. `INV-010`: `data.py` dùng `resolve_canonical_column()` + `build_non_ml_columns()`. `INV-013`: toàn bộ kết quả đánh giá ủy quyền cho `MetricEvaluator.evaluate()` (đã qua `_sanitize_for_json()`, không `NaN`/`Infinity`). |
| Architecture Doc-Sync (`INV-015`) | Yes | Thêm 1 dòng mô tả `usfds-experiments` (offline benchmark CLI ngoài runtime) vào `docs/arch/01-context-and-runtime.md` (có comment `[YY-MM-DD]`) trong cùng PR sau khi người dùng duyệt plan. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_temporal_splitter_three_way_preserves_chronological_order` (`usfds-core/tests/test_splitters.py`) | DataFrame 100 dòng có `timestamp` xáo trộn và `SplitConfig(test_size=0.15, val_size=0.15)` | Gọi `TemporalDataSplitter.split_train_val_test(df)` | Trả về `(train, val, test)` đúng tỷ lệ `70/15/15`, `max(train.ts) <= min(val.ts) <= max(val.ts) <= min(test.ts)`, tập `test` khớp 100% với `split_train_test(df)`, giữ nguyên toàn bộ cột | `ISS-060`, `INV-009` |
| M1 | `test_temporal_splitter_rejects_invalid_val_test_ratios` (`usfds-core/tests/test_splitters.py`) | `SplitConfig` có `test_size=0.6, val_size=0.5` hoặc giá trị âm (`val_size=-0.1`) | Gọi `split_train_val_test(df)` | Raise `ValueError` (fail-fast) | `ISS-060` |
| M2 | `test_env_detector_switches_local_and_colab_profiles` (`usfds-experiments/tests/test_runner_and_env.py`) | Môi trường có vs. không có `COLAB_RELEASE_TAG`, kèm biến override `CCFD_DATA_DIR`/`CCFD_OUTPUT_DIR` | Gọi `resolve_runtime_env()` | Tự chọn `colab.yaml` khi có `COLAB_RELEASE_TAG` và `local.yaml` khi không có; override env var có độ ưu tiên cao nhất | `ISS-060` |
| M2 | `test_runner_writes_standard_metrics_json_and_resumes` (`usfds-experiments/tests/test_runner_and_env.py`) | Config mẫu với 1 adapter dummy và dữ liệu parquet nhỏ có cột `transaction_time`/`is_fraud` | Chạy `run_experiment_suite()` lần 1 rồi chạy lại lần 2 với `resume=True` | Lần 1 xuất đủ `metrics.json` (gồm kết quả từ `MetricEvaluator.evaluate()` ở ngưỡng mặc định `0.5` và ngưỡng tối ưu trên `val`, `train_time_sec`, `infer_latency_ms`), `config_resolved.yaml`, `val_probs.npy`, `test_probs.npy`; lần 2 bỏ qua cặp đã chạy (adapter không bị gọi lại) | `ISS-060`, Notion `ISS-001` |
| M2 | `test_runner_skips_model_when_required_roles_missing` (`usfds-experiments/tests/test_runner_and_env.py`) | Dataset không có `user_id` (như `creditcard-ulb`) chạy với adapter khai báo `required_roles={"user_id", "timestamp"}` | Chạy `run_experiment_suite()` | Runner không crash, ghi nhận `status="skipped"` kèm `skipped_reason` chỉ rõ thiếu `user_id` trong summary và `metrics.json` | `ISS-060`, Q2 |
| M3 | `test_tabular_and_dl_adapters_smoke_end_to_end` (`usfds-experiments/tests/test_model_adapters_smoke.py`) | Dữ liệu giao dịch tổng hợp (gồm NaN, cột categorical, `user_id`, `timestamp`, `amount`, `label`) | Chạy `--smoke` (2 epochs) cho `xgboost`, `random_forest`, `ffnn`, `cnn`, `lstm` | Tất cả trả `val_prob`/`test_prob` hợp lệ trong `[0, 1]` khớp kích thước tập `val`/`test`, không `NaN`, sinh `metrics.json` chuẩn | `ISS-060`, Notion `ISS-001` |
| M3 | `test_lstm_preserves_original_row_order` (`usfds-experiments/tests/test_model_adapters_smoke.py`) | Dữ liệu có nhiều `user_id` đan xen thời gian không theo thứ tự `user_id` | Chạy `lstm` adapter ở chế độ chuỗi người dùng | `test_prob` căn chỉnh đúng từng chỉ số hàng gốc của `test_file` (không bị xáo trộn theo nhóm user) | `ISS-060` |
| M3 | `test_gnn_bipartite_and_temporal_no_future_edge_leakage` (`usfds-experiments/tests/test_model_adapters_smoke.py`) | Dữ liệu giao dịch tổng hợp có `user_id`, `timestamp`, `amount`, `label` | Xây đồ thị train cho `gnn_bipartite` & `gnn_temporal` (và chạy smoke train nếu có `torch_geometric`) | Đồ thị bước train của `gnn_bipartite` chứa 0 cạnh trỏ tới node `val`/`test`; mọi cạnh `gnn_temporal` thỏa `timestamp(src) <= timestamp(dst)`; chạy smoke xuất xác suất hợp lệ `[0, 1]` | `ISS-060`, `INV-009` |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Mở rộng lõi tái sử dụng trong `usfds-core`** (`usfds-core`): có `split_train_val_test()`, 100% test core và architecture guards xanh
  - [x] [tests] Viết 2 acceptance tests M1 ở §5; xác nhận fail đúng lý do
  - [x] [core] Thêm `split_train_val_test()` vào `temporal_splitter.py`
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Khung `usfds-experiments` đa môi trường (Local + Colab CLI)** (`usfds-experiments`, `.gitignore`): chạy được unified CLI runner, canonical schema, 3-way split cache, atomic resume và Colab bootstrap
  - [x] [tests] Viết 3 acceptance tests M2 ở §5
  - [x] [core] Khởi tạo `usfds-experiments/` (`pyproject.toml`, `requirements-colab.txt`, `scripts/bootstrap_colab.sh`, `configs/env/{local,colab}.yaml`, `configs/exp/iss-001_protocol_smoke.yaml`, `env.py`, `seed.py`, `data.py`, `splits.py`, `run.py`)
  - [x] [docs] Cập nhật `.gitignore` chặn dataset và artifact nhị phân nặng trong `usfds-experiments/`
  - [x] [verify] `pytest usfds-experiments/tests/test_runner_and_env.py` và `./scripts/test.sh core`
- [x] **M3 — Port & vá lỗi 7 họ mô hình từ `ccfd-models` vào `usfds-experiments/models/`** (`usfds-experiments`, `docs/arch/01-context-and-runtime.md`): toàn bộ 7 model dùng chung contract `ModelAdapter`, sửa sạch lỗi leakage/order/multi-dataset, xanh toàn bộ smoke test
  - [x] [tests] Viết 3 acceptance tests M3 ở §5
  - [x] [core] Xây `models/base.py` và `models/preprocessing.py` (train-only NaN/scaling/OHE)
  - [x] [core] Port `xgb_model.py`, `rf_model.py`, `ffnn_model.py`, `cnn_model.py`, `lstm_model.py`, `gnn_models.py`
  - [x] [docs] ~~Thêm 1 dòng ghi chú vào `docs/arch/01-context-and-runtime.md`~~ — bỏ theo yêu cầu user (26-11-29), không sửa file này
  - [x] [verify] `pytest usfds-experiments/tests` và `./scripts/test.sh core`

Checkpoint log (the agent appends one line per finished milestone):
- 26-11-28 M1 done: `core: 219 passed, 15 skipped in 15.80s`; notes: user yêu cầu không thêm logic metric mới vào `MetricEvaluator` (đã làm ở workstream khác), giữ nguyên `MetricEvaluator` và chỉ mở rộng `TemporalDataSplitter.split_train_val_test()`.
- 26-11-28 M2 done: `usfds-experiments (M2): 3 passed in 8.20s`, `core: 219 passed, 15 skipped in 16.56s`; notes: thêm `models/base.py` sớm ở M2 để phục vụ contract runner + dummy adapter tests.
- 26-11-28 M3 done: `usfds-experiments: 6 passed in 4.78s (with torch-geometric 2.8.1)`, `core: 219 passed, 15 skipped in 16.42s`; notes: thêm xử lý thứ tự import `xgb_model` trước PyTorch và `torch.set_num_threads(1)` trên macOS (`darwin`) để tránh xung đột `libomp` SIGSEGV khi chạy liên tiếp XGBoost và PyTorch trong cùng tiến trình.

- 26-11-29 post-M3: thêm Drive mặc định cho Colab (`drive.py`, `colab.yaml`, `--[no-]mount-drive`, sync dataset Drive→SSD, restore khi `--resume`): `usfds-experiments: 15 passed`, `core: PASS`.

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/preprocessing/splitters/temporal_splitter.py:35-94` (M1): `split_train_test()` và `split_train_val_test()` cùng dùng stable `kind="mergesort"`, validate `math.isfinite` + biên tỷ lệ, và giữ parity 100% tập `test` ngay cả khi có timestamp trùng; phủ bởi `test_temporal_splitter_three_way_preserves_chronological_order` & `test_temporal_splitter_rejects_invalid_val_test_ratios`.
- `usfds-experiments/src/usfds_experiments/data.py:37-138` (M2): `extract_binary_labels()` ủy quyền chuẩn hóa nhãn nhị phân cho `usfds-core` (`C4` / `INV-010`, fail-fast trên null/NaN/non-binary) và `resolve_dataset_schema()` loại toàn bộ cột `non_ml` từ `build_default_system_columns()` (`C1` — lưu ý trên `ieee-cis`, các cột định danh như `id_30`, `id_31`, `P_emaildomain`, `R_emaildomain`, `card1` sẽ bị loại khỏi ma trận đặc trưng phẳng); phủ bởi `test_label_and_timestamp_validation_fail_fast`.
- `usfds-experiments/src/usfds_experiments/splits.py:80-95` (M2): `prepare_temporal_splits()` gọi `TemporalDataSplitter.split_train_val_test(pl_df.to_pandas())` để đảm bảo 100% parity với `usfds-core`, nhưng chuyển sang pandas nhân đôi RAM khi tạo cache split lần đầu (cần theo dõi peak RAM trên Colab 12.7 GB với `ieee-cis`).
- `usfds-experiments/src/usfds_experiments/run.py:55-68,167-276` (M2): Kiểm soát `--resume` (từ chối tái sử dụng kết quả `smoke=True` khi chạy full), kiểm tra `required_roles` bỏ qua `cnn` trên `creditcard-ulb`, và ủy quyền toàn bộ tính metric cho `MetricEvaluator.evaluate_at_threshold()` (lưu ý gọi 3 lần cho ngưỡng `0.5`/`best_f1`/`best_f2` nên payload curve lặp trong `metrics.json`); phủ bởi `test_runner_writes_standard_metrics_json_and_resumes` & `test_runner_skips_model_when_required_roles_missing`.
- `usfds-experiments/src/usfds_experiments/models/cnn_model.py:60-171` (M3): Khắc phục lỗi lệch thứ tự nhóm `rolling(group_by=...)` trên Polars 2.x bằng khóa nối `["__exp_user", "__user_seq"]` + `maintain_order="left"`, và dùng `_DOMAIN_ALIASES` từ `DEFAULT_SYSTEM_COLUMN_SPECS` để nhận diện `merchant_category`/`country`/`channel`; phủ bởi `test_cnn_matrix_alignment_and_ulb_tabular_fallback`.
- `usfds-experiments/src/usfds_experiments/models/lstm_model.py:130-169` (M3): `build_indexed_user_sequences()` & `_predict_sequence_ordered()` gắn `__orig_idx__` và scatter xác suất về đúng thứ tự hàng gốc của `val`/`test`; phủ bởi `test_lstm_preserves_original_row_order`.
- `usfds-experiments/src/usfds_experiments/models/gnn_models.py:478-571,656-738` (M3): `GNNTemporalAdapter` cắt lát `x_train`/`train_edge_index` và `x_val`/`val_edge_index` để `nn.BatchNorm1d` không rò rỉ phân phối `val`/`test` khi train; `GNNBipartiteAdapter` không rò rỉ khi train nhưng chạy full-batch và dùng cạnh 2 chiều mở rộng ở bước eval (`eval_graph_mode="inductive_expanding_split_edges"` — rủi ro OOM trên Colab T4 với `ieee-cis` 590k hàng và message passing giữa các giao dịch test cùng user); phủ bởi `test_gnn_bipartite_and_temporal_no_future_edge_leakage`.

## 8. Open questions
- `—` (đã chốt: **Q1** tạo `ISS-060` trong `docs/issues/` liên kết Notion `ISS-001`; **Q2** `cnn` khai báo `required_roles={"user_id", "timestamp"}` và bỏ qua có `skipped_reason` trên `creditcard-ulb`; **Q3** Colab CLI chỉ sync kết quả sang Google Drive `CCFD_DRIVE_SYNC_DIR`. Đã duyệt `docs/issues/`; user bỏ yêu cầu sửa `docs/arch/01-context-and-runtime.md`.)

## 9. Manual E2E verification (post-merge)
- [ ] Chạy `git clone --depth 1 --filter=blob:none --sparse` + `bash usfds-experiments/scripts/bootstrap_colab.sh` trên 1 phiên Google Colab CLI thật (GPU T4) → xác nhận `import usfds_core`, `from usfds_core.services.preprocessing.splitters import TemporalDataSplitter`, `from usfds_core.services.training.evaluators import MetricEvaluator`, và `import torch_geometric` thành công không lỗi CUDA/dependency.
- [ ] Chạy `python -m usfds_experiments.run --exp configs/exp/iss-001_protocol_smoke.yaml --smoke` trên cả **Local** và **Colab CLI** → xác nhận cả 2 sinh cùng cấu trúc `metrics.json` với `seed=42`, `--resume` bỏ qua run đã hoàn tất, và `CCFD_DRIVE_SYNC_DIR` nhận đủ file trên Colab.
