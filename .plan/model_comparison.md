# Plan: Multi-Run Model Comparison & Thesis Export

> **Task ID:** `model_comparison` · **Issues:** ISS-078 · **Spec:** `docs/features/detection/training/suc-spec.md`
> **Conflict verdict:** NEEDS-SEQUENCING (Đợt 2 — chạy ngay sau khi `training_config_and_preprocessing` merge) · **Status:** Approved (26-12-18)

## 1. Context (facts)
- `TrainingRunDetailView.tsx` (`usfds-web/src/components/modules/model/TrainingRunDetailView.tsx:28-200`) và `ModelHubView.tsx` (`usfds-web/src/components/modules/model/ModelHubView.tsx:40-200`) hiện chỉ xem được kết quả đánh giá của từng `TrainingRun` riêng lẻ, không có màn hình hay API đối chiếu nhiều run cùng lúc.
- `MetricEvaluator.evaluate` (`usfds-core/src/usfds_core/services/training/evaluators/metric_evaluator.py:217-478`) đã lưu đầy đủ chỉ số TASK-105 (`roc_auc`, `pr_auc`, `pr_auc_at_0_2`, `f1_score`, `f2_score`, `mcc`, `precision_at_k`, `card_precision_at_k`, `roc_curve`, `pr_curve`, `pr_curve_card`, `threshold_tuning_grid`) vào `training_runs.custom_metrics`.
- `training_router.py` (`usfds-server/src/usfds_server/routers/training_router.py`), `trainingApi.ts`, `types/model.ts` và `TrainingRunDetailView.tsx` sẽ được sửa ở task `training_config_and_preprocessing` (`ISS-077`) để bổ sung `preprocessing_config` và `selected_features` trên `TrainingRunResponse`.

## 2. Goal, scope verdict & non-goals
- **Goal:** Cung cấp API và màn hình `/models/compare` cho phép so sánh 2–8 `TrainingRun` đã `COMPLETED` trong cùng project (Leaderboard theo Baseline + Delta, chuyển đổi ngưỡng tối ưu/chung, biểu đồ chồng ROC/PR/P@K, Config Diff tiền xử lý & siêu tham số, xuất CSV / Markdown / LaTeX cho khóa luận).
- **Scope:** OK
- **Non-goals / omitted:**
  - Không đọc `eval_predictions.parquet` trên server để chạy kiểm định thống kê (Bootstrap CI / McNemar test).
  - Không so sánh xuyên project.
  - Không giới hạn chỉ `ModelVersion` đã đăng ký (so sánh trực tiếp mọi `TrainingRun` ở trạng thái `COMPLETED`).
- **Assumptions:**
  - `training_config_and_preprocessing` (`ISS-077`) được merge trước khi triển khai task này nên `TrainingRun.preprocessing_config` và `TrainingRun.selected_features` đã có sẵn trên domain/API.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
sequenceDiagram
    participant HUB as "ModelHubView / RunDetailView"
    participant CMP as ModelComparisonView
    participant API as "POST /api/v1/training/runs/compare"
    participant SVC as TrainingOrchestrationService
    HUB->>CMP: "Navigate /models/compare?runs=id1,id2,..."
    CMP->>API: "{ project_id, run_ids }"
    API->>SVC: "compare_training_runs(project_id, run_ids, owner_filter)"
    SVC-->>API: "runs + same_dataset_artifact + artifact summaries"
    API-->>CMP: "CompareTrainingRunsResponse"
    CMP->>CMP: "KPI Delta + Overlaid ROC/PR/P@K + Config Diff + CSV/MD/LaTeX Export"
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| API / RBAC | Thêm `POST /api/v1/training/runs/compare` (request `{ project_id: UUID, run_ids: List[UUID] }` với `2 <= len <= 8`, loại trùng giữ thứ tự). Quyền `training:read` trên `project_id` + lọc `GrantScope.OWN` (`INV-002`, `INV-003`): nếu bất kỳ `run_id` nào không thuộc `project_id` hoặc không thuộc `owner_filter`, trả `404` (anti-404-oracle). Nếu run chưa `COMPLETED`, trả `400`. | Đọc hoàn toàn từ metadata DB (`training_runs`, `run_datasets`, `models`, `model_versions`), **0 đọc Parquet/DuckDB** (`P-03`, `INV-007`). |
| Response Contract | `CompareTrainingRunsResponse`: `same_dataset_artifact: bool`, `dataset_artifacts_summary: Dict[str, DatasetArtifactSummary]`, `runs: List[ComparableTrainingRunItem]` (gồm `run_id`, `run_name`, `model_id`, `model_name`, `display_name`, `framework`, `version_semver`, `dataset_artifact_id`, `dataset_name`, `duration_seconds`, `created_at`, `default_threshold`, `recommended_threshold`, `hyperparameters`, `preprocessing_config`, `selected_features`, `custom_metrics`). | Tái sử dụng toàn bộ metrics & curves đã có sẵn trong `custom_metrics`. |
| Web Routes & Entry Points | Thêm `<Route path="compare" element={<ModelComparisonView />} />` trong `usfds-web/src/pages/ModelTrainingPage.tsx`. Mở từ 2 điểm: (1) nút "So sánh với mô hình khác" trên `TrainingRunDetailView.tsx` (pin run hiện tại làm Baseline + modal/drawer chọn thêm run); (2) checkbox multi-select trên bảng `COMPLETED` runs trong `ModelHubView.tsx` kèm thanh action "So sánh (N)". | Thuận tiện cho cả luồng đi từ danh sách lẫn đi từ chi tiết 1 run. |
| Analysis Panels & Export | (1) Banner cảnh báo khi `!same_dataset_artifact` ("Các mô hình đánh giá trên tập dữ liệu khác nhau"). (2) **KPI Leaderboard:** chọn Baseline, cột Delta (`+` / `-`), highlight giá trị tốt nhất, nút chuyển giữa **Ngưỡng tối ưu riêng** và **Ngưỡng chung (slider)** nội suy từ `threshold_tuning_grid`. (3) **Biểu đồ chồng:** ROC Curve, PR Curve (Transaction & Card), P@K (`50/100/200/500`) dùng `chartTokens` chuẩn `docs/design-system.md`. (4) **Config Diff:** so sánh `dataset_artifact`, `selected_features`, `preprocessing_config.*`, `hyperparameters.*` kèm toggle "Chỉ hiện tham số khác biệt". (5) `comparisonExport.ts`: xuất **CSV**, **Markdown**, và **LaTeX (`booktabs`, escape `_`/`%`, `\textbf{}` cho giá trị tốt nhất)**. | Phục vụ trực tiếp việc phân tích và chép bảng kết quả vào báo cáo khóa luận. |

### Edge cases, concurrency & failure handling
- **Run cũ không có `threshold_tuning_grid` hoặc `card_precision_at_k`:** Hiển thị `—` cho các ô thiếu và chỉ vẽ các run có curve tương ứng, không crash UI.
- **Định dạng đường cong không đồng nhất / quá nhiều điểm:** Guard kiểm tra mảng `fpr`/`tpr`/`precision`/`recall` khác rỗng và bằng độ dài trước khi vẽ SVG polyline.
- **Khác tập đánh giá (`!same_dataset_artifact`):** Vẫn cho phép so sánh (đúng yêu cầu thực nghiệm đa phiên bản FE) nhưng luôn hiển thị banner cảnh báo rõ ràng và ghi chú dòng cảnh báo ở file Markdown/LaTeX export.
- **LaTeX & CSV escaping:** `comparisonExport.ts` escape đầy đủ `_`, `%`, `&`, `#` trong tên model/run khi sinh LaTeX và quote chuẩn RFC-4180 khi sinh CSV.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | Thêm `compare_training_runs(...)` |
| modify | `usfds-server/src/usfds_server/schemas/training_api_schemas.py` | M1 | Thêm `CompareTrainingRunsRequest`, `CompareTrainingRunsResponse`, `ComparableTrainingRunItem` |
| modify | `usfds-server/src/usfds_server/routers/training_router.py` | M1 | Thêm `POST /api/v1/training/runs/compare` |
| create | `usfds-web/src/utils/comparisonExport.ts` | M2 | Pure helpers xuất CSV, Markdown, LaTeX (`booktabs`) |
| create | `usfds-web/src/hooks/useModelComparison.ts` | M2 | Hook fetch compare + quản lý Baseline, threshold mode, diff filter |
| create | `usfds-web/src/components/modules/model/ModelComparisonView.tsx` | M2 | Trang `/models/compare` |
| create | `usfds-web/src/components/modules/model/comparison/ComparisonChartsPanel.tsx` | M2 | Biểu đồ chồng ROC, PR (Tx & Card), P@K |
| create | `usfds-web/src/components/modules/model/comparison/ComparisonKpiTable.tsx` | M2 | Bảng KPI + Baseline Delta + Best highlight + Export menu |
| create | `usfds-web/src/components/modules/model/comparison/ComparisonConfigDiff.tsx` | M2 | Bảng Diff tiền xử lý & siêu tham số |
| modify | `usfds-web/src/types/model.ts` | M2 | Thêm types `CompareTrainingRunsResponse`, `ComparableTrainingRunItem` |
| modify | `usfds-web/src/api/trainingApi.ts` | M2 | Thêm `compareTrainingRuns(...)` |
| modify | `usfds-web/src/pages/ModelTrainingPage.tsx` | M2 | Thêm sub-route `compare` |
| modify | `usfds-web/src/components/modules/model/ModelHubView.tsx` | M2 | Checkbox multi-select & nút "So sánh (N)" |
| modify | `usfds-web/src/components/modules/model/TrainingRunDetailView.tsx` | M2 | Nút "So sánh với mô hình khác" + picker modal |
| modify | `usfds-web/src/components/modules/model/index.ts` | M2 | Append-only export `ModelComparisonView` |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | Yes: `training_config_and_preprocessing` (`ISS-077`) cho `preprocessing_config` và `selected_features` |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | Yes: `training_router.py`, `trainingApi.ts`, `types/model.ts`, `TrainingRunDetailView.tsx` trùng với `training_config_and_preprocessing` |
| C2 | Hot-spot files touched | `usfds-web/src/components/modules/model/index.ts` (append-only) |
| C3 | Schema change | No (không cần Alembic migration) |
| C4 | Public contract change | No (chỉ thêm endpoint mới `POST /api/v1/training/runs/compare`) |
| C5 | Shared UI shell change | No (`ModelTrainingPage.tsx` sub-route nội bộ module `/models/*`) |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | `POST /api/v1/training/runs/compare` kiểm tra `training:read`, project scope (`INV-002`), và `GrantScope.OWN` (`INV-003`): trả `404` nếu có `run_id` ngoài project hoặc không thuộc owner. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | No | N/A |
| Principles (`P-NN`) | Yes | `P-03`: API chỉ đọc DB metadata đã tổng hợp sẵn, không load Parquet. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | No | Không dùng pandas, không đụng DB schema (`INV-006`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | No | N/A (read-only compare). |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Dùng trực tiếp metrics TASK-105 chuẩn (`INV-013`) từ `custom_metrics` và ngưỡng trong `threshold_tuning_grid`. |
| Architecture Doc-Sync (`INV-015`) | No | Không thay đổi contract `C1–C5`, state machine hay bảng DB (`—`). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_compare_training_runs_happy_path_and_cross_artifact_flag` (`usfds-server/tests/test_training_api.py`) | 3 `TrainingRun` `COMPLETED` (2 cùng artifact, 1 khác artifact) có `custom_metrics` & `preprocessing_config` | `POST /api/v1/training/runs/compare` | Trả về đủ 3 runs theo thứ tự yêu cầu, `same_dataset_artifact=False` khi trộn artifact và `True` khi cùng artifact | ISS-078 |
| M1 | `test_compare_training_runs_enforces_project_own_and_status_guards` (`usfds-server/tests/test_training_api.py`) | Run thuộc project khác, run của user khác với `OWN` scope, run `FAILED`, và list 1 hoặc 9 run | Gọi `POST /api/v1/training/runs/compare` | Trả `404` cho cross-project / `OWN` (`INV-002`, `INV-003`), `400` cho `FAILED`, `422` cho `< 2` hoặc `> 8` run | ISS-078, INV-002, INV-003 |
| M2 | `test_comparison_export_formats_and_latex_escaping` (`usfds-web/src/utils/comparisonExport.test.ts`) | Danh sách run có tên chứa `_`, `%` và giá trị metric tốt nhất | Gọi hàm xuất CSV, Markdown, LaTeX | LaTeX dùng `booktabs`, escape đúng `\_` / `\%`, bọc `\textbf{...}` cho ô tốt nhất | ISS-078 |
| M2 | `test_model_comparison_view_delta_threshold_diff_and_entry_points` (`usfds-web/src/components/modules/model/ModelComparisonView.test.tsx`) | Mock `compareTrainingRuns` với 2 run khác artifact & khác hyperparams | Đổi Baseline, chuyển sang "Ngưỡng chung", bật "Chỉ hiện khác biệt", mở từ `ModelHubView` & `TrainingRunDetailView` | Hiển thị banner cảnh báo khác artifact, delta tính lại theo Baseline, ẩn tham số giống nhau khi bật lọc | ISS-078 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Compare service & API** (`usfds-core`, `usfds-server`):
  - [x] [tests] Viết test M1 trong `usfds-server/tests/test_training_api.py`
  - [x] [core] Thêm `compare_training_runs` trong `training_service.py`
  - [x] [server] Thêm schemas và route `POST /api/v1/training/runs/compare` trong `training_router.py`
  - [x] [verify] `./scripts/test.sh core server`
- [x] **M2 — Comparison UI, Charts, Config Diff & Export** (`usfds-web`):
  - [x] [tests] Viết test M2 (`comparisonExport.test.ts`, `ModelComparisonView.test.tsx`, cập nhật `ModelHubView.test.tsx` & `TrainingRunDetailView.test.tsx`)
  - [x] [web] Cài đặt `comparisonExport.ts`, `useModelComparison.ts`, `ModelComparisonView.tsx` + 3 sub-components, nối route và 2 điểm vào
  - [x] [verify] `./scripts/test.sh web`
- [x] **M3 — Full regression** (all packages):
  - [x] [verify] Chạy full `./scripts/test.sh` và `usfds-review` trước Final Report

Checkpoint log:
- 26-12-18 M1 done: `usfds-core` 332 passed / 15 skipped (`./scripts/test.sh core`) + targeted `compare_training_runs` & `route_security_guard` 8 passed; notes: full `server` suite queued in M3 regression
- 26-12-18 M2 done: `usfds-web` 43 files / 151 tests passed (`./scripts/test.sh web`), `npm run build` exit 0, `npm run lint` 0 errors; notes: `ModelComparisonView` + 3 panels have 0 `src/api/*` imports (`INV-014`)
- 26-12-18 M3 done: `./scripts/test.sh` PASS across all 6 packages (`core` 332 passed / 15 skipped, `infra` 117 passed, `server` 121 passed, `worker` 26 passed, `cli` 5 passed, `web` 43 files / 153 tests + 3 pretest passed), `npm run build` exit 0, `npm run lint` 0 errors; `usfds-review` verdict `APPROVE_WITH_NOTES` (all 3 `MAJOR` + clean `MINOR` + test gaps fixed & re-verified)

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/training/training_service.py` & `usfds-server/src/usfds_server/routers/training_router.py` — `compare_training_runs` + `POST /api/v1/training/runs/compare` (`INV-002`, `INV-003`, `404` before `400` order invariance, `P-03` zero Parquet reads).
- `usfds-web/src/utils/comparisonExport.ts` — `resolveRunMetricsAtThreshold` (aligned `optimal` F1/F2, `shared` grid interpolation + `null` fallback), single-pass `escapeLatexText`, CSV/Markdown escaping.
- `usfds-web/src/hooks/useModelComparison.ts` & `usfds-web/src/components/modules/model/TrainingRunDetailView.tsx` — stale-async-fetch request counter guards & compare picker error handling.
- `usfds-web/src/components/modules/model/comparison/{ComparisonChartsPanel,ComparisonKpiTable,ComparisonConfigDiff}.tsx` — Light/Dark `seriesColors` contrast, curve guards, Baseline/Delta, and Config Diff.

## 8. Open questions
- —

## 9. Manual E2E verification (post-merge)
- [ ] Chạy 3 mô hình trên cùng `FEATURE_ENGINEERED` artifact (VD: XGBoost với SMOTE vs không SMOTE, và LSTM), mở `/models/compare` từ cả `ModelHubView` và `TrainingRunDetailView`, kiểm tra hiển thị Light/Dark theme và dán bảng LaTeX xuất ra vào trình biên dịch LaTeX.
