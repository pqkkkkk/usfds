# USFDS Experiments (`usfds-experiments`)
Experiments for ML models on CCFD

---

## 1. Luồng chạy tổng thể của Experiment Runner

Luồng điều khiển chính khi gọi `python -m usfds_experiments.run --exp <config.yaml> [--env auto|local|colab] [--resume] [--smoke]`:

```mermaid
flowchart LR
    CLI["CLI: python -m usfds_experiments.run"] --> ENV["env.py: resolve_runtime_env() (auto local/colab + CCFD_* overrides)"]
    ENV --> CFG["run.py: load_experiment_config() (exp_id, seed, split, datasets, models)"]
    CFG --> DS["splits.py: prepare_temporal_splits() (cache key theo file + ratio)"]
    DS -->|"cache miss"| CORE_SPLIT["data.py + usfds-core (C1 schema, C4 label fail-fast, TemporalDataSplitter 3-way)"]
    CORE_SPLIT --> CACHE["train.parquet / val.parquet / test.parquet + schema.json"]
    DS -->|"cache hit"| CACHE
    CACHE --> LOOP["Vòng lặp từng cặp (dataset, model, variant)"]
    LOOP --> RESUME{"--resume và có metrics.json khớp cờ smoke?"}
    RESUME -->|"Yes"| SKIP_RESUME["Bỏ qua (tái sử dụng kết quả cũ)"]
    RESUME -->|"No"| ROLES{"schema.present_roles đủ adapter.required_roles?"}
    ROLES -->|"Thiếu (vd: thiếu user_id)"| SKIP_ROLE["Ghi status='skipped' + skipped_reason -> Drive sync"]
    ROLES -->|"Đủ"| TRAIN["seed.py + MODEL_REGISTRY[model].run_experiment()"]
    TRAIN --> PROBS["Validate finite [0,1] -> lưu val_probs.npy & test_probs.npy"]
    PROBS --> EVAL["usfds-core MetricEvaluator (tune best_f1/best_f2 trên val -> chấm test @0.5, @f1, @f2)"]
    EVAL --> WRITE["Atomic write metrics.json + config_resolved.yaml -> Drive sync"]
```

Khi chạy `--env colab` **từ máy Local** (`is_running_in_colab() == False`), `run.py` tự động gọi `colab_remote.py` điều phối Colab VM qua [`google-colab-cli`](https://github.com/googlecolab/google-colab-cli) (`colab`):

```mermaid
sequenceDiagram
    participant Local as Local CLI (run.py --env colab)
    participant CLI as google-colab-cli (colab)
    participant VM as Google Colab VM (/content)

    Local->>CLI: colab new -s <session> --gpu T4 [--high-mem]
    CLI-->>VM: Cấp phát GPU runtime
    opt --mount-drive
        Local->>CLI: colab drivemount -s <session>
    end
    Local->>CLI: colab upload usfds_bundle.tar.gz (+ --upload-data)
    Local->>CLI: colab exec --timeout 0 --env CCFD_IN_COLAB_VM=1 -f driver.py
    VM->>VM: Giải nén -> bootstrap_colab.sh -> run.py --env colab
    VM->>VM: Đóng gói /content/usfds_results.tar.gz (metrics.json + config)
    Local->>CLI: colab download /content/usfds_results.tar.gz
    CLI-->>Local: Giải nén về ./usfds-experiments/outputs/<exp_id>/
    alt không truyền --keep-session / --reuse-session
        Local->>CLI: finally: colab stop -s <session>
    end
```

## 2. Cài đặt & Chạy

### 2.1 Local (macOS / Linux, Python 3.12)

```bash
uv venv --python 3.12 .venv-exp
uv pip install --python .venv-exp/bin/python -e "usfds-experiments[dev,gnn]"
uv pip install --python .venv-exp/bin/python --no-deps -e usfds-core

# Chạy smoke kiểm chứng giao thức
export CCFD_DATA_DIR=./usfds-experiments/dataset
.venv-exp/bin/python -m usfds_experiments.run \
    --exp usfds-experiments/configs/exp/iss-001_protocol_smoke.yaml \
    --env local \
    --smoke
```

### 2.2 Google Colab CLI (GPU T4 — chạy trực tiếp từ máy Local)

Yêu cầu đã cài và đăng nhập [`google-colab-cli`](https://github.com/googlecolab/google-colab-cli) (`uv tool install google-colab-cli`, kiểm tra bằng `colab sessions`):

```bash
# Cách 1: 1 lệnh khép kín (cấp phát T4 -> upload code & data -> bootstrap -> chạy -> kéo metrics.json -> tự tắt VM)
.venv-exp/bin/python -m usfds_experiments.run \
    --exp usfds-experiments/configs/exp/iss-001_protocol_smoke.yaml \
    --env colab \
    --colab-gpu T4 \
    --upload-data ./usfds-experiments/dataset \
    --smoke

# Cách 2 (mặc định của --env colab): Drive làm nguồn dataset + nơi lưu kết quả, giữ VM để chạy nhiều issue liên tiếp
#   - Tự chạy `colab drivemount` (tắt bằng --no-mount-drive)
#   - Dataset đọc từ thư mục Drive mặc định (colab.yaml `drive_data_dir`), copy từng file sang SSD VM khi cần
#   - Kết quả mirror vào thư mục Drive mặc định (colab.yaml `drive_sync_dir`) -> `--resume` trên VM mới tự khôi phục, không train lại
.venv-exp/bin/python -m usfds_experiments.run \
    --exp usfds-experiments/configs/exp/iss-001_protocol_smoke.yaml \
    --env colab \
    --colab-session thesis-t4 \
    --colab-gpu T4 \
    --keep-session \
    --resume

# Đổi thư mục Drive (ID, URL hoặc đường dẫn đã mount); giá trị rỗng = tắt
export CCFD_DRIVE_DATA_DIR=/content/drive/MyDrive/usfds-datasets
export CCFD_DRIVE_SYNC_DIR=

# Lần chạy sau trên cùng VM đã bootstrap sẵn
.venv-exp/bin/python -m usfds_experiments.run \
    --exp usfds-experiments/configs/exp/iss-001_protocol_smoke.yaml \
    --env colab \
    --colab-session thesis-t4 \
    --reuse-session \
    --resume

# Tắt VM khi xong để giải phóng compute units
colab stop -s thesis-t4
```

### 2.3 Biến môi trường (`CCFD_*`)

> **Lưu ý Drive folder ID:** trên VM, ID được đổi sang path đã mount theo thứ tự: cache JSON → `/content/drive/.shortcut-targets-by-id/<ID>` → quét `MyDrive` (độ sâu ≤ 3) đọc xattr `user.drive.id` (best-effort, chưa kiểm chứng trên Colab thật). Cách chắc chắn nhất: thêm thư mục vào "My Drive" dưới dạng shortcut (hoặc thư mục được chia sẻ), hoặc đặt biến môi trường thành path đã mount. Không tìm được ID thì runner dừng với lỗi rõ ràng.

| Biến | Mặc định (`local.yaml` / `colab.yaml`) | Ý nghĩa |
|---|---|---|
| `CCFD_ENV` | `auto` | Ép profile `local` hoặc `colab` (mặc định nhận diện qua `COLAB_RELEASE_TAG` / `COLAB_GPU`). |
| `CCFD_DATA_DIR` | `./usfds-experiments/dataset` / `/content/data` | Thư mục chứa file dataset gốc (`.parquet` / `.csv`). |
| `CCFD_OUTPUT_DIR` | `./usfds-experiments/outputs` / `/content/outputs` | Thư mục xuất kết quả theo `<exp_id>/<dataset>__<model>[__<variant>]/`. |
| `CCFD_SPLIT_CACHE_DIR` | `<data_dir>/.split_cache` | Nơi cache `train/val/test.parquet` và `schema.json`. |
| `CCFD_DRIVE_SYNC_DIR` | `null` / folder ID `1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL` | Thư mục Drive cha lưu kết quả (`<exp_id>/<run_key>/metrics.json`, `config_resolved.yaml`, `*.npy`). Nhận ID, URL hoặc path đã mount; rỗng = tắt. |
| `CCFD_DRIVE_DATA_DIR` | `null` / folder ID `1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO` | Thư mục Drive chứa dataset; file được copy sang `CCFD_DATA_DIR` khi chưa tồn tại. Rỗng = tắt. |
| `CCFD_DEVICE` | `auto` | Ép `cpu`, `cuda`, hoặc `mps`. |
| `CCFD_TORCH_NUM_THREADS` | *(trống → `1` trên macOS)* | Override số luồng CPU PyTorch trên macOS ARM64 (mặc định đặt `1` để tránh xung đột `libomp` với XGBoost). |

---

## 3. Cấu trúc thư mục & Đầu ra

```text
usfds-experiments/
├── configs/
│   ├── env/{local,colab}.yaml         # Profile hạ tầng (không sửa code khi đổi máy)
│   └── exp/iss-001_protocol_smoke.yaml# Cấu hình học thuật bất biến cho từng issue
├── scripts/bootstrap_colab.sh         # Script dựng môi trường Colab CLI
├── src/usfds_experiments/
│   ├── colab_remote.py, env.py, seed.py, data.py, splits.py, run.py
│   └── models/                        # base.py, preprocessing.py + 7 model adapters
└── outputs/<exp_id>/<run_key>/        # Git chỉ track metrics.json & config_resolved.yaml
    ├── metrics.json                   # Kết quả từ MetricEvaluator (@0.5, @best_f1, @best_f2) + latency
    ├── config_resolved.yaml           # Snapshot cấu hình & schema đã resolve
    ├── val_probs.npy                  # Xác suất tập val (đã chặn trong .gitignore)
    ├── test_probs.npy                 # Xác suất tập test (đã chặn trong .gitignore)
    └── artifacts/                     # Model checkpoint & preprocessor (đã chặn trong .gitignore)
```

---

## 4. Chạy kiểm thử

```bash
# Chạy toàn bộ test của usfds-experiments
.venv-exp/bin/python -m pytest -q -p no:cacheprovider usfds-experiments/tests

# Chạy kiểm tra tương thích lõi và architecture guards của usfds-core
./scripts/test.sh core
```
