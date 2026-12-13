"""Pure DB-free Feature Engineering compute executor (P-03, INV-005, INV-016)."""
from usfds_core.domain.entities.dataset import DatasetArtifact
from usfds_core.domain.entities.enums import PipelineStage, ValidationStatus
from usfds_core.domain.schemas.compute_payloads import (
	FeatureEngineeringPayload,
	FeatureEngineeringResult,
)
from usfds_core.services.preprocessing.feature_engineering_service import (
	FeatureEngineeringExecutionService,
)
from usfds_core.storage.base_storage import IFileStorage


class FeatureEngineeringExecutor:
	"""Phase 2 pure compute wrapper over `FeatureEngineeringExecutionService` (0 DB, pickle-safe)."""

	def __init__(self, file_storage: IFileStorage) -> None:
		self.file_storage = file_storage

	def execute(self, payload: FeatureEngineeringPayload) -> FeatureEngineeringResult:
		try:
			parent_status = ValidationStatus(payload.parent_validation_status)
		except ValueError:
			parent_status = ValidationStatus.PASSED

		parent_artifact = DatasetArtifact(
			artifact_id=payload.parent_artifact_id,
			dataset_id=payload.dataset_id,
			pipeline_stage=PipelineStage.MAPPED,
			storage_path=payload.parent_storage_path,
			output_paths=dict(payload.parent_output_paths),
			validation_status=parent_status,
			validation_report=dict(payload.parent_validation_report),
		)
		artifact = FeatureEngineeringExecutionService(self.file_storage).execute(
			parent_artifact=parent_artifact,
			config=payload.config,
			user_name=payload.user_name,
			planned_artifact_id=payload.artifact_id,
		)
		val_status_str = (
			artifact.validation_status.value
			if hasattr(artifact.validation_status, "value")
			else str(artifact.validation_status)
		)
		return FeatureEngineeringResult(
			dataset_id=artifact.dataset_id,
			parent_artifact_id=payload.parent_artifact_id,
			artifact_id=artifact.artifact_id,
			storage_path=artifact.storage_path,
			output_paths=dict(artifact.output_paths or {}),
			checksum_sha256=artifact.checksum_sha256 or "",
			schema_snapshot=dict(artifact.schema_snapshot or {}),
			row_count=int(artifact.row_count or 0),
			column_count=int(artifact.column_count or 0),
			validation_status=val_status_str,
			validation_report=dict(artifact.validation_report or {}),
			created_by=artifact.created_by or payload.user_name,
		)


__all__ = ["FeatureEngineeringExecutor"]
