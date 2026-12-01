# Module 3 — Model Training, Registry & Remote Compute
<!-- [26-11-27] Created. [26-11-28] English rewrite; P-02 / P-03 reference module; bug details moved to issues. [26-11-29] Updated Model and ModelVersion archive-only lifecycle (ISS-065). [26-11-30] Built-in catalog + deep built-ins (ISS-068). [26-12-01] Clarified single-writer RemoteTrainingPoller, pure-read GET /runs/{run_id}, and uq_model_versions_run_id. -->

## 1. Responsibility & boundary
- **Does:**
  - Manages the model catalog: `BUILTIN` (`random_forest`, `xgboost`, and deep `ffnn`, `cnn`, `lstm`, `gnn_temporal`, `gnn_bipartite` ported from `usfds-experiments`) and `SCRIPT` (user-uploaded plugins with AST validator + synthetic dry run). This is the reference implementation of `P-02`.
  - `BUILTIN_MODEL_CATALOG` (`services/training/models/builtin_catalog.py`) is the single source for built-in seeding, `ModelTrainerFactory`, `register_builtin_model` and the compute-routing framework (`pytorch` → `dl-pytorch-gpu`, `pyg` → `dl-pyg-gpu`). Adding a built-in = adding one catalog entry. <!-- [26-11-30] -->
  - Orchestrates `TrainingRun` on 3 compute targets — **in-process**, **BullMQ worker** (`usfds-training`), **remote** (Modal CPU / GPU T4) — via `ComputeSelectionPolicy` + `RoutingTrainingDispatcher` + `RemoteTrainingPoller`. This is the reference implementation of `P-03`.
  - Manages `ModelVersion` (monotonic `v1, v2, ...` unique per `(project_id, model_id)` and at most 1 version per `run_id` via `uq_model_versions_run_id`), SHA-256 check on `APPROVED`, lineage `DatasetArtifact → TrainingRun → ModelVersion`. <!-- [26-12-01] -->
- **Does not:** score transactions (module 4). `TrainingRunExecutor` never touches the DB (`INV-005`).

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| Model registry | `models`, `model_versions`, `training_runs`, `run_datasets` | `project_id IS NULL` = global built-ins (editable only with `model_builtin:manage`); separate unique indexes for `project_id IS NULL` and `IS NOT NULL`. |
| Plugin & run artifacts | `models/{model_id}/plugin_source.zip`, `models/{model_id}/runs/{run_id}/...` | Model artifact + companions (`fitted_feature_engineers.joblib`, `column_mapping.json`, `metrics.json`, `eval_predictions.parquet`). |

## 3. Shared contracts

- **`C3` — model artifact & companions:**
  - Trainers/plugins declare `framework`, `artifact_format`, `primary_artifact_filename`, and optional `export_artifacts`: `BUILTIN` → `model.joblib` (`joblib`) + `preprocessor.joblib` (+ secondary export `model.json` (`xgboost_json`) for XGBoost); `BUILTIN` deep → `model.joblib` (`frame_model_joblib`): a `FrameScoringModel` that owns its preprocessing and is scored by `predict_proba_frame(df)` on the whole FEATURE_ENGINEERED batch with identifiers (`user_id`, `timestamp`) kept and the label dropped, so it can build per-user windows, sequences or graphs (`ISS-068`, `[26-11-30]`); `SCRIPT` → `src/` + `artifacts/` zipped as `model_bundle.zip` (`plugin_bundle_zip`).
  - Run folders (`models/{model_id}/runs/{run_id}/`) persist immutable `artifact_manifest.json` (`schema_version`, `framework`, `primary_artifact`, `artifact_format`, `exports`, `companions`, `non_ml_columns`), sibling `fitted_feature_engineers.joblib`, optional `fitted_pipeline.joblib` (copied from `PRE_PROCESSED`), and `column_mapping.json`. <!-- [26-11-28] -->
- **Remote compute contract (`RemoteTrainingJobSpec`):** `RoutingTrainingDispatcher` signs presigned GET for inputs (`train`, `test`, `fe_artifact`, plugin zip) and presigned PUT for a **fixed set of output file names**, TTL `USFDS_REMOTE_PRESIGNED_TTL_SECONDS`. The container uses only `PresignedUrlStorage` — zero S3 / DB credentials (`INV-004`).
- **Auto compute policy** (`compute_policy.py`): `auto` picks remote GPU for `SCRIPT` plugins and deep `BUILTIN` models (framework from `BUILTIN_MODEL_CATALOG`, `[26-11-30]`) using DL / graph keywords (`torch`, `tensorflow`, `gnn`, `pyg`, `dgl`, ...), remote CPU when `row_count >= USFDS_AUTO_COMPUTE_ROW_THRESHOLD`, else local. Routing values are candidates for system metadata (`P-01`, `ISS-058`).

## 4. State machine & critical flow

```mermaid
sequenceDiagram
    participant API as usfds-server
    participant Disp as RoutingTrainingDispatcher
    participant Exec as Worker / Modal
    participant S3 as Storage (S3/Local)
    participant Poll as RemoteTrainingPoller

    API->>Disp: dispatch(TrainingRunPayload)
    alt Local / BullMQ
        Disp->>Exec: enqueue("training_run")
        Exec->>S3: read train/test, write artifacts
        Exec->>API: handle_training_completion()
    else Remote (Modal)
        Disp->>Exec: spawn(RemoteTrainingJobSpec + presigned URLs)
        loop every 15 s (3-phase DB hygiene)
            Poll->>Exec: poll(external_job_id) [no DB session]
            Exec-->>Poll: COMPLETED + TrainingRunResult
            Poll->>API: apply_remote_status() -> ModelVersion(CANDIDATE)
        end
    end
```

- **`ModelStatus`:** `ACTIVE ↔ ARCHIVED` via `POST /v1/training/models/{id}/{archive,unarchive}` (`model:archive`, or `model_builtin:manage` for global built-ins); blocked `409` for active training runs, active detection jobs, or models with any `APPROVED` version; hidden from default list (`include_archived=false`). <!-- [26-11-29] -->
- **`TrainingRunStatus`:** `PENDING → RUNNING → COMPLETED | FAILED | CANCELLED` (immutable execution/audit history; terminal immutable, idempotent on redelivery). `RemoteTrainingPoller` is the sole background writer for remote runs while `GET /api/v1/training/runs/{run_id}` is pure-read (`INV-008`, `INV-012`). <!-- [26-11-29] [26-12-01] -->
- **`ModelVersionStatus`:** `DRAFT | CANDIDATE → APPROVED → DEPRECATED`; non-`APPROVED` `↔ ARCHIVED` via `POST /v1/training/models/{mid}/versions/{vid}/{archive,unarchive}` (`model:archive`) saving/restoring `archived_from_status` (`APPROVED` verifies file exists + SHA-256 and blocks archiving `409` until deprecated; preserves S3 artifacts; archived versions/models/datasets/projects blocked from training/activation). <!-- [26-11-29] -->

## 5. Known traps & code / spec map
- Remote runs can upload only the pre-signed file names; any extra plugin file must live inside `model_bundle.zip`.
- Deep built-ins need `torch` (`usfds-core[dl]`) / `torch-geometric` (`[gnn]`) wherever they train **or score** (server, worker, Modal `dl-*` profiles); without them the run/job fails with a clear error. Context at scoring time is the scored batch only (no persisted user history); `cnn`, `gnn_*` require `user_id` + `timestamp`. <!-- [26-11-30] -->
- `IRemoteComputeProvider` is still training-specific; other job types cannot run remotely yet (`ISS-056`, draft epic `.plan/remote_compute_multi_workload.md`).
- Resolved `[26-11-28]`: `ISS-001`, `ISS-050`, `ISS-051` (per-run `artifact_manifest.json`, dynamic `non_ml_columns`, manifest-driven plugin detection without `main.py`, and `PRE_PROCESSED` `fitted_pipeline.joblib` copied into the run folder); `ISS-038` (`TASK-105` pure-NumPy metrics). <!-- [26-11-28] -->
- **Code:** `usfds-core/src/usfds_core/services/training/` (incl. `remote_entrypoint.py`, `models/builtin_catalog.py`, `models/deep/`), `usfds-infra/src/usfds_infra/compute/{modal_provider,modal_images}.py`, `usfds-server/src/usfds_server/{routers/training_router.py,services/remote_poller.py}`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_training_run`, `handle_plugin_dry_run`).
- **Spec:** [`detection/training/suc-spec.md`](../../features/detection/training/suc-spec.md), [`detection/training/model_plugin/design.md`](../../features/detection/training/model_plugin/design.md). <!-- [26-11-28] -->
