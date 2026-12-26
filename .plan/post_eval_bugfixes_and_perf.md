# Plan: Khắc phục & Kiểm thử E2E ISS-081..ISS-090 (Post-Evaluation Bugfixes & Performance)

> **Task ID:** `post_eval_bugfixes_and_perf` · **Issues:** ISS-081, ISS-082, ISS-083, ISS-084, ISS-085, ISS-086, ISS-087, ISS-088, ISS-089, ISS-090 · **Spec:** `docs/issues/12-25-2026.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Done (26-12-26)

## 1. Context (facts)
- **`ISS-081` (P1, PyTorch pin):** `usfds-core/pyproject.toml:27-28,49-50`, `usfds-infra/src/usfds_infra/compute/modal_images.py:20-21`, `deploy/Dockerfile.server:18-19`, và `deploy/Dockerfile.worker:18-19` dùng `torch>=2.2.0` chưa pin. Khi cài mới sẽ tải `torch 2.16.0` (bỏ `torch.jit.script`), làm vỡ `torch-geometric`. `deploy/Dockerfile.server` cũng chưa cài gói `modal`.
- **`ISS-082` (P1, DuckDB 512MB OOM):** `create_bounded_duckdb_connection()` (`usfds-core/src/usfds_core/services/warehouse/project_warehouse.py:96-109`) và `create_utc_bounded_duckdb_connection()` (`usfds-core/src/usfds_core/services/data_management/duckdb_io.py:68-80`) hardcode `memory_limit="512MB"`, `threads=2` không đọc env và giữ `preserve_insertion_order=true`. `SchemaMappingExecutor.run()` (`usfds-core/src/usfds_core/services/data_management/executor.py:461`) bị OOM trên IEEE-CIS (`501,959 × 434`), trả raw HTTP `500` ở `dataset_router.py`.
- **`ISS-083` (P2, Rule backtest RAM/latency):** `RuleExecutor.backtest_dataframe()` (`usfds-core/src/usfds_core/services/rule_engine/executor.py:445`) gọi `work_df.to_dict(orient="records")` trên toàn bộ DataFrame (gây `5.13 GiB` RSS & `220s/rule` trên 501k dòng). `backtest_from_storage()` (`executor.py:552-593`) đọc nguyên file bằng `file_storage.read_bytes()`.
- **`ISS-084` (P2, Rule validator hint):** `ProjectSchemaValidator.validate_rule_condition()` (`usfds-core/src/usfds_core/services/project_management/schema_validator.py:483-541`) đã hỗ trợ tiền tố `enriched.<feature_key>` (đồng bộ với `usfds-web/src/utils/jsonLogicParser.ts:154` và archive guard `INV-011`). Khi gọi API bằng tên trần (`is_night`), lỗi 400 hiện không gợi ý dùng `enriched.is_night`.
- **`ISS-085` (P2, Modal submit đồng bộ):** `TrainingOrchestrationService.prepare_and_dispatch()` (`usfds-core/src/usfds_core/services/training/training_service.py:480-498`) và `RoutingTrainingDispatcher.dispatch_remote()` (`routing_dispatcher.py:98-132`) gọi `provider.submit()` đồng bộ ngay trong HTTP request `POST /api/v1/training/runs` (`training_router.py:872`), gây `ReadTimeout` 120s khi cold build image. Mục tiêu người dùng: remote training không phụ thuộc `usfds-worker` (mở rộng `RemoteTrainingPoller` sẵn có trong `usfds-server/src/usfds_server/services/remote_poller.py`).
- **`ISS-086` (P2, Modal GPU payment restriction):** `ModalTrainingProvider.submit()` (`usfds-infra/src/usfds_infra/compute/modal_provider.py:174`) không bắt `modal.exception.InvalidError` khi thiếu billing GPU, và `supported_tiers` luôn trả `["cpu", "gpu"]` kể cả khi `gpu_type=""`.
- **`ISS-087` (P2, DataFrame fragmentation khi inference):** `usfds-core/src/usfds_core/services/features/compiler.py:506-508` gán từng cột thiếu vào `tail[c]` trong vòng lặp, gây `PerformanceWarning` và giảm tốc độ inference IEEE-CIS xuống `~225 rows/s`.
- **`ISS-088` (P2, TabularEncoder fragmentation & duplicate detection jobs):** `TabularEncoder._prepare()` (`usfds-core/src/usfds_core/services/training/models/deep/frame_features.py:168-173`) gán từng cột vào `out[col]` trong vòng lặp. Bảng `detection_jobs` (`usfds-infra/src/usfds_infra/database/tables/detection.py`) chưa có `idempotency_key` / `policy_fingerprint`, và `usfds-worker` chưa có concurrency riêng cho `QUEUE_BATCH_INFERENCE`.
- **`ISS-089` (P2, Apache AGE 142s + `INV-008` session leak + web timeout):** `usfds-infra/src/usfds_infra/graph/apache_age_engine.py:263-289` thiếu B-tree index cho `end_id` và `start_id` trên edge labels; `prepare_query()` (`lines 548-560`) chạy `SELECT DISTINCT start_id, end_id` quét toàn bộ 423k cạnh; `query_hub_candidates()` / `query_node()` (`lines 586-730`) dùng `cypher(...)` bỏ qua index; `network_graph_router.py` chưa giải phóng OLTP session trước khi gọi AGE; `InvestigationModule.tsx` chưa đọc `?days=`, `investigationApi.ts` dùng timeout global 30s và chưa truyền `AbortSignal`.
- **`ISS-090` (P1, PG 17 `SELECT DISTINCT` over `JSON`):** `SqliteTrainingRunRepository.list_active_by_artifact_ids()` (`usfds-infra/src/usfds_infra/database/repos/model.py:569-587`) gọi `.distinct()` trên toàn bộ `TrainingRunModel` có cột `JSON`. SQLite cho phép nhưng PostgreSQL 17 lỗi `UndefinedFunction` (`500`) khi archive dataset. `pg_compat.py` chưa bắt lỗi này.

## 2. Goal, scope verdict & non-goals
- **Goal:** Khắc phục triệt để cả 10 issue `ISS-081`–`ISS-090` với tests tự động (red-to-green), giữ vững toàn bộ invariant `INV-001..016`, và xác minh E2E trực tiếp trên stack Docker Client–Server thật (PG 17 + Apache AGE + BullMQ + RustFS + IEEE-CIS 501k + Sparkov 423k edges + Modal).
- **Scope:** OK — đã thống nhất toàn bộ nhánh thiết kế với người dùng qua `/grill-me` (gom 10 issue thành 1 plan với 6 milestones M1–M6, làm trực tiếp trên nhánh `main` local).
- **Non-goals / omitted:**
  - Không thay đổi contract `enriched.<feature_key>` của Rule Studio sang tên trần (giữ chuẩn tiền tố, chỉ cải thiện thông báo lỗi gợi ý ở `ISS-084`).
  - Không thêm bảng tổng hợp cạnh riêng cho Apache AGE (ưu tiên index `end_id`/`start_id` + SQL trực tiếp không join `User`).
  - Không sửa file trong `docs/` hoặc `git push` khi chưa có yêu cầu/phê duyệt riêng.
- **Assumptions:**
  - Docker host đủ RAM/disk để chạy PostgreSQL 17 + RustFS + worker/server + dataset IEEE-CIS/Sparkov từ Google Drive.
  - `modal` CLI/SDK chạy với `$MODAL_TOKEN_ID` / `$MODAL_TOKEN_SECRET` từ môi trường mà không in/log giá trị bí mật.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

```mermaid
sequenceDiagram
    participant C as Client
    participant API as usfds-server (training_router)
    participant DB as PostgreSQL (training_runs)
    participant S3 as RustFS (IFileStorage)
    participant P as RemoteTrainingPoller
    participant M as ModalTrainingProvider

    C->>API: "POST /api/v1/training/runs (compute_target=modal)"
    API->>S3: "Write remote_job_spec.json + presigned URLs"
    API->>DB: "Insert TrainingRun (PENDING, external_job_id=NULL)"
    API-->>P: "notify_remote_poller() after commit"
    API-->>C: "201 Created (status=PENDING)"
    P->>DB: "Phase 1: read PENDING remote runs, close session"
    P->>S3: "Phase 2 (0 DB): fetch remote_job_spec.json"
    P->>M: "Phase 2 (0 DB): provider.submit(job_spec)"
    alt Submit OK (or opt-in CPU fallback)
        P->>DB: "Phase 3: RUNNING + external_job_id + metadata"
    else GPU InvalidError / Provider Error
        P->>DB: "Phase 3: FAILED + actionable Vietnamese error"
    end
```

```mermaid
flowchart LR
    A["backtest_from_storage(payload)"] --> B{"All enriched keys in view\nand JsonLogic SQL-compatible?"}
    B -->|"Yes"| C["DuckDB SQL pushdown\n(1 agg query + LIMIT max_samples)"]
    B -->|"No"| D{"Needs stateful\nmaterialization?"}
    D -->|"No (Parquet)"| E["PyArrow iter_batches(20k)\n+ JsonLogicEvaluator"]
    D -->|"Yes"| F["Materialize enriched feats\n+ chunked backtest_dataframe"]
    C --> G["RuleBacktestResult (0 pandas)"]
    E --> G
    F --> G
```

```mermaid
flowchart LR
    R["network_graph_router"] --> O["1. Load overlay & project\n(OLTP session)"]
    O --> C["2. session.commit() + close()\n(INV-008 zero idle-in-tx)"]
    C --> Q["3. ApacheAgeGraphEngine\n(dedicated psycopg + statement_timeout)"]
    Q --> I["Composite B-tree indexes:\nidx_elabel_end_pid_day\nidx_elabel_start_pid_day\nidx_elabel_pid_day"]
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| API / RBAC (`ISS-082`, `084`, `085`, `086`, `088`) | `POST /datasets/{id}/schema-mapping` trả `507` khi OOM; `POST /rules` trả `400` gợi ý `enriched.<key>`; `POST /training/runs` remote trả `201 PENDING` tức thì (hoặc `400` khi sync submit lỗi provider / GPU tắt); `POST /detection/jobs` hỗ trợ header/body `Idempotency-Key` và trả `409` nếu trùng job đang `PENDING`/`RUNNING`. | Bảo toàn `INV-001..003`, `INV-008`, `INV-011`. |
| Data / Schema (`ISS-088`, `089`, `090`) | 1 Alembic revision thêm `detection_jobs.idempotency_key` (`String(128)`, `UQ(project_id, idempotency_key)`) và `detection_jobs.policy_fingerprint` (`String(64)`, index). AGE thêm `idx_{elabel}_end_pid_day` và `idx_{elabel}_start_pid_day`. `list_active_by_artifact_ids()` bỏ `.distinct()` dùng `IN (subquery)`. | `INV-006` single head, PostgreSQL 17 compatible. |
| Config / Env (`ISS-082`, `086`, `088`) | `USFDS_DUCKDB_MEMORY_LIMIT` (default `2GB`), `USFDS_DUCKDB_THREADS` (default `2`), `USFDS_MODAL_ALLOW_CPU_FALLBACK` (default `false`), `USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY` (default `1`). | Chỉ infra/runtime limits (`P-01`). |
| Dependencies (`ISS-081`) | Pin `torch==2.10.0` và `torch-geometric>=2.5.0,<3.0.0` trên `pyproject.toml`, `Dockerfile.{server,worker}`, `modal_images.py`; thêm `modal` SDK vào `Dockerfile.server`. | Khớp `poetry.lock`, tránh `torch 2.16.0` phá `torch.jit.script`. |

### Edge cases, concurrency & failure handling
- `RemoteTrainingPoller` dùng `_submitting_run_ids` (protected by `threading.Lock`) + background task riêng cho submit để cold image build không chặn poll `RUNNING` runs. Commit DB trước khi `notify_remote_poller()`.
- `POST /detection/jobs` bắt `IntegrityError` race trên `uq_detection_jobs_project_idempotency_key` và trả lại job đã tồn tại.
- `ApacheAgeGraphEngine` đặt `SET LOCAL statement_timeout = '55s'` và `usfds-web` truyền `timeout: 60000` + `AbortSignal` để tránh orphan query.
- `sql_compiler.py` (0 pandas) trả `None` cho mọi toán tử/kiểu không chắc chắn (NULL semantics, arithmetic, cross-column type ambiguity) để fallback an toàn sang PyArrow batch.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/pyproject.toml`, `deploy/Dockerfile.server`, `deploy/Dockerfile.worker`, `usfds-infra/src/usfds_infra/compute/modal_images.py` | M1 | Pin `torch==2.10.0`, `torch-geometric>=2.5.0,<3.0.0`, add `modal` to server image |
| modify | `usfds-infra/src/usfds_infra/testing/pg_compat.py`, `usfds-infra/src/usfds_infra/database/repos/model.py` | M1, M3 | Guard `DISTINCT` over `JSON`; fix `list_active_by_artifact_ids`; add `list_pending_remote_runs` |
| modify | `usfds-core/src/usfds_core/services/warehouse/project_warehouse.py`, `usfds-core/src/usfds_core/services/data_management/{duckdb_io,executor}.py`, `usfds-server/src/usfds_server/routers/dataset_router.py`, `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py` | M1 | Env DuckDB limits, `preserve_insertion_order=False`, `MemoryError` → `507` |
| modify | `usfds-core/src/usfds_core/services/project_management/schema_validator.py` | M1 | Actionable `enriched.<key>` hint |
| modify | `deploy/.env.example`, `deploy/docker-compose.yml` | M1, M3, M4 | Append-only new env vars |
| create | `usfds-core/src/usfds_core/services/rule_engine/sql_compiler.py` | M2 | 0 pandas JsonLogic → DuckDB SQL |
| modify | `usfds-core/src/usfds_core/services/rule_engine/executor.py` | M2 | Hybrid DuckDB pushdown + PyArrow chunked fallback |
| modify | `usfds-core/src/usfds_core/domain/exceptions.py`, `usfds-core/src/usfds_core/services/training/{dispatchers/routing_dispatcher,training_service,compute_policy}.py`, `usfds-core/src/usfds_core/repositories/{base_training_run_repo,in_memory_repos}.py` | M3 | `RemoteComputeProviderError`, `stage_remote_job_spec`, `async_remote_submit`, `list_pending_remote_runs` |
| modify | `usfds-infra/src/usfds_infra/compute/modal_provider.py`, `usfds-server/src/usfds_server/{config,api,providers/training,services/remote_poller,routers/training_router}.py` | M3 | GPU payment error/fallback, async submit poller |
| modify | `usfds-core/src/usfds_core/services/features/compiler.py`, `usfds-core/src/usfds_core/services/training/models/deep/frame_features.py` | M4 | Eliminate DataFrame fragmentation |
| modify | `usfds-core/src/usfds_core/domain/entities/detection.py`, `usfds-core/src/usfds_core/repositories/{base_detection_job_repo,in_memory_repos}.py`, `usfds-core/src/usfds_core/services/inference/inference_service.py` | M4 | `idempotency_key`, `policy_fingerprint`, duplicate guard |
| modify | `usfds-infra/src/usfds_infra/database/tables/detection.py`, `usfds-infra/src/usfds_infra/database/repos/detection.py` | M4 | Columns + unique constraint |
| migration | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_add_detection_job_idempotency_key_and_policy_fingerprint.py` | M4 | Single Alembic head |
| modify | `usfds-server/src/usfds_server/routers/detection_router.py`, `usfds-server/src/usfds_server/schemas/detection_api_schemas.py`, `usfds-worker/src/usfds_worker/{config,main}.py` | M4 | `Idempotency-Key` header/body, `409`, per-queue concurrency |
| modify | `usfds-infra/src/usfds_infra/graph/apache_age_engine.py`, `usfds-server/src/usfds_server/routers/network_graph_router.py` | M5 | AGE indexes + direct SQL + OLTP session release |
| modify | `usfds-web/src/api/investigationApi.ts`, `usfds-web/src/hooks/useNetworkGraph.ts`, `usfds-web/src/components/modules/{InvestigationModule,investigation/NetworkGraphExplorer}.tsx` | M5 | `?days=`, 60s timeout, `AbortSignal`, no double fetch |
| modify | Tests tương ứng tại `usfds-core/tests/`, `usfds-infra/tests/`, `usfds-server/tests/`, `usfds-worker/tests/`, `usfds-web/src/**/*.test.tsx` | M1–M5 | Acceptance tests §5 |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (`docs_dashboard_architecture_review` chỉ sở hữu `DocsDashboardPage` / `docs_dashboard/**`) |
| C2 | Hot-spot files touched | `deploy/.env.example`, `usfds-server/src/usfds_server/config.py`, `usfds-server/src/usfds_server/api.py`, `usfds-worker/src/usfds_worker/main.py` (append-only) |
| C3 | Schema change | Yes: `detection_jobs` (+`idempotency_key`, +`policy_fingerprint`, unique constraint) — 1 Alembic revision |
| C4 | Public contract change | Yes (backward-compatible): `POST /detection/jobs` accepts optional `Idempotency-Key` header/field; `POST /training/runs` returns `201 PENDING` when `remote_poller_enabled=True` |
| C5 | Shared UI shell change | No (`client.ts` không cần sửa) |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | No | Giữ nguyên mọi auth dependency, `project_id`, và `owner_id` check. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | Yes | Remote compute tiếp tục chỉ nhận `PresignedUrlStorage` qua `remote_job_spec.json`; không lộ secret. |
| Principles (`P-NN`) | Yes | Env chỉ giữ infra/runtime limits (`P-01`); 0 pandas mới (`sql_compiler.py`); compute nặng chạy qua DuckDB/PyArrow/poller (`P-03`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | Tăng cường guard `pg_compat.py` bắt `DISTINCT` trên `JSON`; không thêm file nào vào `PANDAS_IMPORT_ALLOWLIST`; DuckDB bounded env-driven. |
| Queue / Delete / Concurrency (`INV-008,011`) | Yes | `RemoteTrainingPoller` và `network_graph_router` không giữ DB session qua network I/O; `MemoryError` là non-retryable; `Idempotency-Key` chống chạy trùng; `archive` dataset sửa xong trên PG 17. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010`) | Yes | `sql_compiler.py` tái sử dụng `build_label_parse_sql` (`C4`, `INV-010`) và `resolve_canonical_column` (`C1`). |
| Architecture Doc-Sync (`INV-015`) | Yes | Ghi chú cập nhật `docs/arch/01`, `02`, `04` (worker-less async submit, `detection_jobs` columns, AGE indexes) trong Merge Notes chờ phê duyệt sửa `docs/`. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_guard_rejects_select_distinct_over_json_column` (`usfds-infra/tests/test_pg_compat_guard.py`) | SQLite engine có guard | Chạy `select(TrainingRunModel).distinct()` | Raise `PostgresCompatibilityError` | ISS-090, INV-006 |
| M1 | `test_list_active_by_artifact_ids_avoids_distinct_on_json_columns` (`usfds-infra/tests/test_pg_compat_guard.py`) | Run liên kết artifact (kể cả duplicate link) | Gọi `list_active_by_artifact_ids()` | Pass PG guard, trả kết quả đã dedup | ISS-090 |
| M1 | `test_archive_dataset_with_completed_training_run_succeeds_without_json_distinct` (`usfds-server/tests/test_dataset_api.py`) | Dataset có completed run & running run | `POST /api/v1/datasets/{id}/archive` | Completed → `200`, Running → `409` | ISS-090, INV-011 |
| M1 | `test_torch_version_pinned_consistently_across_manifests` (`usfds-infra/tests/test_modal_provider.py`) | 4 file manifest/Docker/modal_images | Đọc cấu hình | Tất cả pin `torch==2.10.0` & `torch-geometric>=2.5.0,<3.0.0`, server có `modal` | ISS-081 |
| M1 | `test_create_bounded_duckdb_connection_respects_env_memory_limit_and_threads` (`usfds-core/tests/test_compute_executors.py`) | Env `USFDS_DUCKDB_MEMORY_LIMIT`, `THREADS` | Tạo connection | Setting khớp env; mặc định `2GB`/`2` | ISS-082 |
| M1 | `test_schema_mapping_disables_preserve_insertion_order_and_maps_oom_to_507` (`usfds-server/tests/test_dataset_api.py`) | DuckDB ném OOM/`MemoryError` | `POST /datasets/{id}/schema-mapping` (sync & queue) | HTTP `507` + thông điệp hướng dẫn `USFDS_DUCKDB_MEMORY_LIMIT` | ISS-082 |
| M1 | `test_rule_validator_hints_enriched_prefix_for_bare_active_feature` (`usfds-core/tests/test_rule_engine.py`) | Active feature `is_night` | Validate `{"var": "is_night"}` | Error chứa `"enriched.is_night"` | ISS-084 |
| M1 | `test_rule_create_accepts_enriched_feature_and_hints_on_bare_name` (`usfds-server/tests/test_rule_api.py`) | Project có raw schema locked & active `is_night` | `POST /v1/rules` bare vs `enriched.is_night` | Bare → `400` có gợi ý; `enriched.is_night` → `201` | ISS-084 |
| M2 | `test_backtest_from_storage_duckdb_pushdown_matches_python_evaluator` (`usfds-core/tests/test_rule_engine.py`) | Parquet có nhiều toán tử & label mapping | Gọi `backtest_from_storage()` | Exact match metrics & `sample_hits` | ISS-083, INV-010 |
| M2 | `test_backtest_from_storage_falls_back_to_pyarrow_batches_for_complex_ops` (`usfds-core/tests/test_rule_engine.py`) | JsonLogic có toán tử `*` | Gọi `backtest_from_storage()` | Fallback PyArrow batch, kết quả đúng | ISS-083, INV-016 |
| M2 | `test_backtest_from_storage_with_enriched_features_succeeds` (`usfds-core/tests/test_rule_engine.py`) | Artifact có cột enriched hoặc materialize | Gọi `backtest_from_storage()` với `enriched.*` | Metrics chính xác | ISS-083, ISS-084 |
| M2 | `test_backtest_dataframe_avoids_full_to_dict_records_and_preserves_json_primitives` (`usfds-core/tests/test_rule_engine.py`) | DataFrame có Timestamp/NaN/Inf | Gọi `backtest_dataframe()` | Không gọi `to_dict(orient="records")`; `json.dumps` OK | ISS-083, ISS-062 |
| M3 | `test_modal_provider_hides_gpu_tier_when_gpu_type_empty` (`usfds-infra/tests/test_modal_provider.py`) | `gpu_type=""` | Đọc `supported_tiers` | `["cpu"]` | ISS-086 |
| M3 | `test_modal_provider_catches_invalid_error_on_gpu_payment_restriction` (`usfds-infra/tests/test_modal_provider.py`) | Mock `InvalidError` payment, fallback off | `submit(gpu_spec)` | Raise `RemoteComputeProviderError` tiếng Việt rõ ràng | ISS-086 |
| M3 | `test_modal_provider_falls_back_to_cpu_when_opt_in_enabled` (`usfds-infra/tests/test_modal_provider.py`) | Mock `InvalidError` payment, fallback on | `submit(gpu_spec)` | Retry không có `gpu`, ghi `gpu_fallback_reason` | ISS-086 |
| M3 | `test_start_remote_training_run_returns_201_pending_without_blocking_on_submit` (`usfds-server/tests/test_training_api.py`) | `remote_poller_enabled=True` | `POST /v1/training/runs` (`modal`) | `201 PENDING`, `submit` chưa bị gọi trong request | ISS-085 |
| M3 | `test_remote_poller_submits_pending_run_with_zero_db_session_and_handles_gpu_error` (`usfds-server/tests/test_remote_poller.py`) | Có `PENDING` remote run | Chạy `poller.submit_pending_once()` | Phase 2 0 DB session; OK → `RUNNING`; lỗi → `FAILED` | ISS-085, ISS-086, INV-008 |
| M3 | `test_training_router_returns_400_on_remote_provider_error_in_sync_mode` (`usfds-server/tests/test_training_api.py`) | `remote_poller_enabled=False` | `POST /v1/training/runs` lỗi provider | HTTP `400`, run chuyển `FAILED` | ISS-085, ISS-086 |
| M4 | `test_feature_compiler_transform_no_dataframe_fragmentation_warning` (`usfds-core/tests/test_feature_engineering_service.py`) | DataFrame 400 cột + partial tail | `transform()` | 0 `PerformanceWarning`, parity dữ liệu | ISS-087 |
| M4 | `test_tabular_encoder_prepare_no_fragmentation_warning` (`usfds-core/tests/test_builtin_deep_models.py`) | DataFrame 400 cột num+cat | `_prepare()` | 0 `PerformanceWarning`, dtype `float64` chuẩn | ISS-088 |
| M4 | `test_create_detection_job_idempotency_key_returns_existing_job` (`usfds-server/tests/test_detection_api.py`) | Gửi cùng `Idempotency-Key` 2 lần | `POST /v1/detection/jobs` (sync & queue) | Cùng `job_id`, không enqueue trùng | ISS-088 |
| M4 | `test_create_detection_job_blocks_concurrent_duplicate_in_flight_with_409` (`usfds-server/tests/test_detection_api.py`) | Job `RUNNING` trùng artifact + policy | `POST /v1/detection/jobs` không key | HTTP `409`; khi `COMPLETED` → `201` | ISS-088 |
| M4 | `test_worker_batch_inference_concurrency_env_override` (`usfds-worker/tests/test_worker_guards.py`) | Env global `2`, batch `1` | `WorkerSettings.from_env()` | `concurrency==2`, `batch_inference_concurrency==1` | ISS-088 |
| M5 | `test_age_ensure_schema_creates_end_id_and_start_id_indexes` (`usfds-infra/tests/test_apache_age_engine.py`) | Mock psycopg connection | `ensure_schema()` | Tạo `idx_*_end_pid_day` & `idx_*_start_pid_day` | ISS-089 |
| M5 | `test_age_prepare_query_uses_indexed_exists_and_hub_candidates_uses_direct_sql` (`usfds-infra/tests/test_apache_age_engine.py`) | Mock psycopg connection | `prepare_query()`, `query_hub_candidates()`, `query_node()` | Không dùng `SELECT DISTINCT start_id` sort / không dùng `cypher(...)` | ISS-089 |
| M5 | `test_network_graph_router_releases_oltp_session_before_graph_query` (`usfds-server/tests/test_network_graph_api.py`) | Spy graph service | Gọi `/hubs`, `/subgraph` | `session.in_transaction()` là `False` khi vào graph engine | ISS-089, INV-008 |
| M5 | `test_network_route_respects_days_url_param_and_avoids_duplicate_90_3650_fetch` (`usfds-web/src/components/modules/investigation/NetworkGraphExplorer.test.tsx`) | URL có `?days=3650` | Render route | Chỉ fetch `days=3650`, timeout `60000`, có `signal` | ISS-089 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — P1 Correctness Blockers & Guardrails** (`core`, `infra`, `server`, `worker`, `deploy`)
  - [x] [tests] Viết toàn bộ reproducing tests M1 (`ISS-090`, `081`, `082`, `084`) và xác nhận fail đúng lý do
  - [x] [infra] Cập nhật `pg_compat.py` bắt `SELECT DISTINCT` trên `JSON`; sửa `list_active_by_artifact_ids()`; pin `modal_images.py`; kiểm tra `bullmq_queue.py` tái tạo `MemoryError`
  - [x] [core] Env hóa DuckDB limits + `preserve_insertion_order=False` + wrap OOM → `MemoryError`; gợi ý `enriched.<key>` trong `schema_validator.py`
  - [x] [server] Map `MemoryError` → `507` trong `dataset_router.py`
  - [x] [deploy] Pin `torch==2.10.0`, `torch-geometric>=2.5.0,<3.0.0` trong `pyproject.toml`, Dockerfiles; cài `modal` trong `Dockerfile.server`; thêm `USFDS_DUCKDB_*`
  - [x] [verify] `./scripts/test.sh core infra server worker`
- [x] **M2 — Hybrid Rule Backtest Engine** (`core`, `worker`, `server`)
  - [x] [tests] Viết test M2 (`ISS-083`)
  - [x] [core] Tạo `sql_compiler.py` (0 pandas); nâng cấp `executor.py` dùng DuckDB pushdown + PyArrow batch fallback + chunked `backtest_dataframe`
  - [x] [verify] `./scripts/test.sh core worker server`
- [x] **M3 — Worker-less Async Modal Submit & GPU Fallback** (`core`, `infra`, `server`)
  - [x] [tests] Viết test M3 (`ISS-085`, `086`)
  - [x] [core] Thêm `RemoteComputeProviderError`, `stage_remote_job_spec`, `async_remote_submit`, `list_pending_remote_runs`
  - [x] [infra] Bắt `InvalidError`, opt-in CPU fallback, ẩn tier GPU khi `gpu_type=""`
  - [x] [server] Mở rộng `RemoteTrainingPoller` submit bất đồng bộ (0 DB ở Phase 2), notify sau commit, map `400` sync fallback
  - [x] [verify] `./scripts/test.sh core infra server`
- [x] **M4 — Inference Throughput, Duplicate Guard & Worker Concurrency** (`core`, `infra`, `server`, `worker`)
  - [x] [tests] Viết test M4 (`ISS-087`, `088`)
  - [x] [core] Batch concat trong `compiler.py` và `frame_features.py`; thêm `idempotency_key` + `policy_fingerprint` logic
  - [x] [infra] Cập nhật ORM table/repo + 1 Alembic migration + `migrate check` / `heads`
  - [x] [server] Nhận `Idempotency-Key` header/body, trả `409` duplicate in-flight
  - [x] [worker] Tách `USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY` (mặc định `1`)
  - [x] [verify] `./scripts/test.sh core infra server worker`
- [x] **M5 — Apache AGE Optimization, Session Hygiene & Web Graph** (`infra`, `server`, `web`)
  - [x] [tests] Viết test M5 (`ISS-089`)
  - [x] [infra] Thêm index `end_id`/`start_id`, thay full `DISTINCT` & `cypher(...)` bằng SQL trực tiếp, thêm `statement_timeout`
  - [x] [server] Giải phóng OLTP session trước khi gọi AGE ở `network_graph_router.py`
  - [x] [web] Hỗ trợ `?days=`, timeout `60000`, `AbortSignal`, tránh double fetch
  - [x] [verify] `./scripts/test.sh infra server web` + `npm run build && npm run lint && npm test`
- [x] **M6 — Full Test Suite & Live Docker Client–Server E2E** (all packages + Docker)
  - [x] [verify] `./scripts/test.sh` toàn bộ xanh
  - [x] [verify] Dựng stack Docker (`postgres` PG17+AGE, `rustfs`, `server`, `worker`, `web`), tải IEEE-CIS & Sparkov từ Drive
  - [x] [verify] Kiểm thử live E2E cho cả 10 issue `ISS-081..090` (ghi nhận latency, RSS, HTTP status, PG `pg_stat_activity`, worker logs)
  - [x] [verify] Dọn dẹp container & file tạm (`deploy/.env`)

Checkpoint log:
- 26-12-25 M1 done: core `test_project_warehouse.py` 6 passed (338 other passed earlier), infra 121 passed, server 126 passed, worker 26 passed; notes: pinned `torch==2.10.0` in `usfds-server/pyproject.toml` too + rebuilt corrupted `usfds-server` venv (fixed `ctypes` segfault in `_preload_cuda_lib`).
- 26-12-25 M2 done: core `test_rule_engine.py` 20 passed (342 other passed, 15 skipped in full run), worker 26 passed, server rule/queue/security 13 passed; notes: fixed `is_night` test fixture to match built-in `BOOLEAN` (`extract_hour(timestamp) < 6`).
- 26-12-25 M3/M4/M5 done: core 345 passed / 15 skipped, infra 126 passed (single Alembic head `f17efd305203`, idempotent `_inspect_table()`), worker 27 passed, server 130 passed (`task-636`) + 2 fixed `UUID` import tests passed (`task-725`) = 132 passed, web 160 passed (`DocsDashboardPage.test.tsx` 16/16 rerun green in `task-640`), `npm run build` OK (4.82s), `npm run lint` 0 errors (88 warnings).
- 26-12-26 M6 + `usfds-review` done: fixed 2 BLOCKERs (`sql_compiler.py` reversed `contains(?, col)` + loose equality/bool-vs-str/non-varchar parity) + 4 RISKs (`executor.py` log/re-raise `MemoryError`, `apache_age_engine.py` `e.project_id`, `remote_poller.py` `wake()` `RuntimeError`, `inference_service.py` `Idempotency-Key` `user_id` guard) + `BatchInferenceExecutor` OOM (`_evaluate_hybrid_decisions` selective projection, flagged-only `raw_attributes`, single `pd.concat`, `fe_cache.clear()`, `upload_file`). Re-verified: core targeted 48 passed / 9 skipped, infra targeted 17 passed, server targeted 16 passed, web `NetworkGraphExplorer.test.tsx` 6 passed + `npm run build` OK (7.06s). Live Docker E2E (`E2E-081`..`E2E-090`) all PASS; stack torn down (`down -v`) and `deploy/.env` deleted.

## 7. Review hotspots (filled in after implementation)
1. `usfds-core/src/usfds_core/services/rule_engine/sql_compiler.py:160-420` (M2 / review fix): DuckDB JsonLogic pushdown compiler — swapped `contains(?, col)`, aligned `in` NULL/NaN semantics (`False` matching `JsonLogicEvaluator`), and falls back cleanly on cross-type loose equality / non-`VARCHAR` `!`/`!!` / `BOOLEAN` vs `str`. Covered by `test_backtest_from_storage_duckdb_pushdown_matches_python_evaluator`.
2. `usfds-core/src/usfds_core/services/rule_engine/executor.py:990-1015` (M2 / review fix): Hybrid DuckDB → PyArrow `iter_batches(20_000)` → chunked `backtest_dataframe()` fallback; re-raises `MemoryError` and logs `warning` on runtime pushdown fallback.
3. `usfds-core/src/usfds_core/services/inference/executor.py:622-860,1083-1115` (M4 / M6 fix): Eliminated full `to_dict(orient="records")` + column-by-column fragmentation in `_evaluate_hybrid_decisions()`; projects only needed columns via `.iloc[:, pos].tolist()`, serializes `raw_attributes` only for flagged rows when `flagged * cols <= 2_000_000` (router falls back to parquet columns otherwise), clears `fe_cache`, and streams output parquet via `upload_file()`. Covered by `test_batch_inference_evaluate_hybrid_decisions_avoids_full_to_dict_and_fragmentation`.
4. `usfds-core/src/usfds_core/services/inference/inference_service.py:968-976,1239-1248` (M4 / review fix): `Idempotency-Key` pre-check and `DuplicateDetectionIdempotencyKeyError` race recovery enforce `existing.user_id == user_id` (`INV-003`). **Remaining `RISK`:** `policy_fingerprint` omits active rule IDs/versions, so editing an `ACTIVE` rule while an identical job is `RUNNING` returns `409`.
5. `usfds-server/src/usfds_server/services/remote_poller.py:77-165` (M3 / review fix): 3-phase `submit_pending_once()` keeps 0 DB session in Phase 2, guards `wake()` against closed event loop, commits before `notify_remote_poller()`. **Remaining `RISK`s:** if a run is `CANCELLED` mid-Phase-2, the remote sandbox is not cancelled; presigned `spec_get_url` TTL hardcoded to `14400`; sequential submit loop means one slow cold build delays later `PENDING` runs.
6. `usfds-infra/src/usfds_infra/compute/modal_provider.py:20-36` (M3): `_is_modal_gpu_restriction_error()` catches `InvalidError` tokens including `"gpu"` (typo in `USFDS_MODAL_GPU_TYPE` could trigger CPU fallback if `USFDS_MODAL_ALLOW_CPU_FALLBACK=true`).
7. `usfds-infra/src/usfds_infra/database/migrations/versions/f17efd305203_add_detection_job_idempotency_key_and_.py` (M4): Single Alembic head adding `idempotency_key` (`UQ(project_id, idempotency_key)`) and `policy_fingerprint` (indexed) at table end with idempotent `_inspect_table()` guards. Covered by `test_migrations.py`.
8. `usfds-infra/src/usfds_infra/graph/apache_age_engine.py:580-605,795-835` & `usfds-server/src/usfds_server/routers/network_graph_router.py` (M5 / review fix): Direct SQL reads with `idx_*_end_pid_day` / `idx_*_start_pid_day`, `SET LOCAL statement_timeout = 55000`, `e.project_id = %s` filter added in `query_1hop_from_user()`, and `session.commit() + close()` before graph calls. **Remaining `RISK`:** `prepare_query()` counts `total_nodes` across all project vertices regardless of `days`.
9. `usfds-infra/src/usfds_infra/testing/pg_compat.py` & `usfds-infra/src/usfds_infra/database/repos/model.py` (M1): Guard rejects `SELECT DISTINCT` over non-JSONB `JSON` columns on SQLite tests; `list_active_by_artifact_ids()` rewritten using `IN (SELECT ...)`.

## 8. Open questions
— (đã chốt toàn bộ với người dùng qua `/grill-me`)

## 9. Manual E2E verification (post-merge / M6 live run)
- [x] `E2E-081`: `usfds-server`: `torch 2.10.0+cpu`, `torch_geometric 2.8.1`, `modal 1.7.1`; `usfds-worker`: `torch 2.10.0+cpu`, `torch_geometric 2.8.1`.
- [x] `E2E-082`: IEEE-CIS (`590,540 × 434`) import `8.93s`, `schema-mapping` `201` trong `64.95s` (worker RSS `885.2 → 926.2 MiB`); với `USFDS_DUCKDB_MEMORY_LIMIT=16MB` trả `507` sau `12.52s` kèm gợi ý tăng env.
- [x] `E2E-083`: DuckDB SQL pushdown (`amount > 500`, 590,540 dòng) → `22,879` hits (`3.87%`, `tp=1,008`, `fp=21,871`, `tn=548,006`, `fn=19,655`) trong `849.14 ms` (`0.881s` HTTP, RSS `926.4 → 914.7 MiB` vs `220s`/`5.13 GiB`); `enriched.is_night` trên artifact `MAPPED` (cần materialize) trả `200` trong `207.921s` (`2.622 GiB`).
- [x] `E2E-084`: `POST /v1/rules` bare `is_night` → `400` gợi ý `'enriched.is_night'`; `enriched.is_night` → `201`.
- [x] `E2E-085` & `086`: Tắt `usfds-worker`, gọi `POST /v1/training/runs` (`modal`, `gnn_bipartite`) → `201 PENDING` (`1.797s`); `RemoteTrainingPoller` gọi Modal API thật, bắt `InvalidError` (`"Please add a payment method to use T4 GPU sandboxes."`) và chuyển `FAILED` kèm hướng dẫn tiếng Việt; `ModalTrainingProvider(gpu_type="").supported_tiers == ['cpu']`.
- [x] `E2E-087` & `088`: IEEE-CIS `RAW` batch detection `590,540 × 434` (`xgboost` + rules) `COMPLETED` trong `565.52s` (**`1,044.2 rows/s`** vs `~225 rows/s`), `fraud_records=42,383` (`7.18%`), `0` `PerformanceWarning`, `Idempotency-Key` trả cùng `job_id` (`201`/`201`), duplicate in-flight không key trả `409` (transient peak RSS `14.23 GiB` do `OneHotEncoder(sparse_output=False)` sẵn có — theo dõi follow-up ISS).
- [x] `E2E-089`: Sparkov 150k synced vào Apache AGE (`2,517` nodes, `190,990` edges), `8` index `idx_*_end_pid_day` / `idx_*_start_pid_day` được tạo trong `usfds_graph`; `days=3650`: `/hubs` = `6.575s` (vs `141.95s`), `/subgraph` 2-hop super-node = `36.099s` (200 nodes / 2,397 edges, vs `143.97s`), `pg_stat_activity` `0` `idle in transaction`, `usfds-web` HTTP `200` (test assert `timeout: 60000` + `AbortSignal` + no duplicate `days=90`).
- [x] `E2E-090`: Archive dataset có completed XGBoost training run trên PG 17 trả `200 OK` (không còn `UndefinedFunction` 500), unarchive trả `200 OK`.
