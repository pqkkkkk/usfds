"""Typed configuration for system_settings key `ingestion.policy` (P-01, ISS-070)."""
from pydantic import BaseModel, ConfigDict, Field

INGESTION_POLICY_KEY = "ingestion.policy"
INGESTION_POLICY_CATEGORY = "ingestion"


class IngestionPolicyConfig(BaseModel):
	"""Business thresholds for data source ingestion, editable by system_admin."""

	model_config = ConfigDict(extra="forbid")

	max_file_size_mb: int = Field(default=1024, ge=1, le=102400)
	pull_batch_size: int = Field(default=50_000, ge=100, le=1_000_000)
	max_pull_rows: int = Field(default=10_000_000, ge=1)
	connect_timeout_seconds: int = Field(default=10, ge=1, le=300)
	query_timeout_seconds: int = Field(default=300, ge=1, le=7200)
	scheduler_enabled: bool = False
	default_watermark_lag_seconds: int = Field(default=60, ge=0, le=86400)
	min_interval_minutes: int = Field(default=15, ge=1, le=10080)
	default_interval_minutes: int = Field(default=60, ge=1, le=10080)
	stale_run_timeout_minutes: int = Field(default=360, ge=1, le=10080)

	@property
	def max_file_size_bytes(self) -> int:
		return int(self.max_file_size_mb) * 1024 * 1024
