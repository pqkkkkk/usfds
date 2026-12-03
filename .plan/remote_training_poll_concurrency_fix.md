# Plan: Khắc phục race condition polling & trùng lặp ModelVersion cho remote training

> **Task ID:** `remote_training_poll_concurrency_fix` · **Issues:** — (phát hiện từ E2E Modal ngày `26-12-01`) · **Spec:** [`docs/arch/modules/training-and-models.md`](../docs/arch/modules/training-and-models.md), [`docs/arch/03-system-invariants.md`](../docs/arch/03-system-invariants.md)
> **Conflict verdict:** `PARALLEL-SAFE` · **Status:** `Done (26-12-01)`

## 1. Context (facts)
- `usfds-server/src/usfds_server/services/remote_poller.py:35-123` (`RemoteTrainingPoller`) và `usfds-server/src/usfds_server/routers/training_router.py:1078-1195` (`get_training_run`) cùng poll `provider.poll(external_job_id)` khi `TrainingRun` đang `RUNNING` và cùng gọi `apply_remote_status()` trong hai transaction tách biệt (3-phase DB hygiene).
- `usfds-core/src/usfds_core/services/training/training_service.py:409-418,469-537` kiểm tra `run.status` và `run.version_id is not None` bằng `SELECT` thường không có row lock; khi hai transaction cùng vào nhánh tạo `ModelVersion`, transaction thứ hai gặp `DuplicateModelVersionError` ở `training_service.py:520-526` và retry lên `v+1` mà không kiểm tra lại xem cùng `run_id` đã có `ModelVersion` được tạo hay chưa.
- `usfds-infra/src/usfds_infra/database/tables/model.py:40-86` (`model_versions`) chỉ có ràng buộc unique trên `(project_id, model_id, semver)` (và partial unique khi `project_id IS NULL`), chưa có ràng buộc unique trên `run_id` → trong kiểm thử E2E Modal thực tế (`run_id=5632b265-1735-4570-955a-2b00ff79d261`), PostgreSQL đã tạo hai phiên bản `CANDIDATE` trùng lặp (`v2` và `v3`, cách nhau `69 ms`, cùng SHA-256).
- `usfds-web/src/hooks/useTrainingRunDetail.ts:94-102` dùng `window.setInterval(..., 2500)` không chống chồng chéo khi request `GET` trước kéo dài > `2.5s`.
- `usfds-server/tests/test_route_security_guard.py:35-37` hiện phải giữ `("GET", "/api/v1/training/runs/{run_id}")` trong `MANUAL_SESSION_AUTH_ALLOWLIST` chỉ vì endpoint `GET` đang tự quản lý DB session thủ công cho on-demand poll.

## 2. Goal, scope verdict & non-goals
- **Goal:** Chặn triệt để race condition tạo trùng `ModelVersion` cho cùng một `TrainingRun` bằng 3 lớp phòng thủ: (1) DB partial unique index trên `model_versions.run_id` + row lock và idempotency ở `TrainingOrchestrationService`, (2) chuyển `GET /api/v1/training/runs/{run_id}` thành pure-read giao toàn quyền poll/ghi cho `RemoteTrainingPoller`, và (3) UI polling tuần tự không chồng chéo.
- **Scope:** `OK`
- **Non-goals / omitted:** Không xử lý lỗi HTTP 500 từ `ModalTrainingProvider.submit()` khi thiếu payment method (TC-3) hay việc `ModelLineagePanel` chưa tự refresh khi run hoàn tất (sẽ tách task riêng nếu người dùng yêu cầu). Không sửa `usfds-server/src/usfds_server/config.py` (giữ mặc định `USFDS_REMOTE_POLL_INTERVAL_SECONDS=15`).
- **Assumptions:** Trên môi trường chạy remote training, `USFDS_REMOTE_POLLER_ENABLED=true` (đã là mặc định tại `usfds-server/src/usfds_server/config.py:191-194`). Nếu DB dev/staging đang chứa bản ghi trùng `run_id` từ lần chạy E2E trước, cần dọn trước khi chạy `alembic upgrade head` (chi tiết ở §2.5 và §9).

## 2.5 Design & Approach
### Diagram(s)
```mermaid
sequenceDiagram
    participant UI as "useTrainingRunDetail (sequential setTimeout)"
    participant API as "GET /api/v1/training/runs/{run_id} (pure read)"
    participant Poller as "RemoteTrainingPoller (3-phase)"
    participant Modal as "provider.poll() (no DB session)"
    participant Service as "TrainingOrchestrationService"
    participant DB as "PostgreSQL / SQLite"

    UI->>API: "GET /api/v1/training/runs/{run_id}"
    API->>DB: "SELECT TrainingRun (read-only)"
    DB-->>API: "TrainingRunDTO"
    API-->>UI: "200 OK (no Modal call)"
    Note over UI: "Schedule next setTimeout only after response settles"

    loop "Every remote_poll_interval_seconds"
        Poller->>DB: "Phase 1: list_active_remote_runs() -> close session"
        Poller->>Modal: "Phase 2: provider.poll(external_job_id)"
        Modal-->>Poller: "COMPLETED + TrainingRunResult"
        Poller->>Service: "Phase 3: apply_remote_status(run_id, status)"
        Service->>DB: "get_by_id_for_update() + get_by_run_id() + UNIQUE(run_id)"
        DB-->>Service: "Exactly 1 ModelVersion (idempotent)"
    end
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| API / RBAC | `GET /api/v1/training/runs/{run_id}` trở thành pure-read sử dụng chuẩn FastAPI `Depends(get_actor_context)`, `Depends(get_authz_service)`, `Depends(get_training_service)`, `Depends(get_user_repo)`; bỏ manual session handling và xóa khỏi `MANUAL_SESSION_AUTH_ALLOWLIST`. | Giữ nguyên kiểm tra `training:read` + `project_id` + `OWN` scope (`INV-001..003`); tách HTTP `GET` khỏi side-effect ghi DB. `sync_remote_run()` vẫn giữ trên `TrainingOrchestrationService` để không phá caller nội bộ/unit test. |
| Data / Schema | Thêm partial unique index `uq_model_versions_run_id` trên `model_versions(run_id)` với `sqlite_where=(run_id.is_not(None))` và `postgresql_where=(run_id.is_not(None))` qua 1 Alembic revision mới từ head `66548fcb8660`. | Đảm bảo bất biến ở tầng DB: 1 `TrainingRun` ↔ tối đa 1 `ModelVersion`, trong khi các bản ghi cũ/seed tay có `run_id IS NULL` không bị ảnh hưởng. |
| Ports / Service | Thêm `ITrainingRunRepository.get_by_id_for_update(run_id)` (mặc định gọi `get_by_id`; `SqliteTrainingRunRepository` dùng `.execution_options(populate_existing=True)` và `.with_for_update()` khi dialect != `sqlite`), `IModelVersionRepository.get_by_run_id(run_id)`, và exception `DuplicateRunModelVersionError(ValueError)` tách khỏi `DuplicateModelVersionError`. | `apply_remote_status()` và `handle_training_completion()` đọc bằng `get_by_id_for_update()`, kiểm tra `get_by_run_id(run.run_id)` trước khi insert, và khi gặp `DuplicateRunModelVersionError` hoặc `DuplicateModelVersionError` đều re-check `get_by_run_id()` trước khi quyết định retry `v+1`. |
| Frontend (`usfds-web`) | Trong `useTrainingRunDetail.ts`, thay `window.setInterval(..., 2500)` bằng chuỗi `window.setTimeout(..., 2500)` chỉ được lên lịch sau khi `await loadRunDetails(true)` hoàn tất, kèm cờ `cancelled` khi cleanup. | Ngăn chồng chéo request `GET /runs/{run_id}` nếu mạng/server chậm > `2.5s`. |
| Config / Env | `—` | Không thêm hoặc đổi biến `USFDS_*`. |

### Edge cases, concurrency & failure handling
- **2 `TrainingRun` khác nhau hoàn tất đồng thời trên cùng `(project_id, model_id)`:** Vẫn bắt `DuplicateModelVersionError`, xác nhận `get_by_run_id(run.run_id)` là `None`, rồi retry `v+1` để cấp đúng `v1`, `v2` tách biệt.
- **Cùng 1 `run_id` bị gọi `apply_remote_status()` / `handle_training_completion()` đồng thời (multi-worker / multi-replica):** `get_by_id_for_update()` khóa dòng `TrainingRun` trên PostgreSQL; nếu 2 transaction vẫn đi vào đồng thời (ví dụ SQLite không có `FOR UPDATE`), `uq_model_versions_run_id` ném `DuplicateRunModelVersionError`, nhánh xử lý đọc lại `get_by_run_id(run.run_id)` và trả về idempotent gắn đúng `version_id` đã tồn tại.
- **`ModelVersion` có `run_id IS NULL`:** Partial unique index chỉ áp dụng khi `run_id IS NOT NULL`, nên nhiều bản ghi không gắn `run_id` vẫn hợp lệ.
- **DB hiện hữu đã có dữ liệu trùng `run_id` (như `usfds-pg` sau lượt E2E):** Migration giữ nguyên không tự ý xóa dữ liệu; cần dọn bản ghi test trùng trong `usfds-pg` trước khi `alembic upgrade head` (ghi rõ tại §9).

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/repositories/base_model_version_repo.py` | M1 | Thêm `DuplicateRunModelVersionError`, `get_by_run_id()` |
| modify | `usfds-core/src/usfds_core/repositories/base_training_run_repo.py` | M1 | Thêm `get_by_id_for_update()` mặc định |
| modify | `usfds-core/src/usfds_core/repositories/in_memory_repos.py` | M1 | Triển khai `get_by_run_id()` & check trùng `run_id` |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | Row lock, check `get_by_run_id()`, xử lý `DuplicateRunModelVersionError` |
| modify | `usfds-core/tests/training/test_remote_compute.py` | M1 | Acceptance test race `run_id` |
| modify | `usfds-infra/src/usfds_infra/database/tables/model.py` | M1 | Partial unique index `uq_model_versions_run_id` |
| modify | `usfds-infra/src/usfds_infra/database/repos/model.py` | M1 | `get_by_id_for_update()`, `get_by_run_id()`, map `DuplicateRunModelVersionError` |
| create | `usfds-infra/src/usfds_infra/database/migrations/versions/5d6e9064f70b_unique_model_version_run_id.py` | M1 | 1 Alembic revision từ head `66548fcb8660` |
| modify | `usfds-infra/tests/test_model_version_uniqueness.py` | M1 | Acceptance tests DB constraint + concurrent same-run + null `run_id` |
| modify | `usfds-server/src/usfds_server/routers/training_router.py` | M2 | `GET /runs/{run_id}` pure-read với FastAPI `Depends` |
| modify | `usfds-server/tests/test_route_security_guard.py` | M2 | Bỏ `GET /runs/{run_id}` khỏi `MANUAL_SESSION_AUTH_ALLOWLIST` |
| modify | `usfds-server/tests/test_training_api.py` | M2 | Test pure-read & cập nhật flow qua `RemoteTrainingPoller` |
| modify | `usfds-server/tests/test_remote_poller.py` | M2 | Test `RemoteTrainingPoller` giữ 3-phase DB hygiene |
| modify | `usfds-web/src/hooks/useTrainingRunDetail.ts` | M3 | Chuyển `setInterval` sang `setTimeout` tuần tự không chồng chéo |
| modify | `usfds-web/src/components/modules/model/TrainingRunDetailView.test.tsx` | M3 | Acceptance test polling không chồng chéo request |
| modify | `docs/arch/03-system-invariants.md` | M4 | Chỉ khi được duyệt: bổ sung 1:1 `run_id` vào `INV-012` |
| modify | `docs/arch/modules/training-and-models.md` | M4 | Chỉ khi được duyệt: ghi rõ `GET /runs/{run_id}` pure-read, `RemoteTrainingPoller` single-writer |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (`docs_dashboard_architecture_review` chỉ sở hữu `docs_dashboard/**`) |
| C2 | Hot-spot files touched | `—` (`tables/model.py` và `repos/model.py` không thuộc danh sách hot-spot `models.py`/`repositories.py`) |
| C3 | Schema change | Yes: thêm partial unique index `uq_model_versions_run_id` trên `model_versions(run_id)` qua 1 Alembic revision từ head `66548fcb8660` |
| C4 | Public contract change | Yes: `GET /api/v1/training/runs/{run_id}` chuyển từ on-demand poll sang pure-read → consumers: `usfds-web` (`useTrainingRunDetail.ts`, vẫn tương thích qua `RemoteTrainingPoller`) và 2 tests trong `usfds-server/tests/test_training_api.py` |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | `GET /api/v1/training/runs/{run_id}` chuyển về dùng `Depends(get_actor_context)` chuẩn của FastAPI, bỏ khỏi `MANUAL_SESSION_AUTH_ALLOWLIST`, giữ nguyên `project_id`, `training:read` và `owner_id`. |
| File I/O / Sandbox / Remote Creds (`INV-004`) | No | `—` |
| Principles (`P-NN`) | No | `—` (`P-04` bảo toàn: port `get_by_id_for_update` & `get_by_run_id` nằm ở `usfds-core`, triển khai SQLAlchemy ở `usfds-infra`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | 1 Alembic head duy nhất, `schema_drift == []`, partial unique index tương thích cả SQLite & PostgreSQL (`sqlite_where` + `postgresql_where`), `.with_for_update()` chỉ chạy ngoài SQLite (`INV-006`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Bảo toàn 3-phase DB hygiene trong `RemoteTrainingPoller` (`INV-008`); củng cố `INV-012` với ràng buộc 1 `TrainingRun` ↔ tối đa 1 `ModelVersion` và idempotency chống duplicate khi polling đồng thời. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | No | `—` (`C3` artifact contract và schema response `TrainingRunResponse` giữ nguyên). |
| Architecture Doc-Sync (`INV-015`) | Yes | Cần cập nhật ngắn tại `docs/arch/03-system-invariants.md` (`INV-012`) và `docs/arch/modules/training-and-models.md` khi được người dùng duyệt sửa `docs/`. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_model_version_unique_run_id_prevents_duplicate_versions_for_same_run` (`usfds-infra/tests/test_model_version_uniqueness.py`) | Đã có 1 `ModelVersion` gắn `run_id = R` | Insert thêm `ModelVersionModel` khác cùng `run_id = R` (dù khác `semver`) | DB từ chối bằng `IntegrityError`; qua repo ném `DuplicateRunModelVersionError` | `INV-012` |
| M1 | `test_concurrent_completion_same_run_is_idempotent_and_creates_single_version` (`usfds-infra/tests/test_model_version_uniqueness.py`) | 1 `TrainingRun` `RUNNING` có hai session cùng giữ bản snapshot trước khi commit | Cả hai session gọi `handle_training_completion()` cho cùng `run_id` | Chỉ tồn tại đúng 1 `ModelVersion` trong DB, cả hai trả về cùng `version_id` | `INV-008`, `INV-012` |
| M1 | `test_model_version_allows_multiple_null_run_ids` (`usfds-infra/tests/test_model_version_uniqueness.py`) | Có sẵn `ModelVersion` với `run_id = None` | Lưu thêm `ModelVersion` khác cũng `run_id = None` (khác `semver`) | Lưu thành công không vướng unique index | `INV-006`, `INV-012` |
| M1 | `test_handle_training_completion_reuses_existing_version_on_duplicate_run_id_race` (`usfds-core/tests/training/test_remote_compute.py`) | Repo giả lập race khiến `save()` ném `DuplicateRunModelVersionError` vì `run_id` vừa được luồng khác ghi | `handle_training_completion()` chạy | Không nhảy sang `v2`; tái sử dụng version hiện có của `run_id` và gắn `run.version_id` đúng | `INV-008`, `INV-012` |
| M2 | `test_get_training_run_is_pure_read_and_does_not_poll_remote_provider` (`usfds-server/tests/test_training_api.py`) | `TrainingRun` đang `RUNNING` với `external_job_id` | Client gọi `GET /api/v1/training/runs/{run_id}` | `provider.poll()` được gọi `0` lần; API trả `RUNNING` hiện tại từ DB | `INV-008` |
| M2 | `test_remote_training_poller_releases_db_session_before_provider_poll` (`usfds-server/tests/test_remote_poller.py`) | `TrainingRun` `RUNNING` với `external_job_id` | `RemoteTrainingPoller.poll_once()` gọi `provider.poll()` | Số connection DB đang checkout lúc gọi `provider.poll()` là `0`, sau đó run chuyển `COMPLETED` với 1 `ModelVersion` | `INV-008` |
| M2 | `test_remote_compute_targets_and_auto_dispatch` (`usfds-server/tests/test_training_api.py`) & `test_route_security_guard.py` | Remote run tạo qua `POST /runs`, `MANUAL_SESSION_AUTH_ALLOWLIST` trống | `RemoteTrainingPoller.poll_once()` chạy rồi client gọi `GET /runs/{run_id}`; client chưa login gọi `GET /runs/{run_id}` | `GET /runs/{run_id}` trả `COMPLETED` + `version_id`; request thiếu JWT vẫn trả `401` | `INV-001`, `INV-008` |
| M3 | `test_training_run_detail_polling_does_not_overlap_inflight_requests` (`usfds-web/src/components/modules/model/TrainingRunDetailView.test.tsx`) | `TrainingRun` `RUNNING`, request `GET /runs/{run_id}` đầu tiên bị giữ chưa resolve trong > `2500ms` | Fake timers chạy qua mốc `2500ms` khi request cũ vẫn in-flight | Không có request `GET /runs/{run_id}` thứ hai nào bắn ra cho đến khi request trước settle | `INV-014` |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — DB uniqueness & Service idempotency** (`usfds-core`, `usfds-infra`): Đảm bảo tối đa 1 `ModelVersion` cho mỗi `TrainingRun` ở cả tầng port/service và DB constraint.
  - [x] [tests] Viết các test M1 trong §5 (`test_model_version_uniqueness.py`, `test_remote_compute.py`) và xác nhận fail đúng lý do.
  - [x] [core] Cập nhật `base_model_version_repo.py`, `base_training_run_repo.py`, `in_memory_repos.py`, `training_service.py`.
  - [x] [infra] Cập nhật `tables/model.py`, `repos/model.py`, tạo 1 Alembic revision mới từ `66548fcb8660`.
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M2 — Pure-read `GET /runs/{run_id}` & single-writer poller** (`usfds-server`): Loại bỏ đường polling ghi DB thứ hai từ API `GET`.
  - [x] [tests] Viết/cập nhật các test M2 trong §5 (`test_training_api.py`, `test_remote_poller.py`, `test_route_security_guard.py`) và xác nhận fail đúng lý do.
  - [x] [server] Sửa `training_router.py` (`get_training_run` pure-read dùng chuẩn `Depends`) và `test_route_security_guard.py`.
  - [x] [verify] `./scripts/test.sh server`
- [x] **M3 — Non-overlapping UI polling** (`usfds-web`): Ngăn browser bắn request chồng chéo khi mạng chậm.
  - [x] [tests] Viết test M3 trong §5 (`TrainingRunDetailView.test.tsx`) và xác nhận fail trước khi sửa.
  - [x] [web] Sửa `useTrainingRunDetail.ts` sang `setTimeout` tuần tự có cleanup.
  - [x] [verify] `./scripts/test.sh web`
- [x] **M4 — Full verification, doc-sync & adversarial review**: Đồng bộ docs (nếu được duyệt) và chạy toàn bộ guard/test suite.
  - [x] [docs] Cập nhật `docs/arch/03-system-invariants.md` và `docs/arch/modules/training-and-models.md` (nếu user đã duyệt).
  - [x] [verify] `./scripts/test.sh` (full) + chạy `usfds-review` trước báo cáo cuối.

Checkpoint log:
- 26-12-01 M1 done: usfds-core 300 passed, 9 skipped; usfds-infra 77 passed (revision 5d6e9064f70b); notes: added offline/online index existence guard in migration 5d6e9064f70b for legacy create_all DB compatibility.
- 26-12-01 M2 done: usfds-server 94 passed, 1 skipped (incl. test_route_security_guard, test_remote_poller, test_training_api); notes: —
- 26-12-01 M3 done: usfds-web build OK, oxlint OK, pretest 3/3 OK, TrainingRunDetailView.test.tsx 4/4 passed; full vitest 132 passed / 2 pre-existing Blob/undici timeouts in projectScopedApi.test.ts and DatasetHubView.test.tsx (TypeError: object.stream is not a function).
- 26-12-01 M4 done: usfds-worker 16 passed; usfds-infra re-verified 77 passed after strengthening SQLite savepoint race test; doc-sync applied to INV-012 & training-and-models.md; usfds-review PASS WITH NOTES (0 blockers).

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/training/training_service.py:409-551` (M1): Dùng `get_by_id_for_update()` (row lock `FOR UPDATE` trên PostgreSQL), kiểm tra `get_by_run_id()` trước và trong nhánh `DuplicateRunModelVersionError`/`DuplicateModelVersionError` để tránh retry nhảy semver sai cho cùng `run_id`. Lưu ý rủi ro (`usfds-review`): `handle_training_completion()` vẫn chỉ short-circuit trên `COMPLETED and version_id is not None` (an toàn với `RemoteTrainingPoller` vì đi qua `apply_remote_status()`, nhưng caller trực tiếp tương lai cần lưu ý nếu run đã `FAILED`/`CANCELLED`). Được phủ bởi `test_handle_training_completion_reuses_existing_version_on_duplicate_run_id_race` và `test_concurrent_completion_same_run_is_idempotent_and_creates_single_version`.
- `usfds-infra/src/usfds_infra/database/migrations/versions/5d6e9064f70b_unique_model_version_run_id.py:21-48` (M1): Thêm partial unique index `uq_model_versions_run_id` (`WHERE run_id IS NOT NULL`). Rủi ro triển khai (`usfds-review`): `alembic upgrade head` sẽ fail nếu DB đang tồn tại sẵn cặp bản ghi trùng `run_id` (như DB test E2E `usfds-pg` trước đó); phải dọn trùng trước khi upgrade. Được phủ bởi `test_migrations.py` và `test_model_version_uniqueness.py`.
- `usfds-infra/src/usfds_infra/database/repos/model.py:272-298,489-498` (M1): `SqliteModelVersionRepository.save()` dùng `begin_nested()` savepoint và phân tách `DuplicateRunModelVersionError` khỏi `DuplicateModelVersionError` theo tên index PG và thông báo cột SQLite; `get_by_id_for_update()` bật `.with_for_update()` ngoài SQLite. Được phủ bởi `test_model_version_uniqueness.py`.
- `usfds-server/src/usfds_server/routers/training_router.py:997-1026` (M2): Chuyển `GET /api/v1/training/runs/{run_id}` sang pure-read với chuẩn `Depends(get_actor_context)` và xóa khỏi `MANUAL_SESSION_AUTH_ALLOWLIST` ở `test_route_security_guard.py`. Rủi ro phụ thuộc: yêu cầu `USFDS_REMOTE_POLLER_ENABLED=true` (mặc định) để remote runs được cập nhật trạng thái. Được phủ bởi `test_get_training_run_is_pure_read_and_does_not_poll_remote_provider`, `test_remote_training_poller_releases_db_session_before_provider_poll`, và `test_route_security_guard.py`.
- `usfds-web/src/hooks/useTrainingRunDetail.ts:94-118` (M3): Chuyển polling từ `setInterval` sang chuỗi `setTimeout` sau khi `await loadRunDetails(true)` settle, kèm cờ `cancelled`. Được phủ bởi `test_training_run_detail_polling_does_not_overlap_inflight_requests`.

## 8. Open questions
1. Bạn duyệt plan này để tôi bắt đầu implement theo đúng quy trình `usfds-task-workflow` (tests-first) chứ?
2. Bạn muốn tôi thực hiện trên git worktree/nhánh riêng `task/remote_training_poll_concurrency_fix` (mặc định) hay trực tiếp trên `main`?
3. Bạn có đồng ý để tôi cập nhật ngắn mục `INV-012` trong `docs/arch/03-system-invariants.md` và luồng polling ở `docs/arch/modules/training-and-models.md` (`INV-015`) khi hoàn tất không?

## 9. Manual E2E verification (post-merge)
- [x] Dọn cặp bản ghi `ModelVersion` trùng `run_id=5632b265-1735-4570-955a-2b00ff79d261` (`v2`/`v3`) trong DB test `usfds-pg`, chạy `alembic upgrade head`, rồi submit lại 1 lượt training Modal từ UI `usfds-web` đang mở `TrainingRunDetailView` → xác nhận chỉ sinh đúng 1 `ModelVersion` (`v4`, `run_id=136e921b-98ce-46d0-9ae1-8c0bf344c0b8`, `sb-01M8S6M7Q9NC7EAT3F7Q7ZB6RX`) và server log có `0` dòng `Duplicate model version`.
