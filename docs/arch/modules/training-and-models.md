# Module 3 — Model Training, Registry & Remote Compute
<!-- [26-11-27] Created. [26-11-28] English rewrite; P-02 / P-03 reference. [26-11-29] Archive-only lifecycle (ISS-065). [26-11-30] Built-in catalog + deep built-ins (ISS-068). [26-12-01] RemoteTrainingPoller & uq_model_versions_run_id. [26-12-03] Fixed /api/v1/ paths, removed Resolved line, deduplicated C3 & state machines to 02, removed INV-012 tag. [26-12-18] ISS-077: per-run model-owned preprocessing (5 groups + validation/early stopping), selected_features ablation, training_capabilities, and /artifacts/{id}/columns schema endpoint. [26-12-26] ISS-081/085/086: torch==2.10.0 pin, worker-less async RemoteTrainingPoller submission, GPU InvalidError handling & opt-in CPU fallback. -->

## 1. Responsibility & boundary
- **Does:**
  - Manages the model catalog: `BUILTIN` (`random_forest`, `xgboost`, and deep `ffnn`, `cnn`, `lstm`, `gnn_temporal`, `gnn_bipartite`) and `SCRIPT` (user-uploaded plugins with AST validator + synthetic dry run). Reference implementation of `P-02`.
  - `BUILTIN_MODEL_CATALOG` (`services/training/models/builtin_catalog.py`) is the single source for built-in seeding, `ModelTrainerFactory`, `register_builtin_model`, and compute-routing framework (`pytorch` → `dl-pytorch-gpu`, `pyg` → `dl-pyg-gpu`). Adding a built-in = adding one catalog entry.
  - Orchestrates `TrainingRun` on 3 compute targets — **in-process**, **BullMQ worker** (`usfds-training`), **remote** (Modal CPU / GPU T4) — via `ComputeSelectionPolicy` + `RoutingTrainingDispatcher` + `RemoteTrainingPoller`. Reference implementation of `P-03`.
  - Manages `ModelVersion` (monotonic `v1, v2, ...` unique per `(project_id, model_id)` and at most 1 version per `run_id` via `uq_model_versions_run_id`), SHA-256 check on `APPROVED`, lineage `DatasetArtifact → TrainingRun → ModelVersion`.
- **Does not:** score transactions (module 4). `TrainingRunExecutor` never touches the DB (`INV-005`).

## 2. Data ownership

| Resource | Owned | Boundary |
|---|---|---|
| Model registry | `models`, `model_versions`, `training_runs`, `run_datasets` | `project_id IS NULL` = global built-ins (editable only with `model_builtin:manage`); separate unique indexes for `project_id IS NULL` and `IS NOT NULL`. |
| Plugin & run artifacts | `models/{model_id}/plugin_source.zip`, `models/{model_id}/runs/{run_id}/...` | Model artifact + companions (`fitted_feature_engineers.joblib`, `column_mapping.json`, `metrics.json`, `eval_predictions.parquet`). |

## 3. Shared contracts

- **`C3` — model artifact & companions:** canonical bundle contract lives in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#3-shared-contracts-c1c5). Tabular built-ins embed the configured 5-group model-owned preprocessing pipeline (`preprocessing_builder.py`: imputation, train-only outlier clipping, scaler, categorical encoder, dim reduction, and train-only resampling) + `selected_features` inside `preprocessor.joblib` (`TabularModelPreprocessor`). Deep built-ins use `frame_model_joblib` (`FrameScoringModel.predict_proba_frame(df)`), retaining identifiers (`user_id`, `timestamp`) and configurable `TabularEncoder` transforms while rejecting resampling on sequence/graph architectures; both split chronological-tail validation for early stopping without touching test data (`INV-009`, `ISS-077`).
- **Model capabilities & schema discovery (`ISS-077`):** `BUILTIN_MODEL_CATALOG` declares per-model `ui_group` (`basic`/`advanced`), `training_capabilities` (`supports_builtin_preprocessing`, `supports_resampling`, `supports_early_stopping`), and `default_preprocessing_config`, exposed on `ModelResponse` (DB seeded/synced via `seed_builtin_models`). `GET /api/v1/training/artifacts/{artifact_id}/columns` inspects Parquet columns with bounded DuckDB `DESCRIBE` behind `training:create` + `INV-002` project ownership checks.
- **Remote compute contract (`RemoteTrainingJobSpec`):** `RoutingTrainingDispatcher` signs presigned GET for inputs (`train`, `test`, `fe_artifact`, plugin zip) and presigned PUT for a **fixed set of output file names**, TTL `USFDS_REMOTE_PRESIGNED_TTL_SECONDS`. The container uses only `PresignedUrlStorage` — zero S3 / DB credentials (`INV-004`).
- **Auto compute policy** (`compute_policy.py`): `auto` picks remote GPU for `SCRIPT` plugins and deep `BUILTIN` models (framework from `BUILTIN_MODEL_CATALOG`) using DL/graph keywords (`torch`, `tensorflow`, `gnn`, `pyg`, `dgl`, ...), remote CPU when `row_count >= USFDS_AUTO_COMPUTE_ROW_THRESHOLD`, else local. When `USFDS_MODAL_GPU_TYPE=""`, `ModalTrainingProvider.supported_tiers` omits `"gpu"` and explicit GPU requests fail fast with `400` (`ISS-086`) <!-- [26-12-26] -->. Routing values are candidates for system metadata (`P-01`, `ISS-058`).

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
    else Remote (Modal, async_remote_submit=True)
        Disp->>S3: stage remote_job_spec.json
        API-->>Poll: commit PENDING + notify_remote_poller()
        Poll->>Exec: submit_pending_once() -> spawn [0 DB session]
        loop every 15 s (3-phase DB hygiene)
            Poll->>Exec: poll(external_job_id) [no DB session]
            Exec-->>Poll: COMPLETED + TrainingRunResult
            Poll->>API: apply_remote_status() -> ModelVersion(CANDIDATE)
        end
    end
```

- **`ModelStatus`, `TrainingRunStatus`, `ModelVersionStatus`:** canonical transitions & archive guards (`POST /api/v1/training/models/{id}/{archive,unarchive}`, `POST /api/v1/training/models/{mid}/versions/{vid}/{archive,unarchive}`, `model:archive`) live in [`02-data-and-lifecycle-flows.md`](../02-data-and-lifecycle-flows.md#4-state-machines) and `INV-011`. `RemoteTrainingPoller` is the sole background writer for remote runs (running independent `_run_submit_loop` and `_run_loop` tasks; `GET /api/v1/training/runs/{run_id}` is pure-read, `INV-008`). Modal GPU payment/quota `InvalidError` raises `RemoteComputeProviderError` (marking the run `FAILED` with actionable Vietnamese guidance, or retrying on CPU only when `USFDS_MODAL_ALLOW_CPU_FALLBACK=true`, `ISS-085`, `ISS-086`) <!-- [26-12-26] -->.

## 5. Known traps & code / spec map
- Remote runs can upload only the pre-signed file names; any extra plugin file must live inside `model_bundle.zip`.
- Deep built-ins pin `torch==2.10.0` and `torch-geometric>=2.5.0,<3.0.0` consistently across `pyproject.toml`, Dockerfiles, and `modal_images.py` (to prevent `torch 2.16.0` removing `torch.jit.script`, `ISS-081`) <!-- [26-12-26] -->; they are required wherever deep models train **or score** (server, worker, Modal `dl-*` profiles). Context at scoring time is the scored batch only (no persisted user history); `cnn`, `gnn_*` require `user_id` + `timestamp`.
- `IRemoteComputeProvider` is still training-specific; other job types cannot run remotely yet (`ISS-056`, draft epic [`.plan/remote_compute_multi_workload.md`](../../../.plan/remote_compute_multi_workload.md)).
- **Code:** `usfds-core/src/usfds_core/services/training/` (incl. `remote_entrypoint.py`, `models/builtin_catalog.py`, `models/deep/`), `usfds-infra/src/usfds_infra/compute/{modal_provider,modal_images}.py`, `usfds-server/src/usfds_server/{routers/training_router.py,services/remote_poller.py}`, `usfds-worker/src/usfds_worker/handlers.py` (`handle_training_run`, `handle_plugin_dry_run`).
- **Spec:** [`detection/training/suc-spec.md`](../../features/detection/training/suc-spec.md), [`detection/training/model_plugin/design.md`](../../features/detection/training/model_plugin/design.md).
