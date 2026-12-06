"""Repository providers for every domain (pure: depend only on get_db). Append new repo getters here (26-11-14, ISS-026)."""
from fastapi import Depends
from sqlalchemy.orm import Session
from usfds_infra.database import (
	SqlCustomReportRepository,
	SqlFeatureRepository,
	SqlFeatureSetRepository,
	SqlGraphSyncRepository,
	SqlLabelFeedbackJobRepository,
	SqlOlapSyncRepository,
	SqlSystemSettingsRepository,
	SqlSystemColumnMetadataRepository,
	SqlSystemConfigRepository,
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteRuleRepository,
	SqliteRuleVersionRepository,
	SqliteTrainingRunRepository,
)
from usfds_infra.database.case_repositories import SqliteAuditRepository, SqliteBlacklistRepository, SqliteCaseRepository
from usfds_server.dependencies import get_db


def get_dataset_repo(session: Session = Depends(get_db)) -> SqliteDatasetRepository:
    return SqliteDatasetRepository(session)


def get_artifact_repo(session: Session = Depends(get_db)) -> SqliteDatasetArtifactRepository:
    return SqliteDatasetArtifactRepository(session)


def get_detection_job_repo(session: Session = Depends(get_db)) -> SqliteDetectionJobRepository:
	return SqliteDetectionJobRepository(session)


def get_case_repo(session: Session = Depends(get_db)) -> SqliteCaseRepository:
	return SqliteCaseRepository(session)


def get_blacklist_repo(session: Session = Depends(get_db)) -> SqliteBlacklistRepository:
	return SqliteBlacklistRepository(session)


def get_audit_repo(session: Session = Depends(get_db)) -> SqliteAuditRepository:
	return SqliteAuditRepository(session)


def _unused_legacy_case_repo(session: Session = Depends(get_db)) -> SqliteCaseRepository:
    return SqliteCaseRepository(session)


def get_project_repo(session: Session = Depends(get_db)) -> SqliteProjectRepository:
    return SqliteProjectRepository(session)


def get_rule_repo(session: Session = Depends(get_db)) -> SqliteRuleRepository:
    return SqliteRuleRepository(session)


def get_rule_version_repo(session: Session = Depends(get_db)) -> SqliteRuleVersionRepository:
    return SqliteRuleVersionRepository(session)


def get_model_repo(session: Session = Depends(get_db)) -> SqliteModelRepository:
    return SqliteModelRepository(session)


def get_model_version_repo(session: Session = Depends(get_db)) -> SqliteModelVersionRepository:
    return SqliteModelVersionRepository(session)


def get_training_run_repo(session: Session = Depends(get_db)) -> SqliteTrainingRunRepository:
	return SqliteTrainingRunRepository(session)


def get_system_metadata_repo(session: Session = Depends(get_db)) -> SqlSystemColumnMetadataRepository:
	return SqlSystemColumnMetadataRepository(session)


def get_feature_repo(session: Session = Depends(get_db)) -> SqlFeatureRepository:
	return SqlFeatureRepository(session)


def get_feature_set_repo(session: Session = Depends(get_db)) -> SqlFeatureSetRepository:
	return SqlFeatureSetRepository(session)


def get_graph_sync_repo(session: Session = Depends(get_db)) -> SqlGraphSyncRepository:
	return SqlGraphSyncRepository(session)


def get_olap_sync_repo(session: Session = Depends(get_db)) -> SqlOlapSyncRepository:
	return SqlOlapSyncRepository(session)


def get_custom_report_repo(session: Session = Depends(get_db)) -> SqlCustomReportRepository:
	return SqlCustomReportRepository(session)


# --- ISS-070 pluggable data source ingestion ---------------------------------------------------------------
def get_system_settings_repo(session: Session = Depends(get_db)) -> SqlSystemSettingsRepository:
	return SqlSystemSettingsRepository(session)


def get_system_config_repo(session: Session = Depends(get_db)) -> SqlSystemConfigRepository:
	return SqlSystemConfigRepository(session)


def get_label_feedback_job_repo(session: Session = Depends(get_db)) -> SqlLabelFeedbackJobRepository:
	return SqlLabelFeedbackJobRepository(session)
