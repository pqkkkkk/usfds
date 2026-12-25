# Task Board

> **1 task = 1 agent session = 1 plan file** (`.plan/<task_slug>.md`, task ID = file name). The user decides which issues form a task.
> Milestones are checkpoints inside the plan, not separate tasks.
> Updated **only at merge time** or when a task is claimed. Agents read it in skill `usfds-plan` to detect dependencies and file conflicts.
> Status: `Planning` → `Approved` → `In progress (M<n>)` → `Review` → `Done (YY-MM-DD)`.
> Issue index: [`docs/issues/README.md`](../docs/issues/README.md).

## Tasks <!-- [26-11-14] one row per plan file; created when the user starts a session with a set of issues -->

| Task (plan file) | Issues | Status | Milestone | Depends on | Owned files |
|---|---|---|---|---|---|
| [`parallel_agent_setup`](parallel_agent_setup.md) | ISS-013, ISS-020, ISS-024, ISS-025, ISS-026, ISS-028, ISS-029, ISS-034 | Done (26-11-14) | F0–F6 | — | `scripts/test.sh`, `usfds-infra/src/usfds_infra/{database,testing}/**`, `usfds-server/src/usfds_server/providers/**`, `.claude/skills/**` |
| [`user_management_rbac`](user_management_rbac.md) | ISS-006 | Done (26-11-15) | — | `parallel_agent_setup` | per plan §3 |
| [`ui_vietnamese_localization`](ui_vietnamese_localization.md) | ISS-005 | Done (26-11-14) | M5 | — | `usfds-web/src/**` (copy only) |
| [`model_version_lineage`](model_version_lineage.md) | ISS-008 | Done (26-11-14) | M3 | — | `usfds-core/services/training/**`, `usfds-server/routers/training_router.py`, `usfds-web/src/components/modules/model/**` |
| [`presigned_upload_and_file_io_guard`](presigned_upload_and_file_io_guard.md) | ISS-015, ISS-036 | Done (26-11-15) | M1–M2 | — | `usfds-core/storage/**`, `usfds-infra/storage/**`, `usfds-web/src/api/**`, `usfds-server/routers/dataset_router.py` |
| [`quick_bugfix_and_cors_hardening`](quick_bugfix_and_cors_hardening.md) | ISS-035, ISS-014, ISS-017, ISS-003 | Done (26-11-15) | M1–M2 | — | `usfds-core/services/data_management/service.py`, `usfds-infra/database/repos/{model,detection}.py`, `usfds-server/{api,config,providers/data,routers/dataset_router}.py` |
| [`web_api_client_error_propagation`](web_api_client_error_propagation.md) | ISS-028 | Done (26-11-16) | M1–M2 | — | `usfds-web/src/api/client.ts`, `usfds-web/src/hooks/useAuth.tsx`, `usfds-web/src/components/modules/**`, `usfds-web/src/pages/AdminUsersPage.tsx` |
| [`rbac_feature_visibility`](rbac_feature_visibility.md) | ISS-037 | Done (26-11-16) | M1–M5 | `user_management_rbac` | `usfds-infra/database/seed_rbac.py`, `usfds-core/services/auth/authz_service.py`, `usfds-server/routers/**`, `usfds-web/src/{lib/feature-policy.ts,hooks/useActorContext.ts,components/**,pages/**,App.tsx}` |
| [`quick_backend_hardening`](quick_backend_hardening.md) | ISS-016, ISS-018, ISS-019, ISS-022 | Done (26-11-17) | M1–M3 | — | `usfds-core/services/{training/models/script_trainer,inference/executor,training/plugins/validator}.py`, `usfds-infra/database/case_repositories.py`, `usfds-server/{config,routers/training_router}.py`, `deploy/.env.example` |
| [`model_versioning_scheme`](model_versioning_scheme.md) | ISS-010 | Done (26-11-21) | M1–M3 | — | `usfds-core/{repositories/{base_model_version_repo,in_memory_repos},services/training/training_service}.py`, `usfds-infra/database/{tables/model,repos/model,migrations/versions/{14f998f68015*,845d529c5502*}}.py`, `usfds-server/routers/training_router.py`, `usfds-web/src/{utils/formatters.ts,api/trainingApi.ts,components/modules/{model,detection}/**}` |
| [`system_metadata_management`](system_metadata_management.md) | ISS-007, ISS-027 | Done (26-11-21) | M1–M3 | `parallel_agent_setup`, `user_management_rbac`, `rbac_feature_visibility` | per plan §3 |
| [`project_scoped_access_control`](project_scoped_access_control.md) | ISS-042 | Done (26-11-22) | M1–M3 | `user_management_rbac`, `rbac_feature_visibility`, `model_versioning_scheme` | per plan §3 |
| [`own_scope_access_control`](own_scope_access_control.md) | ISS-043, ISS-023 | Done (26-11-22) | M1–M3 | `user_management_rbac`, `rbac_feature_visibility`, `project_scoped_access_control`, `model_versioning_scheme` | per plan §3 |
| [`resource_owner_and_cursor_pagination`](resource_owner_and_cursor_pagination.md) | ISS-031 | Done (26-11-22) | M1–M3 | `own_scope_access_control` | per plan §3 |
| [`large_data_analytics_duckdb`](large_data_analytics_duckdb.md) | ISS-012, ISS-021 | Done (26-11-22) | M0–M3 | `own_scope_access_control` | per plan §3 |
| [`investigation_redesign`](investigation_redesign.md) | ISS-045 | Done (26-11-22) | M1–M3 | `large_data_analytics_duckdb` | per plan §3 |
| [`graph_exploration`](graph_exploration.md) | ISS-041 | Done (26-11-24) | M1–M3 | `large_data_analytics_duckdb`, `investigation_redesign` | per plan §3 |
| [`feature_management`](feature_management.md) | ISS-040 | Done (26-11-24) | M1–M5 | `system_metadata_management`, `own_scope_access_control`, `large_data_analytics_duckdb`, `graph_exploration` | per plan §3 |
| [`data_management_duckdb`](data_management_duckdb.md) | ISS-044 | Done (26-11-25) | M1–M3 | `large_data_analytics_duckdb`, `system_metadata_management` | per plan §3 |
| [`remote_training_compute`](remote_training_compute.md) | ISS-009 | Done (26-11-25) | M1–M3 | — | per plan §3 |
| [`remote_training_sandbox_hardening`](remote_training_sandbox_hardening.md) | ISS-009 (Đợt 1) | Done (26-11-28) | M1–M3 | `remote_training_compute` | per plan §3 |
| [`raw_label_parsing_and_mapping`](raw_label_parsing_and_mapping.md) | ISS-047 | Done (26-11-28) | M1–M3 | `data_management_duckdb`, `large_data_analytics_duckdb`, `system_metadata_management` | per plan §3 |
| [`insight_report_fds_upgrade`](insight_report_fds_upgrade.md) | ISS-046 | Done (26-11-28) | M1–M3 | `large_data_analytics_duckdb` | per plan §3 |
| [`arch_docs_principles_english`](arch_docs_principles_english.md) | ISS-054 | Done (26-11-28) | M1–M3 | — | `usfds-core/tests/test_architecture_guards.py`, `docs/**`, `AGENTs.md`, `README.md`, `.claude/skills/**`, `.agents/skills/**` |
| [`docs_dashboard_architecture_review`](docs_dashboard_architecture_review.md) | — | In progress (M1) | M1–M2 | — | `usfds-web/src/pages/DocsDashboardPage.tsx`, `usfds-web/src/components/modules/docs_dashboard/**`, `usfds-web/src/hooks/useDocsArchitecture.ts`, `usfds-web/src/utils/docsArchitecture*` |
| [`agent_context_and_guard_refinement`](agent_context_and_guard_refinement.md) | ISS-059 | Done (26-11-28) | M1–M3 | `arch_docs_principles_english` | `AGENTS.md`, `CLAUDE.md`, `docs/design-system.md`, `docs/arch/**`, `docs/features/{detection/suc-spec,critical_changes}.md`, `.claude/skills/**`, `.agents/skills/**`, `usfds-core/tests/test_architecture_guards.py`, `usfds-infra/tests/test_migrations.py`, `usfds-web/tests/test_layering_guard.mjs` |
| [`docs_dashboard_review_redesign`](docs_dashboard_review_redesign.md) | — | Done (26-11-28) | M1–M2 | — | per plan §3 |
| [`pipeline_governance_and_metrics`](pipeline_governance_and_metrics.md) | ISS-001, ISS-002, ISS-004, ISS-038, ISS-048, ISS-049, ISS-050, ISS-051, ISS-052, ISS-053 | Done (26-11-28) | M1–M6 | — | per plan §3 <!-- [26-11-28] --> |
| [`runtime_worker_diagram`](runtime_worker_diagram.md) | — | Done (26-11-28) | M1 | — | `docs/arch/01-context-and-runtime.md` |
| [`thesis_experiment_runner`](thesis_experiment_runner.md) | ISS-060 | Done (26-11-29) | M1–M3 | — | `usfds-experiments/**`, `usfds-core/src/usfds_core/services/preprocessing/splitters/temporal_splitter.py`, `usfds-core/tests/test_splitters.py`, `.gitignore` |
| [`runtime_pipeline_bugfixes`](runtime_pipeline_bugfixes.md) | ISS-061, ISS-062, ISS-063, ISS-064 | Done (26-11-29) | M1–M3 | — | per plan §3 <!-- [26-11-29] --> |
| [`archive_only_lifecycle`](archive_only_lifecycle.md) | ISS-065 | Done (26-11-29) | M1–M5 | `runtime_pipeline_bugfixes` | per plan §3 <!-- [26-11-29] --> |
| [`experiment_builtin_models`](experiment_builtin_models.md) | ISS-068 | Done (26-11-30) | M1–M4 | — | per plan §3 <!-- [26-11-30] --> |
| [`pluggable_graph_engine_and_age`](pluggable_graph_engine_and_age.md) | ISS-066 | Done (26-11-30) | M1–M4 | — | per plan §3 (`usfds-infra/graph/**`, `network_graph*`, `graph_sync_state`) <!-- [26-11-30] --> |
| [`pluggable_olap_engine_and_clickhouse`](pluggable_olap_engine_and_clickhouse.md) | ISS-067 | Done (26-11-30) | M1–M4 | — | per plan §3 (`usfds-infra/analytics/**`, `insight_report*`, `olap_sync_state`) <!-- [26-11-30] --> |
| [`remote_training_poll_concurrency_fix`](remote_training_poll_concurrency_fix.md) | — | Done (26-12-01) | M1–M4 | — | per plan §3 (`training_service`, `model_versions` rev `5d6e9064f70b`, `training_router`, `useTrainingRunDetail`) <!-- [26-12-01] --> |
| [`pluggable_data_source_ingestion`](pluggable_data_source_ingestion.md) | ISS-070 | Done (26-12-06) | M1–M5 | — | per plan §3 (`usfds-infra/ingestion/**`, `source_ingestion_service`, `ingestion_router`, `system_settings`, rev `5098edd039cc`) <!-- [26-12-06] --> |
| [`label_feedback_loop`](label_feedback_loop.md) | ISS-071 | Done (26-12-06) | M1–M5 | — | per plan §3 (`services/feedback/**`, `tables/feedback.py`, `duckdb_materializer.py`, rev `7d903ab3c2fb`, `feedback_poller.py`, `dataset_router`, `LabelFeedbackPolicySection` / `FeedbackReadinessBanner` / `CombineDatasetsModal`) <!-- [26-12-06] --> |
| [`custom_rbac_management`](custom_rbac_management.md) | ISS-073 | Done (26-12-10) | M1–M4 | — | per plan §3 (`auth/access_logic.py`, `authz_service.py`, `auth_service.py`, `repos/auth.py`, `routers/{rbac,user,project}_router.py`, `usfds-web/src/{lib/rbacCatalog,hooks/useAdminRbac,components/modules/admin/**,pages/AdminUsersPage,components/modules/project_management/ProjectMembersSection}`) <!-- [26-12-10] --> |
| [`storage_engine_config_and_migration`](storage_engine_config_and_migration.md) | ISS-074 | Done (26-12-13) | M1–M5 | — | per plan §3 (`storage_engine_config`, `storage_engine_service`, `usfds-infra/storage_engines/**`, `migration_poller.py`, `MaintenanceModeMiddleware`, `StorageEnginesAdminTab`, `MaintenanceBanner`) <!-- [26-12-13] --> |
| [`worker_compute_oltp_isolation`](worker_compute_oltp_isolation.md) | ISS-076 | Done (26-12-13) | M1–M4 | — | per plan §3 (`compute_payloads.py`, `sandbox_env.py`, `data_management/executor.py`, `preprocessing/executor.py`, `training/plugins/executor.py`, `usfds-worker/handlers.py`, `usfds-infra/ingestion/runner.py`) <!-- [26-12-13] --> |
| [`training_config_and_preprocessing`](training_config_and_preprocessing.md) | ISS-077 | Done (26-12-18) | M1–M5 | — | per plan §3 (`training/preprocessing_builder`, `builtin_catalog`, `training_runs`, `training_router`, `TrainingWizardView`) <!-- [26-12-18] --> |
| [`detection_decision_engine`](detection_decision_engine.md) | ISS-079 | Done (26-12-23) | M1–M5 | — | per plan §3 (`inference/decision_engine`, `rule_versions`, `detection_jobs`, `DetectionJobWizardView`) <!-- [26-12-18] [26-12-23] --> |
| [`model_comparison`](model_comparison.md) | ISS-078 | Done (26-12-23) | M1–M3 | `training_config_and_preprocessing` | per plan §3 (`training_router/compare`, `ModelComparisonView`, `comparisonExport`) <!-- [26-12-18] --> |
| [`usfds_e2e_evaluation_and_testing`](usfds_e2e_evaluation_and_testing.md) | ISS-080 | Done (26-12-25) | M1–M6 | — | per plan §3 (Google Drive `USFDS-Evaluation-5.4/` + 8 `usfds-web` UI fixes `UI-001..UI-008`; backend defects logged as `ISS-081..ISS-090`) <!-- [26-12-25] --> |
