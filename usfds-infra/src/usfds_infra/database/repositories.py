"""Compatibility shim: repositories now live in `usfds_infra.database.repos.<domain>` (split 26-11-14, ISS-026).

New repositories go into a new or existing `repos/<domain>.py`; then append the import below (append-only hot spot).
"""
from usfds_infra.database.repos.project import SqliteProjectRepository
from usfds_infra.database.repos.dataset import SqliteDatasetArtifactRepository, SqliteDatasetRepository
from usfds_infra.database.repos.rule import SqliteRuleRepository, SqliteRuleVersionRepository
from usfds_infra.database.repos.model import (
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteTrainingRunRepository,
)
from usfds_infra.database.repos.detection import SqliteDetectionJobRepository
from usfds_infra.database.repos.auth import (
	SqlPermissionRepository,
	SqlProjectMemberRepository,
	SqlRoleRepository,
	SqlUserRepository,
	SqlUserSessionRepository,
)
from usfds_infra.database.repos.system_metadata import SqlSystemColumnMetadataRepository
from usfds_infra.database.repos.feedback import SqlLabelFeedbackJobRepository, SqlSystemConfigRepository
from usfds_infra.database.repos.feature import SqlFeatureRepository, SqlFeatureSetRepository
from usfds_infra.database.repos.graph_sync import SqlGraphSyncRepository
from usfds_infra.database.repos.olap_sync import SqlOlapSyncRepository
from usfds_infra.database.repos.custom_report import SqlCustomReportRepository
from usfds_infra.database.repos.system_settings import SqlSystemSettingsRepository
from usfds_infra.database.repos.ingestion import (
	SqlDataSourceConnectionRepository,
	SqlIngestionApiKeyRepository,
	SqlIngestionRunRepository,
	SqlIngestionScheduleRepository,
)

__all__ = [
	"SqliteProjectRepository",
	"SqliteDatasetRepository",
	"SqliteDatasetArtifactRepository",
	"SqliteRuleRepository",
	"SqliteRuleVersionRepository",
	"SqliteModelRepository",
	"SqliteModelVersionRepository",
	"SqliteTrainingRunRepository",
	"SqliteDetectionJobRepository",
	"SqlUserRepository",
	"SqlUserSessionRepository",
	"SqlRoleRepository",
	"SqlPermissionRepository",
	"SqlProjectMemberRepository",
	"SqlSystemColumnMetadataRepository",
	"SqlSystemConfigRepository",
	"SqlLabelFeedbackJobRepository",
	"SqlFeatureRepository",
	"SqlFeatureSetRepository",
	"SqlGraphSyncRepository",
	"SqlOlapSyncRepository",
	"SqlCustomReportRepository",
	"SqlSystemSettingsRepository",
	"SqlDataSourceConnectionRepository",
	"SqlIngestionScheduleRepository",
	"SqlIngestionRunRepository",
	"SqlIngestionApiKeyRepository",
]
