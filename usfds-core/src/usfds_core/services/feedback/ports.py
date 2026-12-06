"""Port & DTO contracts for bounded-memory feedback materialization and dataset combining (P-04)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

from usfds_core.domain.entities.case import Case, FeedbackCaseRecord
from usfds_core.domain.entities.enums import ValidationStatus
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.services.feedback.policies import FeedbackStats


@dataclass(frozen=True)
class FeedbackColumnContext:
	"""Resolved mapping metadata used to produce a standardized C1 MAPPED artifact without manual mapping."""
	event_id_column: str
	user_id_column: str
	time_column: str
	amount_column: str
	optional_columns: Dict[str, str] = field(default_factory=dict)
	column_semantic_types: Dict[str, str] = field(default_factory=dict)
	time_format: str = "AUTO"
	fallback_label_column: Optional[str] = None
	label_value_mapping: Optional[Dict[str, int]] = None
	active_metadata: List[SystemColumnMetadata] = field(default_factory=list)


@dataclass(frozen=True)
class MaterializedFeedbackResult:
	"""Output produced by ILabelFeedbackMaterializer.materialize_feedback_mapped."""
	skipped_identical: bool
	label_fingerprint: str
	stats: FeedbackStats
	next_maturity_at: Optional[datetime]
	delta: Dict[str, int] = field(default_factory=lambda: {"added": 0, "relabeled": 0, "revoked": 0})
	storage_path: Optional[str] = None
	checksum_sha256: Optional[str] = None
	schema_snapshot: Optional[Dict[str, str]] = None
	row_count: int = 0
	column_count: int = 0
	validation_status: ValidationStatus = ValidationStatus.PENDING
	validation_report: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class CombineSourceSpec:
	"""One source READY dataset & its latest MAPPED artifact included in a Combine Datasets operation."""
	dataset_id: UUID
	dataset_name: str
	dataset_purpose: str
	artifact_id: UUID
	mapped_path: str
	retained_columns: List[str]
	validation_report: Dict[str, Any] = field(default_factory=dict)
	artifact_created_at: Optional[datetime] = None


@dataclass(frozen=True)
class CombineMappedResult:
	"""Output produced by ILabelFeedbackMaterializer.combine_mapped_artifacts."""
	storage_path: str
	checksum_sha256: str
	schema_snapshot: Dict[str, str]
	row_count: int
	column_count: int
	validation_status: ValidationStatus
	validation_report: Dict[str, Any]


class ILabelFeedbackMaterializer(ABC):
	"""Clean Architecture port implemented by DuckDB adapter in usfds-infra (P-04, INV-007, INV-016)."""

	@abstractmethod
	def materialize_feedback_mapped(
		self,
		dataset_id: UUID,
		planned_artifact_id: UUID,
		raw_path: str,
		predictions_path: str,
		detection_job_id: UUID,
		detection_completed_at: Optional[datetime],
		cases: Sequence[Case | FeedbackCaseRecord],
		column_ctx: FeedbackColumnContext,
		policy_config: FeedbackPolicyConfig,
		previous_fingerprint: Optional[str] = None,
		previous_mapped_path: Optional[str] = None,
		now: Optional[datetime] = None,
	) -> MaterializedFeedbackResult:
		pass

	@abstractmethod
	def combine_mapped_artifacts(
		self,
		new_dataset_id: UUID,
		new_artifact_id: UUID,
		sources: Sequence[CombineSourceSpec],
		active_metadata: Sequence[SystemColumnMetadata],
	) -> CombineMappedResult:
		pass


__all__ = [
	"CombineMappedResult",
	"CombineSourceSpec",
	"FeedbackColumnContext",
	"ILabelFeedbackMaterializer",
	"MaterializedFeedbackResult",
]
