"""FastAPI dependency providers for automated Label Feedback Loop & System Config (ISS-070)."""
from fastapi import Depends
from sqlalchemy.orm import Session

from usfds_core.services.feedback import LabelFeedbackConfigService, LabelFeedbackSyncService
from usfds_infra.database import (
	SqlLabelFeedbackJobRepository,
	SqlSystemColumnMetadataRepository,
	SqlSystemSettingsRepository,
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteTrainingRunRepository,
)
from usfds_infra.database.case_repositories import SqliteAuditRepository, SqliteCaseRepository
from usfds_infra.feedback import DuckDBLabelFeedbackMaterializer
from usfds_infra.storage.local_storage import LocalFileStorage
from usfds_server.dependencies import get_db, get_storage
from usfds_server.providers.repos import (
	get_artifact_repo,
	get_dataset_repo,
	get_detection_job_repo,
	get_label_feedback_job_repo,
	get_model_version_repo,
	get_project_repo,
	get_system_metadata_repo,
	get_system_settings_repo,
	get_training_run_repo,
)


def get_label_feedback_config_service(
	settings_repo: SqlSystemSettingsRepository = Depends(get_system_settings_repo),
) -> LabelFeedbackConfigService:
	return LabelFeedbackConfigService(settings_repo=settings_repo)


def get_label_feedback_sync_service(
	db: Session = Depends(get_db),
	dataset_repo: SqliteDatasetRepository = Depends(get_dataset_repo),
	artifact_repo: SqliteDatasetArtifactRepository = Depends(get_artifact_repo),
	feedback_job_repo: SqlLabelFeedbackJobRepository = Depends(get_label_feedback_job_repo),
	config_service: LabelFeedbackConfigService = Depends(get_label_feedback_config_service),
	detection_job_repo: SqliteDetectionJobRepository = Depends(get_detection_job_repo),
	metadata_repo: SqlSystemColumnMetadataRepository = Depends(get_system_metadata_repo),
	model_version_repo: SqliteModelVersionRepository = Depends(get_model_version_repo),
	training_run_repo: SqliteTrainingRunRepository = Depends(get_training_run_repo),
	project_repo: SqliteProjectRepository = Depends(get_project_repo),
	storage: LocalFileStorage = Depends(get_storage),
) -> LabelFeedbackSyncService:
	return LabelFeedbackSyncService(
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		feedback_job_repo=feedback_job_repo,
		config_service=config_service,
		file_storage=storage,
		materializer=DuckDBLabelFeedbackMaterializer(storage),
		detection_job_repo=detection_job_repo,
		case_repo=SqliteCaseRepository(db),
		audit_repo=SqliteAuditRepository(db),
		metadata_repo=metadata_repo,
		model_version_repo=model_version_repo,
		training_run_repo=training_run_repo,
		project_repo=project_repo,
	)


__all__ = [
	"get_label_feedback_config_service",
	"get_label_feedback_sync_service",
]
