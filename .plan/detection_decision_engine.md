# Plan: Pluggable Multi-Model & Multi-Rule Detection Decision Engine (TASK-107)

> **Task ID:** `detection_decision_engine` · **Issues:** ISS-079 · **Spec:** `docs/features/detection/inference/suc-spec.md` · [Notion TASK-107](https://app.notion.com/p/40db99c6a9508026a2e9f0b74659b212)
> **Conflict verdict:** PARALLEL-SAFE (Đợt 1 song song với `training_config_and_preprocessing`) · **Status:** Approved (26-12-18)

## 1. Context (facts)
- `BatchInferenceExecutor._evaluate_hybrid_decisions` (`usfds-core/src/usfds_core/services/inference/executor.py:433-639`) và `BatchInferencePayload` (`usfds-core/src/usfds_core/domain/schemas/inference_payload.py:19-42`) chỉ hỗ trợ tối đa 1 `ModelVersion` (`model_version_id`) và đóng cứng logic `BR-DT-07` (`Rule REJECT > Rule REVIEW hoặc model_score >= threshold > ALLOW` tại dòng `545-556`).
- `RuleVersion` (`usfds-core/src/usfds_core/domain/entities/rule.py:8-18`, `usfds-infra/src/usfds_infra/database/tables/rule.py:48-69`) chưa có cột `risk_weight`.
- `EntityBlacklist` (`usfds-core/src/usfds_core/domain/entities/case.py:79-92`, `usfds-infra/src/usfds_infra/database/case_models.py:49-66`) chưa được nối vào Bước Pre-Screening của `BatchInferenceExecutor`.
- `ProjectSchemaValidator.validate_rule_condition` (`usfds-core/src/usfds_core/services/project_management/schema_validator.py:470-475`) mới nhận biến `model_score`, `model.score`, `model.fraud_probability`, chưa chấp nhận `model.ensemble_score` và `model.<model_name>.score`.
- `DetectionJobModel` (`usfds-infra/src/usfds_infra/database/tables/detection.py:10-50`) và `ProjectModel` (`usfds-infra/src/usfds_infra/database/tables/project.py:10-30`) chưa lưu `decision_policy` / `default_decision_policy`; luồng `auto_detect` (`usfds-infra/src/usfds_infra/ingestion/runner.py:78-82`) hiện chỉ gọi `start_detection_job` với 1 `model_version_id`.

## 2. Goal, scope verdict & non-goals
- **Goal:** Xây dựng Detection Decision Engine pluggable (`P-02`) 3 tầng cho phép kết hợp $M \ge 0$ mô hình (`M1..M5`), tập luật có trọng số `risk_weight` + `RuleAction.ALLOW` + `EntityBlacklist` pre-screening, và 4 chính sách hợp nhất (`H1..H4`) cấu hình mặc định theo Project (dùng cho cả `auto_detect`) hoặc ghi đè theo từng `DetectionJob`, kèm giải trình chi tiết ở Detection Result và Investigation Workbench.
- **Scope:** OK
- **Non-goals / omitted:**
  - **Không** thêm `RuleStatus.SHADOW` (giữ nguyên state machine `RuleStatus`).
  - **Không** tạo bảng/UI `EntityWhitelist` riêng (`RuleAction.ALLOW` đóng vai trò luật miễn trừ).
  - **Không** thêm panel phân tích Champion-vs-Challenger vào Insight & Report (Insight giữ nguyên đọc `final_action` & `model_score`).
  - Không thay đổi luồng legacy `Deployment` / online inference.
- **Assumptions:**
  - Tất cả mô hình trong một `DetectionJob` đều là `APPROVED`, không `ARCHIVED`, thuộc cùng `project_id` (hoặc global built-in nếu đã có version thuộc project).

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
flowchart LR
    IN["Input RAW Batch"] --> BL["Step 1: EntityBlacklist Pre-Screening\n(snapshot from DB)"]
    BL --> ML["Step 2: Multi-Model Scoring\n(M models + Layer 1 Registry M1..M5)"]
    ML --> RL["Step 3: Multi-Rule JsonLogic\n(risk_weight + model.* context)"]
    RL --> HY["Step 4: Hybrid Aggregator\n(Layer 3 Registry H1..H4)"]
    HY --> PQ["predictions.parquet\n(C5 + decision_trace + breakdown)"]
```

```mermaid
erDiagram
    projects ||--o{ detection_jobs : configures
    projects {
        json default_decision_policy "Project default policy"
    }
    detection_jobs {
        json decision_policy "Immutable job snapshot"
    }
    rule_versions {
        float risk_weight "0..100 weight"
    }
    fraud_cases {
        json decision_evidence "Multi-model & trace"
    }
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Pluggable Layer 1 (`P-02`) | Package mới `usfds-core/src/usfds_core/services/inference/decision_engine/` (**0 pandas**, **0 DB**): `IModelAggregationPolicy` + registry cho 5 chế độ: `M1` `WEIGHTED_AVERAGE` ($\sum w_i p_i$), `M2` `THRESHOLD_CALIBRATED` (piecewise linear $\theta_i \to 0.5$ rồi trung bình có trọng số $\sum w_i \tilde{p}_i$), `M3` `MAX_RISK` ($\max_i \tilde{p}_i$), `M4` `MAJORITY_VOTING` ($\sum \mathbb{I}(p_i \ge \theta_i) \ge K$ hoặc weighted quorum ratio), `M5` `CHAMPION_CHALLENGER` (chỉ 1 `CHAMPION` quyết định $S_{\text{ML}}$, các `CHALLENGER` chỉ ghi log `model_scores_breakdown`). | Thêm chế độ mới chỉ cần đăng ký 1 class vào registry, không dùng `if/else` rải rác. |
| Layer 2 Rules & Blacklist | `RuleVersion.risk_weight` (`0.0..100.0`, default `25.0` cho `REVIEW`/`REJECT`, `0.0` cho `ALLOW`). $S_{\text{Rule}} = \min(100.0, \sum_{j \in \text{Triggered non-ALLOW}} w_j)$. `BatchInferencePayload` nhận snapshot `blacklist_entries: List[BlacklistEntrySnapshot]` (`USER_ID`, `CARD_ID`, `DEVICE_ID`, `IP_ADDRESS`, `MERCHANT_ID`) tra cứu theo `resolve_canonical_column()` (`INV-010`) khi `use_blacklist=True`. `RuleAction.ALLOW` là luật miễn trừ (có cờ `allow_ml_extreme_override` + `ml_override_threshold`). Ngữ cảnh JsonLogic luôn bơm `model_score`, `model.score`, `model.fraud_probability`, `model.ensemble_score`, và `model.<sanitized_model_name>.score` / `.calibrated_score`; cập nhật `ProjectSchemaValidator.validate_rule_condition` (`BR-PM-05`). | Tận dụng `EntityBlacklist` và `RuleAction.ALLOW` sẵn có, giữ executor không chạm DB (`INV-005`). |
| Pluggable Layer 3 (`P-02`) | `IHybridDecisionPolicy` + registry cho 4 chế độ: `H1` `PRIORITY_WATERFALL` (giữ hành vi `BR-DT-07` mở rộng), `H2` `UNIFIED_RISK_SCORE` (hỗ trợ `formula: "weighted_blend"` $\alpha S_{\text{ML}} + (1-\alpha) S_{\text{Rule}}$ và `"additive_boost"` $\min(100, S_{\text{ML}} + \beta S_{\text{Rule}})$ với 2 ngưỡng `reject_threshold`, `review_threshold`), `H3` `MATRIX_2D` (lưới $3 \times 3$ `Rule Tier x ML Tier` cho phép chỉnh sửa từng ô), `H4` `RULE_AST_ONLY` (Rule với `model.*` đưa phán quyết + `fallback_on_no_rule`: `ALLOW` hoặc `ML_THRESHOLD`). | Đáp ứng đầy đủ 4 kiến trúc trong Notion `TASK-107`. |
| Multi-Model Execution | Mở rộng `BatchInferencePayload` với `models: List[InferenceModelSpec]`, `decision_policy: Optional[DecisionPolicyConfig]`, `blacklist_entries`. Giữ nguyên các field cũ (`model_version_id`, `model_artifact_uri`, `decision_threshold`) để tương thích ngược hoàn toàn: khi chỉ có 1 model và không truyền `decision_policy`, tự động bọc thành 1 model + `H1`. Cache kết quả `apply_domain_feature_engineers` theo `(fe_artifact_path, sorted(column_mapping))` để các model dùng chung FE không chạy lại 2 lần. | Chấm điểm song song tuần tự sạch sẽ trên cùng batch, không phá vỡ test/job cũ. |
| API / RBAC & Project Default (`P-01`) | Thêm `GET /api/v1/projects/{project_id}/decision-policy` (`project:read`) và `PUT /api/v1/projects/{project_id}/decision-policy` (`project:update`). `POST /api/v1/detection/jobs`: `StartDetectionJobRequest` thêm `decision_policy: Optional[DecisionPolicyConfig]` và `save_as_project_default: bool = False` (lưu default yêu cầu `project:update`). Nếu bỏ trống `decision_policy`, kế thừa `project.default_decision_policy` (kể cả khi `auto_detect` trong `ingestion/runner.py` chạy). Kiểm tra mọi `model_version_id` thuộc `project_id` + `APPROVED` (`INV-002`, `INV-011`). `POST/PUT /api/v1/rules` nhận `risk_weight` (đổi `risk_weight` tạo `RuleVersion` mới). | Đáp ứng `P-01` (cấu hình sống trên Project, snapshot bất biến trên Job). |
| `predictions.parquet` (`C5`) & UI | Giữ nguyên toàn bộ cột cũ (`model_score` = $S_{\text{ML}} \in [0,1]$, `final_action`, `is_flagged`, ...), bổ sung `model_scores_breakdown`, `rule_risk_score`, `unified_risk_score`, `watchlist_hit`, `decision_trace` (`ProjectWarehouse` dùng `union_by_name=true`). UI: `RuleVersion` `risk_weight` trong Rule Studio/Catalog; `ProjectSettingsView` thêm mục Chính sách Phán quyết mặc định; `DetectionJobWizardView` chọn đa mô hình (`M1..M5`) + ma trận/công thức (`H1..H4`); `DetectionResultExplorerView` & `CaseWorkbenchView` (`Case.decision_evidence`) hiển thị đầy đủ giải trình điểm từng mô hình, điểm rule, blacklist hit và decision trace. | Tương thích ngược 100% với Warehouse & Insight (`C5`). |

### Edge cases, concurrency & failure handling
- **Rule-only (`M = 0`):** Khi không chọn model nào, $S_{\text{ML}} = 0$, `has_model = False`, vẫn chạy được `H1..H4` (và `RuleAction.ALLOW` / `EntityBlacklist`) bình thường.
- **Validation tham số Policy:** Chặn `weight <= 0` khi có model tham gia, tự động chuẩn hóa tổng trọng số về `1.0`; với `M2`, kẹp $\theta_i \in [10^{-6}, 1 - 10^{-6}]$ tránh chia cho 0; với `M5`, bắt buộc có đúng 1 `CHAMPION` khi $M \ge 1$; với `H2`, bắt buộc `0 < review_threshold <= reject_threshold <= 100`.
- **`INV-011` Archive Guard cho Multi-Model:** Khi kiểm tra xem `Model` hoặc `ModelVersion` có đang được `DetectionJob` active (`PENDING`/`RUNNING`) tham chiếu hay không, kiểm tra cả `job.model_version_id` lẫn toàn bộ `model_version_id` bên trong `job.decision_policy["models"]`.
- **`auto_detect` khi default policy có model bị deprecated/archived:** Validate tất cả `model_version_id` của default policy trước khi dispatch; nếu có version không còn `APPROVED`, log cảnh báo rõ ràng và fail `auto_detect` an toàn mà không làm fail `IngestionRun` đã commit (`INV-008`).

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `usfds-core/src/usfds_core/domain/schemas/decision_policy.py` | M1 | DTOs `DecisionPolicyConfig`, `ModelAggregationMode`, `HybridDecisionMode`, `BlacklistEntrySnapshot` |
| create | `usfds-core/src/usfds_core/services/inference/decision_engine/__init__.py` | M1 | Exports & registry lookup |
| create | `usfds-core/src/usfds_core/services/inference/decision_engine/model_aggregation.py` | M1 | `IModelAggregationPolicy` + `M1..M5` (0 pandas) |
| create | `usfds-core/src/usfds_core/services/inference/decision_engine/hybrid_policies.py` | M1 | `IHybridDecisionPolicy` + `H1..H4` + blacklist/ALLOW gate (0 pandas) |
| create | `usfds-core/src/usfds_core/services/inference/decision_engine/engine.py` | M1 | Orchestrator đánh giá row-level & `decision_trace` (0 pandas) |
| modify | `usfds-core/src/usfds_core/domain/entities/rule.py` | M1 | Thêm `risk_weight: float = 25.0` vào `RuleVersion` |
| modify | `usfds-core/src/usfds_core/domain/entities/system.py` | M1 | Thêm `default_decision_policy: Optional[Dict[str, Any]] = None` vào `Project` |
| modify | `usfds-core/src/usfds_core/domain/entities/detection.py` | M1 | Thêm `decision_policy: Optional[Dict[str, Any]] = None` vào `DetectionJob` |
| modify | `usfds-core/src/usfds_core/domain/entities/case.py` | M1 | Thêm `decision_evidence: Optional[Dict[str, Any]] = None` vào `Case` |
| modify | `usfds-core/src/usfds_core/domain/schemas/inference_payload.py` | M1 | Thêm `models`, `decision_policy`, `blacklist_entries` vào `BatchInferencePayload`; `risk_weight` vào `ActiveRuleSnapshot` |
| modify | `usfds-core/src/usfds_core/services/project_management/schema_validator.py` | M1 | Chấp nhận `model.ensemble_score`, `model.<name>.score` / `.calibrated_score` |
| modify | `usfds-core/src/usfds_core/services/rule_engine/manager.py` | M1 | Hỗ trợ `risk_weight` (`0..100`) khi create/update rule |
| modify | `usfds-core/src/usfds_core/services/inference/executor.py` | M1 | Chấm đa mô hình (cache FE) + gọi `decision_engine` + ghi thêm cột trace vào `predictions.parquet` |
| modify | `usfds-core/src/usfds_core/services/inference/inference_service.py` | M1 | Multi-model lineage & authz, kế thừa `project.default_decision_policy`, blacklist snapshot, truyền trace vào `results` & `send_to_investigation` |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | Kiểm tra `INV-011` cả `model_version_id` nằm trong `job.decision_policy` |
| modify | `usfds-infra/src/usfds_infra/database/tables/project.py` | M2 | Thêm `default_decision_policy` (`JSON`, nullable) |
| modify | `usfds-infra/src/usfds_infra/database/tables/detection.py` | M2 | Thêm `decision_policy` (`JSON`, nullable) |
| modify | `usfds-infra/src/usfds_infra/database/tables/rule.py` | M2 | Thêm `risk_weight` (`Float`, `server_default="25.0"`) |
| modify | `usfds-infra/src/usfds_infra/database/case_models.py` | M2 | Thêm `decision_evidence` (`JSON`, nullable) |
| modify | `usfds-infra/src/usfds_infra/database/repos/project.py` | M2 | Map `default_decision_policy` |
| modify | `usfds-infra/src/usfds_infra/database/repos/detection.py` | M2 | Map `decision_policy` |
| modify | `usfds-infra/src/usfds_infra/database/repos/rule.py` | M2 | Map `risk_weight` |
| modify | `usfds-infra/src/usfds_infra/ingestion/runner.py` | M2 | Cho phép `auto_detect` kế thừa `project.default_decision_policy` |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_detection_decision_engine.py` | M2 | 1 Alembic rev (one head) |
| modify | `usfds-server/src/usfds_server/schemas/project_api_schemas.py` | M3 | Schema `DecisionPolicyConfig` / `ProjectDecisionPolicyResponse` |
| modify | `usfds-server/src/usfds_server/routers/project_router.py` | M3 | `GET/PUT /api/v1/projects/{project_id}/decision-policy` |
| modify | `usfds-server/src/usfds_server/schemas/rule_api_schemas.py` | M3 | Thêm `risk_weight` vào Create/Update/Response rule |
| modify | `usfds-server/src/usfds_server/routers/rule_router.py` | M3 | Truyền & trả `risk_weight` |
| modify | `usfds-server/src/usfds_server/schemas/detection_api_schemas.py` | M3 | Mở rộng `StartDetectionJobRequest`, `DetectionJobResponse`, `DetectionTransactionRecordResponse`, `TriggeredRuleDetailResponse` |
| modify | `usfds-server/src/usfds_server/routers/detection_router.py` | M3 | Truyền `decision_policy`, `save_as_project_default`, trả breakdown & propagate `decision_evidence` |
| modify | `usfds-server/src/usfds_server/schemas/investigation_api_schemas.py` | M3 | Thêm `decision_evidence` vào `CaseResponse` & `CaseIntakeRequest` |
| modify | `usfds-server/src/usfds_server/routers/investigation_router.py` | M3 | Map `decision_evidence` |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M3 | Đảm bảo `handle_batch_inference` chuyển `decision_policy` & `blacklist_entries` đầy đủ trong Phase 1/2/3 |
| modify | `usfds-web/src/types/rule.ts` | M4 | Thêm `risk_weight` |
| modify | `usfds-web/src/types/detection.ts` | M4 | Types `DecisionPolicyConfig`, `model_scores_breakdown`, `decision_trace`, `watchlist_hit` |
| modify | `usfds-web/src/types/investigation.ts` | M4 | Thêm `decision_evidence` trên `CaseResponse` |
| modify | `usfds-web/src/api/projectApi.ts` | M4 | `getDecisionPolicy`, `updateDecisionPolicy` |
| modify | `usfds-web/src/api/detectionApi.ts` | M4 | Gửi `decision_policy` & `save_as_project_default` |
| create | `usfds-web/src/components/modules/detection/DecisionPolicyEditor.tsx` | M4 | Component tái sử dụng cho Project Settings & Detection Wizard (M1..M5 + H1..H4 + Matrix 3×3) |
| modify | `usfds-web/src/components/modules/project_management/ProjectSettingsView.tsx` | M4 | Mục cấu hình Project Default Decision Policy |
| modify | `usfds-web/src/components/modules/rule/RuleOutcomeCard.tsx` | M4 | Input `risk_weight` (0–100) |
| modify | `usfds-web/src/components/modules/rule/RuleCatalogView.tsx` | M4 | Hiển thị badge `risk_weight` |
| modify | `usfds-web/src/components/modules/detection/DetectionJobWizardView.tsx` | M4 | Multi-model picker + `DecisionPolicyEditor` + lưu làm mặc định |
| modify | `usfds-web/src/components/modules/detection/DetectionResultExplorerView.tsx` | M4 | Hiển thị breakdown đa mô hình, `rule_risk_score`, `unified_risk_score`, `watchlist_hit`, `decision_trace` |
| modify | `usfds-web/src/components/modules/investigation/WorkbenchPanels.tsx` | M4 | Hiển thị `decision_evidence` card trong Case Workbench |
| modify | `docs/arch/02-data-and-lifecycle-flows.md` | M5 | Cập nhật `BR-DT-07` thành configurable Decision Engine & `C5` |
| modify | `docs/arch/04-data-model-erd.md` | M5 | Ghi chú 4 cột mới |
| modify | `docs/arch/modules/detection-and-rules.md` | M5 | Cập nhật kiến trúc 3 tầng + `risk_weight` + blacklist snapshot |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (không trùng `training_config_and_preprocessing` hay `docs_dashboard_architecture_review`) |
| C2 | Hot-spot files touched | Không chạm hot-spot registry (`enums.py` không thêm `RuleStatus.SHADOW`; nếu chỉ tạo migration nhớ rebase `down_revision` nếu `ISS-077` merge trước) |
| C3 | Schema change | Yes: 4 cột mới trên `projects`, `detection_jobs`, `rule_versions`, `fraud_cases` (1 Alembic revision) |
| C4 | Public contract change | Yes (additive optional): `StartDetectionJobRequest`, `DetectionJobResponse`, `RuleVersionResponse`, `CaseResponse`, `BatchInferencePayload` |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | `GET/PUT /decision-policy` kiểm tra `project:read` / `project:update`. `start_detection_job` kiểm tra mọi `model_version_id` trong `decision_policy.models` đều `APPROVED`, không `ARCHIVED` và thuộc `project_id` (`INV-002`); lưu default từ wizard yêu cầu `project:update`. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Không thay đổi cơ chế sandbox plugin hay presigned URL. |
| Principles (`P-NN`) | Yes | `P-01`: Project default decision policy lưu trên DB, sửa qua UI. `P-02`: Tầng 1 (`IModelAggregationPolicy`) và Tầng 3 (`IHybridDecisionPolicy`) dùng registry pluggable, không `if/else` ở call site. `P-03`: Chấm đa mô hình + rule + blacklist snapshot chạy hoàn toàn trong `BatchInferenceExecutor` (0 DB). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | Package `decision_engine/` hoàn toàn **0 pandas** (`INV-016`) và **0 DB** (`INV-005`). `predictions.parquet` mới vẫn đọc qua bounded DuckDB (`prediction_results.py`, `INV-007`). Alembic migration tương thích PostgreSQL (`INV-006`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | `handle_batch_inference` giữ nguyên 3-phase DB hygiene (`INV-008`): đọc blacklist snapshot & models ở Phase 1, chấm điểm ở Phase 2 (0 session), ghi kết quả ở Phase 3. Archive guard (`INV-011`) quét cả `decision_policy.models` của `DetectionJob` đang `PENDING`/`RUNNING`. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | `C3`: Mỗi model dùng đúng `artifact_manifest.json`, `fitted_feature_engineers.joblib`, `preprocessor.joblib`, `non_ml_columns` riêng. `C5`: giữ nguyên tên/kiểu các cột `predictions.parquet` cũ và chỉ thêm cột mới (`union_by_name=true`). `INV-010`: tra cứu cột blacklist bằng `resolve_canonical_column()`. |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `02-data-and-lifecycle-flows.md`, `04-data-model-erd.md`, `modules/detection-and-rules.md` ở M5. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_layer1_model_aggregation_policies_m1_to_m5` (`usfds-core/tests/test_decision_engine.py`) | 3 model với xác suất $p_i$ và ngưỡng $\theta_i$ khác nhau | Chạy lần lượt `M1..M5` | `M2` ánh xạ $\theta_i \to 0.50$; `M3` lấy max; `M4` đếm phiếu $\ge K$; `M5` chỉ dùng `CHAMPION` nhưng vẫn trả `CHALLENGER` trong breakdown | ISS-079, TASK-107, P-02 |
| M1 | `test_layer3_hybrid_policies_h1_to_h4_and_watchlist` (`usfds-core/tests/test_decision_engine.py`) | Bộ `ActiveRuleSnapshot` có `risk_weight`, `RuleAction.ALLOW` và `BlacklistEntrySnapshot` | Chạy `H1..H4` (bao gồm `weighted_blend`, `additive_boost`, `MATRIX_2D`, `RULE_AST_ONLY` với `model.<name>.score` và `ALLOW` override) | Kết quả và `decision_trace` khớp từng kịch bản; `BLACKLIST` luôn thắng `ALLOW`; `ALLOW` tôn trọng `ml_override_threshold` khi bật | ISS-079, TASK-107, INV-010 |
| M1 | `test_multi_model_batch_inference_executor_and_backward_compat` (`usfds-core/tests/test_decision_engine.py`) | 2 model artifacts (`C3`) + rules + blacklist snapshot; và 1 job legacy chỉ có `model_version_id` | Chạy `BatchInferenceExecutor.run()` cho cả hai | Job multi-model ghi đủ cột trace trong `predictions.parquet`; job legacy cho kết quả y hệt `BR-DT-07` cũ | ISS-079, C3, C5 |
| M1 | `test_schema_validator_accepts_multimodel_jsonlogic_vars` (`usfds-core/tests/test_rule_engine.py`) | Rule dùng `model.ensemble_score` và `model.xgboost.score` | Gọi `ProjectSchemaValidator.validate_rule_condition` | Hợp lệ cho biểu thức số học, từ chối so sánh chuỗi sai kiểu | ISS-079, BR-PM-05 |
| M2 | `test_decision_engine_migrations_and_archive_guard` (`usfds-infra/tests/test_detection_decision_persistence.py`) | Alembic head + `DetectionJob` RUNNING tham chiếu `model_version_id` trong `decision_policy.models` | Lưu & đọc `Project`, `DetectionJob`, `RuleVersion`, `Case`; thử archive `ModelVersion` | Toàn bộ field mới round-trip chính xác; archive bị chặn `409 Conflict` | ISS-079, INV-006, INV-011 |
| M3 | `test_project_default_policy_job_override_and_auto_detect` (`usfds-server/tests/test_detection_api.py`) | Project có `default_decision_policy` dùng `H2` + 2 model | Tạo job không truyền policy, tạo job override + `save_as_project_default`, thử gửi model của project khác, chạy `auto_detect` | Job & `auto_detect` kế thừa default; model project khác bị chặn `404/403` (`INV-002`); `send-to-investigation` mang `decision_evidence` sang Case | ISS-079, INV-002, P-01 |
| M4 | `test_detection_wizard_and_result_explorer_multimodel_ui` (`usfds-web/src/components/modules/detection/DetectionJobWizardView.test.tsx`) | Mock 2 `APPROVED` models, rules có `risk_weight` và Project default policy | Chọn 2 models + chế độ `M2` + `H3` Matrix 3×3 và xem kết quả ở `DetectionResultExplorerView` / `CaseWorkbenchView` | Payload gửi đủ `decision_policy`; UI render đúng breakdown từng model, điểm rule và ô ma trận | ISS-079 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Core pluggable Decision Engine & BatchInferenceExecutor** (`usfds-core`):
  - [x] [tests] Viết test M1 (`test_decision_engine.py`, `test_rule_engine.py`), xác nhận fail trước khi code
  - [x] [core] Tạo `decision_policy.py` và `services/inference/decision_engine/` (0 pandas, 0 DB)
  - [x] [core] Cập nhật entities (`rule`, `system`, `detection`, `case`), `inference_payload.py`, `schema_validator.py`, `rule_engine/manager.py`, `executor.py`, `inference_service.py`, `training_service.py`
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — Database migration, repos & ingestion auto_detect** (`usfds-infra`):
  - [x] [tests] Viết test M2 (`test_detection_decision_persistence.py`)
  - [x] [infra] Tạo 1 Alembic migration, cập nhật ORM tables + repos (`project`, `detection`, `rule`, `case`) + `ingestion/runner.py`
  - [x] [verify] `./scripts/test.sh infra`
- [x] **M3 — Server API & Worker** (`usfds-server`, `usfds-worker`):
  - [x] [tests] Viết test M3 (`test_detection_api.py`, `test_rule_api.py`, `test_investigation_api.py`)
  - [x] [server] Cập nhật schemas & routers (`project`, `rule`, `detection`, `investigation`)
  - [x] [worker] Kiểm tra/cập nhật `handlers.py` giữ 3-phase DB hygiene (`INV-008`)
  - [x] [verify] `./scripts/test.sh server worker`
- [x] **M4 — Web UI (Rule weight, Project Settings, Detection Wizard/Results, Case Workbench)** (`usfds-web`):
  - [x] [tests] Viết test M4 cho `DetectionJobWizardView`, `DetectionResultExplorerView`, `CaseWorkbenchView`
  - [x] [web] Tạo `DecisionPolicyEditor.tsx`, cập nhật `RuleOutcomeCard`, `RuleCatalogView`, `ProjectSettingsView`, `DetectionJobWizardView`, `DetectionResultExplorerView`, `WorkbenchPanels`
  - [x] [verify] `./scripts/test.sh web`
- [x] **M5 — Doc sync & full regression** (`docs/arch`, all packages):
  - [x] [docs] Cập nhật `docs/arch/02-data-and-lifecycle-flows.md`, `04-data-model-erd.md`, `modules/detection-and-rules.md`
  - [x] [verify] Chạy full `./scripts/test.sh` và `usfds-review` trước Final Report

Checkpoint log:
- [26-12-23] M1 PASS — `./scripts/test.sh core`: 336 passed, 15 skipped (inclu. `test_decision_engine.py`, `test_rule_engine.py`, `test_architecture_guards.py`).
- [26-12-23] M2 PASS — `./scripts/test.sh infra`: 118 passed (`test_detection_decision_persistence.py`, `test_migrations.py`, `test_pg_compat_guard.py`, `test_ingestion_runner_hygiene.py`).
- [26-12-23] M3 PASS — `./scripts/test.sh server`: 122 passed (`test_detection_api.py`, `test_route_security_guard.py`, `test_auth_and_rbac_api.py`); `./scripts/test.sh worker`: 26 passed.
- [26-12-23] M4 PASS — `./scripts/test.sh web`: 44 files / 154 tests passed (+ 3/3 pretest layering & theme guards), `npm run build` & `npm run lint` 0 errors.
- [26-12-23] M5 PASS — Doc-sync (`02`, `04`, `modules/detection-and-rules.md`), independent `usfds-review` (`PASS WITH NOTES` → all 4 `[RISK]` + 2 `[NIT]` fixed), final full regression GREEN: `core` 337 passed / 15 skipped, `infra` 118 passed, `server` 123 passed, `worker` 26 passed, `cli` 5 passed, `web` 44 files / 154 passed.

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/inference/decision_engine/` (`engine.py`, `model_aggregation.py`, `hybrid_policies.py`): 0-pandas / 0-DB pluggable `M1..M5` & `H1..H4` registries, finite float guards, duplicate `var_key` dedup, and `Blacklist -> H1..H4 -> ALLOW exemption` precedence.
- `usfds-core/src/usfds_core/services/inference/executor.py` (`_prepare_model_fe_dataframe`, `_score_single_model_spec`, `_evaluate_hybrid_decisions`): multi-model `C3` workspace isolation, companion-scoped `fe_cache` key, and additive `predictions.parquet` trace columns (`C5`).
- `usfds-core/src/usfds_core/services/inference/inference_service.py` (`start_detection_job`, `get_project_decision_policy`, `update_project_decision_policy`): `M2`/`M3` calibrated threshold parity (`0.50`), `Project.default_decision_policy` inheritance (including `auto_detect`), and `INV-002` multi-model lineage validation.
- `usfds-server/src/usfds_server/routers/detection_router.py` & `project_router.py`: `GrantScope.OWN` `project:update` check (`owner_id=existing_proj.user_id`) on `save_as_project_default=True`, `GET/PUT /api/v1/projects/{project_id}/decision-policy`, and `decision_evidence` extraction in `build_case_intake_from_job`.
- `usfds-infra/src/usfds_infra/database/migrations/versions/c7a9d4e2b801_add_detection_decision_engine.py`: single-head Alembic migration adding `projects.default_decision_policy`, `detection_jobs.decision_policy`, `rule_versions.risk_weight`, and `fraud_cases.decision_evidence` (SQLite + PostgreSQL compatible).
- `usfds-web/src/components/modules/detection/DecisionPolicyEditor.tsx` & `hooks/useProjectDecisionPolicy.ts`: pure presentational `M1..M5`/`H1..H4`/3×3 matrix editor (0 `src/api/*` imports, stale non-APPROVED model cleanup, derived draft state without `useEffect`).

## 8. Open questions
- —

## 9. Manual E2E verification (post-merge)
- [ ] Chạy Batch Detection với tổ hợp `XGBoost + LSTM` dùng `M2 (Threshold-Calibrated)` + `H3 (2D Policy Matrix)` + `EntityBlacklist` + `Rule ALLOW`, kiểm tra kết quả trên `DetectionResultExplorerView` và đưa 1 giao dịch sang `CaseWorkbenchView`.
- [ ] Kiểm tra `auto_detect` qua Banking Push API / External Pull để xác nhận job tự động dùng `Project Default Decision Policy`.
- [ ] Kiểm tra tương thích ngược `Insight & Report` (DuckDB / ClickHouse) khi `ProjectWarehouse` đọc lẫn lộn `predictions.parquet` cũ và mới.
