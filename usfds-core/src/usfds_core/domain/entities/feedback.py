"""Pure domain entities for System Config & Automated Label Feedback Jobs (ISS-070, P-01)."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Union
from uuid import UUID, uuid4

from usfds_core.domain.entities.enums import FeedbackJobStatus, FeedbackTriggerSource


@dataclass
class SystemConfig:
	"""General-purpose key/value system configuration stored in `system_configs`."""
	config_key: str
	category: str
	config_value: Dict[str, Any] = field(default_factory=dict)
	config_id: UUID = field(default_factory=uuid4)
	description: Optional[str] = None
	updated_by: Optional[str] = None
	created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
	updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class FeedbackPolicyConfig:
	"""Configurable policy parameters governing the automated Label Feedback Loop."""
	unflagged_policy: str = "assume_legit_after_maturity"
	unflagged_params: Dict[str, Any] = field(
		default_factory=lambda: {"maturity_days": 0, "maturity_reference": "tx_timestamp"}
	)
	readiness_policy: str = "threshold_ratio"
	readiness_params: Dict[str, Any] = field(
		default_factory=lambda: {"min_verified_cases": 1, "min_resolution_ratio": 0.8}
	)
	min_labeled_rows: int = 20
	min_positive_samples: int = 1
	min_negative_samples: int = 1
	debounce_seconds: int = 30
	allow_manual_promote: bool = True

	def __post_init__(self) -> None:
		if int(self.min_labeled_rows) < 1:
			raise ValueError("min_labeled_rows phải >= 1.")
		if int(self.min_positive_samples) < 1:
			raise ValueError("min_positive_samples phải >= 1.")
		if int(self.min_negative_samples) < 1:
			raise ValueError("min_negative_samples phải >= 1.")
		if int(self.debounce_seconds) < 0:
			raise ValueError("debounce_seconds phải >= 0.")
		self.min_labeled_rows = int(self.min_labeled_rows)
		self.min_positive_samples = int(self.min_positive_samples)
		self.min_negative_samples = int(self.min_negative_samples)
		self.debounce_seconds = int(self.debounce_seconds)
		self.allow_manual_promote = bool(self.allow_manual_promote)
		self.unflagged_params = dict(self.unflagged_params or {})
		self.readiness_params = dict(self.readiness_params or {})

	def to_dict(self) -> Dict[str, Any]:
		return {
			"unflagged_policy": self.unflagged_policy,
			"unflagged_params": dict(self.unflagged_params),
			"readiness_policy": self.readiness_policy,
			"readiness_params": dict(self.readiness_params),
			"min_labeled_rows": self.min_labeled_rows,
			"min_positive_samples": self.min_positive_samples,
			"min_negative_samples": self.min_negative_samples,
			"debounce_seconds": self.debounce_seconds,
			"allow_manual_promote": self.allow_manual_promote,
		}

	@classmethod
	def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "FeedbackPolicyConfig":
		if not raw:
			return cls()
		return cls(
			unflagged_policy=str(raw.get("unflagged_policy", "assume_legit_after_maturity")),
			unflagged_params=dict(
				raw.get("unflagged_params")
				if raw.get("unflagged_params") is not None
				else {"maturity_days": 0, "maturity_reference": "tx_timestamp"}
			),
			readiness_policy=str(raw.get("readiness_policy", "threshold_ratio")),
			readiness_params=dict(
				raw.get("readiness_params")
				if raw.get("readiness_params") is not None
				else {"min_verified_cases": 1, "min_resolution_ratio": 0.8}
			),
			min_labeled_rows=int(raw.get("min_labeled_rows", 20)),
			min_positive_samples=int(raw.get("min_positive_samples", 1)),
			min_negative_samples=int(raw.get("min_negative_samples", 1)),
			debounce_seconds=int(raw.get("debounce_seconds", 30)),
			allow_manual_promote=bool(raw.get("allow_manual_promote", True)),
		)


@dataclass
class LabelFeedbackJob:
	"""Append-only lifecycle record of a single label-feedback sync execution on an INFERENCE dataset."""
	project_id: UUID
	dataset_id: UUID
	source_watermark: str
	job_id: UUID = field(default_factory=uuid4)
	trigger_source: Union[FeedbackTriggerSource, str] = FeedbackTriggerSource.AUTO_POLLER
	status: Union[FeedbackJobStatus, str] = FeedbackJobStatus.PENDING
	planned_artifact_id: Optional[UUID] = None
	result_artifact_id: Optional[UUID] = None
	label_fingerprint: Optional[str] = None
	policy_snapshot: Optional[Dict[str, Any]] = None
	summary: Optional[Dict[str, Any]] = None
	next_maturity_at: Optional[datetime] = None
	error_message: Optional[str] = None
	created_by: Optional[str] = None
	created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
	started_at: Optional[datetime] = None
	completed_at: Optional[datetime] = None
	duration_seconds: Optional[float] = None


@dataclass(frozen=True)
class DatasetWatermarkSnapshot:
	"""Computed state of ground-truth tables affecting a Dataset(INFERENCE)."""
	dataset_id: UUID
	project_id: UUID
	source_watermark: str
	last_change_at: Optional[datetime]
	completed_jobs_count: int
	latest_detection_job_id: Optional[UUID]


__all__ = [
	"DatasetWatermarkSnapshot",
	"FeedbackPolicyConfig",
	"LabelFeedbackJob",
	"SystemConfig",
]
