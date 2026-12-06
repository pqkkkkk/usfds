"""Compatibility shim: ORM tables now live in `usfds_infra.database.tables.<domain>` (split 26-11-14, ISS-026).

New tables go into a new or existing `tables/<domain>.py`; then append the import below (append-only hot spot).
Importing this module registers every table on `Base.metadata` (used by Alembic env and repositories).
"""
from usfds_infra.database.tables.project import ProjectModel
from usfds_infra.database.tables.dataset import DatasetArtifactModel, DatasetModel
from usfds_infra.database.tables.rule import RuleModel, RuleVersionModel
from usfds_infra.database.tables.model import MLModel, ModelVersionModel, RunDatasetModel, TrainingRunModel
from usfds_infra.database.tables.detection import DetectionJobModel
from usfds_infra.database.tables.auth import (
	PermissionModel,
	ProjectMemberModel,
	RoleModel,
	RolePermissionModel,
	SystemUserRoleModel,
	UserModel,
	UserSessionModel,
)
from usfds_infra.database.tables.system_metadata import SystemColumnMetadataModel
from usfds_infra.database.tables.feedback import LabelFeedbackJobModel, SystemConfigModel
from usfds_infra.database.tables.feature import (
	DatasetArtifactFeatureModel,
	DatasetArtifactFeatureSetModel,
	FeatureDependencyModel,
	FeatureModel,
	FeatureSetItemModel,
	FeatureSetModel,
)
from usfds_infra.database.tables.graph_sync import GraphSyncStateModel
from usfds_infra.database.tables.olap_sync import OlapSyncStateModel
from usfds_infra.database.tables.custom_report import CustomReportModel
from usfds_infra.database.tables.system_settings import SystemSettingModel
from usfds_infra.database.tables.ingestion import (
	DataSourceConnectionModel,
	IngestionApiKeyModel,
	IngestionRunModel,
	IngestionScheduleModel,
)

__all__ = [
	"ProjectModel",
	"DatasetModel",
	"DatasetArtifactModel",
	"RuleModel",
	"RuleVersionModel",
	"MLModel",
	"ModelVersionModel",
	"TrainingRunModel",
	"RunDatasetModel",
	"DetectionJobModel",
	"UserModel",
	"UserSessionModel",
	"RoleModel",
	"PermissionModel",
	"RolePermissionModel",
	"SystemUserRoleModel",
	"ProjectMemberModel",
	"SystemColumnMetadataModel",
	"SystemConfigModel",
	"LabelFeedbackJobModel",
	"FeatureModel",
	"FeatureDependencyModel",
	"FeatureSetModel",
	"FeatureSetItemModel",
	"DatasetArtifactFeatureSetModel",
	"DatasetArtifactFeatureModel",
	"GraphSyncStateModel",
	"OlapSyncStateModel",
	"CustomReportModel",
	"SystemSettingModel",
	"DataSourceConnectionModel",
	"IngestionScheduleModel",
	"IngestionRunModel",
	"IngestionApiKeyModel",
]
