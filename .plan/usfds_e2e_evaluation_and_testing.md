# Plan: End-to-End USFDS Evaluation, 6-Model Benchmarking & System Testing (Thesis Sec 5.4)

> **Task ID:** `usfds_e2e_evaluation_and_testing` · **Issues:** ISS-080 · **Spec:** Notion `Lịch hoàn thiện KLTN (25/12 – 05/03)` (`[5.4.1]`–`[5.4.5]`), `Report Board ISS-021` (Sec 5.4), `ISS-013` (NFR-01..NFR-04), `Dataset Summary`
> **Conflict verdict:** CLEAR (UI/UX redesign applied and verified in `usfds-web` on 26-12-25) · **Status:** Done (26-12-25) — uploaded to Google Drive `USFDS-Evaluation-5.4/`

## 1. Context (facts)
- **Execution environment:** 4 vCPU, 15 GiB RAM (+8 GiB swap), 85 GiB free disk, no local GPU. Docker daemon, Docker Compose v5.8.0, Python 3.12, Poetry 2.5.1, Node 22 / npm / pnpm, Playwright (Python) + `/usr/bin/google-chrome`, and `gdrive` CLI (`crkeo169@gmail.com`) are available. `ffmpeg` can be installed via `sudo apt-get` when capturing videos.
- **Remote GPU credentials:** `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` are provisioned in the VM environment (never print or log their values).
- **Runtime Modal gap:** `deploy/Dockerfile.server` does not install the `modal` Python SDK; `ModalTrainingProvider.is_available()` requires `modal` inside the running server/worker container.
- **Remote storage tunnel:** `S3FileStorage` signs path-style S3v4 presigned URLs using `USFDS_S3_PUBLIC_ENDPOINT_URL`, and `PresignedUrlStorage` fetches/uploads over HTTPS (`urllib.request`, 120s timeout). A `cloudflared` Quick Tunnel (`cloudflared tunnel --url http://127.0.0.1:9000`) exposes local RustFS without interstitial pages (fallback: `ngrok` if any single PUT exceeds 100 MB).
- **Datasets (Google Drive — `pqkkkkk/ccfd-sample-datasets` is inaccessible via scoped GitHub token):**
  - Ready folder: `1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO` (`ieee-cis/` `13N3Z-aj2tCG7BUUWevrXKJYUog_xBKJ1` with `train_transaction.csv` 651.7 MB, `train_identity.csv` 25.3 MB, `test_transaction.csv` 584.8 MB, `test_identity.csv` 24.6 MB).
  - Raw folder: `1aZfuLmk6HnQYIxJfb6Vsg9erTQ-K26fN` (`simulated-using-sparkov.zip` `18PlsAZSdpF4fY7IS8erEDCcN5jb97XiK`, 196.5 MB).
  - Experiments output folder: `1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL` (empty; target subfolder `USFDS-Evaluation-5.4/`).
- **Auto-mapping & graph readiness:** `DEFAULT_SYSTEM_COLUMN_SPECS` already auto-maps `IEEE-CIS` (`TransactionID`, `TransactionDT`, `TransactionAmt`, `card1`, `isFraud`, `id_30`, `id_31`, `P_emaildomain`, `card2/3/6`) and `Sparkov` (`trans_num`, `trans_date_trans_time`, `amt`, `cc_num`, `merchant`, `category`, `is_fraud`). `NetworkGraphService` requires `user_id` plus at least one of `device_id`, `ip_address`, `card_id`, or `merchant` (`IEEE-CIS` joined with `train_identity` yields `Device` + `Card`; `Sparkov` yields `Merchant` + `Card`).
- **Known open/in-progress issues:** `ISS-011` (stop training job: Needs spec), `ISS-039` (AutoML Optuna: Planned), and `ISS-069` (Custom Report Builder: In progress — smoke-test carefully and log any bugs without blocking).
- **Model execution constraints:** `GNNTemporalTrainer` uses full-batch training (`fit_full_batch`, 50 epochs) and `LSTMTrainer` pads per-user sequences; full `IEEE-CIS` (~590k rows) may stress Modal T4 16 GB VRAM/RAM.

## 2. Goal, scope verdict & non-goals
- **Goal:** Execute end-to-end USFDS functional/non-functional testing (`[5.4.1]`–`[5.4.5]`, `NFR-01..NFR-04`) and 6-model out-of-time comparative benchmarking on `IEEE-CIS` and `Sparkov` in Light Mode, capture high-res PNG screenshots and 1080p MP4 demo videos, compile a thesis-ready evaluation report + defect log, and upload all deliverables to Google Drive (`USFDS-Evaluation-5.4/`).
- **Scope:** OK
- **Non-goals / omitted:**
  - `gnn_bipartite` is excluded from evaluation.
  - Custom plugins (`logistic_regression`, `svm`) are excluded from comparative benchmarking (verified only in functional testing during M2).
  - Ablation studies (feature/preprocessing ablations) are deferred unless time permits after M6.
  - Backend bugs discovered during execution are logged (not fixed mid-run) so evaluation proceeds without blocking.
  - No edits to `usfds-web` or backend source code are performed as part of creating this plan.
- **Assumptions:**
  - The session's UI/UX redesign static prototype (`usfds_ui_ux_prototype.html`) was reviewed, approved, and applied to `usfds-web` on 26-12-25.
  - `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`, and `gdrive` authentication remain valid during execution.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
flowchart LR
    GD["Google Drive Datasets<br/>(IEEE-CIS + Sparkov)"] --> PREP["Data Prep<br/>(IEEE-CIS Join +<br/>Sparkov Temporal Window)"]
    PREP --> STACK["USFDS Client-Server Stack<br/>Web (Light Mode) · Server (+modal)<br/>Worker · PG/AGE · ClickHouse · RustFS"]
    STACK <-->|"S3v4 Presigned URLs"| TUN["cloudflared Quick Tunnel<br/>(USFDS_S3_PUBLIC_ENDPOINT_URL)"]
    TUN <--> MODAL["Modal GPU Workers<br/>(T4/A10G · 6 Built-in Models)"]
    STACK --> FLOW["Detection · Rules · Graph<br/>Investigation · OLAP · NFR Tests"]
    FLOW --> MEDIA["Playwright (Light Mode)<br/>PNG Captures + 1080p MP4 (ffmpeg)"]
    MEDIA --> RPT["Thesis Report (MD/CSV/LaTeX)<br/>+ Defect Log + Raw Artifacts"]
    RPT --> OUT["Google Drive Upload<br/>USFDS-Evaluation-5.4/"]
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
| --- | --- | --- |
| Datasets | `IEEE-CIS` (joined `train_transaction` + `train_identity`) & `Sparkov` (contiguous temporal window + out-of-time detection batch) | Realistic fraud benchmarks aligned with Ch.1 (`ISS-001`) out-of-time evaluation |
| Models | 6 built-in models: `random_forest`, `xgboost`, `ffnn`, `cnn`, `lstm`, `gnn_temporal`; exclude `gnn_bipartite` | Covers classical tabular, deep tabular/sequence, and temporal GNN families |
| Plugins | `logistic_regression`, `svm` in M2 functional tests only | Keeps comparative benchmark strictly focused on built-in models |
| Compute & Tunnel | Modal GPU + `cloudflared` Quick Tunnel (`ngrok` fallback if any PUT > 100 MB) | No local GPU on VM; `cloudflared` avoids interstitial pages for `PresignedUrlStorage` |
| UI & Media | `html[data-theme="light"]` for all Playwright PNG captures and 1080p MP4 demo videos (`ffmpeg`) | User preference for thesis readability and consistent Light Mode styling |
| Defect Policy | Auto-fix UI bugs (with vitest/MSW test) during run; log backend bugs without blocking | Prevents evaluation stalls while keeping thesis UI polished |
| Drive Delivery | Upload all reports, CSV/LaTeX tables, screenshots, videos, and raw artifacts to `1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL` → `USFDS-Evaluation-5.4/` | Single persistent deliverable bundle for thesis writing |

### Edge cases, concurrency & failure handling
- **`GNNTemporalTrainer` / `LSTMTrainer` OOM on full `IEEE-CIS` (~590k rows):** If full-batch GNN or padded LSTM exceeds Modal T4 16 GB VRAM/RAM, fall back to a contiguous temporal slice (e.g., 200k–300k consecutive rows sorted by `TransactionDT`, preserving strict out-of-time train/val/test split) or higher-VRAM Modal GPU (`A10G`/`A100`). Document the exact slice and rationale in the final report.
- **`cloudflared` Quick Tunnel 100 MB single-PUT limit:** Verify serialized artifact sizes (`model.joblib` / deep weights) before remote upload. If any single PUT exceeds 100 MB, switch `USFDS_S3_PUBLIC_ENDPOINT_URL` to an `ngrok` tunnel and restart presigning.
- **Secret hygiene (`INV-004`):** Never print, commit, or upload `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`, or `.env` files containing credentials.
- **UI bug-fix containment:** Any UI bug fixed mid-run follows `usfds-frontend-change` and must pass relevant `usfds-web` tests before resuming captures.
- **Backend defect logging:** Record endpoint, HTTP method, sanitized request payload, status code, traceback excerpt, severity, affected task (`[5.4.x]`), and workaround used.
- **Known incomplete features:** Treat `ISS-011` (stop training), `ISS-039` (AutoML), and any `ISS-069` Custom Report Builder issues as explicit skip/smoke-test notes rather than blocking failures.

## 3. Files
| Action | File | Milestone | Note |
| --- | --- | --- | --- |
| runtime | Docker Compose override / runtime image layer installing `modal` SDK | M1 | Keep repo clean unless approved |
| create (scratch) | Playwright Light Mode capture & 1080p MP4 demo script + `ffmpeg` pipeline | M6 | Persisted in evaluation bundle before Drive upload |
| upload (Drive) | `USFDS-Evaluation-5.4/` (`report.md`, `defect_log.md`, `tables/*.{csv,tex,md}`, `screenshots/*.png`, `videos/*.mp4`, `raw/*.json`) | M6 | Uploaded under `1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL` |
| modify (conditional) | `usfds-web/**` + tests | M2–M6 | Only if UI bugs are discovered during E2E execution |

No production database schema changes or Alembic migrations are planned.

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
| --- | --- | --- |
| D1 | Needs unfinished task? | No (UI/UX redesign in `usfds-web` completed and verified on 26-12-25) |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No |
| C2 | Hot-spot files touched | — (evaluation run only; conditional UI fixes follow append-only rules) |
| C3 | Schema change | No |
| C4 | Public contract change | No |
| C5 | Shared UI shell change | No (unless a shell UI bug is fixed during M2–M6) |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
| --- | --- | --- |
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes (verified) | Tested in M2 & M6 (`NFR-03`) for project isolation, role RBAC, and `GrantScope.OWN` enforcement |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes (verified) | Modal workers receive only short-lived presigned S3v4 URLs via `cloudflared` tunnel; no cloud/LLM/Modal secrets printed or logged |
| Principles (`P-NN`) | No | No architecture or metadata changes planned |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | No | Verification run uses real PostgreSQL 17 + Apache AGE + ClickHouse + RustFS |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes (verified) | Verified in M6 (`NFR-04`): BullMQ job execution, archive-only lifecycle, and failure recovery |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes (verified) | M3 cross-checks UI metrics, exported CSV/Markdown/LaTeX tables, and raw `custom_metrics` JSON |
| Architecture Doc-Sync (`INV-015`) | No | Evaluation artifacts live in Drive; only `ISS-080` and this plan live in repo |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
| --- | --- | --- | --- | --- | --- |
| M1 | Stack, tunnel & Modal readiness | Docker Compose up with `modal` SDK installed and `cloudflared` running | Run health checks and `ModalTrainingProvider.is_available()` | All services healthy, RustFS reachable via `USFDS_S3_PUBLIC_ENDPOINT_URL`, Modal auth succeeds without printing secrets | Infra setup |
| M2 | `[5.4.1]` Data, FE, Rules & Plugin E2E | `IEEE-CIS` and `Sparkov` uploaded | Execute ingest, schema mapping, DQ, FE, rule backtest/approve, and `logistic_regression`/`svm` plugins | All pipeline stages complete with valid artifacts and rule backtest metrics | `[5.4.1]` |
| M3 | `[5.4.2]` 6-model benchmark & comparison | Datasets mapped & split out-of-time | Train all 6 built-in models on both datasets via Modal GPU; open Model Comparison | All 12 runs finish (or documented OOM fallback slice), ROC/PR/Card-PR/Top-K charts render in Light Mode, CSV/MD/LaTeX exports match `custom_metrics` | `[5.4.2]` |
| M4 | `[5.4.3]` Hybrid ML + Rule detection | Trained models + approved rules + blacklist | Run single-model and multi-model detection jobs on out-of-time batches | `predictions.parquet` and decision traces reflect configured policy (`M1..M5` / `H1..H4`), blacklist pre-screening, and `ALLOW` override | `[5.4.3]` |
| M5 | `[5.4.4]` Investigation, Graph, Feedback & Reports | Detection results generated | Assign/verdict cases, sync graph to Apache AGE, inspect fraud rings, run label feedback promotion, load ClickHouse OLAP reports & smoke-test `ISS-069` | Graph entities/rings match dataset (`Device`/`Card` or `Merchant`/`Card`), feedback promotes labeled data, reports match expected counts | `[5.4.4]` |
| M6 | `[5.4.5]` NFRs, Media, Report & Drive upload | M2–M5 completed | Execute `NFR-01..NFR-04` (including Local Desktop mode parity), record Light Mode PNGs + 1080p MP4 videos, compile report/defect log, upload to Drive | `gdrive` confirms `USFDS-Evaluation-5.4/` populated with all reports, tables, PNGs, MP4s, and raw JSON | `[5.4.5]`, `NFR-01..04` |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)

- [x] **M1 — Environment, Stack, Modal SDK & Tunnel Setup** (infra):
  - [x] Confirm `usfds-web` UI/UX redesign is merged on target branch (completed 26-12-25)
  - [x] Install `ffmpeg` (via `sudo apt-get`) and `cloudflared` binary
  - [x] Start Docker Compose stack (PostgreSQL 17 + Apache AGE, ClickHouse, RustFS, `usfds-server` with `modal` SDK installed in runtime, `usfds-worker`, `usfds-web`)
  - [x] Start `cloudflared` Quick Tunnel to RustFS (`127.0.0.1:9000`), set `USFDS_S3_PUBLIC_ENDPOINT_URL`, verify presigned S3v4 GET/PUT
  - [x] Download `IEEE-CIS` and `Sparkov` from Google Drive, join `IEEE-CIS` (`train_transaction` + `train_identity`), and prepare contiguous `Sparkov` temporal window + out-of-time detection batch
  - [x] [verify] Stack health checks, Modal provider check, Light Mode UI smoke check
- [x] **M2 — `[5.4.1]` Data Management, Feature Engineering, Rules & Plugin Functional Testing** (e2e):
  - [x] Test project setup, user roles, dataset ingestion, auto schema mapping (`DEFAULT_SYSTEM_COLUMN_SPECS`), and data quality checks
  - [x] Configure & execute Feature Engineering pipelines
  - [x] Author, backtest, and approve fraud rules (including `risk_weight` and `ALLOW` rules)
  - [x] Functional test custom plugin uploads/runs (`logistic_regression`, `svm`) — excluded from benchmark table
  - [x] Capture Light Mode screenshots; auto-fix UI bugs (with tests) / log backend bugs
- [x] **M3 — `[5.4.2]` 6-Model Benchmarking & Multi-Model Comparison (`IEEE-CIS` & `Sparkov`)** (training, modal):
  - [x] Train `random_forest`, `xgboost`, `ffnn`, `cnn`, `lstm`, `gnn_temporal` on `IEEE-CIS` via Modal CPU (T4 blocked on Starter tier → `ISS-086`)
  - [x] Train all 6 models on `Sparkov` via Modal CPU
  - [x] Verify multi-model comparison UI in Light Mode (KPI table, winner strip, threshold modes, ROC/PR/Card-PR/Top-K/Trade-off charts, Config Diff)
  - [x] Export CSV, Markdown, and LaTeX tables and cross-check against persisted `custom_metrics` JSON
  - [x] Capture high-res Light Mode screenshots
- [x] **M4 — `[5.4.3]` Hybrid ML + Rule Detection & Decision Policy Evaluation** (inference):
  - [x] Run out-of-time batch detection comparing single-model vs multi-model ensemble + rules + `EntityBlacklist`
  - [x] Verify decision matrix, weighted score, and `ALLOW` override traces in Detection Result Explorer
  - [x] Measure batch throughput & alert volume reduction; capture Light Mode screenshots
- [x] **M5 — `[5.4.4]` Investigation Workbench, Apache AGE Fraud Ring Graph, Label Feedback & Insight Reports** (investigation, insight-report):
  - [x] Assign cases, review `decision_evidence`, record verdicts, and verify label feedback promotion back to Data Management
  - [x] Sync entities to Apache AGE and capture fraud ring graph visualizations (`Device`/`Card` on `IEEE-CIS` in UI; `Merchant`/`Card` on `Sparkov` verified via backend API due to `ISS-089`)
  - [x] Verify ClickHouse OLAP Insight & Report metrics and smoke-test `ISS-069` Custom Report Builder
  - [x] Capture Light Mode screenshots
- [x] **M6 — `[5.4.5]` Non-Functional Testing (`NFR-01..NFR-04`), Light Mode Media, Final Report & Google Drive Upload** (e2e, docs):
  - [x] `NFR-01`: API latency, batch inference throughput, training turnaround & resource usage table
  - [x] `NFR-02`: Local Desktop mode parity check vs Client–Server mode (12/12 PASS)
  - [x] `NFR-03`: RBAC, project isolation (`INV-002`), `GrantScope.OWN` (`INV-003`), secret hygiene (`INV-004`) (5/5 PASS)
  - [x] `NFR-04`: Resilience, invalid upload handling, archive-only lifecycle, worker restart/idempotency (5/6 PASS; `inv011_archive_dataset` logged as `ISS-090`)
  - [x] Record 1080p MP4 E2E & per-module demo videos using Playwright (`record_video_dir`) + `ffmpeg` in Light Mode
  - [x] Compile thesis-ready evaluation report (Markdown + CSV + LaTeX tables) and complete Defect Log
  - [x] Upload `USFDS-Evaluation-5.4/` bundle to Google Drive (`1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL` → `https://drive.google.com/drive/folders/1_TpV-3pp2V1hveG9Km-2qBM3x5z6yMpt`) and verify uploaded listing via `gdrive`

Checkpoint log:
- **26-12-25 M1–M6 Complete:** 12/12 Modal CPU runs (`xgboost` #1 on both IEEE-CIS PR-AUC `0.4886` & Sparkov PR-AUC `0.9097`), 8/8 full-OOT hybrid detection + 4/4 smoke checks, M5 (`24/30` cases resolved/project, Label Feedback promoted, ClickHouse synced `332k`/`442.9k`, `ISS-069` CRUD PASS), `NFR-01..04` executed, 29 Light Mode PNGs + 3× 1080p MP4s + 15 CSV/MD/LaTeX tables + 16 raw JSONs uploaded (`secret audit: checked=4, leaks=[]`). Drive: `https://drive.google.com/drive/folders/1_TpV-3pp2V1hveG9Km-2qBM3x5z6yMpt`.

## 7. Review hotspots (filled in after implementation)
- **8 UI bug fixes applied in `usfds-web` (`UI-001..UI-008`, `./scripts/test.sh web` 45/45 files & 159/159 tests PASS):**
  - `usfds-web/src/components/modules/feature_management/FeatureCatalogTab.tsx` (`UI-001` badge wrap)
  - `usfds-web/src/components/modules/model/ModelHubView.tsx` (`UI-002` `OwnerBadge` folded under timestamp, compact padding)
  - `usfds-web/src/components/layout/PageHeader.tsx` (`UI-003` `min-w-[280px]` & `flex-wrap`)
  - `usfds-web/src/components/modules/model/comparison/ComparisonKpiTable.tsx` (`UI-004` all 12 core columns fit at `1440×900`)
  - `usfds-web/src/components/modules/investigation/NetworkGraphExplorer.tsx` (`UI-005` `3650`-day window option, `UI-008` `max-h-28 overflow-y-auto` on pattern alert stack)
  - `usfds-web/src/components/modules/detection/DetectionJobsHubView.tsx` (`UI-006` folded `OwnerBadge`, removed owner column)
  - `usfds-web/src/components/common/OwnerBadge.tsx`, `usfds-web/src/components/modules/detection/DetectionResultExplorerView.tsx` (`UI-007` KPI card `OwnerBadge` truncation/overflow)
- **Backend/Infra defects discovered & logged (no backend edits):** `ISS-081`–`ISS-090` (in `docs/issues/12-25-2026.md`).

## 8. Open questions
- Prioritize fixing the 3 P1 backend issues (`ISS-081` torch pin, `ISS-082` DuckDB 512MB limit, `ISS-090` PG `SELECT DISTINCT` on JSON during dataset archive) and P2 `ISS-089` (Apache AGE `project_id` index) in follow-up tasks.

## 9. Manual E2E verification (post-merge)
- [x] Upload & verify Google Drive folder `USFDS-Evaluation-5.4/` (`report.md`, `defect_log.md`, `tables/`, `screenshots/`, `videos/`, `raw/`).
- [x] Verify Light Mode screenshots (29/29) and 1080p MP4 videos (3/3 QA frames) match thesis formatting requirements (`Report Board ISS-021`).
