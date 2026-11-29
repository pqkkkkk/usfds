# Plan: Archive-Only Lifecycle Across Lineage Resources (`ISS-065`)

> **Task ID:** `archive_only_lifecycle` · **Issues:** ISS-065 · **Spec:** `docs/issues/11-29-2026.md` + `docs/arch/02-data-and-lifecycle-flows.md` + `docs/arch/03-system-invariants.md`
> **Conflict verdict:** NEEDS-SEQUENCING (chạy sau `runtime_pipeline_bugfixes` vì trùng 6+ file; không trùng `docs_dashboard_architecture_review`) · **Status:** Done (26-11-29)

## 1. Context (facts)
- Hệ thống hiện vẫn còn 5 route `DELETE` thuộc chuỗi lineage và xử lý không đồng nhất:
  - `DELETE /v1/projects/{project_id}` (`usfds-server/src/usfds_server/routers/project_router.py:236` → `project_service.py:270`) xóa cứng theo tầng dataset, rule và file trên storage dù `ProjectStatus.ARCHIVED` đã có trong `enums.py:136`.
  - `DELETE /v1/datasets/{dataset_id}` (`dataset_router.py:265` → `service.py:131`) xóa cứng DB và file S3; `Dataset` chưa có cột `status` hay `archived_at`.
  - `DELETE /v1/rules/{rule_id}` (`rule_router.py:319` → `manager.py:339`) soft-archive sang `RuleStatus.ARCHIVED` nhưng vẫn dùng HTTP `DELETE` và chưa có `/unarchive`.
  - `DELETE /v1/features/{feature_id}` (`feature_router.py:307` → `feature_service.py:320`) và `DELETE /v1/feature-sets/{feature_set_id}` (`feature_router.py:513` → `feature_service.py:438`) xóa cứng DB dù `FeatureStatus.ARCHIVED` đã có trong `enums.py:208`.
- 3 route `DELETE` phi-lineage (`project_router.py:379`, `project_router.py:443`, `system_metadata_router.py:123`) là thao tác gỡ thành viên/role và metadata cột hệ thống, cần giữ nguyên hard-delete.
- `enums.py` đã có `ProjectStatus.ARCHIVED`, `RuleStatus.ARCHIVED`, `FeatureStatus.ARCHIVED`, `ModelVersionStatus.ARCHIVED`; nhưng `Dataset`, `FeatureSet`, `Model` chưa có `status`/`archived_at`, và chưa bảng nào lưu `archived_from_status`.
- `seed_rbac.py:38,45,57,77` dùng mã `*:delete` và chưa có `model:archive`; `seed_rbac.py:195` chỉ xóa các mã lỗi thời `("rule:propose", "case:assign", "case:claim")` và không cập nhật description quyền cũ.
- `TrainingOrchestrationService` (`training_service.py:83-110`) chưa inject `project_repo` và `detection_job_repo`; `activate_model_version` (`lines 629-675`) và `DataManagementService.map_schema`/`execute_feature_engineering` (`service.py:225-265`) chưa chặn tài nguyên `ARCHIVED`.

## 2. Goal, scope verdict & non-goals
- **Goal:** Thay thế toàn bộ hard-delete trên 7 tài nguyên lineage (`Project`, `Dataset`, `Rule`, `Feature`, `FeatureSet`, `Model`, `ModelVersion`) bằng vòng đời archive/unarchive tường minh (`status = ARCHIVED`, `archived_at`, và `archived_from_status` cho entity nhiều trạng thái) xuyên suốt DB, RBAC, core services, REST API, web UI và `docs/arch/`.
- **Scope:** `OK` — thực hiện trọn gói `ISS-065` sau khi `runtime_pipeline_bugfixes` hoàn tất.
- **Non-goals / omitted:**
  - `TrainingRun`, `DetectionJob`, `FraudCase` là bản ghi thực thi/audit bất biến — không thêm chức năng archive/unarchive hay quyền `training:archive`.
  - `ProjectMember`, phân quyền member và `SystemColumnMetadata` giữ nguyên hard-delete.
  - Không đổi unique constraints sang partial unique index và không nới lỏng khóa `raw_schema` (`BR-PM-03`) với bản ghi đã archive để bảo đảm `INV-006` và `/unarchive` không xung đột tên/schema.
- **Assumptions:** User chấp thuận cho phép sửa `docs/arch/` và `docs/features/` trong task này theo quy định `AGENTS.md`.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)
```mermaid
stateDiagram-v2
    state "2-State Resources (Project, Dataset, FeatureSet, Model)" as S2 {
        [*] --> ACTIVE
        ACTIVE --> ARCHIVED: "POST .../archive (block 409 if active job/run or APPROVED version)"
        ARCHIVED --> ACTIVE: "POST .../unarchive (clear archived_at)"
    }
    state "Multi-State Resources (Rule, Feature, ModelVersion)" as SM {
        [*] --> NonDeployed: "DRAFT | INACTIVE | CANDIDATE | DEPRECATED | ACTIVE(Feature)"
        NonDeployed --> ARCHIVED_M: "POST .../archive (save archived_from_status + archived_at; block 409 if ACTIVE Rule / APPROVED ModelVersion)"
        ARCHIVED_M --> NonDeployed: "POST .../unarchive (restore exact archived_from_status)"
    }
```

```mermaid
flowchart LR
    MIG["Alembic Migration (1 head)\n+status/archived_at/archived_from_status\n+RBAC *:delete -> *:archive"] --> REPO["Repos & List Queries\ndefault hide ARCHIVED\n(include_archived=false)"]
    REPO --> SVC["Core Services\n409 in-use guards\nProjectStatus.ARCHIVED write guard\nno S3 deletion"]
    SVC --> API["FastAPI Routers\nRemove 5 DELETE routes\nAdd 14 POST /archive & /unarchive"]
    API --> WEB["usfds-web (5 modules)\nfeature-policy + hooks\nLuu tru / Khoi phuc + toggle"]
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Phạm vi tài nguyên | Áp dụng archive-only cho đúng 7 lineage resource: `Project`, `Dataset`, `Rule`, `Feature`, `FeatureSet`, `Model`, `ModelVersion`. Giữ bất biến `TrainingRun`, `DetectionJob`, `FraudCase`; giữ hard-delete cho `ProjectMember`, member roles, `SystemColumnMetadata`. | Chốt theo `/grill-me`: giữ lịch sử thực thi nguyên vẹn, không đánh mất traceability. |
| REST API & List Filter | Xóa hẳn 5 route `DELETE` lineage (`projects`, `datasets`, `rules`, `features`, `feature-sets`). Thêm 14 endpoint chuẩn hóa: `POST /v1/{projects,datasets,rules,features,feature-sets,models}/{id}/{archive,unarchive}` và `POST /v1/models/{model_id}/versions/{version_id}/{archive,unarchive}`. Tất cả 7 `GET` list endpoint ẩn `ARCHIVED` mặc định ở tầng query DB với param `include_archived: bool = False` (nếu truyền tường minh `status=ARCHIVED` vẫn trả về bản ghi đã lưu trữ). | Giữ chính xác cursor pagination (`ISS-031`) và không nhập nhằng ý nghĩa HTTP `DELETE`. |
| RBAC (`seed_rbac.py` & `feature-policy.ts`) | Đổi 4 mã `project:delete`, `dataset:delete`, `rule:delete`, `feature:delete` → `project:archive`, `dataset:archive`, `rule:archive`, `feature:archive`, và thêm `model:archive`. Cấp `SYSTEM` cho `system_admin`, `PROJECT` cho `project_admin` (cả 5 mã), và `OWN` cho `data_scientist` (4 mã trừ `project:archive`). Dùng chung 1 mã quyền cho cả `/archive` và `/unarchive`. Trong migration & `seed_rbac.py:195`, chuyển liên kết role từ mã `*:delete` sang `*:archive` trước khi xóa 4 mã cũ. | Bảo toàn quyền của custom roles hiện hữu khi nâng cấp DB. |
| Data / Schema | 1 Alembic revision mới nối tiếp head `f56bffce222f`: thêm `DatasetStatus`, `FeatureSetStatus`, `ModelStatus` (`ACTIVE` \| `ARCHIVED`); thêm `status` (`NOT NULL`, `server_default='ACTIVE'`) + `archived_at` cho `datasets`, `feature_sets`, `models`; thêm `archived_at` cho `projects`; thêm `archived_at` + `archived_from_status` cho `rules`, `features`, `model_versions`. | Tường minh trạng thái `ARCHIVED` và khôi phục chính xác trạng thái cũ khi `/unarchive`. |
| Guards & Constraints | Không xóa file S3 khi archive. Archive `Project` **không** cascade sửa `status` entity con mà chặn mọi thao tác ghi/chạy dưới `ProjectStatus.ARCHIVED` (`409`). Chặn archive (`409`) khi có `TrainingRun`/`DetectionJob` đang `PENDING`/`RUNNING`, `Rule` đang `ACTIVE` (hoặc có job `use_rules=True` đang chạy), `ModelVersion` đang `APPROVED`, `Model` có version `APPROVED`, hoặc `Feature` built-in / đang được `ACTIVE` rule / phụ thuộc dùng. Giữ nguyên unique constraints và khóa `reset_project_schema` (`BR-PM-03`) khi còn dataset/rule đã archive. | Khi unarchive `Project`, mọi entity con phục hồi trạng thái mà không bị mất state; `/unarchive` không bao giờ đụng trùng tên hay lệch `raw_schema`. |
| Web UI (`usfds-web`) | Cập nhật `feature-policy.ts`, API clients, hooks (`useProjects`, `useDatasetList`, `useRuleCatalog`, `useFeatures`, `useModelHub`) và 5 module view sang tiếng Việt ("Lưu trữ", "Khôi phục", "Đã lưu trữ", toggle "Hiển thị đã lưu trữ", modal xác nhận) theo `docs/design-system.md`. | Loại bỏ hoàn toàn nút/luồng xóa vĩnh viễn trên UI lineage. |

### Edge cases, concurrency & failure handling
- **Dữ liệu `ARCHIVED` cũ trước migration:** Với `Rule`/`Feature`/`ModelVersion` đã ở trạng thái `ARCHIVED` từ trước (nên `archived_from_status IS NULL`), `/unarchive` dùng fallback an toàn: `Rule → INACTIVE`, `Feature → DRAFT`, `ModelVersion → DEPRECATED`.
- **Archive/Unarchive idempotency:** Gọi `/archive` lên bản ghi đã `ARCHIVED` hoặc `/unarchive` lên bản ghi không ở trạng thái `ARCHIVED` trả `409 Conflict` rõ ràng.
- **Tài nguyên con bị archive:** Mapping, Feature Engineering, Training, Batch Detection và `activate_model_version` phải từ chối (`400`/`409`) nếu `Project`, `Dataset`, `Feature`, `FeatureSet`, `Model` hoặc `ModelVersion` được tham chiếu đang `ARCHIVED`.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/domain/entities/enums.py` | M1 | Append `DatasetStatus`, `FeatureSetStatus`, `ModelStatus` |
| modify | `usfds-core/src/usfds_core/domain/entities/{project,dataset,rule,feature,model}.py` | M1 | Add `status`, `archived_at`, `archived_from_status` fields |
| modify | `usfds-core/src/usfds_core/repositories/base_{project,dataset,rule,feature,model,model_version}_repo.py` | M1 | `include_archived: bool = False` signatures |
| modify | `usfds-core/src/usfds_core/repositories/in_memory_repos.py` | M1 | Match archive fields & `include_archived` filtering |
| modify | `usfds-core/src/usfds_core/services/project_management/project_service.py` | M1 | Replace `delete_project` with `archive_project` / `unarchive_project` + schema lock check |
| modify | `usfds-core/src/usfds_core/services/data_management/service.py` | M1 | Replace `delete_dataset` with `archive_dataset` / `unarchive_dataset` + `ProjectStatus.ARCHIVED` & `DatasetStatus.ARCHIVED` guards |
| modify | `usfds-core/src/usfds_core/services/rule_engine/manager.py` | M1 | Replace `delete_rule` with `archive_rule` / `unarchive_rule` (`archived_from_status`) |
| modify | `usfds-core/src/usfds_core/services/features/feature_service.py` | M1 | Replace `delete_feature` / `delete_feature_set` with archive/unarchive + guards |
| modify | `usfds-core/src/usfds_core/services/training/training_service.py` | M1 | Inject `project_repo` & `detection_job_repo`; add `archive/unarchive_model` & `model_version`; guard `ARCHIVED` |
| modify | `usfds-core/src/usfds_core/services/inference/inference_service.py` | M1 | Guard `ProjectStatus.ARCHIVED`, `DatasetStatus.ARCHIVED`, `ModelVersionStatus.ARCHIVED` |
| create | `usfds-core/tests/test_archive_lifecycle.py` | M1 | Acceptance tests core archive/unarchive & guards |
| modify | `usfds-infra/src/usfds_infra/database/tables/{project,dataset,rule,feature,model}.py` | M2 | Columns `status`, `archived_at`, `archived_from_status` |
| create | `usfds-infra/src/usfds_infra/database/migrations/versions/<rev>_archive_only_lifecycle.py` | M2 | Single Alembic revision after `f56bffce222f` |
| modify | `usfds-infra/src/usfds_infra/database/repos/{project,dataset,rule,feature,model}.py` | M2 | Mapping & `include_archived` query filtering |
| modify | `usfds-infra/src/usfds_infra/database/seed_rbac.py` | M2 | Replace `*:delete` → `*:archive` + `model:archive`, migrate role grants |
| modify | `usfds-infra/tests/test_migrations.py` | M2 | Verify upgrade/downgrade & PG SQL |
| modify | `usfds-infra/tests/test_auth_repositories.py` | M2 | Verify RBAC permission migration |
| create | `usfds-infra/tests/test_archive_repositories.py` | M2 | Verify `include_archived` & pagination |
| modify | `usfds-server/src/usfds_server/providers/{training,data,rule,feature,project}.py` | M3 | Wire `project_repo` & `detection_job_repo` into `TrainingOrchestrationService` |
| modify | `usfds-worker/src/usfds_worker/handlers.py` | M3 | Wire `project_repo` & `detection_job_repo` where `TrainingOrchestrationService` is constructed |
| modify | `usfds-server/src/usfds_server/routers/{project,dataset,rule,feature,training}_router.py` | M3 | Remove 5 `DELETE` routes; add 14 `POST /archive` & `/unarchive` routes + `include_archived` |
| create | `usfds-server/tests/test_archive_lifecycle_api.py` | M3 | Acceptance tests API archive/unarchive, RBAC, 404/405 for removed DELETE |
| modify | `usfds-server/tests/{test_project_api,test_dataset_api,test_rule_api,test_feature_api,test_auth_and_rbac_api,test_authz_enforcement}.py` | M3 | Update existing tests from removed `DELETE` to `/archive` |
| modify | `usfds-web/src/lib/feature-policy.ts` | M4 | Sync `*:archive` + `model:archive` |
| modify | `usfds-web/src/types/{project,dataset,rule,feature,model}.ts` | M4 | Add `status`/`archived_at`/`archived_from_status` & list filter params |
| modify | `usfds-web/src/api/{projectApi,datasetApi,ruleApi,featureApi,trainingApi}.ts` | M4 | Replace `delete*` with `archive*`/`unarchive*` & `include_archived` |
| modify | `usfds-web/src/hooks/{useProjects.tsx,useDatasetList.ts,useRuleCatalog.ts,useFeatures.ts,useModelHub.ts}` | M4 | Archive/unarchive mutations + `includeArchived` state |
| modify | `usfds-web/src/components/modules/{project_management/ProjectManagementView.tsx,project_management/ProjectSettingsView.tsx,data_management/DatasetHubView.tsx,rule/RuleCatalogView.tsx,feature_management/FeatureCatalogTab.tsx,feature_management/FeatureSetsTab.tsx,model/ModelHubView.tsx}` | M4 | Replace delete buttons with Lưu trữ / Khôi phục, badge & filter toggle |
| modify | `usfds-web/src/hooks/useActorContext.test.tsx` | M4 | Policy permission assertions |
| modify | `usfds-web/src/components/modules/{project_management/ProjectManagementView.test.tsx,data_management/DatasetHubView.test.tsx,rule/RuleCatalogView.test.tsx,feature_management/FeatureManagement.test.tsx,model/ModelHubView.test.tsx}` | M4 | Archive/unarchive & filter toggle tests |
| modify | `docs/arch/{02-data-and-lifecycle-flows.md,03-system-invariants.md,04-data-model-erd.md}` + `docs/arch/modules/*.md` | M5 | Sync state machines, `INV-011`, ERD columns, API docs (requires user approval) |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | Yes: phải triển khai sau khi `runtime_pipeline_bugfixes` hoàn tất (trùng `data_management/service.py`, `training_service.py`, `rule_router.py`, `dataset_router.py`, `handlers.py`, `types/dataset.ts`). |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (không chạm `DocsDashboardPage.tsx`, `docs_dashboard/**`). |
| C2 | Hot-spot files touched | `enums.py`, `seed_rbac.py`, `providers/*.py`, `feature-policy.ts`, `usfds-infra/database/tables/*`. |
| C3 | Schema change | Yes: 1 Alembic revision mới nối sau `f56bffce222f` thêm `status`, `archived_at`, `archived_from_status` và migrate RBAC permissions. |
| C4 | Public contract change | Yes: xóa 5 route `DELETE` lineage, thêm 14 route `POST .../archive` & `.../unarchive`, thêm query `include_archived`, đổi 4 mã RBAC `*:delete` → `*:archive` + thêm `model:archive`. |
| C5 | Shared UI shell change | Yes: `usfds-web/src/lib/feature-policy.ts`. |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Cả 14 route mới đều qua `get_actor_context`, kiểm tra `project_id` trước khi trả dữ liệu (`INV-002`), áp dụng `GrantScope.OWN` cho `data_scientist` và `PROJECT` cho `project_admin` (`INV-003`). |
| File I/O / Sandbox / Remote Creds (`INV-004`) | No | Archive không đụng tới S3 path hay sandbox thực thi. |
| Principles (`P-01..P-04`) | Yes | `TrainingOrchestrationService` nhận `project_repo` & `detection_job_repo` qua port interface (`P-04`). |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | 1 Alembic head duy nhất, SQL chuẩn PostgreSQL + `schema_drift == []` (`INV-006`), không thêm import pandas (`INV-016`). |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Cập nhật `INV-011` từ xóa cứng sang archive-only bảo toàn lineage & zero-orphan S3 artifacts; chặn `409` khi đang chạy workload hoặc `ACTIVE`/`APPROVED`. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | Yes | Artifact `C2`/`C3` không bị xóa mất; mọi tài nguyên `ARCHIVED` bị từ chối khi khởi tạo Mapping/FE/Training/Detection mới. |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật đồng bộ `docs/arch/02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `04-data-model-erd.md`, và `docs/arch/modules/*.md` cùng PR (sau khi được user duyệt). |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_archive_unarchive_2state_resources_preserves_artifacts_and_blocks_active_workloads` (`usfds-core/tests/test_archive_lifecycle.py`) | `Project`, `Dataset`, `FeatureSet`, `Model` ở trạng thái `ACTIVE` có file trên storage hoặc có job/version `APPROVED` | Gọi `archive_*` rồi `unarchive_*` | Chặn `409` khi có workload/version `APPROVED`; khi hợp lệ chuyển `ARCHIVED` + set `archived_at`, giữ nguyên file storage; `/unarchive` trả về `ACTIVE` | ISS-065 |
| M1 | `test_archive_unarchive_multistate_resources_restores_exact_previous_status` (`usfds-core/tests/test_archive_lifecycle.py`) | `Rule` (`DRAFT`/`INACTIVE`), `Feature` (`DRAFT`/`ACTIVE`), `ModelVersion` (`DRAFT`/`CANDIDATE`/`DEPRECATED`) | Gọi `archive_*` rồi `unarchive_*` (và thử archive `ACTIVE` Rule / `APPROVED` ModelVersion) | Archive `ACTIVE` Rule / `APPROVED` ModelVersion bị chặn `409`; entity hợp lệ lưu `archived_from_status` và `/unarchive` khôi phục đúng trạng thái gốc | ISS-065 |
| M1 | `test_archived_project_and_dataset_block_mutations_mapping_fe_and_training` (`usfds-core/tests/test_archive_lifecycle.py`) | `Project` hoặc `Dataset`/`ModelVersion` đã `ARCHIVED` | Gọi `map_schema`, `execute_feature_engineering`, `start_training`, `activate_model_version`, `run_detection` | Đều bị từ chối (`409`/`400`), đồng thời giữ nguyên status hiện hữu của entity con khi archive project | ISS-065 |
| M1 | `test_reset_project_schema_stays_locked_when_archived_dataset_or_rule_exists` (`usfds-core/tests/test_archive_lifecycle.py`) | Project có `raw_schema` đã lock và chỉ còn dataset/rule `ARCHIVED` | Gọi `reset_project_schema` | Từ chối reset (`409`) để bảo vệ schema khi unarchive | ISS-065 / BR-PM-03 |
| M2 | `test_alembic_archive_columns_upgrade_downgrade_and_pg_sql` (`usfds-infra/tests/test_migrations.py`) | Schema ở `f56bffce222f` | Chạy `upgrade head`, kiểm tra `schema_drift == []`, `downgrade -1` | Single head, không drift, render PG SQL hợp lệ | ISS-065 / INV-006 |
| M2 | `test_seed_rbac_migrates_delete_permissions_to_archive_and_grants_model_archive` (`usfds-infra/tests/test_auth_repositories.py`) | DB đã seed quyền `*:delete` cũ và có custom role gắn `dataset:delete` | Chạy `seed_rbac` | 4 mã `*:delete` bị xóa, custom role được chuyển sang `dataset:archive`, có đủ `*:archive` + `model:archive` cho `system_admin`/`project_admin`/`data_scientist` | ISS-065 / INV-003 |
| M2 | `test_repo_list_queries_hide_archived_by_default_and_support_include_archived` (`usfds-infra/tests/test_archive_repositories.py`) | DB có cả bản ghi `ACTIVE` và `ARCHIVED` trên 7 bảng | Gọi repo list mặc định và với `include_archived=True` (hoặc `status=ARCHIVED`) | Mặc định chỉ trả bản ghi chưa lưu trữ (đúng cursor pagination); `include_archived=True` trả đủ cả hai | ISS-065 |
| M3 | `test_legacy_lineage_delete_routes_removed_and_non_lineage_deletes_kept` (`usfds-server/tests/test_archive_lifecycle_api.py`) | FastAPI app đã khởi tạo | Gọi `DELETE` lên 5 route lineage và 3 route `members`/`system-metadata` | 5 route lineage trả `404`/`405`; 3 route phi-lineage giữ nguyên hành vi cũ | ISS-065 |
| M3 | `test_archive_and_unarchive_endpoints_enforce_rbac_project_and_own_scope` (`usfds-server/tests/test_archive_lifecycle_api.py`) | Actor `project_admin`, `data_scientist` (chủ sở hữu & không phải chủ sở hữu), `fraud_analyst` | Gọi `POST .../archive` và `.../unarchive` trên cả 7 resource | `project_admin` thành công mọi resource trong project; `data_scientist` chỉ thành công trên resource của mình (403 với resource người khác & project); `fraud_analyst` nhận `403` | ISS-065 / INV-001..003 |
| M3 | `test_list_endpoints_default_hide_archived_and_respect_include_archived_param` (`usfds-server/tests/test_archive_lifecycle_api.py`) | Project có bản ghi `ACTIVE` và `ARCHIVED` trên 7 resource | Gọi 7 `GET` list endpoint với mặc định và `?include_archived=true` | Mặc định ẩn `ARCHIVED`; `?include_archived=true` hiển thị đầy đủ | ISS-065 |
| M4 | `test_feature_policy_uses_archive_permissions` (`usfds-web/src/hooks/useActorContext.test.tsx`) | ActorContext với quyền `*:archive` và `model:archive` | Kiểm tra `feature-policy.ts` | Khớp hoàn toàn danh mục quyền backend, không còn tham chiếu `*:delete` cũ | ISS-065 / INV-014 |
| M4 | `test_project_dataset_rule_feature_model_archive_unarchive_and_filter_toggle` (5 module test files) | Mock MSW có item `ACTIVE` và `ARCHIVED` | Bấm Lưu trữ (xác nhận modal), bật filter "Hiển thị đã lưu trữ", bấm Khôi phục | Gọi đúng `POST .../archive` & `.../unarchive`, cập nhật badge và danh sách theo toggle | ISS-065 / INV-014 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Core enums, entities, repo ports & lifecycle services** (`usfds-core`):
  - [x] [tests] Viết trước các test M1 trong `test_archive_lifecycle.py`; xác nhận fail
  - [x] [core] Thêm `DatasetStatus`, `FeatureSetStatus`, `ModelStatus` và các trường `status`/`archived_at`/`archived_from_status` trên entities & repo ports
  - [x] [core] Thay `delete_*` bằng `archive_*` / `unarchive_*` kèm guard `409` trên cả 7 resource và `ProjectStatus.ARCHIVED` write guard
  - [x] [verify] `./scripts/test.sh core`
- [x] **M2 — ORM tables, Alembic migration, repos & RBAC seed** (`usfds-infra`):
  - [x] [tests] Viết/cập nhật test migration, RBAC seed và repo `include_archived`
  - [x] [infra] Cập nhật ORM tables, repos, `seed_rbac.py` và tạo 1 Alembic revision sau `f56bffce222f`
  - [x] [verify] `./scripts/test.sh infra`
- [x] **M3 — FastAPI routers, providers & worker wiring** (`usfds-server`, `usfds-worker`):
  - [x] [tests] Viết `test_archive_lifecycle_api.py` và cập nhật các test API đang gọi `DELETE` cũ
  - [x] [server] Xóa 5 route `DELETE` lineage, thêm 14 endpoint `archive`/`unarchive` và `include_archived`, cập nhật providers & `usfds-worker/src/usfds_worker/handlers.py`
  - [x] [verify] `./scripts/test.sh server worker`
- [x] **M4 — Frontend policy, API, hooks & 5 modules UX** (`usfds-web`):
  - [x] [tests] Cập nhật `useActorContext.test.tsx` và 5 module test files
  - [x] [web] Cập nhật `feature-policy.ts`, types, API clients, hooks và UI (Lưu trữ / Khôi phục / toggle "Hiển thị đã lưu trữ")
  - [x] [verify] `./scripts/test.sh web`
- [x] **M5 — Architecture doc sync & full verification** (`docs` + all packages):
  - [x] [docs] Cập nhật `docs/arch/02-data-and-lifecycle-flows.md`, `03-system-invariants.md`, `04-data-model-erd.md` và `docs/arch/modules/*.md` (sau khi được user đồng ý)
  - [x] [verify] `./scripts/test.sh` (kiểm tra cả `test_every_orm_table_is_documented_in_arch_erd` và `test_layering_guard.mjs`)

Checkpoint log (the agent appends one line per finished milestone):
- 26-11-29 M1: `core: 245 passed, 15 skipped` (added `ResourceConflictError` in `domain/exceptions.py` for unified HTTP 409 mapping; `Project` entity lives in `domain/entities/system.py`).
- 26-11-29 M2: `infra: 62 passed` (Alembic single head `b536d6069bc6` after `f56bffce222f`, `migrate check` exit 0, RBAC `*:delete -> *:archive` + `model:archive` migrated).
- 26-11-29 M3: `server: 77 passed`, `worker: 14 passed` (removed 5 lineage DELETE routes, added 14 POST archive/unarchive routes + include_archived; hardened PATCH /projects status transition to require project:archive).
- 26-11-29 M4: `web: 36 files / 119 passed` + 3 pretest guards (`test_layering_guard.mjs`), `oxlint` 0 errors, `tsc -b && vite build` green (removed unused `vi` import in `RuleCatalogView.test.tsx`).
- 26-11-29 M5: Synced `docs/arch/{02-data-and-lifecycle-flows,03-system-invariants,04-data-model-erd}.md` and `docs/arch/modules/{auth-and-access,data-and-features,training-and-models,detection-and-rules}.md` with `[26-11-29]`; hardened queue `ResourceConflictError` propagation (`INV-008`), `project_id` anti-404-oracle enforcement on archive/unarchive routes (`INV-002`), Feature/FeatureSet unarchive dependency checks & built-in model active-job checks (`INV-011`), and `FeatureSetsTab` error banner/archived-picker UX (`INV-014`); full `./scripts/test.sh` PASS across all 6 packages (`core: 247 passed/15 skipped`, `infra: 63 passed`, `server: 78 passed`, `worker: 14 passed`, `cli: 5 passed`, `web: 36 files / 120 passed`).

## 7. Review hotspots (filled in after implementation)
- **Alembic migration & RBAC migration (`INV-006`, `INV-003`):** `usfds-infra/src/usfds_infra/database/migrations/versions/b536d6069bc6_archive_only_lifecycle.py` and `usfds-infra/src/usfds_infra/database/seed_rbac.py:216-245` (migrates legacy `*:delete` role grants including custom roles to `*:archive` before deleting old codes).
- **Archive/Unarchive 409 guards & `archived_from_status` restore (`INV-011`):**
  - `usfds-core/src/usfds_core/services/project_management/project_service.py` (`archive_project`, `unarchive_project`, `reset_project_schema` lock check with archived records).
  - `usfds-core/src/usfds_core/services/data_management/service.py` (`archive_dataset`, `unarchive_dataset`, `_require_writable_project`, `_require_active_dataset`).
  - `usfds-core/src/usfds_core/services/rule_engine/manager.py` (`archive_rule`, `unarchive_rule`), `feature_service.py` (`archive_feature`/`unarchive_feature`, `archive_feature_set`/`unarchive_feature_set`), `training_service.py` (`archive_model`/`unarchive_model`, `archive_model_version`/`unarchive_model_version`), `inference_service.py`.
- **API route security & RBAC enforcement (`INV-001..003`):** `usfds-server/src/usfds_server/routers/{project,dataset,rule,feature,training}_router.py` (5 lineage `DELETE` removed, 14 `POST .../archive` & `.../unarchive` added, `PATCH /projects` and `PATCH /rules/{id}/status` require `*:archive`).
- **Frontend policy & archive UX (`INV-014`):** `usfds-web/src/lib/feature-policy.ts`, `usfds-web/src/components/common/ArchiveConfirmModal.tsx`, 5 hooks & 5 module views/tests.
- **Adversarial review verdict (`usfds-review`):** **PASS** (0 `BLOCKER`s, 0 open `RISK`s — all surfaced issues resolved and regression-tested):
  1. **Resolved (`INV-008` / `INV-011`):** `usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py` (`raise_from_failed_reason`) now recognizes `ResourceConflictError:`, `DatasetInUseError:`, and `RuleInUseError:` prefixes from worker failures so queue-mode endpoints return HTTP `409` instead of `500`.
  2. **Resolved (`INV-002`):** `project_id` is now required on dataset, rule, and model-version `/archive` & `/unarchive` routes (and passed from `datasetApi.ts`/`ruleApi.ts` via `useDatasetList.ts`/`useRuleCatalog.ts`); omitting `project_id` on `/models/{id}/{archive,unarchive}` pre-authorizes `model_builtin:manage` before DB lookup (zero existence oracle).
  3. **Resolved (`INV-011`):** `feature_service.py` (`unarchive_feature`, `unarchive_feature_set`) now rejects (`409`) restoring a dependent `Feature` or `FeatureSet` while any referenced dependency/member `Feature` is still `ARCHIVED`.
  4. **Resolved (`INV-011`):** `training_service.py` (`archive_model`) now checks active `DetectionJob`s across all project IDs of a model's versions, covering global built-in models (`model.project_id is None`).
  5. **Resolved (`INV-014`):** `FeatureSetsTab.tsx` now renders its `role="alert"` error banner outside the create form (so archive/unarchive errors are always visible) and excludes `ARCHIVED` features from the new-set feature picker.

## 8. Open questions
- Đã được user phê duyệt sửa `docs/arch/` (với comment `[26-11-29]`). Không còn câu hỏi mở.

## 9. Manual E2E verification (post-merge)
- [ ] Trên Postgres + S3 + Web UI: thử archive và unarchive lần lượt cả 7 resource (`Project`, `Dataset`, `Rule`, `Feature`, `FeatureSet`, `Model`, `ModelVersion`), xác nhận file S3 vẫn nguyên vẹn.
- [ ] Kiểm tra nút gạt "Hiển thị đã lưu trữ" và phân trang cursor trên danh sách có trộn `ACTIVE`/`ARCHIVED`.
- [ ] Kiểm tra quyền `project_admin` vs `data_scientist` (`OWN`) vs `fraud_analyst` (`403`) trên các hành động Lưu trữ / Khôi phục.
- [ ] Archive một `Project` và xác nhận UI/API chặn tạo mapping, feature engineering, training và detection mới dưới project đó, sau đó unarchive và xác nhận hoạt động lại bình thường.
