# Plan: Custom Report & Chart Builder (semantic layer trên `v_transactions`)

> **Task ID:** `custom_report_builder` · **Issues:** ISS-069 (mới; user chọn 069 vì ISS-066..068 đã được các plan nháp khác đề xuất) · **Spec:** `docs/features/insight_report/suc-spec.md` (bổ sung `SUC-26` sau khi được duyệt) · `docs/arch/modules/insight-and-warehouse.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Approved (26-11-30)

## 1. Context (facts)
- Mọi metric Insight hiện được viết sẵn trong `DuckDBInsightEngine` (`compute_executive_overview`, `compute_effectiveness_analysis`, `compute_typology_and_patterns` — `usfds-core/src/usfds_core/services/insight_report/engine.py:648,1406,1826`). User không tự tổ hợp được chỉ số × chiều × bộ lọc.
- Lớp phân tích chỉ có **1 bảng denormalized** `v_transactions` (facts warehouse dedup theo `event_id` + `v_cases`, đã tính sẵn `effective_label`, `label_origin` theo `label_source`) — `engine.py:148-213`. Không cần join → không cần semantic layer bên ngoài (Cube/MetricFlow) để suy luận join.
- Engine dùng bounded DuckDB (`create_bounded_duckdb_connection`, `usfds-core/src/usfds_core/services/warehouse/project_warehouse.py:96`) — `INV-007`. Khoảng tiền đã có `AMOUNT_BRACKET_SPECS` (`engine.py:55`).
- `InsightReportService._build_engine` (`service.py:193-221`) đã gom scope (project, job_ids, date range, label_source) và cô lập project (`BR-IR-01`).
- Router dùng helper `_report()` (`usfds-server/src/usfds_server/routers/insight_report_router.py:64-82`): chạy in-process hoặc qua `QUEUE_ANALYTICS/JOB_INSIGHT_REPORT` (`attempts=3`). Worker map operation → method qua `_INSIGHT_OPERATIONS` (`usfds-worker/src/usfds_worker/handlers.py:373,382-414`).
- RBAC đã có `report:read|create|export` (PROJECT) — `usfds-infra/src/usfds_infra/database/seed_rbac.py:71-73`; FE có `insightReport`, `createReport` trong `usfds-web/src/lib/feature-policy.ts:52,101`.
- FE: `InsightReportModule.tsx` có 4 tab (`usfds-web/src/components/modules/InsightReportModule.tsx:21-30`), file này nằm trong allowlist legacy gọi `api/*` trực tiếp (`usfds-web/tests/test_layering_guard.mjs:18`). Thư viện chart `recharts` đã cài.
- Module Insight hiện **không có bảng OLTP** (`docs/arch/04-data-model-erd.md:228`).

## 2. Goal, scope verdict & non-goals
- **Goal:** User có quyền `report:read` tự cấu hình report/chart (chọn measure, dimension, bộ lọc, loại chart) trên UI, xem kết quả tính từ `v_transactions` qua một semantic layer có quản trị (whitelist), và user có `report:create` lưu/sửa/xoá cấu hình đó theo project.
- **Scope:** OK — một luồng dọc core → infra → server → worker → web, tái sử dụng engine/queue/RBAC sẵn có; 1 bảng mới.
- **Non-goals / omitted (MVP):**
  - Công thức do user tự viết, SQL tự do, join sang bảng khác (`rules`, `audit_logs`…).
  - Measure phụ thuộc FN/TN (`Missed Fraud $`, `VDR`, `Customer Insult Rate`) — cần logic `ground_truth_coverage` của `BR-IR-04`; giữ ở dashboard viết sẵn.
  - Dimension "explode" `rule_code` (UNNEST làm đếm trùng measure).
  - Dashboard kéo-thả nhiều chart, chia sẻ, lập lịch gửi, export custom report ra file.
  - Thư viện semantic layer bên ngoài (Cube, MetricFlow, Boring Semantic Layer) — lý do ở §2.5.
- **Assumptions:**
  - Report lưu **chỉ spec** (measures/dimensions/filters/chart). Scope (khoảng ngày, job, nguồn nhãn) lấy từ `ReportScopeToolbar` lúc xem — giống 3 tab hiện có.
  - Saved report là tài nguyên cấp project (PROJECT scope), không phải lineage resource → được hard delete (`INV-011` chỉ áp archive-only cho 7 lineage resource).

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

Luồng chạy truy vấn custom:
```mermaid
sequenceDiagram
    participant UI as "CustomReportBuilderTab"
    participant H as "useCustomReportQuery"
    participant R as "insight_report_router"
    participant Q as "_report() / JOB_INSIGHT_REPORT"
    participant S as "InsightReportService.run_custom_report"
    participant C as "custom_report.compiler"
    participant E as "DuckDBInsightEngine"
    UI->>H: "spec + ReportScopeFilter"
    H->>R: "POST /api/v1/reports/custom/query"
    R->>R: "require_project_permission(report:read)"
    R->>Q: "operation=custom_query"
    Q->>S: "in-process hoặc worker usfds-analytics"
    S->>C: "validate_spec(spec) → compile(spec)"
    C-->>S: "SQL (identifier whitelist) + bound params"
    S->>E: "_build_engine(scope) → execute_custom_query(sql, params)"
    E-->>S: "rows (LIMIT max+1)"
    S-->>R: "columns, rows, truncated, small-sample flags"
    R-->>UI: "ApiResponse → recharts"
```

Compiler (semantic layer) — từ spec sang SQL:
```mermaid
flowchart LR
    SPEC["CustomReportSpec JSON"] --> VAL{"validate_spec"}
    VAL -->|"key ngoài catalog / sai giới hạn / chart không khớp"| ERR["ValueError → 400"]
    VAL --> CAT["catalog.MEASURES / DIMENSIONS"]
    CAT --> SEL["SELECT dim_expr, measure_expr"]
    SPEC --> WH["WHERE dim_expr IN (?, ?) — giá trị bind"]
    SEL --> SQL["FROM v_transactions GROUP BY ORDER BY LIMIT n+1"]
    WH --> SQL
    SQL --> OUT["(sql, params)"]
```

Bảng mới:
```mermaid
erDiagram
    projects ||--o{ custom_reports : "project_id (CASCADE)"
    users ||--o{ custom_reports : "owner_id (RESTRICT)"
    custom_reports {
        string custom_report_id PK
        string project_id FK
        string owner_id FK
        string name
        text description
        json spec
        int spec_version
        datetime created_at
        datetime updated_at
    }
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Semantic layer | **Tự viết compiler có whitelist** trong `usfds_core/services/insight_report/custom_report/` (`catalog.py`, `spec.py`, `compiler.py`). Không dùng thư viện ngoài. | Chỉ 1 bảng, không join. Cube cần service Node riêng và không đọc được `v_transactions` `:memory:`; MetricFlow cần dự án dbt. Compiler tự viết kiểm soát được `INV-013`. Compiler **không import `duckdb`** → không đụng allowlist `P-04`. |
| Catalog measures (14) | `tx_count`, `total_amount`, `avg_amount`, `flagged_count`, `flag_rate`, `review_count`, `reject_count`, `case_count`, `avg_model_score`, `distinct_users`, `confirmed_fraud_count`, `confirmed_fraud_amount`, `labeled_fraud_rate`, `verified_precision` | Measure theo nhãn chỉ dùng `effective_label IN (0,1)` (không trộn `UNVERIFIED`, `INV-013`). Rate = `x / NULLIF(n, 0)` → luôn ∈ `[0,1]` hoặc `null`. Mỗi measure có `label`, `format` (`count|currency|rate|score`), `requires_label`. |
| Catalog dimensions (16) | `tx_date` (grain `day|week|month`), `hour_utc`, `final_action`, `rule_action`, `label_origin`, `case_status`, `case_priority`, `model_version`, `job_name`, `amount_band` (từ `AMOUNT_BRACKET_SPECS`), `merchant_category`, `merchant_id`, `device_id`, `ip_address`, `card_id`, `user_id` | Chiều có cardinality cao (`merchant_id`, `device_id`, `ip_address`, `card_id`, `user_id`) bị đánh dấu `high_cardinality` → bắt buộc sort theo measure DESC và `limit ≤ 50`. `model_version` hiển thị tên qua `_resolve_model_labels` có sẵn. |
| Spec contract (`spec_version=1`) | `{measures: [1..3], dimensions: [0..2], time_grain?, filters: [{dimension, op: eq|in|not_in, values: [1..100]}] (≤5), sort?: {key, direction}, limit?: 1..500, chart_type: KPI|BAR|LINE|PIE|TABLE}` | Chart rules: `KPI` → 0 dimension; `LINE` → dimension đầu là `tx_date`/`hour_utc`; `PIE` → đúng 1 dimension + 1 measure; `BAR` → 1–2 dimension. Vi phạm → `ValueError` tiếng Việt → `400`. |
| Small-sample (`BR-IR-04`) | Khi chọn measure `requires_label` dạng rate, compiler thêm cột ẩn `__labeled_n`; service gắn `is_small_sample = n < 30` cho từng dòng. | Thống nhất với leaderboard/segment hiện có. |
| Kết quả | `{columns: [{key, label, kind: dimension|measure, format}], rows: [...], truncated: bool, row_limit, label_source, generated_at}`; NaN/Inf → `null`. | Truy vấn `LIMIT n+1` để biết `truncated`. |
| API / RBAC | `GET /api/v1/reports/custom/catalog?project_id` (`report:read`, tĩnh, không chạy DuckDB) · `POST /api/v1/reports/custom/query` body `{project_id, spec, job_ids?, date_from?, date_to?, label_source}` (`report:read`, qua `_report(..., "custom_query")`) · `GET /api/v1/reports/custom?project_id` (`report:read`) · `GET /custom/{id}?project_id` (`report:read`) · `POST /custom` (`report:create`) · `PUT /custom/{id}` (`report:create`) · `DELETE /custom/{id}?project_id` (`report:create`) | Thêm vào `insight_report_router.py` (không đụng `api.py`). Route `/custom/catalog` và `/custom/query` khai báo **trước** `/custom/{id}`. Authorize `project_id` trước khi tra record; record khác project → `404` (`INV-002`). `owner_id = actor.user_id`, không nhận từ body. |
| Data / Schema | Bảng `custom_reports` (ER ở trên), unique `(project_id, name)`; 1 Alembic revision. Entity `CustomReport`, port `ICustomReportRepository`, repo `SqlCustomReportRepository`. | Spec được validate lại với catalog hiện hành khi lưu và khi chạy. |
| Worker | Append `"custom_query": "run_custom_report"` vào `_INSIGHT_OPERATIONS`. Không thêm queue/job constant. | `ValueError` spec → `UnrecoverableError` như các operation khác. |
| Config / Env | — | Giới hạn (3 measure, 2 dimension, 500/50 dòng, 5 filter, 100 giá trị, n<30) là hằng số trong `catalog.py` — xem §4.5 `P-01` và §8. |
| Web | Tab thứ 5 **"Báo cáo tùy chỉnh"** trong `InsightReportModule` (hiện với `report:read`; nút Lưu/Xoá chỉ hiện với `createReport`). Layering mới: `CustomReportBuilderTab` → `useCustomReports` → `customReportApi`. Chart bằng `recharts`. | Không thêm route/sidebar (không đụng `App.tsx`, `Sidebar.tsx`). |

### Edge cases, concurrency & failure handling
- **SQL injection:** chỉ chèn identifier/biểu thức lấy từ catalog và literal grain đã whitelist; mọi giá trị filter là tham số bind `?`. Key lạ → `400`.
- **Project rỗng / chưa có job COMPLETED:** trả `rows: []`, UI hiển thị trạng thái trống (không lỗi).
- **`tx_timestamp` null:** nhóm `NULL` hiển thị "(Không xác định)".
- **Spec đã lưu bị lỗi thời** (catalog đổi): `GET` vẫn trả spec; `query` trả `400` có thông điệp → UI báo "Cấu hình không còn hợp lệ".
- **Sửa đồng thời:** last-write-wins (`updated_at`) — chấp nhận cho MVP, không phải dữ liệu nghiệp vụ.
- **Queue timeout:** dùng nguyên `USFDS_ANALYTICS_WAIT_TIMEOUT_SECONDS` / `attempts=3` hiện có.
- **Trùng tên trong project:** `409`.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `usfds-core/src/usfds_core/services/insight_report/custom_report/__init__.py` | M1 | |
| create | `usfds-core/src/usfds_core/services/insight_report/custom_report/catalog.py` | M1 | measures, dimensions, limits |
| create | `usfds-core/src/usfds_core/services/insight_report/custom_report/spec.py` | M1 | dataclass + `validate_spec` |
| create | `usfds-core/src/usfds_core/services/insight_report/custom_report/compiler.py` | M1 | `compile_spec → (sql, params)` |
| modify | `usfds-core/src/usfds_core/services/insight_report/engine.py` | M1 | thêm `execute_custom_query(sql, params)` (tuple fetch, không pandas) |
| modify | `usfds-core/src/usfds_core/services/insight_report/service.py` | M1 | `run_custom_report`, CRUD saved report, nhận `custom_report_repo` (optional) |
| create | `usfds-core/src/usfds_core/domain/entities/custom_report.py` | M1 | entity |
| create | `usfds-core/src/usfds_core/repositories/base_custom_report_repo.py` | M1 | port |
| modify | `usfds-core/src/usfds_core/repositories/in_memory_repos.py` | M1 | in-memory impl cho test core |
| create | `usfds-core/tests/test_custom_report_compiler.py` | M1 | |
| modify | `usfds-core/tests/test_insight_report_service.py` | M1 | thêm test `run_custom_report` |
| create | `usfds-infra/src/usfds_infra/database/tables/custom_report.py` | M1 | |
| create | `usfds-infra/src/usfds_infra/database/repos/custom_report.py` | M1 | |
| modify | `usfds-infra/src/usfds_infra/database/{models,repositories,__init__}.py` | M1 | append-only (hot-spot) |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_custom_reports.py` | M1 | |
| create | `usfds-infra/tests/test_custom_report_repositories.py` | M1 | |
| modify | `usfds-server/src/usfds_server/routers/insight_report_router.py` | M2 | 7 endpoint |
| create | `usfds-server/src/usfds_server/schemas/custom_report_api_schemas.py` | M2 | request/response Pydantic |
| modify | `usfds-server/src/usfds_server/providers/repos.py`, `providers/<insight provider>`, `dependencies.py` | M2 | append-only; wiring `custom_report_repo` |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M2 | append operation + wiring repo |
| create | `usfds-server/tests/test_custom_report_api.py` | M2 | |
| create | `usfds-web/src/types/customReport.ts`, modify `usfds-web/src/types/index.ts` | M3 | barrel append |
| create | `usfds-web/src/api/customReportApi.ts`, modify `usfds-web/src/api/index.ts` | M3 | barrel append |
| create | `usfds-web/src/hooks/useCustomReports.ts`, modify `usfds-web/src/hooks/index.ts` | M3 | barrel append |
| create | `usfds-web/src/components/modules/reports/custom/{CustomReportBuilderTab,CustomReportConfigPanel,CustomReportChart,SavedCustomReportList}.tsx` | M3 | |
| modify | `usfds-web/src/components/modules/InsightReportModule.tsx` | M3 | thêm tab `custom` |
| create | `usfds-web/src/components/modules/reports/custom/CustomReportBuilderTab.test.tsx` | M3 | vitest + MSW |
| modify | `docs/issues/11-30-2026.md` (tạo mới), `docs/issues/README.md` | M0 | ghi ISS-069 (sau khi duyệt) |
| modify | `docs/arch/04-data-model-erd.md`, `docs/arch/modules/insight-and-warehouse.md`, `docs/features/insight_report/suc-spec.md` | M4 | `INV-015`, thêm `SUC-26` |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No. Lưu ý: plan nháp `pluggable_graph_and_olap_engines` (chưa lên BOARD) định đưa engine vào port `IInsightEngine`; nếu làm sau, `execute_custom_query` phải được chuyển vào port đó. |
| C1 | Modified files owned by in-progress task? | No — task in-progress duy nhất `docs_dashboard_architecture_review` sở hữu `DocsDashboardPage`/`docs_dashboard/**`. |
| C2 | Hot-spot files touched | `database/{models,repositories,__init__}.py`, `providers/repos.py`, `dependencies.py`, barrel `types/index.ts`, `api/index.ts`, `hooks/index.ts` — append-only. |
| C3 | Schema change | Yes: bảng mới `custom_reports` (1 revision riêng). |
| C4 | Public contract change | Yes (chỉ thêm): 7 endpoint `/api/v1/reports/custom*`, operation `custom_query` trong payload `JOB_INSIGHT_REPORT`. Không đổi endpoint/payload cũ. |
| C5 | Shared UI shell change | No (không đụng `App.tsx`, `Sidebar.tsx`, `client.ts`, `feature-policy.ts`). |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | 7 route mới dùng `get_actor_context` + `require_project_permission` (`report:read`/`report:create`); authorize trước khi tra record; repo luôn lọc `(project_id, custom_report_id)` → cross-project `404`. `owner_id` lấy từ actor. Không quyền mới. `test_route_security_guard.py` tự quét route mới. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | No | Không có code/file do user upload; spec là JSON khai báo, không thực thi. |
| Principles (`P-NN`) | Yes | `P-03`: truy vấn chạy như operation của job `insight_report` (in-process hoặc worker), API chỉ validate/authorize/dispatch; catalog endpoint tĩnh. `P-04`: compiler không import `duckdb`; thực thi qua engine đã có trong allowlist. `P-01`: **gap có chủ ý** — giới hạn compiler là hằng số (giống limit insight hiện tại), gắn `# TODO: ISS-058`. `P-02`: catalog là registry dict, thêm measure = thêm entry, không `if/else`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | Core không import infra/sqlalchemy; router không import ORM. Bảng/migration PG-compatible (JSON, String(36), FK có tên). DuckDB bounded có sẵn; `LIMIT` cứng ≤ 501 dòng; fetch bằng `fetchall()`, **không** `.df()`/pandas. |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Operation mới đi qua handler hiện có (`asyncio.to_thread`, `ValueError`→`UnrecoverableError`); không thêm `JOB_*`/`QUEUE_*`. Saved report không phải lineage → hard delete hợp lệ. Last-write-wins (không phải bảng có `expected_version`). |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Chỉ **đọc** `C5` qua `v_transactions`, không đổi schema. `INV-013`: measure nhãn chỉ dùng `effective_label IN (0,1)`, rate có `NULLIF` → `[0,1]`/`null`, sanitize NaN/Inf; test thuộc tính ở M1. |
| Architecture Doc-Sync (`INV-015`) | Yes | `04-data-model-erd.md` (§6 thêm `custom_reports`, guard Tier-1 `test_every_orm_table_is_documented_in_arch_erd`), `modules/insight-and-warehouse.md` (ownership bảng + semantic layer), `suc-spec.md` (`SUC-26`, `BR-IR-06`). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_compile_rejects_unknown_measure_or_dimension_key` (`usfds-core/tests/test_custom_report_compiler.py`) | spec có key `"amount; DROP TABLE x"` | `validate_spec` | `ValueError`, không sinh SQL | ISS-069 (an toàn) |
| M1 | `test_compile_binds_filter_values_as_parameters` | filter `merchant_category in ["a'--", "b"]` | `compile_spec` | SQL chỉ chứa `?`, giá trị nằm trong `params` | ISS-069 |
| M1 | `test_validate_enforces_chart_type_rules_and_limits` | `PIE` 2 dimension; `LINE` không có dimension thời gian; 4 measure; high-cardinality không sort | `validate_spec` | mỗi trường hợp `ValueError` | ISS-069 |
| M1 | `test_custom_report_group_by_matches_hand_computed_totals` (`usfds-core/tests/test_insight_report_service.py`) | warehouse fixture 2 job, có case | `run_custom_report(tx_count, total_amount by final_action)` | khớp tổng tính tay; tổng `tx_count` = số `event_id` sau dedup | ISS-069, `C5` |
| M1 | `test_custom_report_label_measures_stay_in_unit_interval_and_skip_unverified` | dữ liệu có `effective_label = -1` | chạy `labeled_fraud_rate`, `verified_precision` theo `amount_band` | mọi giá trị ∈ `[0,1]` hoặc `null`; dòng `-1` không vào mẫu số; `is_small_sample` khi n<30; không NaN | `INV-013`, `BR-IR-04` |
| M1 | `test_custom_report_respects_label_source_verified_only` | dataset có nhãn, không có case | `label_source=VERIFIED_ONLY` | `confirmed_fraud_count = 0`, rate = `null` | `BR-IR-02` |
| M1 | `test_custom_report_marks_truncated_when_rows_exceed_limit` | > `limit` nhóm | chạy với `limit=5` | 5 dòng, `truncated = true` | `INV-007` |
| M1 | `test_custom_report_repo_crud_is_project_scoped` (`usfds-infra/tests/test_custom_report_repositories.py`) | 2 project | create/get/list/update/delete | `get` sai project → `None`; trùng tên → lỗi | `INV-002` |
| M1 | `test_migrations.py` (hiện có) | revision mới | `check`, `heads`, render PG offline, ERD parity | 1 head, không drift, bảng có trong ERD | `INV-006`, `INV-015` |
| M2 | `test_custom_query_requires_report_read_and_project_membership` (`usfds-server/tests/test_custom_report_api.py`) | user ngoài project / không quyền | `POST /custom/query` | `403`/`404`, không lộ dữ liệu | `INV-001..003` |
| M2 | `test_custom_query_returns_same_result_in_queue_mode` | `client` và `client_queue_mode` | cùng spec | payload bằng nhau | `INV-008`, `P-03` |
| M2 | `test_custom_query_invalid_spec_returns_400` | spec sai luật chart | `POST /custom/query` | `400` kèm thông điệp | ISS-069 |
| M2 | `test_saved_report_crud_permissions_and_cross_project_404` | analyst chỉ có `report:read`; report thuộc project B | POST/PUT/DELETE; GET id của project B dưới project A | `403` khi thiếu `report:create`; `404` cross-project; trùng tên `409` | `INV-002`, `INV-003` |
| M2 | `test_catalog_endpoint_lists_measures_dimensions_and_limits` | user có `report:read` | `GET /custom/catalog` | đủ key, label tiếng Việt, cờ `high_cardinality`, `requires_label` | ISS-069 |
| M3 | `renders custom tab and runs query from config` (`CustomReportBuilderTab.test.tsx`) | MSW catalog + query | chọn measure/dimension/BAR, bấm "Chạy" | chart hiển thị; gọi đúng body | ISS-069 |
| M3 | `hides save and delete actions without report:create` | actor chỉ `report:read` | mở tab | không có nút "Lưu"/"Xoá" | `INV-014` |
| M3 | `shows small-sample badge and truncated notice` | MSW trả `is_small_sample`, `truncated` | render | badge "Mẫu nhỏ" + thông báo bị cắt | `BR-IR-04` |
| M3 | `shows api error message for invalid saved spec` | MSW `400` | chạy report đã lưu | hiển thị lỗi tiếng Việt, không crash | `INV-014` |
| M3 | `test_layering_guard.mjs` (hiện có) | component mới | guard | không import `api/*` trực tiếp | `INV-014` |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)

- [x] **M0 — Ghi issue** (docs): ISS-069 có trong index.
  - [x] [docs] Tạo `docs/issues/11-30-2026.md` với `ISS-069` (feature · insight-report, server, worker, web · P2 · Plan: `custom_report_builder`) + dòng index `docs/issues/README.md`
- [x] **M1 — Semantic layer + persistence** (core, infra): compiler, catalog, `run_custom_report`, bảng `custom_reports`.
  - [x] [tests] Viết test M1 ở §5; xác nhận fail đúng lý do
  - [x] [core] `catalog.py` (reuse `AMOUNT_BRACKET_SPECS`), `spec.py`, `compiler.py`
  - [x] [core] `DuckDBInsightEngine.execute_custom_query` (fetchall, sanitize NaN/Inf)
  - [x] [core] `InsightReportService.run_custom_report` + CRUD saved report; entity, port (in-memory repo dropped: unused)
  - [x] [infra] table, repo, append exports, Alembic revision; `migrate check` + `heads`
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M2 — API + worker** (server, worker): 7 endpoint, operation `custom_query`.
  - [x] [tests] Viết test M2; xác nhận fail
  - [x] [server] schemas, endpoints trong `insight_report_router.py`, wiring provider (append-only)
  - [x] [worker] append `custom_query` vào `_INSIGHT_OPERATIONS`, (không cần truyền `custom_report_repo`: worker chỉ chạy truy vấn)
  - [x] [verify] `./scripts/test.sh server worker`
- [x] **M3 — Web builder** (web): tab "Báo cáo tùy chỉnh".
  - [x] [tests] Viết test M3 (vitest + MSW); xác nhận fail
  - [x] [web] types, `customReportApi`, `useCustomReports` (react-query), 4 component, tab trong `InsightReportModule`
  - [x] [web] Copy tiếng Việt, token design-system, trạng thái trống/lỗi/đang tải, `MetricInfoTooltip` cho measure
  - [x] [verify] `./scripts/test.sh web`
- [x] **M4 — Doc-sync & review** (docs): `INV-015`.
  - [x] [docs] ERD §6, `modules/insight-and-warehouse.md`, `suc-spec.md` (`SUC-26`, `BR-IR-06`) với `[26-11-30]`
  - [x] [verify] `./scripts/test.sh` (toàn bộ) — `usfds-review` chạy sau checkpoint này

Checkpoint log (the agent appends one line per finished milestone):
- 26-11-30 M1 done: core 256 passed/15 skipped (incl. architecture guards), infra 64 passed; notes: in-memory repo not created (no consumer); added 2 small extra tests (time grain/limit+1, unknown project); fixed `test_alembic_archive_columns_upgrade_downgrade_and_pg_sql` hard-coded `downgrade -1` target; migration `66548fcb8660` is idempotent for legacy `create_all` DBs; ERD doc updated early because the parity guard is part of M1.
- 26-11-30 M2 done: server 85 passed (incl. route security guard), worker 14 passed, core 256 passed, infra 64 passed; notes: worker handler needed only the `custom_query` map entry (no repo wiring); `_handle_service_error` now maps `ResourceConflictError` -> 409 (additive); `dependencies.py` not touched (service provider already re-exported).
- 26-11-30 M3 done: web 38 files / 131 tests passed (vitest), build OK, lint: 0 new warnings, layering guard 3/3; notes: added `utils/customReport.test.ts` (5 tests) and a save-flow component test beyond plan §5; `SaveReportForm` is keyed by active report to avoid set-state-in-effect.
- 26-11-30 M4 done: full `./scripts/test.sh` green (core 256, infra 64, server 85, worker 14, cli 5, web 131); docs synced (ERD in M1, module doc, suc-spec SUC-26/BR-IR-06).

## 7. Review hotspots (filled in after implementation)
- `usfds-core/.../custom_report/compiler.py` + `catalog.py` (M1): the only place user input meets SQL; only catalog expressions and whitelisted literals are inlined, filter values are bound `?`. Covered by `test_compile_*`, `test_validate_*`.
- `usfds-core/.../custom_report/catalog.py` measure expressions (M1): label rates use `effective_label IN (0, 1)` + `NULLIF`; `labeled_fraud_rate` under `VERIFIED_ONLY` is the fraud share among investigated cases (cases are always flagged), not among all transactions. Covered by `test_custom_report_label_measures_*`, `test_custom_report_respects_label_source_verified_only`.
- `usfds-server/.../insight_report_router.py` custom routes (M2): authorize `project_id` before any lookup; records fetched by `(project_id, id)`; `owner_id` from actor; spec validated before enqueue. Covered by `test_custom_query_requires_report_read_and_project_membership`, `test_saved_report_crud_permissions_and_cross_project_404`.
- `usfds-infra/.../66548fcb8660_add_custom_reports.py` (M1): idempotent for legacy `create_all` DBs; plus the `test_migrations.py` downgrade target edit.
- `usfds-web/.../useCustomReports.ts` (M3): draft / ranSpec / activeReport state; tab is keyed by project so state resets on project switch.

Known risks accepted (from `usfds-review`, verdict PASS WITH NOTES, no blockers; fixed in-branch: non-string filter dimension 500, tx_date filter grain, validate-before-enqueue, project-switch state, saved-list error, empty-filter hint, doc table count):
- Concurrent duplicate name hits the unique constraint -> 500 instead of 409 (low probability).
- `is_small_sample` is row-level; KPI cards show the badge under every measure of that row.
- No query timeout; two high-cardinality dimensions together can be slow (bounded by 512MB + spill + 500 rows).


## 8. Open questions
1. ~~Số hiệu issue~~ → Đã chốt `ISS-069` (user, 26-11-30).
2. ~~**`P-01` — giới hạn dạng hằng số:** chưa có registry system metadata cho limit (chỉ có `SystemColumnMetadata`). Đề xuất: hằng số trong `catalog.py` + `# TODO: ISS-058` (cùng mức với limit insight hiện tại). Đồng ý, hay muốn đưa vào system metadata ngay (thêm phạm vi đáng kể)?~~ → Đã duyệt: hằng số + `TODO: ISS-058`.
3. ~~Quyền sửa/xoá~~ → Đã duyệt: mọi user có `report:create` trong project.
4. ~~Danh mục §2.5~~ → Đã duyệt.

## 9. Manual E2E verification (post-merge)
- [ ] PostgreSQL + BullMQ (`USFDS_DISPATCH_BACKEND=queue`): tạo, lưu, mở lại, chạy report `BAR` theo `merchant_category` và `LINE` theo `tx_date` (tuần) trên project có ≥ 2 detection job; so khớp tổng với tab Tổng quan.
- [ ] Dữ liệu lớn (≥ 1 triệu dòng fact): report theo `user_id` top 50 trả kết quả trong thời gian chờ analytics, worker không vượt `memory_limit`.
