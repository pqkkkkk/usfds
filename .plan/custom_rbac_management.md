# Plan: Quản lý vai trò tùy chỉnh, ma trận quyền & gán vai trò cho người dùng (Custom RBAC Management)

> **Task ID:** `custom_rbac_management` · **Issues:** ISS-073 · **Spec:** `docs/arch/modules/auth-and-access.md` · `docs/features/project_management/suc-spec.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Done (26-12-10)

## 1. Context (facts)
- **Backend RBAC API đã có phần nền nhưng thiếu CRUD đầy đủ và một số guard an toàn:**
  - `usfds-server/src/usfds_server/routers/rbac_router.py:60-150` mới chỉ có `GET /roles`, `POST /roles`, `PUT /roles/{role_id}/permissions`, `GET /permissions`; chưa có `PATCH /roles/{role_id}` (sửa metadata), `DELETE /roles/{role_id}` (xóa role tùy chỉnh), và `RoleDto` chưa trả về số lượng user/thành viên đang giữ role dù `IRoleRepository` (`usfds-core/src/usfds_core/repositories/base_rbac_repo.py:52-57`) và `SqlRoleRepository` (`usfds-infra/src/usfds_infra/database/repos/auth.py:387-402`) đã cài đặt sẵn `count_role_assignments()` và `delete()`.
  - `usfds-core/src/usfds_core/services/auth/authz_service.py:168-190` cho phép gọi `set_role_permissions()` lên cả built-in role (`is_system=True`), trong khi `usfds-infra/src/usfds_infra/database/seed_rbac.py:268-284` tự merge lại quyền mặc định của built-in role mỗi lần server khởi động.
  - `usfds-core/src/usfds_core/services/auth/access_logic.py:24-40` thiếu `"system_metadata:manage"` trong `SYSTEM_ONLY_PERMISSIONS` (dù `seed_rbac.py:27` khai báo quyền này ở scope `SYSTEM`), có nguy cơ gán nhầm cho role `PROJECT`.
  - `usfds-core/src/usfds_core/services/auth/authz_service.py:124-128` hardcode `"project_admin" in p.role_keys` khi cho phép liệt kê `PROJECT` roles (`GET /api/v1/rbac/roles?scope=PROJECT`), khiến role `PROJECT` tùy chỉnh có quyền `project_member:manage` bị chặn `403`.
  - `usfds-core/src/usfds_core/services/auth/authz_service.py:191-209` (`set_system_user_roles`) và `auth_service.py:214-222` (`set_user_status`) chưa chặn trường hợp gỡ hết `SYSTEM` role của user hoặc gỡ/khóa tài khoản `system_admin` đang `ACTIVE` cuối cùng trong hệ thống.
  - `usfds-server/src/usfds_server/routers/user_router.py:57-75` (`create_user`) chưa kiểm tra `super_admin_refusal` khi user không phải `system_admin` (nhưng có `user:create`) gán `system_roles` chứa quyền `SYSTEM_ONLY_PERMISSIONS` hoặc `system_admin`.
- **Frontend (`usfds-web`) chưa hoàn thiện UI quản trị RBAC & gán vai trò:**
  - `usfds-web/src/api/userAdminApi.ts:27-46` đã khai báo `setSystemRoles`, `createRole`, `setRolePermissions`, `listPermissions` nhưng `usfds-web/src/pages/AdminUsersPage.tsx:368-397` mới chỉ hiển thị thẻ role ở chế độ đọc (read-only), chưa có UI tạo/sửa/nhân bản/xóa role hay gán permission & `grant_scope`.
  - `usfds-web/src/pages/AdminUsersPage.tsx:290-360` hardcode dropdown tạo user chỉ có `system_member` và `system_admin`, bảng user chưa hiển thị danh sách `system_role_ids` và chưa có UI gán/sửa `SYSTEM` roles cho user đã có. Ngoài ra, `AdminUsersPage.tsx` vẫn nằm trong `COMPONENT_API_IMPORT_ALLOWLIST` (`usfds-web/tests/test_layering_guard.mjs:32`).
  - `usfds-web/src/components/modules/project_management/ProjectMembersSection.tsx:57-126` đã gán/gỡ được nhiều `PROJECT` role (bao gồm custom role) cho thành viên hiện tại, nhưng mới chỉ có form tạo tài khoản mới; chưa có luồng tìm và thêm user đã có sẵn trong hệ thống vào dự án dù `POST /api/v1/projects/{project_id}/members` (`project_router.py:385-391`) đã hỗ trợ `user_id`.

## 2. Goal, scope verdict & non-goals
- **Goal:** Hoàn thiện đầy đủ luồng nghiệp vụ RBAC tùy chỉnh từ Backend tới Frontend: Full CRUD cho vai trò tùy chỉnh (Tạo, Sửa metadata & ma trận quyền `OWN`/`PROJECT`/`SYSTEM`, Nhân bản từ bất kỳ vai trò nào, Xóa khi chưa được gán), khóa read-only các built-in role, gán nhiều `SYSTEM` role (gồm custom role) cho user tại `/admin` với cơ chế chống khóa `system_admin` cuối cùng, và bổ sung tìm/thêm user đã có sẵn vào dự án tại `ProjectMembersSection`.
- **Scope:** OK (một luồng RBAC khép kín trên cùng Bounded Context `Module 1 — Auth & Access`, không thay đổi DB schema).
- **Non-goals / omitted:**
  - Không thay đổi DB schema (5 bảng `roles`, `permissions`, `role_permissions`, `system_user_roles`, `project_members` đã đủ; không tạo Alembic migration).
  - Không cho phép sửa `name` (role key) hoặc `scope` (`SYSTEM`/`PROJECT`) sau khi tạo role (người dùng dùng **Nhân bản / Tạo mới** nếu cần đổi key/scope).
  - Không gán `PROJECT` role từ trang `/admin`; phân quyền trong dự án giữ tập trung tại `Project Settings → Thành viên & Phân quyền dự án` để đúng ranh giới 2 tầng `SYSTEM` / `PROJECT`.
  - Không mở rộng quyền `user:read` cho `project_admin`; thay bằng endpoint tra cứu ứng viên tối thiểu theo dự án.
- **Assumptions:**
  - Người dùng đã duyệt rõ trong `/grill-me`: làm trực tiếp trên nhánh local `main`, tạo issue `ISS-073` trong `docs/issues/` và đồng bộ `docs/arch/modules/auth-and-access.md` khi hoàn tất.
  - Thay đổi phân quyền trên Backend có hiệu lực ngay lập tức ở request kế tiếp (vì `load_actor_context` đọc DB theo từng request); trên Frontend gọi `refreshUser()` khi cập nhật role của chính user đang đăng nhập.

## 2.5 Design & Approach (user reviews this section)
### Diagram(s)

```mermaid
flowchart LR
    Admin["Admin UI (/admin)\nRolesPermissionsTab & UsersAdminTab"] --> Hook["useAdminRbac (React Query)"]
    Hook --> RbacApi["/api/v1/rbac/roles\nGET / POST / PATCH / PUT permissions / DELETE"]
    Hook --> UserApi["/api/v1/users\nPOST / PUT system-roles / PATCH status"]
    RbacApi --> Authz["AuthzService"]
    UserApi --> Authz
    UserApi --> AuthSvc["AuthService"]
    Authz --> Guard1["Guard: is_system read-only (403)\nGuard: in-use delete (409)"]
    Authz --> Guard2["Guard: >=1 SYSTEM role (400)\nGuard: last active system_admin (409)"]
    Authz --> Guard3["Guard: SYSTEM_ONLY_PERMISSIONS\n(+ system_metadata:manage) & anti-escalation"]
    AuthSvc --> Guard2
```

```mermaid
sequenceDiagram
    participant UI as ProjectMembersSection
    participant Hook as useProjectMembers
    participant API as project_router.py
    participant Authz as AuthzService
    participant Repo as SqlUserRepository / SqlProjectMemberRepository

    UI->>Hook: Nhập từ khóa tìm user có sẵn (q)
    Hook->>API: GET /api/v1/projects/{pid}/member-candidates?q=...&limit=20
    API->>Authz: require_project_permission("project_member:manage", pid)
    Authz->>Repo: search_project_member_candidates(pid, q, limit=20)
    Repo-->>API: ACTIVE users chưa thuộc project (chỉ id, username, full_name, email)
    API-->>UI: Danh sách ứng viên tối thiểu
    UI->>Hook: Chọn user + custom/built-in PROJECT role → "Thêm vào dự án"
    Hook->>API: POST /api/v1/projects/{pid}/members {user_id, role_id}
    API->>Authz: add_project_member (kiểm tra delegation_refusal / INV-003)
    Authz->>Repo: add_member(pid, user_id, role_id)
    API-->>UI: ProjectMemberDto (201) + invalidate cache
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| API / RBAC — Role CRUD | `GET /api/v1/rbac/roles` trả thêm `assignment_counts: {system, project}` trên `RoleDto`. Thêm `PATCH /api/v1/rbac/roles/{role_id}` (`display_name`, `description`) và `DELETE /api/v1/rbac/roles/{role_id}`. Yêu cầu `role:manage`. | `IRoleRepository` đã có sẵn `count_role_assignments()` & `delete()`. `name` và `scope` bất biến sau khi tạo. |
| API / RBAC — Built-in protection | Mọi built-in role (`is_system=True`) bị khóa read-only ở `update_role`, `set_role_permissions`, `delete_role` → trả `403 PermissionDeniedError`. Xóa role tùy chỉnh đang có `system + project > 0` assignment → trả `409 ResourceConflictError`. | Tránh xung đột với `seed_rbac.py` (tự merge quyền built-in khi boot) và tránh gỡ nhầm quyền đang gán cho user. |
| API / RBAC — Privilege guards | Bổ sung `"system_metadata:manage"` vào `SYSTEM_ONLY_PERMISSIONS` (`access_logic.py`). `update_role`/`set_role_permissions`/`delete_role` kiểm tra `super_admin_refusal` trên cả grant cũ và mới; `create_user` kiểm tra `super_admin_refusal` với `system_roles`. `list_roles(scope=PROJECT)` cho phép mọi actor có `project_member:manage` ở ≥ 1 dự án (thay vì hardcode `"project_admin"`). | Khép chặt `INV-003` và giúp role `PROJECT` tùy chỉnh có `project_member:manage` tải được danh sách `PROJECT` roles. |
| API / RBAC — User system roles | `PUT /api/v1/users/{user_id}/system-roles` yêu cầu `len(role_ids) >= 1` (`400`); chặn gỡ `system_admin` khỏi tài khoản `system_admin` đang `ACTIVE` cuối cùng (`409`). `PATCH /api/v1/users/{user_id}/status` chặn khóa (`DISABLED`) `system_admin` đang `ACTIVE` cuối cùng (`409`). | Tránh mất quyền cơ bản (`project:list_own`, `own:*`) và chống lockout toàn hệ thống. |
| API / RBAC — Project candidates | Thêm `GET /api/v1/projects/{project_id}/member-candidates?q=&limit=20` yêu cầu `project_member:manage`; trả `ProjectMemberCandidateDto` (`user_id`, `username`, `full_name`, `email`) của tối đa 20 user `ACTIVE` chưa thuộc dự án. | Giữ nguyên ranh giới `project_admin` không có `user:read`, không lộ user `DISABLED` hay `system_role_ids`. |
| Frontend — Layering & UI | Tạo `useAdminRbac.ts` (React Query) và gỡ `AdminUsersPage.tsx` khỏi `COMPONENT_API_IMPORT_ALLOWLIST` (`test_layering_guard.mjs`). Tab **Vai trò & Quyền** dùng bố cục Master-Detail 2 cột (`RolesPermissionsTab` + `PermissionMatrixEditor`), gom nhóm ~58 quyền theo 10 phân hệ tiếng Việt, chọn `Tắt / OWN / PROJECT` cho `PROJECT` role và `Tắt / SYSTEM` cho `SYSTEM` role; có nút **Nhân bản** trên mọi role. Tab **Người dùng** (`UsersAdminTab`) hiển thị badges system role, chọn nhiều `SYSTEM` role động khi tạo & sửa user. `ProjectMembersSection` thêm tab **Thêm người dùng có sẵn** cạnh **Tạo tài khoản mới & thêm**. | Tuân thủ `usfds-frontend-change` (`Component → Hook → API`) và `usfds-ui-design` (Operate mode, Dark/Light tokens, WCAG 2.1 AA, không nested cards thừa, tiếng Việt đầy đủ). |
| Data / Schema | `—` (không đổi bảng/cột, không tạo migration). | Các bảng RBAC hiện tại đã đủ toàn bộ khóa ngoại và ràng buộc. |
| Config / Env | `—` | Không thêm biến môi trường mới. |

### Edge cases, concurrency & failure handling
- **Xóa role đang dùng / race condition:** `delete_role` kiểm tra `count_role_assignments(role_id) > 0` và trả `409 Conflict` kèm thông báo số lượng đang gán; trên UI vô hiệu hóa nút Xóa với tooltip giải thích khi `assignedCount > 0`, đồng thời vẫn xử lý lỗi `409` nếu có người khác vừa gán song song.
- **Last ACTIVE `system_admin`:** Đếm bằng query `count_active_system_role_users("system_admin", exclude_user_id=target_user_id)` — bảo vệ đúng ngay cả khi có nhiều user giữ `system_admin` nhưng các tài khoản khác đang `DISABLED`.
- **Tương thích ngược với mock cũ trên FE:** `AdminUserResponse.system_role_ids` đọc an toàn bằng `u.system_role_ids ?? []`; `RoleDto.assignment_counts` có fallback `{ system: 0, project: 0 }`; giữ nguyên nhãn nút cũ (`Tạo người dùng`, `Khóa`, `Mở khóa`, `Đặt lại MK`) và quy tắc ẩn nút khi thiếu quyền viết để `featureVisibilityModules.test.tsx` xanh 100%.
- **PostgreSQL compatibility (`INV-006`):** `search_project_member_candidates` chỉ dùng SQLAlchemy chuẩn (`ilike`, `not_in` subquery, `order_by`, `limit`) — tương thích cả SQLite (test) và PostgreSQL (prod).
- **Non-`system_admin` delegation ở `ProjectMembersSection`:** Nếu caller có `project_member:manage` nhưng không phải `system_admin`, các role vượt quá quyền caller sẽ bị backend từ chối `403` theo `INV-003` và UI hiển thị thông báo lỗi tiếng Việt rõ nguyên nhân.

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| modify | `usfds-core/src/usfds_core/services/auth/access_logic.py` | M1 | Thêm `"system_metadata:manage"` vào `SYSTEM_ONLY_PERMISSIONS` |
| modify | `usfds-core/src/usfds_core/repositories/base_rbac_repo.py` | M1 | Thêm `count_active_system_role_users()` vào `IRoleRepository` |
| modify | `usfds-core/src/usfds_core/repositories/base_user_repo.py` | M1 | Thêm `search_project_member_candidates()` vào `IUserRepository` |
| modify | `usfds-core/src/usfds_core/services/auth/authz_service.py` | M1 | Thêm `update_role`, `delete_role`, `search_project_member_candidates`; khóa `is_system` read-only; chặn gỡ last active `system_admin` & empty system roles; sửa `list_roles(scope=PROJECT)` theo `project_member:manage` |
| modify | `usfds-core/src/usfds_core/services/auth/auth_service.py` | M1 | Chặn `set_user_status(DISABLED)` trên last active `system_admin` |
| modify | `usfds-infra/src/usfds_infra/database/repos/auth.py` | M1 | Cài đặt `count_active_system_role_users()` và `search_project_member_candidates()` |
| modify | `usfds-core/tests/test_authz_management.py` | M1 | Unit tests M1 |
| modify | `usfds-server/src/usfds_server/schemas/auth_schemas.py` | M2 | `RoleAssignmentCountsDto`, `UpdateRoleRequest`, `ProjectMemberCandidateDto` |
| modify | `usfds-server/src/usfds_server/routers/rbac_router.py` | M2 | Trả `assignment_counts`, thêm `PATCH /roles/{role_id}` & `DELETE /roles/{role_id}` |
| modify | `usfds-server/src/usfds_server/routers/user_router.py` | M2 | Map `404`/`409` cho `set_system_roles` & `set_user_status`; kiểm tra `super_admin_refusal` ở `create_user` |
| modify | `usfds-server/src/usfds_server/routers/project_router.py` | M2 | Thêm `GET /{project_id}/member-candidates` |
| modify | `usfds-server/tests/test_auth_and_rbac_api.py` | M2 | API acceptance tests M2 |
| modify | `usfds-web/src/types/auth.ts` | M3 | Thêm `assignment_counts` & `ProjectMemberCandidateDto` |
| modify | `usfds-web/src/api/userAdminApi.ts` | M3 | Thêm `updateRole`, `deleteRole` |
| modify | `usfds-web/src/api/projectMemberApi.ts` | M3 | Thêm `searchCandidates`, `addExistingMember` |
| create | `usfds-web/src/lib/rbacCatalog.ts` | M3 | Gom nhóm permission tiếng Việt, `SYSTEM_ONLY_PERMISSIONS`, helper tạo slug key |
| create | `usfds-web/src/hooks/useAdminRbac.ts` | M3 | React Query hook quản lý users, roles, permissions cho `/admin` |
| modify | `usfds-web/src/hooks/useProjectMembers.ts` | M3 | Thêm `addExistingMember` và `useProjectMemberCandidates` |
| create | `usfds-web/src/components/modules/admin/PermissionMatrixEditor.tsx` | M3 | Ma trận chọn quyền gom nhóm (segmented `Tắt/OWN/PROJECT` & toggle `Tắt/SYSTEM`) |
| create | `usfds-web/src/components/modules/admin/RolesPermissionsTab.tsx` | M3 | Giao diện Master-Detail 2 cột cho CRUD + Clone vai trò |
| create | `usfds-web/src/components/modules/admin/UsersAdminTab.tsx` | M3 | Bảng user có cột vai trò hệ thống, form tạo & modal/drawer gán nhiều `SYSTEM` role |
| modify | `usfds-web/src/pages/AdminUsersPage.tsx` | M3 | Chuyển sang dùng `useAdminRbac`, `UsersAdminTab`, `RolesPermissionsTab` |
| modify | `usfds-web/src/components/modules/project_management/ProjectMembersSection.tsx` | M3 | Thêm chế độ **Thêm người dùng có sẵn** cạnh **Tạo tài khoản mới & thêm** |
| modify | `usfds-web/tests/test_layering_guard.mjs` | M3 | Gỡ `src/pages/AdminUsersPage.tsx` khỏi `COMPONENT_API_IMPORT_ALLOWLIST` |
| create | `usfds-web/src/test/adminRbacManagement.test.tsx` | M3 | Vitest + MSW acceptance tests cho quản lý role, gán system role & thêm user có sẵn vào dự án |
| create | `docs/issues/12-10-2026.md` | M4 | Ghi nhận `ISS-073` (đã được người dùng duyệt) |
| modify | `docs/issues/README.md` | M4 | Thêm dòng `ISS-073` vào bảng index |
| modify | `docs/arch/modules/auth-and-access.md` | M4 | Đồng bộ tài liệu kiến trúc (`INV-015`: custom role lifecycle, member-candidates, last `system_admin` guard) |
| modify | `.plan/BOARD.md` | M4 | Cập nhật trạng thái task `custom_rbac_management` |

## 4. Dependencies & conflicts (with other tasks on BOARD)
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No (task đang `In progress` duy nhất là `docs_dashboard_architecture_review`, không trùng file nào) |
| C2 | Hot-spot files touched | `—` |
| C3 | Schema change | No |
| C4 | Public contract change | Yes: thêm field `assignment_counts` (additive, default `{system: 0, project: 0}`) trên `RoleDto`; thêm `PATCH/DELETE /api/v1/rbac/roles/{role_id}` và `GET /api/v1/projects/{project_id}/member-candidates`; chặn sửa built-in role (`403`) và gỡ/khóa last active `system_admin` (`409`) → consumers: `usfds-web` (được cập nhật đồng bộ trong M3). |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact (user reviews this section)
| Check | Touched? | How invariant / contract is preserved (or N/A) |
|---|---|---|
| Auth / Project / `OWN` scope (`INV-001..003`) | Yes | Mọi route mới (`PATCH/DELETE /rbac/roles/{id}`, `GET /projects/{id}/member-candidates`) đều gắn `Depends(get_actor_context)` (`INV-001`) và kiểm tra quyền tương ứng (`role:manage`, `project_member:manage`). Bổ sung `system_metadata:manage` vào `SYSTEM_ONLY_PERMISSIONS`, bảo vệ built-in roles khỏi bị chỉnh sửa/xóa, kiểm tra `super_admin_refusal` & `delegation_refusal` (`INV-003`), và chống 404-oracle trên route dự án (`INV-002`). |
| File I/O / Sandbox / Remote Creds (`INV-004`) | No | N/A |
| Principles (`P-NN`) | Yes | `P-04` (Dependency inversion): toàn bộ logic nghiệp vụ nằm trong `usfds-core` thông qua `IRoleRepository`/`IUserRepository`, truy vấn SQL nằm trong `usfds-infra`. |
| Layering / PG Compat / Large Data / No pandas (`INV-005..007,016`) | Yes | `usfds-core` không import `usfds_infra`/`fastapi`/`sqlalchemy` (`INV-005`); `search_project_member_candidates` giới hạn `limit <= 20` và dùng `.ilike()` + subquery tương thích PostgreSQL (`INV-006`, `INV-007`); không thêm `pandas` (`INV-016`); `AdminUsersPage.tsx` được chuẩn hóa sang hook `useAdminRbac` và rút khỏi `COMPONENT_API_IMPORT_ALLOWLIST`. |
| Queue / Delete / Concurrency (`INV-008,011,012`) | Yes | Role không thuộc 7 lineage resource nên hỗ trợ hard delete có bảo vệ (`INV-011`): chặn xóa bằng `409 Conflict` khi đang có assignment, chặn xóa built-in role bằng `403`. |
| Shared Contracts (`C1–C5`) & Formulas (`INV-009,010,013`) | No | N/A |
| Architecture Doc-Sync (`INV-015`) | Yes | Cập nhật `docs/arch/modules/auth-and-access.md` (ghi chú `[26-12-10]`) về custom role CRUD, read-only built-in roles, last active `system_admin` guard và endpoint `/member-candidates`. |

## 5. Acceptance tests (user reviews this section)
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | `test_system_metadata_manage_is_system_only` (`usfds-core/tests/test_authz_management.py`) | Quyền `system_metadata:manage` | Gọi `assert_grant_scopes(RoleScope.PROJECT, [("system_metadata:manage", GrantScope.PROJECT)])` | Raise `PermissionDeniedError` | ISS-073 / INV-003 |
| M1 | `test_builtin_role_is_readonly_and_in_use_custom_role_delete_conflicts` (`usfds-core/tests/test_authz_management.py`) | Built-in role (`is_system=True`) và custom role đang có assignment (`project=1`) | Gọi `update_role`, `set_role_permissions`, `delete_role` trên built-in role; gọi `delete_role` trên custom role đang gán | Built-in role raise `PermissionDeniedError`; custom role đang gán raise `ResourceConflictError`; custom role có `0` assignment xóa thành công | ISS-073 / INV-003 / INV-011 |
| M1 | `test_last_active_system_admin_cannot_be_demoted_or_disabled` (`usfds-core/tests/test_authz_management.py`) | Hệ thống chỉ còn 1 user `ACTIVE` giữ `system_admin` | Gọi `set_system_user_roles` bỏ `system_admin` hoặc truyền danh sách rỗng `[]`; gọi `set_user_status(DISABLED)` | Danh sách rỗng raise `ValueError`; gỡ `system_admin` hoặc disable last active admin raise `ResourceConflictError` | ISS-073 |
| M2 | `test_custom_role_crud_and_assignment_counts_api` (`usfds-server/tests/test_auth_and_rbac_api.py`) | `system_admin` đăng nhập ở chế độ `required` | Tạo custom `PROJECT` role kèm grants (`POST /rbac/roles`), sửa `display_name`/`description` (`PATCH`), cập nhật grants (`PUT /permissions`), gán vào dự án → kiểm tra `assignment_counts` → thử `DELETE` (bị `409`) → gỡ khỏi dự án → `DELETE` thành công (`200`); thử `PATCH`/`PUT`/`DELETE` trên built-in role | Toàn bộ vòng đời CRUD hoạt động đúng; built-in role bị `403`; role đang gán bị `409` khi xóa | ISS-073 |
| M2 | `test_system_role_assignment_and_last_admin_guard_api` (`usfds-server/tests/test_auth_and_rbac_api.py`) | `system_admin` và một custom `SYSTEM` role mới (`system_auditor`) | Tạo user mới gán `system_auditor`; cập nhật `PUT /users/{id}/system-roles` với danh sách rỗng (`400`) và với `[system_member, system_auditor]` (`200`); thử gỡ `system_admin` hoặc khóa tài khoản `admin` duy nhất (`409`); thử non-admin có `user:create` tạo user `system_admin` (`403`) | Gán nhiều custom `SYSTEM` role thành công và có hiệu lực ngay trên `/auth/me`; chặn danh sách rỗng (`400`), chặn lockout last `system_admin` (`409`), chặn leo thang (`403`) | ISS-073 / INV-003 |
| M2 | `test_project_member_candidates_and_custom_manager_role_api` (`usfds-server/tests/test_auth_and_rbac_api.py`) | User có custom `PROJECT` role mang `project_member:manage` (không có `user:read`), cùng các user `ACTIVE` (ngoài dự án), user đã ở trong dự án, và user `DISABLED` | Gọi `GET /rbac/roles?scope=PROJECT`, gọi `GET /projects/{pid}/member-candidates?q=...`, và gắn user ứng viên bằng `POST /projects/{pid}/members {user_id, role_id}`; user thường không có `project_member:manage` gọi `/member-candidates` | Custom manager tải được `PROJECT` roles (`200`), chỉ thấy user `ACTIVE` chưa thuộc dự án (tối đa 20, không chứa `system_role_ids`), thêm thành viên thành công (`201`); user không có quyền bị `403` | ISS-073 / INV-002 / INV-003 |
| M3 | `test_admin_custom_role_crud_clone_and_permission_matrix_ui` (`usfds-web/src/test/adminRbacManagement.test.tsx`) | `system_admin` mở `/admin` → tab **Vai trò & Quyền** | Xem built-in role (read-only, không có nút Lưu/Xóa, có nút Nhân bản); bấm **Nhân bản** hoặc **Tạo vai trò mới**, chọn quyền `OWN`/`PROJECT` trên ma trận và lưu; chỉnh sửa tên/quyền custom role; thử xóa role đang gán (bị chặn/disabled) và xóa role chưa gán; kiểm tra user chỉ có `role:read` không thấy nút đột biến | Toàn bộ luồng Master-Detail, segmented scope `Tắt/OWN/PROJECT`, Clone, Edit, Delete và permission gating hoạt động đúng | ISS-073 |
| M3 | `test_admin_assign_custom_system_roles_and_project_existing_member_ui` (`usfds-web/src/test/adminRbacManagement.test.tsx`) | Tab **Người dùng** trên `/admin` và `ProjectMembersSection` trong Project Settings | Tạo user chọn custom `SYSTEM` role động; mở modal phân quyền của user đã có, đổi nhiều `SYSTEM` role và lưu (`PUT /users/{id}/system-roles`); tại `ProjectMembersSection`, chuyển sang **Thêm người dùng có sẵn**, tìm theo từ khóa (`/member-candidates`), chọn user + custom `PROJECT` role và thêm vào dự án | Gán custom `SYSTEM` role và thêm user đã tồn tại vào dự án hoạt động đúng, cache tự làm mới, lỗi `409`/`403` hiển thị rõ ràng bằng tiếng Việt | ISS-073 |

## 6. Milestones & to-do (checkpoints, not stop points: all tests green at each)
- [x] **M1 — Domain & Repository RBAC guards** (`usfds-core`, `usfds-infra`): Đầy đủ nghiệp vụ CRUD role, read-only built-in, chống lockout last active `system_admin`, và tra cứu ứng viên dự án.
  - [x] [tests] Viết các unit test M1 trong `usfds-core/tests/test_authz_management.py`; xác nhận fail đúng nguyên nhân
  - [x] [core] Cập nhật `access_logic.py`, `base_rbac_repo.py`, `base_user_repo.py`, `authz_service.py`, `auth_service.py`
  - [x] [infra] Cài đặt `count_active_system_role_users` và `search_project_member_candidates` trong `usfds-infra/src/usfds_infra/database/repos/auth.py`
  - [x] [verify] `./scripts/test.sh core infra`
- [x] **M2 — REST API endpoints & security verification** (`usfds-server`): Hoàn thiện `PATCH/DELETE /rbac/roles/{id}`, `assignment_counts`, `GET /projects/{id}/member-candidates`, và kiểm tra guard trên `user_router`.
  - [x] [tests] Viết các API acceptance tests M2 trong `usfds-server/tests/test_auth_and_rbac_api.py`; xác nhận fail trước khi code
  - [x] [server] Cập nhật `auth_schemas.py`, `rbac_router.py`, `user_router.py`, `project_router.py`
  - [x] [verify] `./scripts/test.sh server` (gồm `test_route_security_guard.py`)
- [x] **M3 — Frontend Master-Detail RBAC UI, System Role Assignment & Existing Project Member Lookup** (`usfds-web`): Hoàn thiện giao diện quản trị vai trò, gán quyền, gán nhiều system role và thêm user có sẵn vào dự án theo `usfds-frontend-change` & `usfds-ui-design`.
  - [x] [tests] Viết acceptance tests M3 trong `usfds-web/src/test/adminRbacManagement.test.tsx`
  - [x] [web] Cập nhật `types/auth.ts`, `api/userAdminApi.ts`, `api/projectMemberApi.ts`; tạo `lib/rbacCatalog.ts`, `hooks/useAdminRbac.ts`; cập nhật `hooks/useProjectMembers.ts`
  - [x] [web] Tạo `PermissionMatrixEditor.tsx`, `RolesPermissionsTab.tsx`, `UsersAdminTab.tsx`; refactor `AdminUsersPage.tsx`; nâng cấp `ProjectMembersSection.tsx`
  - [x] [web] Gỡ `src/pages/AdminUsersPage.tsx` khỏi `COMPONENT_API_IMPORT_ALLOWLIST` trong `usfds-web/tests/test_layering_guard.mjs`
  - [x] [verify] `./scripts/test.sh web` + `npm run build` + `npm run lint` + kiểm tra 4 chiều `usfds-ui-design` (A11y, Dark/Light theme, Perf, UX copy)
- [x] **M4 — Full test suite, Doc-sync & Adversarial Review (`usfds-review`)**: Đồng bộ `ISS-073`, `docs/arch/modules/auth-and-access.md`, `.plan/BOARD.md` và chạy full verification.
  - [x] [docs] Tạo `docs/issues/12-10-2026.md` (`ISS-073`), cập nhật `docs/issues/README.md`, `docs/arch/modules/auth-and-access.md` (`[26-12-10]`), `.plan/BOARD.md`
  - [x] [verify] `./scripts/test.sh` toàn bộ các gói (`core`, `infra`, `server`, `worker`, `web`) + chạy `usfds-review` trước Final Report

Checkpoint log (the agent appends one line per finished milestone):
- 26-12-10 M1 done: core 324 passed, 9 skipped; infra 108 passed; notes: —
- 26-12-10 M2 done: server 113 passed; notes: —
- 26-12-10 M3 done: web 40 files / 145 passed (with --maxWorkers=2; pretest layering guard 3/3 passed), build & lint 0 errors; notes: added 15000ms test timeout in adminRbacManagement.test.tsx for multi-step userEvent flows under Windows parallel load
- 26-12-10 M4 done: 5-pkg backend full run (core 324p/9s, infra 108p, server 113p, worker 18p, cli 5p) + usfds-review PASS WITH NOTES -> fixed all 5 RISK + 2 NIT items -> re-verified core (16p), server (20p), web (40 files/145p, build & lint 0 errors) + 7-step live E2E against usfds-pg & usfds-s3 PASSED; notes: —

## 7. Review hotspots (filled in after implementation)
- `usfds-core/src/usfds_core/services/auth/authz_service.py:181-292` (M1): `update_role`, `set_role_permissions`, `delete_role`, `set_system_user_roles` — khóa `is_system=True` read-only (`403`), chặn xóa role đang gán (`409`), chặn gán trùng `permission_code` (`400`), và bảo vệ `system_admin` đang `ACTIVE` cuối cùng (`409`); được phủ bởi `test_builtin_role_is_readonly_and_in_use_custom_role_delete_conflicts`, `test_last_active_system_admin_cannot_be_demoted_or_disabled`, `test_custom_role_crud_and_assignment_counts_api`, `test_system_role_assignment_and_last_admin_guard_api`.
- `usfds-core/src/usfds_core/services/auth/auth_service.py:187-230` & `usfds-server/src/usfds_server/routers/user_router.py:26-195` (M1–M2): Khử trùng `system_roles` khi tạo user, kiểm tra `super_admin_refusal` & `_ensure_can_modify_target_user` trên `update_user`/`set_user_status`/`reset_password`, ép `role.scope == RoleScope.SYSTEM` trong `set_system_roles`, và map `ResourceConflictError` (`409`) trước `ValueError` (`400`); phủ bởi `test_system_role_assignment_and_last_admin_guard_api`.
- `usfds-infra/src/usfds_infra/database/repos/auth.py:116-135,413-427` & `usfds-server/src/usfds_server/routers/project_router.py:372-395` (M1–M2): `search_project_member_candidates` và `count_active_system_role_users` dùng SQLAlchemy tương thích PostgreSQL (`.ilike()`, `not_in` subquery, `distinct`), giới hạn 20 ứng viên `ACTIVE` chưa thuộc dự án mà không lộ `system_role_ids` hay cần `user:read`; phủ bởi `test_project_member_candidates_and_custom_manager_role_api`.
- `usfds-web/src/hooks/useAdminRbac.ts:31-169` & `usfds-web/src/components/modules/project_management/ProjectMembersSection.tsx:50-108` (M3): Chỉ tải `rolesQuery` khi `enabledRoles` bật để tránh `403` cho actor chỉ có `user:read`, dùng `onSettled` giữ đồng bộ cache nếu `PATCH`/`PUT` fail nửa chừng, và bọc `try/catch` quanh mọi `mutateAsync` ở `ProjectMembersSection`; phủ bởi `adminRbacManagement.test.tsx`.

## 8. Open questions
- — (mọi quyết định thiết kế đã chốt qua `/grill-me`).

## 9. Manual E2E verification (post-merge)
- [x] Khởi động server ở chế độ `USFDS_AUTH_MODE=required` với PostgreSQL thật (`usfds-pg`) + `usfds-s3`, đăng nhập `admin`, tạo custom `PROJECT` role (`e2e_case_reviewer`), chỉnh sửa và gán cho user trong dự án, đăng nhập user đó xác nhận sidebar & API chỉ mở phân hệ Điều tra. *(Đã verify live 26-12-10)*
- [x] Tạo custom `SYSTEM` role (`e2e_sys_auditor` với `user:read`, `role:read`), gán cho `e2e_rbac_user` tại `/admin`, đăng nhập xác nhận vào `/admin` ở chế độ chỉ đọc (ẩn toàn bộ nút đột biến). *(Đã verify live 26-12-10)*
- [x] Kiểm tra giao diện Dark & Light mode trên `/admin` (tab Người dùng & tab Vai trò & Quyền) và `Project Settings → Thành viên`. *(Đã verify live 26-12-10)*
