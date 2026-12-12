# Module 1 — Auth, RBAC, Project Isolation & Storage Access
<!-- [26-11-27] Created. [26-11-28] Renamed; English rewrite. [26-11-29] Project lifecycle & RBAC archive permissions (ISS-065). [26-12-03] Fixed /api/v1/ path, removed resolved ISS-052 open gap, deduplicated archive rules to 02 §4 & INV-011. [26-12-10] Custom role CRUD, read-only built-in roles, last active system_admin guard, and project member-candidates lookup (ISS-073). -->

## 1. Responsibility & boundary
- **Does:**
  - Authenticates users (`required`: JWT bearer + rotating refresh sessions; `local_auto`: bootstrap admin on desktop).
  - Authorizes with **3-scope RBAC (`OWN < PROJECT < SYSTEM`)**, isolates data by `project_id`, prevents privilege escalation, protects the last active `system_admin` and the last `project_admin`.
  - Manages custom roles (`is_system=False`) with full CRUD (`POST`/`PATCH`/`PUT permissions`/`DELETE` blocked `409` while assigned) while keeping built-in roles (`is_system=True`) read-only (`403`), and exposes `GET /api/v1/projects/{project_id}/member-candidates` (`project_member:manage`, max 20 `ACTIVE` non-members) so project managers can attach existing users without holding `user:read`. <!-- [26-12-10] -->
  - Manages `Project` lifecycle (create, archive/unarchive, lock/reset `ProjectRawSchema`).
  - Signs and authorizes `presigned-upload` / `presigned-download` for `IFileStorage`.
- **Does not:** handle dataset, model, rule, or case content. Supplies `ActorContext`, `BaseQueryFilter`, and authorization helpers to other routers and services.

## 2. Data ownership

| Resource | Owned tables / storage | Access from other modules |
|---|---|---|
| Auth & sessions | `users`, `user_sessions` | Only via `AuthService` / `IUserRepository`. `users.user_id` is referenced with `ON DELETE RESTRICT`. |
| RBAC | `roles`, `permissions`, `role_permissions`, `system_user_roles`, `project_members` | Loaded via `IUserRepository.load_actor_context(user_id)`, checked via `AuthzService`. |
| Projects | `projects` (incl. JSON `raw_schema`) | Others only read `raw_schema` via `IProjectRepository` / `ProjectSchemaValidator`; only `DatasetIngestionService` (lock) and `ProjectService` (reset/unlock) write it. |
| Upload staging | `uploads/{purpose}/{project_id\|global}/{uuid}/{filename}` | Client PUTs via presigned URL; domain services read and copy to the target prefix. |

## 3. Shared contracts

- **`ActorContext`** (`usfds_core/domain/entities/auth.py`): immutable (after `sanitize_actor_context`), carries `user_id`, `status`, `is_system_admin`, `system_permissions`, `projects[project_id].permissions`. Every non-public router receives it from `get_actor_context`.
- **Standard authorization pattern on project routers (`INV-002`, `INV-003`):**
  1. List `GET`: `resolve_project_list_owner(actor, perm, project_id)` → `actor.user_id` for `OWN`, `None` for `PROJECT` / `SYSTEM`, else `403`.
  2. Detail `GET /{id}`: `project_id` required; call `require_project_scope` **before** querying (anti-404-oracle); `404` if the record belongs to another project; then `require_project_permission(..., owner_id=record.user_id)`.
  3. Mutations (`POST`, `PATCH`, `POST .../{archive,unarchive}`, non-lineage `DELETE`): active project membership (`can_create`) or `owner_id=record.user_id` (`can_mutate`). Lineage archive permissions: `{project,dataset,rule,feature,model}:archive`.
- **Storage download authorization** (`storage_router.py`): rejects path traversal (`..`, leading `/`), allows only registered prefixes (`uploads/`, `exports/`, `datasets/`), and checks `project_id` + `OWN` ownership.

## 4. State machine & critical flow

```mermaid
flowchart LR
    REQ["HTTP request"] --> AUTH["get_current_user\n(JWT in required /\nbootstrap in local_auto)"]
    AUTH -->|"ACTIVE"| CTX["get_actor_context\n(sanitize_actor_context)"]
    CTX -->|"system route"| SYS["require_system_permission"]
    CTX -->|"project route"| SCOPE["require_project_scope\n(before DB query)"]
    SCOPE -->|"OWN"| OWN["filter / assert\nrecord.user_id == actor.user_id"]
    SCOPE -->|"PROJECT / SYSTEM"| ALL["allowed within project"]
```

- **`UserStatus`:** `ACTIVE ↔ DISABLED` (`DISABLED` or `reset_password` revokes all `user_sessions`).
- **`ProjectStatus`:** `ACTIVE ↔ ARCHIVED` via `POST /api/v1/projects/{id}/{archive,unarchive}` (`project:archive`); archive/child-status/blocking rules live in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines) and `INV-011`.

## 5. Known traps & code / spec map
- `SYSTEM_ONLY_PERMISSIONS` (e.g. `user:*`, `role:*`, `system_metadata:manage`, `model_builtin:manage`, `project:create`) are never attached to `RoleScope.PROJECT`. <!-- [26-12-10] -->
- **Code:** `usfds-core/src/usfds_core/services/{auth,project_management}/`, `usfds-server/src/usfds_server/routers/{auth,user,rbac,project,storage}_router.py`, `usfds-server/src/usfds_server/providers/auth.py`, `usfds-web/src/lib/{feature-policy,rbacCatalog}.ts`, `usfds-web/src/hooks/useAdminRbac.ts`. <!-- [26-12-10] -->
- **Spec:** [`project_management/suc-spec.md`](../../features/project_management/suc-spec.md), [`project_management/design.md`](../../features/project_management/design.md).
