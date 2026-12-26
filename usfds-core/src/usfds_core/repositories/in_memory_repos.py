from usfds_core.domain.entities.detection import Deployment, DetectionJob, Pipeline
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.pipeline_repo import IPipelineRepository
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.domain.entities.system import Project
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_rule_repo import IRuleRepository, IRuleVersionRepository

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
    DatasetRole,
    DatasetStatus,
    FeatureSetStatus,
    FeatureStatus,
    InvestigationStatus,
    ModelStatus,
    ModelVersionStatus,
    ProjectStatus,
    RuleStatus,
)
from usfds_core.domain.entities.investigation import InvestigationCase
from usfds_core.domain.entities.model import Model, ModelVersion, RunDataset, TrainingRun
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_investigation_repo import IInvestigationRepository
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.repositories.base_model_version_repo import IModelVersionRepository
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_core.domain.entities.enums import (
    DeploymentEnvironment,
    DeploymentStatus,
    PipelineStage,
)


class InMemoryModelRepository(IModelRepository):
    """In-memory store for models."""

    def __init__(self):
        self._models: Dict[UUID, Model] = {}

    def save(self, model: Model) -> Model:
        self._models[model.model_id] = model
        return model

    def get_by_id(self, model_id: UUID) -> Optional[Model]:
        return self._models.get(model_id)

    def list_models(
        self,
        include_archived: bool = False,
        status: Optional[Union[ModelStatus, str]] = None,
    ) -> List[Model]:
        res = list(self._models.values())
        if status is not None:
            st_val = status.value if hasattr(status, "value") else str(status)
            res = [
                m for m in res
                if (m.status.value if hasattr(m.status, "value") else str(m.status)) == st_val
            ]
        elif not include_archived:
            res = [
                m for m in res
                if (m.status.value if hasattr(m.status, "value") else str(m.status)) != ModelStatus.ARCHIVED.value
            ]
        return res


class InMemoryTrainingRunRepository(ITrainingRunRepository):
    """In-memory store for training runs and run-dataset links."""

    def __init__(self):
        self._runs: Dict[UUID, TrainingRun] = {}
        self._links: List[RunDataset] = []

    def save(self, run: TrainingRun) -> TrainingRun:
        self._runs[run.run_id] = run
        return run

    def get_by_id(self, run_id: UUID) -> Optional[TrainingRun]:
        return self._runs.get(run_id)

    def link_dataset(
        self,
        run_id: UUID,
        dataset_artifact_id: UUID,
        dataset_role: Union[DatasetRole, str] = DatasetRole.TRAIN,
        sample_count: Optional[int] = None,
        usage_percentage: Optional[float] = None,
    ) -> RunDataset:
        link = RunDataset(
            run_id=run_id,
            dataset_artifact_id=dataset_artifact_id,
            dataset_role=dataset_role,
            sample_count=sample_count,
            usage_percentage=usage_percentage,
        )
        self._links.append(link)
        return link

    def get_linked_datasets(self, run_id: UUID) -> List[RunDataset]:
        return [l for l in self._links if l.run_id == run_id]

    def list_by_model(self, model_id: UUID) -> List[TrainingRun]:
        return [r for r in self._runs.values() if r.model_id == model_id]

    def list_active_by_artifact_ids(self, artifact_ids: List[UUID]) -> List[TrainingRun]:
        if not artifact_ids:
            return []
        target_ids = set(artifact_ids)
        linked_run_ids = {l.run_id for l in self._links if l.dataset_artifact_id in target_ids}
        return [
            r for r in self._runs.values()
            if r.run_id in linked_run_ids
            and (r.status.value if hasattr(r.status, "value") else str(r.status)) in ("PENDING", "RUNNING")
        ]

    def list_active_by_project(self, project_id: UUID) -> List[TrainingRun]:
        return [
            r for r in self._runs.values()
            if getattr(r, "project_id", None) == project_id
            and (r.status.value if hasattr(r.status, "value") else str(r.status)) in ("PENDING", "RUNNING")
        ]

    def list_active_remote_runs(self) -> List[TrainingRun]:
        return [
            r for r in self._runs.values()
            if (r.status.value if hasattr(r.status, "value") else str(r.status)) == "RUNNING"
            and r.external_job_id is not None
        ]

    def list_pending_remote_runs(self) -> List[TrainingRun]:
        result: List[TrainingRun] = []
        for r in self._runs.values():
            status_str = r.status.value if hasattr(r.status, "value") else str(r.status)
            if status_str != "PENDING" or r.external_job_id is not None:
                continue
            target = (r.compute_target or "").strip().lower()
            meta = r.compute_metadata if isinstance(r.compute_metadata, dict) else {}
            if target not in ("", "local", "worker") and meta.get("provider"):
                result.append(r)
        return result


class InMemoryModelVersionRepository(IModelVersionRepository):
    """In-memory store for model versions."""

    def __init__(self):
        self._versions: Dict[UUID, ModelVersion] = {}

    def save(self, version: ModelVersion) -> ModelVersion:
        from usfds_core.repositories.base_model_version_repo import (
            DuplicateModelVersionError,
            DuplicateRunModelVersionError,
        )

        for existing in self._versions.values():
            if (
                version.run_id is not None
                and existing.run_id == version.run_id
                and existing.version_id != version.version_id
            ):
                raise DuplicateRunModelVersionError(
                    f"ModelVersion already exists for training run {version.run_id}."
                )
            if (
                existing.project_id == version.project_id
                and existing.model_id == version.model_id
                and existing.semver == version.semver
                and existing.version_id != version.version_id
            ):
                raise DuplicateModelVersionError(
                    f"ModelVersion '{version.semver}' already exists for model {version.model_id} "
                    f"in project {version.project_id}."
                )
        self._versions[version.version_id] = version
        return version

    def get_by_id(self, version_id: UUID) -> Optional[ModelVersion]:
        return self._versions.get(version_id)

    def get_by_run_id(self, run_id: UUID) -> Optional[ModelVersion]:
        for existing in self._versions.values():
            if existing.run_id == run_id:
                return existing
        return None

    @staticmethod
    def _matches_scope(
        version: ModelVersion,
        model_id: UUID,
        project_id: Optional[UUID],
        scope_to_project: bool,
    ) -> bool:
        if version.model_id != model_id:
            return False
        if scope_to_project or project_id is not None:
            return version.project_id == project_id
        return True

    def get_latest_version(
        self,
        model_id: UUID,
        project_id: Optional[UUID] = None,
        *,
        scope_to_project: bool = False,
    ) -> Optional[ModelVersion]:
        from usfds_core.repositories.base_model_version_repo import parse_version_sort_key

        model_versions = [
            v for v in self._versions.values()
            if self._matches_scope(v, model_id, project_id, scope_to_project)
        ]
        if not model_versions:
            return None
        return max(
            model_versions,
            key=lambda v: (parse_version_sort_key(v.semver), v.registered_at),
        )

    def list_by_model(
        self,
        model_id: UUID,
        project_id: Optional[UUID] = None,
        *,
        scope_to_project: bool = False,
        include_archived: bool = False,
        status: Optional[Union[ModelVersionStatus, str]] = None,
    ) -> List[ModelVersion]:
        from usfds_core.repositories.base_model_version_repo import parse_version_sort_key

        filtered = [
            v for v in self._versions.values()
            if self._matches_scope(v, model_id, project_id, scope_to_project)
        ]
        if status is not None:
            st_val = status.value if hasattr(status, "value") else str(status)
            filtered = [
                v for v in filtered
                if (v.status.value if hasattr(v.status, "value") else str(v.status)) == st_val
            ]
        elif not include_archived:
            filtered = [
                v for v in filtered
                if (v.status.value if hasattr(v.status, "value") else str(v.status)) != ModelVersionStatus.ARCHIVED.value
            ]
        return sorted(
            filtered,
            key=lambda v: (parse_version_sort_key(v.semver), v.registered_at),
            reverse=True,
        )


class InMemoryDatasetRepository(IDatasetRepository):
    """In-memory store for datasets."""

    def __init__(self):
        self._datasets: Dict[UUID, Dataset] = {}

    def save(self, dataset: Dataset) -> Dataset:
        self._datasets[dataset.dataset_id] = dataset
        return dataset

    def get_by_id(self, dataset_id: UUID) -> Optional[Dataset]:
        return self._datasets.get(dataset_id)

    def get_by_name(self, project_id: UUID, dataset_name: str) -> Optional[Dataset]:
        for d in self._datasets.values():
            if d.project_id == project_id and d.dataset_name == dataset_name:
                return d
        return None

    def list_by_project(
        self,
        project_id: UUID,
        include_archived: bool = False,
    ) -> List[Dataset]:
        res = [d for d in self._datasets.values() if d.project_id == project_id]
        if not include_archived:
            res = [
                d for d in res
                if (d.status.value if hasattr(d.status, "value") else str(d.status)) != DatasetStatus.ARCHIVED.value
            ]
        return res

    def list_all(
        self,
        project_id: Optional[UUID] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
        status: Optional[Union[DatasetStatus, str]] = None,
        purpose: Optional[Any] = None,
        readiness: Optional[Any] = None,
    ) -> List[Dataset]:
        res = list(self._datasets.values())
        if project_id:
            res = [d for d in res if d.project_id == project_id]
        if status is not None:
            st_val = status.value if hasattr(status, "value") else str(status)
            res = [
                d for d in res
                if (d.status.value if hasattr(d.status, "value") else str(d.status)) == st_val
            ]
        elif not include_archived:
            res = [
                d for d in res
                if (d.status.value if hasattr(d.status, "value") else str(d.status)) != DatasetStatus.ARCHIVED.value
            ]
        if purpose is not None:
            p_val = purpose.value if hasattr(purpose, "value") else str(purpose)
            res = [
                d for d in res
                if (d.dataset_purpose.value if hasattr(d.dataset_purpose, "value") else str(d.dataset_purpose)) == p_val
            ]
        if readiness is not None:
            r_val = readiness.value if hasattr(readiness, "value") else str(readiness)
            res = [
                d for d in res
                if (d.training_readiness.value if hasattr(d.training_readiness, "value") else str(d.training_readiness)) == r_val
            ]
        if search:
            lower_s = search.lower()
            res = [
                d for d in res
                if (d.dataset_name and lower_s in d.dataset_name.lower())
                or (d.display_name and lower_s in d.display_name.lower())
                or (d.description and lower_s in d.description.lower())
            ]
        return res

    def delete(self, dataset_id: UUID) -> bool:
        if dataset_id in self._datasets:
            del self._datasets[dataset_id]
            return True
        return False


class InMemoryDatasetArtifactRepository(IDatasetArtifactRepository):
    """In-memory store for dataset artifacts."""

    def __init__(self):
        self._artifacts: Dict[UUID, DatasetArtifact] = {}

    def save(self, artifact: DatasetArtifact) -> DatasetArtifact:
        self._artifacts[artifact.artifact_id] = artifact
        return artifact

    def get_by_id(self, artifact_id: UUID) -> Optional[DatasetArtifact]:
        return self._artifacts.get(artifact_id)

    def list_by_dataset(self, dataset_id: UUID) -> List[DatasetArtifact]:
        return [a for a in self._artifacts.values() if a.dataset_id == dataset_id]

class InMemoryPipelineRepository(IPipelineRepository):
    """In-memory store for Pipeline domain entities."""

    def __init__(
        self,
        pipelines: Optional[Dict[UUID, Pipeline]] = None,
        default_pipeline: Optional[Pipeline] = None,
        use_storage_fallback: bool = True,
    ):
        self._pipelines: Dict[UUID, Pipeline] = pipelines or {}
        self._default_pipeline = default_pipeline
        self._use_storage_fallback = use_storage_fallback

    def register_pipeline(self, deployment_id: UUID, pipeline: Pipeline) -> None:
        """Register a pipeline for a specific deployment ID (useful for testing)."""
        self._pipelines[deployment_id] = pipeline

    def get_by_deployment_id(
        self,
        deployment_id: UUID,
    ) -> Optional[Pipeline]:
        """Retrieve pipeline by deployment ID. Falls back to default pipeline if configured."""
        if deployment_id in self._pipelines:
            return self._pipelines[deployment_id]
        if self._default_pipeline is not None:
            return self._default_pipeline
        if self._use_storage_fallback:
            return self._build_default_storage_pipeline(deployment_id)
        return None

    @staticmethod
    def _build_default_storage_pipeline(deployment_id: UUID) -> Pipeline:
        """Constructs a default Pipeline pointing to the existing test artifacts in storage_output."""

        raw_artifact = DatasetArtifact(
            artifact_id=UUID("2a1f0a2e-4b4e-4e44-8fa2-0d19f182c111"),
            dataset_id=UUID("4b917316-bdb2-4dbc-b64c-fa49264326d4"),
            storage_path="datasets/e-commerce-fraud-detection-dataset",
            output_paths={"raw": "datasets/e-commerce-fraud-detection-dataset/raw.csv"},
            pipeline_stage=PipelineStage.RAW,
        )

        mapped_artifact = DatasetArtifact(
            artifact_id=UUID("8c5e3f1a-6d2b-4c5e-9f3a-1e2d3c4b5a6f"),
            dataset_id=UUID("4b917316-bdb2-4dbc-b64c-fa49264326d4"),
            parent_artifact_id=raw_artifact.artifact_id,
            storage_path="datasets/e-commerce-fraud-detection-dataset",
            output_paths={"mapped": "datasets/e-commerce-fraud-detection-dataset/mapped.csv"},
            pipeline_stage=PipelineStage.MAPPED,
            validation_report={
                "column_mapping": {
                    "transaction_id": "event_id",
                    "transaction_time": "timestamp",
                    "amount": "amount",
                    "user_id": "user_id",
                    "account_age_days": "account_age_days",
                    "total_transactions_user": "total_transactions_user",
                    "avg_amount_user": "avg_amount_user",
                    "country": "country",
                    "bin_country": "bin_country",
                    "channel": "channel",
                    "merchant_category": "merchant_category",
                    "promo_used": "promo_used",
                    "avs_match": "avs_match",
                    "cvv_result": "cvv_result",
                    "three_ds_flag": "three_ds_flag",
                    "shipping_distance_km": "shipping_distance_km",
                    "is_fraud": "label",
                }
            },
            schema_snapshot={
                "event_id": "int64",
                "user_id": "int64",
                "account_age_days": "int64",
                "total_transactions_user": "int64",
                "avg_amount_user": "float64",
                "amount": "float64",
                "country": "object",
                "bin_country": "object",
                "channel": "object",
                "merchant_category": "object",
                "promo_used": "int64",
                "avs_match": "int64",
                "cvv_result": "int64",
                "three_ds_flag": "int64",
                "timestamp": "object",
                "shipping_distance_km": "float64",
                "label": "int64",
            },
        )

        fe_artifact = DatasetArtifact(
            artifact_id=UUID("688f3d5a-b5c7-404f-ace5-ab1f224cfe67"),
            dataset_id=UUID("4b917316-bdb2-4dbc-b64c-fa49264326d4"),
            parent_artifact_id=mapped_artifact.artifact_id,
            storage_path="datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/688f3d5a-b5c7-404f-ace5-ab1f224cfe67",
            output_paths={
                "train": "datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/688f3d5a-b5c7-404f-ace5-ab1f224cfe67/train_enriched.parquet",
                "test": "datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/688f3d5a-b5c7-404f-ace5-ab1f224cfe67/test_enriched.parquet",
                "fitted_engineers": "datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/688f3d5a-b5c7-404f-ace5-ab1f224cfe67/fitted_feature_engineers.joblib",
            },
            pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
        )

        preprocessed_artifact = DatasetArtifact(
            artifact_id=UUID("170d15cd-4c67-44cc-988e-6f78c44bf1cc"),
            dataset_id=UUID("4b917316-bdb2-4dbc-b64c-fa49264326d4"),
            parent_artifact_id=fe_artifact.artifact_id,
            storage_path="datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/170d15cd-4c67-44cc-988e-6f78c44bf1cc",
            output_paths={
                "train": "datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/170d15cd-4c67-44cc-988e-6f78c44bf1cc/train_processed.parquet",
                "test": "datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/170d15cd-4c67-44cc-988e-6f78c44bf1cc/test_processed.parquet",
                "pipeline": "datasets/4b917316-bdb2-4dbc-b64c-fa49264326d4/artifacts/170d15cd-4c67-44cc-988e-6f78c44bf1cc/fitted_pipeline.joblib",
            },
            pipeline_stage=PipelineStage.PRE_PROCESSED,
        )

        model_version = ModelVersion(
            version_id=UUID("e4a3b2c1-0d9e-4f8a-7b6c-5d4e3f2a1b0c"),
            model_id=UUID("10a10637-3ae8-4341-9ef0-064859398c89"),
            run_id=UUID("cc3352ac-a621-482d-81b4-2f8d03bc716d"),
            semver="1.0.0",
            artifact_uri="models/10a10637-3ae8-4341-9ef0-064859398c89/runs/cc3352ac-a621-482d-81b4-2f8d03bc716d/model.joblib",
        )

        deployment = Deployment(
            deployment_id=deployment_id,
            version_id=model_version.version_id,
            deployment_name="ecommerce-fraud-detection",
            environment=DeploymentEnvironment.PRODUCTION,
            status=DeploymentStatus.RUNNING,
        )

        return Pipeline(
            raw_dataset_artifact=raw_artifact,
            mapped_dataset_artifact=mapped_artifact,
            feature_engineered_dataset_artifact=fe_artifact,
            preprocessed_dataset_artifact=preprocessed_artifact,
            model_version=model_version,
            deployment=deployment,
        )


class InMemoryDetectionJobRepository(IDetectionJobRepository):
    """In-memory store for detection jobs."""

    def __init__(self):
        self._jobs: Dict[UUID, DetectionJob] = {}

    def save(self, job: DetectionJob) -> DetectionJob:
        self._jobs[job.job_id] = job
        return job

    def get_by_id(self, job_id: UUID) -> Optional[DetectionJob]:
        return self._jobs.get(job_id)

    def list_by_deployment(self, deployment_id: UUID) -> List[DetectionJob]:
        return [j for j in self._jobs.values() if j.deployment_id == deployment_id]

    def list_by_project(self, project_id: UUID) -> List[DetectionJob]:
        return [j for j in self._jobs.values() if j.project_id == project_id]

    def list_active_by_target_artifact_ids(self, artifact_ids: List[UUID]) -> List[DetectionJob]:
        if not artifact_ids:
            return []
        target_ids = set(artifact_ids)
        return [
            j for j in self._jobs.values()
            if j.target_artifact_id in target_ids
            and (j.status.value if hasattr(j.status, "value") else str(j.status)) in ("PENDING", "RUNNING")
        ]

    def get_by_idempotency_key(self, project_id: UUID, idempotency_key: str) -> Optional[DetectionJob]:
        for j in self._jobs.values():
            if j.project_id == project_id and j.idempotency_key == idempotency_key:
                return j
        return None

    def find_active_duplicate(self, project_id: UUID, policy_fingerprint: str) -> Optional[DetectionJob]:
        for j in self._jobs.values():
            status_str = j.status.value if hasattr(j.status, "value") else str(j.status)
            if (
                j.project_id == project_id
                and j.policy_fingerprint == policy_fingerprint
                and status_str in ("PENDING", "RUNNING")
            ):
                return j
        return None


class InMemoryRuleRepository(IRuleRepository):
    """In-memory store for rules."""

    def __init__(self):
        self._rules: Dict[UUID, Rule] = {}

    def save(self, rule: Rule) -> Rule:
        self._rules[rule.rule_id] = rule
        return rule

    def get_by_id(self, rule_id: UUID) -> Optional[Rule]:
        return self._rules.get(rule_id)

    def get_by_code(self, project_id: UUID, rule_code: str) -> Optional[Rule]:
        for r in self._rules.values():
            if r.project_id == project_id and r.rule_code == rule_code:
                return r
        return None

    def list_by_project(
        self,
        project_id: UUID,
        include_archived: bool = False,
    ) -> List[Rule]:
        res = [r for r in self._rules.values() if r.project_id == project_id]
        if not include_archived:
            res = [
                r for r in res
                if (r.status.value if hasattr(r.status, "value") else str(r.status)) != RuleStatus.ARCHIVED.value
            ]
        return res

    def delete(self, rule_id: UUID) -> bool:
        if rule_id in self._rules:
            del self._rules[rule_id]
            return True
        return False


class InMemoryRuleVersionRepository(IRuleVersionRepository):
    """In-memory store for rule versions."""

    def __init__(self):
        self._versions: Dict[UUID, RuleVersion] = {}

    def save(self, version: RuleVersion) -> RuleVersion:
        self._versions[version.rule_version_id] = version
        return version

    def get_by_id(self, rule_version_id: UUID) -> Optional[RuleVersion]:
        return self._versions.get(rule_version_id)

    def get_latest_version(self, rule_id: UUID) -> Optional[RuleVersion]:
        versions = [v for v in self._versions.values() if v.rule_id == rule_id]
        if not versions:
            return None
        return max(versions, key=lambda v: v.version_number)

    def list_by_rule(self, rule_id: UUID) -> List[RuleVersion]:
        versions = [v for v in self._versions.values() if v.rule_id == rule_id]
        return sorted(versions, key=lambda v: v.version_number)


class InMemoryProjectRepository(IProjectRepository):
    """In-memory store for projects."""

    def __init__(self):
        self._projects: Dict[UUID, Project] = {}

    def save(self, project: Project) -> Project:
        self._projects[project.project_id] = project
        return project

    def get_by_id(self, project_id: UUID) -> Optional[Project]:
        return self._projects.get(project_id)

    def get_by_id_for_update(self, project_id: UUID) -> Optional[Project]:
        return self.get_by_id(project_id)

    def get_by_name(self, user_id: UUID, project_name: str) -> Optional[Project]:
        for p in self._projects.values():
            if p.user_id == user_id and p.project_name.lower() == project_name.lower():
                return p
        return None

    def list_all(
        self,
        user_id: Optional[UUID] = None,
        status: Optional[Union[ProjectStatus, str]] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
    ) -> List[Project]:
        res = list(self._projects.values())
        if user_id:
            res = [p for p in res if p.user_id == user_id]
        if status:
            status_val = status.value if hasattr(status, "value") else str(status)
            res = [
                p for p in res
                if (p.status.value if hasattr(p.status, "value") else str(p.status)) == status_val
            ]
        elif not include_archived:
            res = [
                p for p in res
                if (p.status.value if hasattr(p.status, "value") else str(p.status)) != ProjectStatus.ARCHIVED.value
            ]
        if search:
            lower_s = search.lower()
            res = [
                p for p in res
                if (p.project_name and lower_s in p.project_name.lower())
                or (p.description and lower_s in p.description.lower())
            ]
        return sorted(res, key=lambda p: p.created_at, reverse=True)

    def delete(self, project_id: UUID) -> bool:
        if project_id in self._projects:
            del self._projects[project_id]
            return True
        return False


class InMemoryInvestigationRepository(IInvestigationRepository):
    """In-memory store for investigation cases."""

    def __init__(self):
        self._cases: Dict[UUID, InvestigationCase] = {}

    def save_case(self, case: InvestigationCase) -> InvestigationCase:
        self._cases[case.case_id] = case
        return case

    def get_case_by_id(self, case_id: UUID) -> Optional[InvestigationCase]:
        return self._cases.get(case_id)

    def get_case_by_event_id(self, event_id: int) -> Optional[InvestigationCase]:
        for c in self._cases.values():
            if c.event_id == event_id:
                return c
        return None

    def list_cases(
        self,
        project_id: Optional[UUID] = None,
        status: Optional[InvestigationStatus] = None,
        limit: int = 50,
    ) -> List[InvestigationCase]:
        res = list(self._cases.values())
        if project_id:
            res = [c for c in res if c.project_id == project_id]
        if status:
            st_val = status.value if hasattr(status, "value") else str(status)
            res = [
                c for c in res
                if (c.status.value if hasattr(c.status, "value") else str(c.status)) == st_val
            ]
        res.sort(key=lambda c: c.created_at, reverse=True)
        return res[:limit]

    def get_transaction_record(self, event_id: int) -> Optional[Dict[str, Any]]:
        return None

    def get_user_transaction_history(self, user_id: int, limit: int = 100) -> List[Dict[str, Any]]:
        return []

    def search_correlated_transactions(
        self, criteria: Dict[str, Any], limit: int = 10
    ) -> List[Dict[str, Any]]:
        return []


class InMemoryFeatureRepository:
    """In-memory Feature repository for pure core unit/integration tests."""

    def __init__(self) -> None:
        self._features: Dict[UUID, Any] = {}
        self._artifact_features: Dict[UUID, List[Any]] = {}

    def save(self, feature: Any) -> Any:
        self._features[feature.feature_id] = feature
        return feature

    def get_by_id(self, feature_id: UUID) -> Optional[Any]:
        return self._features.get(feature_id)

    def get_by_key(self, project_id: Optional[UUID], feature_key: str) -> Optional[Any]:
        for f in self._features.values():
            if f.project_id == project_id and f.feature_key == feature_key:
                return f
        return None

    def list_by_project(
        self,
        project_id: Optional[UUID],
        include_builtin: bool = True,
        megafamily: Optional[str] = None,
        status: Optional[str] = None,
        include_archived: bool = False,
    ) -> List[Any]:
        out = []
        for f in self._features.values():
            if project_id is None:
                if f.project_id is not None:
                    continue
            else:
                if f.project_id != project_id and not (include_builtin and f.project_id is None):
                    continue
            if megafamily:
                mf = f.megafamily.value if hasattr(f.megafamily, "value") else str(f.megafamily)
                if mf != str(megafamily):
                    continue
            st = f.status.value if hasattr(f.status, "value") else str(f.status)
            if status:
                if st != str(status):
                    continue
            elif not include_archived and st == FeatureStatus.ARCHIVED.value:
                continue
            out.append(f)
        return sorted(out, key=lambda x: (0 if x.project_id is None else 1, x.feature_key))

    def list_by_ids(self, feature_ids: List[UUID]) -> List[Any]:
        id_set = set(feature_ids)
        return [f for f in self._features.values() if f.feature_id in id_set]

    def list_dependents(self, feature_id: UUID) -> List[Any]:
        return [
            f for f in self._features.values()
            if feature_id in (getattr(f, "depends_on_feature_ids", None) or [])
        ]

    def delete(self, feature_id: UUID) -> bool:
        return self._features.pop(feature_id, None) is not None

    def record_artifact_features(self, artifact_id: UUID, links: List[Any]) -> None:
        self._artifact_features[artifact_id] = list(links)

    def list_artifact_features(self, artifact_id: UUID) -> List[Any]:
        return list(self._artifact_features.get(artifact_id, []))


class InMemoryFeatureSetRepository:
    """In-memory FeatureSet repository for pure core unit/integration tests."""

    def __init__(self) -> None:
        self._sets: Dict[UUID, Any] = {}
        self._artifact_sets: Dict[UUID, List[UUID]] = {}

    def save(self, feature_set: Any) -> Any:
        self._sets[feature_set.feature_set_id] = feature_set
        return feature_set

    def get_by_id(self, feature_set_id: UUID) -> Optional[Any]:
        return self._sets.get(feature_set_id)

    def get_by_key(self, project_id: Optional[UUID], set_key: str) -> Optional[Any]:
        for fs in self._sets.values():
            if fs.project_id == project_id and fs.set_key == set_key:
                return fs
        return None

    def list_by_project(
        self,
        project_id: Optional[UUID],
        include_builtin: bool = True,
        include_archived: bool = False,
        status: Optional[str] = None,
    ) -> List[Any]:
        out = []
        for fs in self._sets.values():
            if project_id is None:
                if fs.project_id is not None:
                    continue
            else:
                if fs.project_id != project_id and not (include_builtin and fs.project_id is None):
                    continue
            st = fs.status.value if hasattr(fs.status, "value") else str(fs.status)
            if status:
                if st != str(status):
                    continue
            elif not include_archived and st == FeatureSetStatus.ARCHIVED.value:
                continue
            out.append(fs)
        return sorted(out, key=lambda x: (0 if x.project_id is None else 1, x.set_key))

    def list_by_ids(self, feature_set_ids: List[UUID]) -> List[Any]:
        id_set = set(feature_set_ids)
        return [fs for fs in self._sets.values() if fs.feature_set_id in id_set]

    def list_sets_containing_feature(self, feature_id: UUID) -> List[Any]:
        return [
            fs for fs in self._sets.values()
            if feature_id in (getattr(fs, "feature_ids", None) or [])
        ]

    def delete(self, feature_set_id: UUID) -> bool:
        return self._sets.pop(feature_set_id, None) is not None

    def record_artifact_feature_sets(self, artifact_id: UUID, feature_set_ids: List[UUID]) -> None:
        self._artifact_sets[artifact_id] = list(feature_set_ids)

    def list_artifact_feature_sets(self, artifact_id: UUID) -> List[UUID]:
        return list(self._artifact_sets.get(artifact_id, []))
