# Changelog

Completed work, newest first. Updated at merge time (see `AGENTS.md` §0.1). Issue IDs refer to `docs/issues/README.md`.

## 2026-11-29 — ISS-060: Thesis Experiment Runner (`usfds-experiments`)
Plan: `.plan/thesis_experiment_runner.md` · Board: `.plan/BOARD.md`

- Core (`usfds-core/.../splitters/temporal_splitter.py`, `usfds-core/tests/test_splitters.py`): added `TemporalDataSplitter.split_train_val_test()` (chronological 70/15/15, stable mergesort, fail-fast ratio validation) and made `split_train_test()` sort stable for parity.
- Experiments (`usfds-experiments/**`, `.gitignore`): new package with a config-driven CLI (`--exp`, `--env local|colab`), canonical schema + cached 3-way split, `ModelAdapter` registry for XGBoost / RandomForest / FFNN / CNN / LSTM / GNN-Temporal / GNN-Bipartite (leakage and row-order defects of `ccfd-models` fixed; adapters skip when required roles such as `user_id` are missing), `MetricEvaluator` reused unchanged, atomic `--resume`.
- Colab: `--env colab` from Local provisions a VM through `google-colab-cli`, mounts Drive by default, reads datasets from the default Drive dataset folder, mirrors results to the default Drive results folder and restores them on resume (folder IDs configurable via `colab.yaml` / `CCFD_DRIVE_DATA_DIR` / `CCFD_DRIVE_SYNC_DIR`).
- Verified: `usfds-experiments` (`15 passed`), `core` (`PASS`); independent review passed with notes (GNN full-batch OOM risk on `ieee-cis`, `to_pandas()` RAM duplication in split cache, repeated curves in `metrics.json`); Drive folder-ID resolution via xattr and real Colab E2E (plan §9) not yet verified.

## 2026-11-28 — Runtime Worker Diagram
Plan: `.plan/runtime_worker_diagram.md` · Board: `.plan/BOARD.md`

- Docs: clarified the BullMQ queue, dedicated and remote worker grouping, and remote status polling in the client–server runtime diagram.
- Verified: Mermaid syntax parsed successfully; runtime interactions checked against implementation.

## 2026-11-28 — Docs Dashboard Review Redesign
Plan: `.plan/docs_dashboard_review_redesign.md` · Board: `.plan/BOARD.md`

- Web: redesigned the internal dashboard and plan review; linked declared architecture references and evidence-based suggestions to source documents and diagrams, preserving editing and draft protection.
- Recovery: made long scope verdicts compact, distinguished Mermaid library load failures from rendering errors, and added document load retry.
- Verified: `web` (`pretest 3 passed`, `34 files / 105 passed`, build and lint successful with warnings); independent review passed.

## 2026-11-28 — ISS-059: Agent Context Refinement, Design System As-Built Sync & Tier-1 Guards
Plan: `.plan/agent_context_and_guard_refinement.md` · Board: `.plan/BOARD.md`

- Entrypoints & Docs (`AGENTS.md`, `CLAUDE.md`, `docs/features/{detection/suc-spec,critical_changes}.md`, `docs/arch/{README,03-system-invariants,modules/training-and-models,modules/detection-and-rules}.md`, `.plan/{training_evaluation_metrics,automl_training_integration,remote_compute_multi_workload}.md`, `.claude/skills/**`, `.agents/skills/**`): normalized git index filename `AGENTs.md` → `AGENTS.md`, added `CLAUDE.md` (`@AGENTS.md`), converted `detection/suc-spec.md` to a thin index and routed `docs/arch/` directly to the 3 split Detection specs, marked legacy `Planned` plans (`ISS-038`, `ISS-039`) as `NEEDS-REPLAN`, and cleaned broken relative links.
- Design System (`docs/design-system.md`): added §2.4 as-built Tailwind `--tw-*` RGB tokens (`bg-dark-*`, `text-slate-*`, per-palette adaptive shades), Light Mode `text-white` restriction vs `text-slate-100`, `useTheme().chartTokens`, real Type Scale utilities, and `RAW → MAPPED → FEATURE_ENGINEERED` stepper without emoji.
- Tier-1 Guards (`usfds-core/tests/test_architecture_guards.py`, `usfds-infra/tests/test_migrations.py`, `usfds-web/tests/test_layering_guard.mjs`): enforced 1:1 `.claude/skills` == `.agents/skills` parity, 1:1 `Base.metadata.tables` == `04-data-model-erd.md` parity (`INV-015`), and shrink-only `INV-014` FE `src/api/*` import allowlist across `src/components/` and `src/pages/` (19 legacy files; excluding `docs_dashboard`).
- Verified: `core` (`217 passed, 15 skipped`), `infra` (`56 passed`), `web` (`pretest 3 passed`, `28 files / 62 passed`, `npm run build && npm run lint` 0 errors); `docs/issues/11-28-2026.md` (`ISS-059` resolved).

## 2026-11-28 — ISS-054: Architecture Docs Dedupe, English Rewrite, Principles P-01..P-04 & INV-016
Plan: `.plan/arch_docs_principles_english.md` · Board: `.plan/BOARD.md`

- Docs (`docs/arch/**`, `AGENTs.md`, `README.md`, `docs/design-system.md`): rewritten in English; single routing table in `docs/arch/README.md`; removed `file.py:NNN` line refs and bug copies (now `ISS-NNN` only); removed `usfds-cli` / `usfds-agent` and "multi-tenant" framing (single organization, `Project` = workspace isolation boundary); added architecture principles `P-01..P-04` and invariant `INV-016` (no pandas) to `03-system-invariants.md`; added relations-level ERD `04-data-model-erd.md` (27 tables); renamed `modules/auth-and-tenancy.md` → `auth-and-access.md`; moved `high-level-design.md` → `docs/research/`.
- Guards (`usfds-core/tests/test_architecture_guards.py`): `test_pandas_imports_limited_to_allowlist`, `test_pandas_allowlist_has_no_stale_entries` (incl. DataFrame producers `.df()` / `.fetchdf()` / `.to_pandas()`), `test_core_engine_imports_limited_to_allowlist` (P-04; `executor.py` exempt); frozen shrink-only allowlists (39 pandas files, 8 core engine files).
- Skills (`.claude/skills/**`, mirrored to `.agents/skills/**`): references to `P-NN` / `INV-NNN`, removed stale `implementation-level-design.md` link.
- Issues: added `docs/issues/11-28-2026.md` (ISS-054 resolved; ISS-055..058 open: pandas removal, compute isolation, DI gaps, system-metadata configurability).
- Verified: `core` (`216 passed, 15 skipped`); 0 broken relative links; 16/16 Mermaid diagrams parse; `docs/arch` contains no `file.py:NNN` refs or Vietnamese text.

## 2026-11-28 — ISS-046: Insight & Report FDS Upgrade (DuckDB OLAP Metrics, Dual-Threshold Simulator & 4-Tab UI)
Plan: `.plan/insight_report_fds_upgrade.md` · Board: `.plan/BOARD.md`

- Core (`services/insight_report/{engine,service,report_builder}.py`): fixed Customer Insult Rate (`FP/(TN+FP)`), REJECT vs REVIEW friction separation, monotonic 4-stage funnel, daily `tx_timestamp` trends, 24h `confirmed_fraud_rate` vs `flagged_rate`, and true user `total_tx_count`; added Missed Fraud / VDR / bps with `VERIFIED_ONLY` `ground_truth_coverage` null guards, Case SLA / MTTR / Backlog Aging / Analyst stats (`CRITICAL <= 4h`, `HIGH <= 24h`, `MEDIUM <= 72h`), Rule `false_alert_rate` / `unique_catch` / `is_small_sample` (`n < 30`) / FP & FN samples, `equal_width` & `equal_count` Calibration + Brier + ECE + KS, Top-K Lift/Gain, PSI Score Drift, Dual-Threshold Simulator (`hybrid` & `model_only`), Model Comparison, 6-dimension Segment Hit-Rate, Watchlist impact, and structured HTML/print export without `<pre>`.
- Server, Worker & Web (`providers/insight.py`, `usfds_worker/handlers.py`, `usfds-web/src/{types/insightReport.ts,components/modules/reports/{MetricInfoTooltip,ExecutiveOverviewTab,EffectivenessTab,TypologiesPatternsTab,ComplianceReportCenterTab}.tsx}`): injected `model_version_repo` & `model_repo` in sync API & analytics worker, replaced hardcoded `"XGBoost"` labels, added Vietnamese `MetricInfoTooltip` and upgraded all 4 report tabs; verified `core` (`197 passed, 15 skipped`), `server` (`60 passed`), `worker` (`10 passed`), `web` (`28 files / 61 passed`, `npm run build && npm run lint` 0 errors).

## 2026-11-28 — ISS-047: Explicit Raw Label Value Mapping to Binary (0/1) & CSV Raw String Preservation
Plan: `.plan/raw_label_parsing_and_mapping.md` · Board: `.plan/BOARD.md`

- Core (`domain/schemas/{label_normalization,preprocessing_config,dataset_profiling}.py`, `services/data_management/{duckdb_io,profiling,mapping,validation}.py`, `services/{warehouse/project_warehouse,inference/inference_service,rule_engine/executor}.py`): added `validate_label_value_mapping`, `build_label_parse_sql`, and `apply_label_mapping` with fail-fast `invalid_cnt > 0` rejection and strict canonical binary (`0`/`1`/`BOOLEAN`) when `label_value_mapping=None`; collected `distinct_values` (`1 <= unique_count <= 20`) during profiling, excluded `BOOLEAN` from CSV `auto_type_candidates` in `register_file_view` so raw strings like `"No"`/`"Yes"` are preserved verbatim, added single-class warnings, and propagated `label_value_mapping` into `ProjectWarehouse` and `RuleExecutor`.
- Web & Tests (`usfds-web/src/{utils/labelMapping.ts,types/dataset.ts,components/modules/data_management/SchemaMappingWorkspace.tsx}`, `usfds-core/tests/*`, `usfds-server/tests/test_dataset_api.py`): added FE default suggestion tokens and compact inline `label` row value-to-binary mapping UI; verified `core` (`208 passed, 15 skipped`), `server` (`63 passed`), `worker` (`10 passed`), `web` (`28 files / 62 passed`, `npm run build && npm run lint` 0 errors).

## 2026-11-28 — ISS-009 (Đợt 1): Remote Training Sandbox Hardening & Runtime Profile Isolation
Plan: `.plan/remote_training_sandbox_hardening.md` · Board: `.plan/BOARD.md`

- Core (`__init__.py`, `services/__init__.py`, `domain/schemas/training_payload.py`, `services/{project_management/schema_validator,training/{compute_policy,executor,training_service,remote_entrypoint,models/trainer_factory,dispatchers/routing_dispatcher}}.py`): removed eager wildcard `import *` (without `__getattr__`) and resolved latent circular import in `schema_validator.py`; added `runtime_profile` resolution (`tabular-sklearn`, `tabular-gbdt`, `tabular-lightgbm`, `tabular-onnx`, `dl-pytorch-gpu`, `dl-pyg-gpu`), `python -m usfds_core.services.training.remote_entrypoint` (`__USFDS_RESULT_JSON__:`), `model_bundle.zip`-only upload for `SCRIPT` plugins, and `timeout_seconds` propagation.
- Infra & Server (`usfds_infra/compute/{modal_images,modal_provider}.py`, removed `modal_app.py`, `usfds_server/{config,providers/training,routers/training_router}.py`, `deploy/.env.example`): migrated from manual `modal deploy` to zero-deploy `App.lookup` + `modal.Sandbox.create` with pinned `scikit-learn>=1.4.0,<1.6.0` profile images, loopback S3 URL guard, `MODAL_TOKEN_ID`/`MODAL_TOKEN_SECRET` env placeholders, and 3-phase DB-session-free `GET /runs/{run_id}` polling; verified `core`, `infra` (`55 passed`), `server`, `worker`.

## 2026-11-25 — ISS-009: Remote Training Compute (Multi-Provider, Modal, In-Server Poller & Auto Selection)
Plan: `.plan/remote_training_compute.md` · Board: `.plan/BOARD.md`

- Core (`domain/{entities/model,schemas/{training_config,training_payload}}.py`, `storage/presigned_storage.py`, `repositories/base_training_run_repo.py`, `services/training/{providers/*,compute_policy,dispatchers/routing_dispatcher,training_service,__init__}.py`): added `external_job_id` & `compute_metadata` on `TrainingRun`, `RemoteTrainingJobSpec` / `RemoteJobStatus` / `ComputeTargetInfo` / `ComputeRecommendation`, `PresignedUrlStorage(IFileStorage)` (`urllib.request`, zero S3 credentials), `IRemoteComputeProvider` + `RemoteProviderRegistry`, `ComputeSelectionPolicy` (`auto` GPU for DL/graph, CPU for large tabular `>= 100,000` rows, local fallback when unavailable), `RoutingTrainingDispatcher`, and idempotent `apply_remote_status` / `sync_remote_run`.
- Infra & Server (`database/{tables/model,repos/model}.py`, Alembic `f56bffce222f_add_training_run_compute_tracking.py`, `compute/{__init__,modal_app,modal_provider}.py`, `services/remote_poller.py`, `api.py`, `config.py`, `providers/training.py`, `schemas/training_api_schemas.py`, `routers/training_router.py`, `deploy/.env.example`): added Modal serverless app (`usfds_core` image, CPU/GPU functions) & `ModalTrainingProvider` (lazy SDK import), in-server `RemoteTrainingPoller` in FastAPI `lifespan` (eliminates `usfds-worker` dependency for remote runs, with 3-phase DB pool hygiene), `GET /api/v1/training/compute-targets` with project RBAC, and on-demand `sync_remote_run` on `GET /runs/{run_id}`.
- Web, Docs & Tests (`usfds-web/src/{types/model.ts,api/trainingApi.ts,hooks/{useComputeTargets.ts,index.ts},components/modules/model/{TrainingWizardView,TrainingRunDetailView}.tsx}`, `docs/features/detection/training/suc-spec.md`): added `useComputeTargets` hook, Step 3 compute selector & recommendation banner, compute metadata display on run detail, and synced `SUC-08`; verified `core` (`190 passed, 15 skipped`), `infra` (`54 passed`), `server` (`59 passed`), `worker` (`10 passed`), `web` (`TrainingWizardView.test.tsx` `2 passed`, `npm run build && npm run lint` 0 errors).

## 2026-11-25 — ISS-044: Data Management Pipeline on Bounded DuckDB & Streaming Export
Plan: `.plan/data_management_duckdb.md` · Board: `.plan/BOARD.md`

- Core (`services/data_management/{duckdb_io,ingestion,profiling,mapping,validation,export,service}.py`, `services/project_management/schema_validator.py`): added shared bounded DuckDB I/O (`create_utc_bounded_duckdb_connection`, `register_file_view`, `copy_query_to_file`, chunked `sha256_file`, type mapping); migrated `DatasetIngestionService.import_dataset`, `ProjectSchemaValidator` (`extract_raw_schema_from_duckdb`, `validate_duckdb_view`), `DataProfilingService` (`analyze_duckdb`, `analyze_file`), `DataMappingService.map_dataset`, and `DataQualityValidationService` (`validate_duckdb`, `validate_file`) to bounded DuckDB (`threads=2`, `memory_limit="512MB"`, UTC timezone) without full-frame pandas loads while keeping backward-compatible DataFrame methods; added `DatasetExportService.export_artifact_bundle_to_file` & `DataManagementService.export_dataset_to_file` (disk ZIP + DuckDB Parquet→CSV). Legacy `VelocityFeatureEngineer` kept out of scope (`CompiledFeaturePipeline` already runs Velocity on DuckDB).
- Server & Tests (`routers/dataset_router.py`, `usfds-core/tests/test_data_management_duckdb.py`, `usfds-server/tests/test_dataset_api.py`): updated `POST /api/v1/datasets/{dataset_id}/artifacts/{artifact_id}/export` to build ZIP on temp disk and stream via `FileResponse` (with `BackgroundTask` cleanup) or `storage.upload_file` when `presigned=true`; verified `usfds-core` (`191 passed, 9 skipped`), `usfds-infra` (`52 passed`), `usfds-server` (`57 passed`), `usfds-worker` (`10 passed`).

## 2026-11-24 — ISS-040: Dynamic 2-Tier Feature Management, Feature Sets & Cross-Module Integration
Plan: `.plan/feature_management.md` · Board: `.plan/BOARD.md`

- Core (`domain/{entities/{enums,feature},schemas/{feature_schemas,system_metadata,preprocessing_config,inference_payload,rule_schemas}}.py`, `repositories/{base_feature_repo,in_memory_repos}.py`, `services/features/**`, `services/{data_management,preprocessing,project_management,rule_engine,inference}/**`): implemented dynamic 2-tier feature store (52 built-in features & 5 domain sets, zero hardcoded `OPERATOR_REGISTRY`): Tier 1 (`VELOCITY`, `EXPRESSION`, `TARGET_RATE`) compiled via `DAGResolver` + bounded DuckDB (`512MB`, `2` threads) + train-only Laplace `TargetRateEncoder`; Tier 2 (`PYTHON_CODE`) stored in DB `source_code`, AST-validated (`code_validator.py`), and executed in isolated subprocess (`BatchedFeatureScriptRunner`, 60s/15s timeout); added 16 optional `DOMAIN` columns in `SystemColumnMetadata` and integrated `CompiledFeaturePipeline` + `feature_set_ids`/`feature_ids` merging across FE, Rule validation/backtest, and Rule-only inference (`feature_warnings`).
- Infra, Server & Worker (`database/{tables/feature,repos/feature,seed_features,seed_rbac}.py`, Alembic `15b917605e94_add_feature_management.py`, `routers/{feature_router,rule_router}.py`, `providers/feature.py`, `config.py`, `deploy/.env.example`, `usfds-worker/handlers.py`): added 6 normalized 3NF tables (`features`, `feature_dependencies`, `feature_sets`, `feature_set_items`, `dataset_artifact_feature_sets`, `dataset_artifact_features`) without altering `dataset_artifacts`, idempotent catalog + RBAC `feature:*` (`OWN`/`PROJECT`) seed, `/api/v1/features/*` & `/api/v1/feature-sets/*` with `CursorPage` (`limit`, `cursor`, `search`, `origin`), compatibility/preview/clone, and worker handler parity.
- Web & Tests (`usfds-web/src/{types/feature.ts,api/featureApi.ts,hooks/useFeatures.ts,pages/FeatureManagementPage.tsx,components/modules/{feature_management/*,data_management/{SchemaMappingWorkspace,FeatureEngineeringWorkspace,DataPipelineWorkspace}.tsx,rule/{RuleWorkspace,RuleClauseRow,RuleDryRunWorkspace}.tsx,detection/DetectionJobWizardView.tsx}}`): added `/features` module (`Quản lý đặc trưng`) with `useInfiniteQuery` `Tải thêm` pagination, 2-tier builder (No-code + Python Code Editor), compatibility badges, Bulk Column Picker (`SchemaMappingWorkspace`), Feature Store pickers in Step 3 FE (legacy hardcoded generator cards removed), and `enriched.*` + `requires_label` warnings in Rule Studio & Detection Wizard; verified `./scripts/test.sh` (`core` `182 passed, 15 skipped`, `infra` `52 passed`, `worker` `10 passed`, `cli` `5 passed`, `server` `56 passed`, `web` `26 files / 57 passed` + `npm run build` & `npm run lint` 0 errors).

## 2026-11-24 — ISS-041: Graph Exploration & Fraud Ring Link Analysis (LadybugDB + Cytoscape, SUC-19)
Plan: `.plan/graph_exploration.md` · Board: `.plan/BOARD.md`

- Core (`pyproject.toml`, `services/warehouse/project_warehouse.py`, `services/investigation/{__init__,network_graph}.py`): added `ladybug>=0.22.0` (`python_version < '3.15'`) and updated Poetry locks across `core`, `infra`, `server`, `worker`, `cli`; added `OPTIONAL_ENTITY_ALIASES` & `resolve_optional_entity_column` in `ProjectWarehouse`; implemented `INetworkGraphService` and `LadybugNetworkGraphService` (`:memory:` bipartite 5-node / 4-rel openCypher graph built from DuckDB `ProjectWarehouse` with thread-safe LRU cache & TTL, 1/2-hop traversal, Top 50 expand cap, 200-node canvas cap, `hide_super_nodes`, `DEVICE_IP_CARD_HUB` & `MERCHANT_RING` detection, bounded DuckDB edge transactions, and `DatasetArtifact` fallback).
- Server & Deploy (`api.py`, `config.py`, `schemas/{network_graph_schemas,investigation_api_schemas}.py`, `routers/{network_graph_router,investigation_router,detection_router}.py`, `deploy/.env.example`): added 4 read-only `/api/v1/network/{hubs,subgraph,expand,edge-transactions}` endpoints with live `Case`/`Blacklist` risk overlay, extracted shared `build_case_intake_from_job` helper in `detection_router.py`, added idempotent `POST /api/v1/blacklist/bulk` & `POST /api/v1/cases/bulk-intake` in `investigation_router.py` with RBAC/project isolation/archived guards, and added `USFDS_GRAPH_*` configuration defaults.
- Web, Docs & Tests (`usfds-web/src/{types/investigation.ts,api/investigationApi.ts,hooks/useNetworkGraph.ts,components/modules/{InvestigationModule,investigation/{CytoscapeCanvas,NetworkGraphExplorer,CaseWorkbenchView,InvestigationViews}}.tsx}`, `docs/features/investigation/suc-spec.md`): added `cytoscape` UI (`CytoscapeCanvas`, `NetworkGraphExplorer`, `useNetworkGraph`), `/investigation/network` tab & `CaseWorkbenchView` graph tab, and synced `SUC-19`; `./scripts/test.sh core infra worker cli server web` passed (`core` `176 passed, 15 skipped`, `infra` `51 passed`, `worker` `10 passed`, `cli` `5 passed`, `server` `53 passed`, `web` `24 files / 55 passed` + `npm run build` & `npm run lint` 0 errors).

## 2026-11-22 — ISS-045: Investigation Redesign (Drop Assign/Claim) & DuckDB Workbench on Project Warehouse
Plan: `.plan/investigation_redesign.md` · Board: `.plan/BOARD.md`

- Core & Infra (`domain/entities/case.py`, `services/investigation/{case_service,behavior_profile}.py`, `services/warehouse/project_warehouse.py`, `services/insight_report/report_builder.py`, `database/{case_models,case_repositories,seed_rbac}.py`, Alembic `40b0ea924c41`): dropped `assigned_to`, `case:assign`, `case:claim` (removed idempotently in `seed_rbac`), and `claim` / `assignee` from `CaseService.update`; updated `escalate` to promote `priority = CRITICAL` with mandatory note only; omitted `assigned_to` from SAR dossiers/markdown; extended `ProjectWarehouse` with 5 nullable entity columns (`device_id`, `ip_address`, `card_id`, `merchant_id`, `merchant_category`) with backward-compatible reading for legacy 20-col fact files; added bounded DuckDB behavior profile queries (`build_behavior_profile_from_warehouse`, `build_behavior_profile_from_storage_file`).
- Server & Web (`schemas/investigation_api_schemas.py`, `routers/investigation_router.py`, `usfds-web/src/{lib/feature-policy.ts,types/*,api/investigationApi.ts,components/modules/{investigation/*,reports/ComplianceReportCenterTab.tsx}}`): removed `POST /api/v1/cases/{case_id}/claim`, `assigned_to`/`unassigned` filters, and `related_assignees`; switched `GET /api/v1/cases/{case_id}/workbench` to DuckDB queries on `ProjectWarehouse` (with artifact fallback, no full-file pandas reads); removed Assign/Claim/Assignee UI controls and SAR `assigned_to` display.
- Docs & Tests (`docs/features/investigation/suc-spec.md`): updated `SUC-17`, `SUC-18`, and `fraud_cases` schema; `./scripts/test.sh core infra worker cli server web` passed (`core` `171 passed, 15 skipped`, `infra` `51 passed`, `worker` `10 passed`, `cli` `5 passed`, `server` `49 passed`, `web` `22 files / 41 passed` + `npm run build` & `npm run lint` 0 errors).

## 2026-11-22 — ISS-012 & ISS-021: Project Fact Warehouse (DuckDB), Worker Analytics Queue & Queue Timeout/Retry
Plan: `.plan/large_data_analytics_duckdb.md` · Board: `.plan/BOARD.md`

- Core & Infra (`storage/{base,local,s3}_storage.py`, `services/warehouse/*`, `services/insight_report/{engine,service}.py`, `services/inference/{inference_service,prediction_results}.py`, `repositories/base_case_repo.py`, `database/case_repositories.py`): added `open_local_path` (zero-copy local, temp download S3) and `upload_file` on `IFileStorage`; added `ProjectWarehouse` (`create_bounded_duckdb_connection(threads=2, memory_limit="512MB")`, per-job `warehouse/{project_id}/fact_transactions/job_{job_id}.parquet`, `sync_missing_jobs` for legacy jobs, `QUALIFY row_number()` deduplication by latest scan, `tx_timestamp` filtering); rewrote `DuckDBInsightEngine` joins & `rule_leaderboard` in SQL and moved `get_detection_job_results`, `export_prediction_results`, and `fetch_prediction_events` to DuckDB with `ICaseRepository.get_case_ids_by_events` (`pg_compat` tested).
- Infra, Worker & Server (`job_queue/*`, `usfds-worker/*`, `api.py`, `config.py`, `routers/{insight_report,detection,investigation,dataset,training,rule}_router.py`, `deploy/.env.example`): added `QueueWaitTimeoutError` (cancels not-started jobs on timeout, keeps `active` jobs running, mapped to `504` `ApiResponse` envelope), `UnrecoverableError` classification in `_make_processor`, terminal-state idempotency in `handle_training_run`/`handle_batch_inference`, `QUEUE_ANALYTICS` (`JOB_INSIGHT_REPORT`, `attempts=3`, exponential backoff, `USFDS_ANALYTICS_WAIT_TIMEOUT_SECONDS=120`) + `USFDS_WORKER_QUEUES`, `FileResponse` streaming export, and single-read `send_to_investigation`.
- Web (`ReportScopeToolbar.tsx`, `InsightReportModule.tsx`): dropped the `DetectionJob` session picker in favor of transaction date range (`tx_timestamp`) and removed the redundant `detection-jobs` query (`ISS-012`).
- Tests: `./scripts/test.sh core infra worker server cli web` passed (`core` `167 passed, 15 skipped`, `infra` `49 passed`, `worker` `10 passed`, `server` `47 passed`, `cli` `5 passed`, `web` `21 files / 39 passed`).

## 2026-11-22 — ISS-043, ISS-023 & ISS-031: `GrantScope.OWN` Enforcement, Unified `user_id` + FKs, Batch-Joined `owner`, and Cursor Pagination
Plans: `.plan/own_scope_access_control.md`, `.plan/resource_owner_and_cursor_pagination.md` · Board: `.plan/BOARD.md`

- Core & Infra (`authz_service.py`, `base_user_repo.py`, `tables/*`, `repos/*`, `seed_rbac.py`, `migrate.py`, Alembic `f232fc1f5c13`): unified owner column `user_id` (`NOT NULL` + `ON DELETE RESTRICT` on 6 user-owned tables; `nullable=True` on `models` for built-in models with `user_id=None`), added 13 named foreign keys (`7 x users.user_id ON DELETE RESTRICT`, `6 x projects.project_id ON DELETE CASCADE`) with legacy backfill and SQLite batch-mode `PRAGMA foreign_keys=OFF` safety (`ISS-023`); added `require_project_scope`, `resolve_project_list_owner`, and `IUserRepository.get_by_ids`; updated `ROLE_GRANTS` (`data_scientist` create/mutate/delete/deploy & `fraud_analyst` `detection:create` -> `OWN`; `project_admin` `dataset:delete`, `rule:deploy/undeploy/delete` -> `PROJECT`) with idempotent `grant_scope` sync (`ISS-043`).
- Server & Worker (`dependencies.py`, `handlers.py`, `schemas/{base_response,pagination,*_api_schemas}.py`, `routers/{project,dataset,training,rule,detection,storage}_router.py`): enforced `GrantScope.OWN` across list/get-by-id/mutate/storage endpoints; removed fake `SYSTEM_USER_ID` and `"mock_user"` fallback; added `CursorPage` (`?limit=&cursor=` -> `{ items, nextCursor }`) on 8 `GET` list endpoints (`ISS-031`, excluding Investigation & Insight Report) and batch-joined `ResourceOwnerDto(user_id, username, full_name)` on 7 resource DTOs.
- Web (`usfds-web/src/{lib/feature-policy.ts,hooks/*,types/*,api/*,components/common/OwnerBadge.tsx,components/modules/**}`): added per-record `canAccessRecordFeature` / `canAccessRecord` gating, `CursorPage<T>` / `useInfiniteQuery` load-more support, and `OwnerBadge` (`full_name || username`, tooltip `@username` + `user_id`, `Hệ thống` for built-in models) across 11 module views.
- Tests: `./scripts/test.sh` passed all 6 packages (`core` `162 passed, 15 skipped`, `infra` `43 passed`, `server` `42 passed`, `worker` `3 passed`, `cli` `5 passed`, `web` `20 files / 38 passed`); `usfds-web` `npm run build` & `npm run lint` passed with 0 errors.

## 2026-11-22 — ISS-042: Project-Scoped Access Control Hardening (List, Get-by-ID & Cross-Project Guards)
Plan: `.plan/project_scoped_access_control.md` · Board: `.plan/BOARD.md`

- Core (`training_service.py`): injected optional `dataset_repo` into `TrainingOrchestrationService` to validate `model.project_id` and `dataset.project_id` against `project_id` (`BR-PM-06`, keeping built-in `model.project_id is None` allowed), and removed `or r.project_id is None` from `list_training_runs(project_id=...)` so `NULL`-project runs do not leak.
- Server (`providers/training.py`, `schemas/{dataset,training}_api_schemas.py`, `routers/{dataset,training,detection,rule,storage}_router.py`): enforced mandatory `project_id: UUID` on all project-scoped `list`, `get by id`, `lineage`, `export`, `POST /datasets/import`, `POST /training/runs`, and `GET /storage/presigned-download` endpoints; checked project permissions before DB/storage reads; returned `404` on project mismatch or `project_id IS NULL` (`ModelVersion`/`TrainingRun`) to prevent existence oracles; validated `target_version.rule_id == rule.rule_id` and non-null `dataset` project ownership in `rule_router`; hardened `_authorize_download_key` against traversal (`\`/`..`) and unverified object key prefixes.
- Web (`usfds-web/src/{api,hooks,components}/**`): required `projectId` across `datasetApi`, `trainingApi`, `detectionApi`, `ruleApi`, and `storageApi` calls, added `projectId` guards in `useDatasetList`, `useDatasetDetail`, `useDatasetPipeline`, `useModelLineage`, and updated callers across Data Management, Model, Detection, and Rule modules (`ISS-042`).
- Tests: `./scripts/test.sh` passed all 6 packages (`core` `161 passed, 15 skipped`, `infra` `40 passed`, `server` `39 passed`, `worker` `3 passed`, `cli` `5 passed`, `web` `20 files / 35 passed`); `usfds-web` `npm run build` & `npm run lint` passed with 0 errors.

## 2026-11-21 — ISS-010 (M3): Project-Scoped Model Versioning & Uniqueness
Plan: `.plan/model_versioning_scheme.md` · Board: `.plan/BOARD.md`

- Core & Infra (`base_model_version_repo.py`, `in_memory_repos.py`, `training_service.py`, `tables/model.py`, `repos/model.py`, Alembic `845d529c5502`): replaced `uq_model_versions_model_semver` with `UniqueConstraint("project_id", "model_id", "semver", name="uq_model_versions_project_model_semver")` plus partial unique index `uq_model_versions_null_project_model_semver` (`WHERE project_id IS NULL`), scoped `_resolve_next_semver` and repository queries by `(project_id, model_id)` (including `scope_to_project=True` for `None`), and fixed `14f998f68015` `down_revision` to `adb5e69392ae`.
- Server, Web & Docs (`training_router.py`, `trainingApi.ts`, `ModelHubView`, `DetectionJobWizardView`, `docs/features/detection/training/suc-spec.md`): added `project_id` query filtering + RBAC checks to `GET /api/v1/training/models/{model_id}/versions`, passed `projectId` from `ModelHubView` & `DetectionJobWizardView`, and updated `BR-DT-03`.
- Tests: `./scripts/test.sh core infra server web` passed (`core` `159 passed, 15 skipped`, `infra` `40 passed`, `server` `36 passed`, `web` `19 test files / 34 passed`); `usfds-web` build & lint 0 errors.

## 2026-11-20 — ISS-010: Model Versioning Scheme (`v1, v2, v3...`) & Uniqueness
Plan: `.plan/model_versioning_scheme.md` · Board: `.plan/BOARD.md`

- Core (`base_model_version_repo.py`, `in_memory_repos.py`, `training_service.py`): simplified `ModelVersion` allocation to monotonic `v1, v2, v3...` (`_resolve_next_semver`), added numeric version sorting (`parse_version_sort_key` so `v10 > v2 > 1.0.0`), avoided `vv1` in `ModelLineageNode.label`, and added a 5-attempt retry loop in `handle_training_completion` on `DuplicateModelVersionError` (`ISS-010`).
- Infra (`tables/model.py`, `repos/model.py`, Alembic `14f998f68015`): added `UniqueConstraint("model_id", "semver", name="uq_model_versions_model_semver")` on `model_versions`, wrapped `SqliteModelVersionRepository.save()` in `begin_nested()` savepoints to map duplicate `IntegrityError` to `DuplicateModelVersionError`, and sorted `get_latest_version` / `list_by_model` by `parse_version_sort_key`.
- Web (`usfds-web/src/utils/formatters.ts`, `ModelHubView`, `ModelLineageModal`, `ModelLineagePanel`, `ActivateModelModal`, `TrainingRunDetailView`, `DetectionJobWizardView`, `DetectionJobsHubView`, `DetectionResultExplorerView`): added `formatModelVersion` so `v1` displays as `v1` (not `vv1`) while legacy `1.0.0` remains `v1.0.0`.
- Tests: `./scripts/test.sh core infra server` passed (`core` `154 passed, 15 skipped`, `infra` `39 passed`, `server` `33 passed`); `usfds-web` `18 test files / 30 passed`, `npm run build` & `npm run lint` 0 errors.
## 2026-11-21 — ISS-007 & ISS-027: System Metadata Management & Alias Consolidation
Plan: `.plan/system_metadata_management.md` · Board: `.plan/BOARD.md`

- Core (`system_metadata`, `mapping`, `preprocessing`, `inference`, `insight_report`, `rule_engine`, `training`): consolidated all canonical column alias lists into `DEFAULT_SYSTEM_COLUMN_ALIASES`, `resolve_canonical_column`, and `build_non_ml_columns` (`ISS-027`); added `SystemColumnMetadata`, `ISystemColumnMetadataRepository`, and `SystemMetadataService` (protecting the 5 `CORE` columns from deletion/structural edits while allowing alias/description updates); updated `DataMappingService` to enforce required `DOMAIN` columns, coerce `LogicalDataType`, write immutable `datasets/{dataset_id}/mapped/{artifact_id}/mapped.parquet` paths, and snapshot `non_ml_columns` + `metadata_snapshot` into `validation_report` (propagated through `FeatureEngineeringExecutionService` to `PreprocessingExecutionService` / `PreprocessingPipelineBuilder`) (`ISS-007`).
- Infra, Server & Worker: added `system_column_metadata` ORM table, `SqlSystemColumnMetadataRepository`, idempotent `seed_system_metadata`, `system_metadata:manage` RBAC permission in `seed_rbac.py`, Alembic migration `adb5e69392ae` (`if_not_exists=True`), `/api/v1/system-metadata/columns` CRUD router, and wired `SqlSystemColumnMetadataRepository` into `usfds-worker/handlers.py`.
- Web (`usfds-web`): added `systemMetadataApi`, `useSystemMetadata`, `SystemMetadataAdminTab` integrated into the `/admin` portal (`Quản trị hệ thống` with scroll & non-wrapping constraint badges), and dynamic `DOMAIN` fields + alias auto-matching + Schema Drift warnings in `SchemaMappingWorkspace`.
- Tests: `./scripts/test.sh` passed all 6 packages (`core` `156 passed, 15 skipped`, `infra` `37 passed`, `server` `35 passed`, `worker` `3 passed`, `cli` `5 passed`, `web` `19 files / 35 passed`); `usfds-web` build & lint 0 errors.

## 2026-11-17 — ISS-016, ISS-018, ISS-019 & ISS-022: Quick Backend Hardening
Plan: `.plan/quick_backend_hardening.md` · Board: `.plan/BOARD.md`

- Core (`script_trainer.py`, `inference/executor.py`, `plugins/validator.py`): added explicit subprocess timeouts (`600s` default for `ScriptPluginTrainer`, `300s` for `execute_plugin_bundle_inference`) converting `TimeoutExpired` into `RuntimeError`, and handled `TimeoutExpired` in `ModelPluginValidator` dry-runs to return `PluginValidationResult(is_valid=False)` (`ISS-022`).
- Infra (`SqliteCaseRepository`): branched `rule_code` search filter by SQL dialect (`json_array_elements_text` on PostgreSQL, `sqlite_only()` + `json_each` on SQLite) and removed `@pytest.mark.xfail` from `test_case_search_by_rule_code_is_postgresql_compatible` (`ISS-018`).
- Server (`config.py`, `deploy/.env.example`, `training_router.py`): added `USFDS_MAX_PLUGIN_UPLOAD_MB` (default `10`), enforced bounded streaming body read (`413` on oversize in `_read_bounded_body`), and offloaded `_register_uploaded_plugin_sync` via `run_in_threadpool` so `POST /api/v1/training/models/plugins/upload` does not block the asyncio event loop (`ISS-016`, `ISS-019`).
- Tests: `./scripts/test.sh core infra server` passed (`core` `152 passed, 15 skipped`, `infra` `37 passed`, `server` `33 passed`).

## 2026-11-16 — ISS-028: Web API client error propagation
Plan: `.plan/web_api_client_error_propagation.md` · Board: `.plan/BOARD.md`

- Web (`usfds-web/src/api/client.ts`): added `ApiClientError` (`statusCode`, `details`), removed error-swallowing `try/catch` in `get`/`post`/`put`/`patch`/`delete`, and threw `ApiClientError` in `normalizeResponse` when `success === false` so `react-query` retries and error states work (`ISS-028`).
- Web (`hooks`, `components`, `pages`): wrapped imperative callers (`useAuth`, `ProfileModal`, `RuleCatalogView`, `RuleWorkspace`, `RuleVersionHistoryModal`, `AdminUsersPage`) with `try/catch` / `.catch` and migrated partial-failure `Promise.all` loads (`ModelHubView`, `TrainingWizardView`, `RuleDryRunWorkspace`, `DetectionJobWizardView`) to `Promise.allSettled`.
- Tests: added `src/api/client.test.ts` (3 passed) and partial-failure test in `ModelHubView.test.tsx` (2 passed); `npm run build` and `npm run lint` passed with 0 errors (`vitest run`: 26 passed, 1 pre-existing MSW+undici blob failure in `DatasetHubView.test.tsx`).
## 2026-11-16 — ISS-037: RBAC Feature Visibility Gating & Backend Router Hardening
Plan: `.plan/rbac_feature_visibility.md` · Board: `.plan/BOARD.md`

- Infra & Core (`seed_rbac.py`, `authz_service.py`): removed `rule:propose` (plus idempotent cleanup from existing DB rows), enforced Phương án A (`fraud_analyst` holds `rule:read` only; `data_scientist` holds all 7 rule permissions), added `detection:export` and `case:create`, and fixed `set_system_user_roles` (`user:update`) and `list_project_members` (`project_member:read`).
- Server (`user`, `dataset`, `rule`, `training`, `detection`, `investigation`, `insight_report` routers): enforced `authz` checks across remaining sub-endpoints, split `case:assign` vs `case:claim` on `POST /cases/{case_id}/claim`, and guarded export (`detection:export`) and case intake (`case:create`).
- Web (`usfds-web`): added centralized `feature-policy.ts` (`ACTOR_FEATURE`, `MODULE_FEATURE_MAP`) and `useActorContext(projectId?)` reusing `/api/v1/auth/me`; added `FeatureRouteGuard.tsx` and direct-route gating in `App.tsx`; hid unauthorized navigation items and actions across Sidebar, Omnisearch, UserAccountMenu, Project Portal/Settings, AdminUsersPage, Data Management, Model & Training, Rule Engine, Detection, Investigation, and Insight & Reports.
- Tests: `./scripts/test.sh` passed all 6 packages (`core` 149 passed / 15 skipped, `infra` 35 passed / 1 xfailed, `server` 31 passed, `worker` 3 passed, `cli` 5 passed, `web` 17 files / 28 tests passed); `usfds-web` build & lint 0 errors.

## 2026-11-15 — ISS-035, ISS-014, ISS-017 & ISS-003: Quick Bugfix & CORS Hardening
Plan: `.plan/quick_bugfix_and_cors_hardening.md` · Board: `.plan/BOARD.md`

- Infra (`SqliteModelRepository`): imported `RiskLevel` in `repos/model.py` so reading models with non-null `risk_level` no longer raises `NameError` (`ISS-035`).
- Core & Infra (`DataManagementService.delete_dataset`): fixed `artifact_repo.list_by_dataset` call and removed the outer `except Exception: pass` so artifact files are deleted from storage (`ISS-017`); added `list_active_by_artifact_ids` (`ITrainingRunRepository`) and `list_active_by_target_artifact_ids` (`IDetectionJobRepository`) to block deleting datasets referenced by `PENDING`/`RUNNING` runs or jobs (`DatasetInUseError` → `409 Conflict`, `ISS-003`).
- Server (`api.py`, `config.py`): wired `settings.cors_origins` into `CORSMiddleware` via `build_cors_options`, changed default `USFDS_CORS_ORIGINS` to local dev origins, and disabled `allow_credentials` when wildcard `*` is configured (`ISS-014`).
- Tests: `core` (`149 passed, 15 skipped`), `infra` (`35 passed, 1 xfailed`), `server` (`30 passed`).

## 2026-11-15 — ISS-015 & ISS-036: Presigned Upload/Export & `IFileStorage` File I/O Guard
Plan: `.plan/presigned_upload_and_file_io_guard.md` · Board: `.plan/BOARD.md`

- Web (`usfds-web`): fixed `storageApi.resolveStoragePath`, `useDatasetImport`, `ImportDatasetModal` (`.pq,.txt`), and `DetectionJobWizardView` so browser S3 mode uploads via presigned URLs without fabricating `../datasets/...` paths, while Electron local mode keeps native paths; unified `datasetApi.exportDataset`, `detectionApi.exportResults`, and `insightReportApi.exportReport` (including `html`) to use presigned URLs on S3 and authenticated `apiClient.getRawAxios()` blobs on local mode.
- Core & Infra (`usfds-core`, `usfds-infra`): consolidated all file existence/read/copy checks into `IFileStorage` (`LocalFileStorage._resolve_path` handles local/Electron paths; `S3FileStorage.save_file` no longer reads server local paths, resolving `ISS-015`); removed 11 scattered `Path(...).is_file()` fallbacks across core services, `rule_router`, and `usfds-worker`.
- Server & Worker (`usfds-server`, `usfds-worker`): updated `dataset_router.import_dataset` and `handle_dataset_ingestion` to pass `actor.user_id` and `actor.username`.
- Tests: `./scripts/test.sh` passed across all 6 packages (`core` 149 passed / 15 skipped, `infra` 34 passed / 1 xfailed, `server` 23 passed, `worker` 3 passed, `cli` passed, `web` 12 files / 23 tests passed).

## 2026-11-14 — ISS-008: Model version & training run data lineage visualization
Plan: `.plan/model_version_lineage.md` · Board: `.plan/BOARD.md`

- Core (`TrainingOrchestrationService`): added `get_model_version_lineage` and `get_training_run_lineage` to trace upstream `DatasetArtifact` chain (`RAW → ... → FEATURE_ENGINEERED/PRE_PROCESSED`) → `TRAINING_RUN` → `MODEL_VERSION` with cycle protection.
- Server: added `GET /api/v1/training/versions/{version_id}/lineage` and `GET /api/v1/training/runs/{run_id}/lineage`.
- Web: extended `LineageCanvasView` for `FEATURE_ENGINEERED`, `TRAINING_RUN`, and `MODEL_VERSION` stages; added read-only `ModelLineagePanel` + `ModelLineageModal` and integrated them into `TrainingRunDetailView` and `ModelHubView` (Model Registry versions table).
- Tests: `core` 146 passed (15 skipped), `server` 16 passed, `web` 11 files / 19 tests passed (`build` + `lint` 0 errors).

## 2026-11-14 — ISS-005: Vietnamese UI copy in usfds-web
Plan: `.plan/ui_vietnamese_localization.md` · Board: `.plan/BOARD.md`

- User-visible copy in `usfds-web` (layout, data management, project, detection, investigation, reports, model, rule) is Vietnamese. Hard-to-translate terms use `Vietnamese (English)`; only `Precision` does so for now. `Artifact` and acronyms stay English.
- Formatters: numbers use `vi-VN`; the missing-date placeholder is `Không có`.
- Tests added for sidebar, topbar, formatters, dataset hub, project management, pipeline labels, detection hub, PoliciesView headers, model hub and rule catalog. `./scripts/test.sh web`: 10 files, 16 tests passed.
- Not done: `docs/issues/` status for ISS-005 (needs approval for `docs/` edits).

## 2026-11-14 — Phase 0: Foundation for parallel AI agents
Plan: `.plan/parallel_agent_setup.md` · Board: `.plan/BOARD.md`

### Agent context
- Skills in `.claude/skills/`: `usfds-plan` (+ `template.md`), `usfds-task-workflow`, `usfds-testing`, `usfds-backend-change`, `usfds-frontend-change`.
- `.plan/BOARD.md`: task status, dependencies and file ownership.
- `AGENTs.md`: fixed the architecture link, added "Parallel Agent Work", and changed the TODO/CHANGELOG rule so these files are updated only at merge.
- Issues restructured with stable IDs (ISS-001..035) and an index in `docs/issues/README.md`. New findings are in `docs/issues/11-14-2026.md`.

### Test environment (no Docker)
- `scripts/test.sh [core|infra|server|worker|cli|web]` is the single entrypoint. Python is pinned to 3.12, Poetry envs are synced from their locks, and `USFDS_*` env vars are isolated. (ISS-024)
- Shared fixtures in `usfds_infra.testing.pytest_plugin`: per-test SQLite migrated with Alembic, local storage, and moto S3. Server tests use `conftest.py` with `server_settings`, `client` and `client_queue_mode`. (ISS-025)
- `usfds_worker.testing.InlineJobQueue` runs queue-mode routes through the real worker handlers with JSON payloads.
- PostgreSQL compatibility guard (G1 DDL/migrations, G2 PostgreSQL compile, G3 SQLite-only function denylist) is on in every backend test. ISS-018 is pinned as a strict xfail.
- Web: vitest + Testing Library + MSW (`npm test`), with the `renderWithProviders` helper and example tests.
- Fixed broken tests: 2 core tests imported infra / used a removed entity; the S3 tests used a fake that had drifted (now moto).

### Backend
- Alembic migrations (`usfds_infra.database.migrate`, baseline `0001_baseline`). `init_db` now migrates instead of `create_all`. Legacy databases keep their data: verified on a copy of the demo DB, where all 13 tables kept their row counts and no drift was reported. (ISS-020)
- ORM tables and repositories split into `database/tables/<domain>.py` and `database/repos/<domain>.py`; server providers split into `usfds_server/providers/`. The old modules are kept as re-export shims. (ISS-026)
- Auth seam drafted and then reverted on 26-11-14: auth and RBAC will be planned and built in a separate session (ISS-006). No auth code remains in `usfds-server`.
- `teardown_infrastructure` now resets every lifecycle global, so a stale session factory or storage no longer leaks across app restarts.

### Web / config
- Dev ports unified on 8200 (Vite proxy, Electron); added `usfds-web/.env.example`. (ISS-029)
- `usfds-agent/.env`, `usfds-server/.env` and `usfds-web/.env` removed from git tracking, and `usfds-agent/.env.example` added. (ISS-013; key rotation by the user)

### Test results
core 143 passed / 15 skipped · infra 32 passed / 1 xfailed (ISS-018) · server 14 passed · worker 3 passed · cli 5 passed · web 6 passed. Total ~28 s.
