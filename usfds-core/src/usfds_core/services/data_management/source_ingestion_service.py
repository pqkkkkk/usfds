"""Orchestration of pluggable data source ingestion: Pull, Push, Watermark, Auto-Pull, API keys (ISS-070).

Every source converges on `DatasetIngestionService.import_dataset` (Dataset + RAW artifact, Project.raw_schema lock).

3-phase DB hygiene (INV-008): a worker calls `begin_run` (short DB session), then `PullExecutor.execute`
(network I/O, NO DB session), then `complete_pull_run` / `fail_run` (second short DB session).
`run_pull` chains the three on one set of repositories for sync mode and tests.
"""
import hashlib
import logging
import secrets
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Tuple
from uuid import UUID

from usfds_core.domain.entities.auth import AuthenticationError, PermissionDeniedError
from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
	DataClassification,
	DatasetPurpose,
	DataSourceType,
	IngestionRunStatus,
	ProjectStatus,
	TrainingReadiness,
	WatermarkType,
)
from usfds_core.domain.entities.ingestion import (
	DataSourceConnection,
	IngestionApiKey,
	IngestionRun,
	IngestionSchedule,
)
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.ingestion_policy import IngestionPolicyConfig
from usfds_core.repositories.base_ingestion_repo import (
	IDataSourceConnectionRepository,
	IIngestionApiKeyRepository,
	IIngestionRunRepository,
	IIngestionScheduleRepository,
)
from usfds_core.services.data_management.ingestion_ports import (
	ConnectorHealthResult,
	DataSourceConnectorRegistry,
	ExtractResult,
	ISecretCipher,
	SourcePreviewResult,
	SourceResourceInfo,
	WatermarkWindow,
)
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.staging import cleanup_staged_upload

logger = logging.getLogger(__name__)

API_KEY_PREFIX = "usfds_ing_"
API_KEY_SCOPES = ("ingest:push", "detection:trigger")
MAX_PREVIEW_ROWS = 50
_TERMINAL = (IngestionRunStatus.COMPLETED, IngestionRunStatus.NO_NEW_DATA, IngestionRunStatus.FAILED)
_DEFAULT_WINDOW_COLUMN = "LastModified"


class IDatasetImporter(Protocol):
	"""Subset of `DatasetIngestionService` used here."""

	def import_dataset(self, **kwargs: Any) -> Tuple[Dataset, DatasetArtifact]: ...


DetectionStarter = Callable[[IngestionRun], Optional[UUID]]
# (user_id, project_id, auto_detect) -> raises when the run owner is disabled or lost `dataset:create` / `detection:create`
OwnerValidator = Callable[[UUID, UUID, bool], None]


@dataclass
class PullPlan:
	"""Everything the network phase needs, so it can run with no DB session and no repositories."""

	run_id: UUID
	project_id: UUID
	connector_type: str
	config: Dict[str, Any]
	secret: Dict[str, Any] = field(repr=False)
	spec: Dict[str, Any]
	window: Optional[WatermarkWindow]
	staged_path: str
	max_bytes: int
	max_rows: int
	batch_size: int


class PullExecutor:
	"""Phase 2: extract from the external source into a staged Parquet object. Touches no repository."""

	def __init__(self, registry: DataSourceConnectorRegistry, file_storage: IFileStorage) -> None:
		self.registry = registry
		self.file_storage = file_storage

	def execute(self, plan: PullPlan) -> ExtractResult:
		connector = self.registry.resolve(plan.connector_type)
		with tempfile.TemporaryDirectory(prefix="usfds-pull-") as tmp_dir:
			dest = Path(tmp_dir) / "data.parquet"
			result = connector.extract_to_parquet(
				config=plan.config,
				secret=plan.secret,
				spec=plan.spec,
				watermark=plan.window,
				dest_path=str(dest),
				max_bytes=plan.max_bytes,
				max_rows=plan.max_rows,
				batch_size=plan.batch_size,
			)
			if result.row_count > 0:
				result.bytes_written = result.bytes_written or dest.stat().st_size
				self.file_storage.upload_file(dest, plan.staged_path)
		return result


def _aware(value: datetime) -> datetime:
	return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _hash_key(raw_key: str) -> str:
	return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _scrub(message: str, secret: Dict[str, Any]) -> str:
	for value in secret.values():
		text = str(value)
		if text and len(text) >= 3:
			message = message.replace(text, "***")
	return message


class SourceIngestionService:
	"""Coordinates connections, schedules, runs and Push API keys on top of the existing RAW ingestion pipeline."""

	def __init__(
		self,
		connection_repo: IDataSourceConnectionRepository,
		schedule_repo: IIngestionScheduleRepository,
		run_repo: IIngestionRunRepository,
		api_key_repo: IIngestionApiKeyRepository,
		project_repo: Any,
		registry: DataSourceConnectorRegistry,
		cipher: ISecretCipher,
		settings_service: SystemSettingsService,
		dataset_importer: IDatasetImporter,
		file_storage: IFileStorage,
		detection_starter: Optional[DetectionStarter] = None,
		owner_validator: Optional[OwnerValidator] = None,
		rollback: Optional[Callable[[], None]] = None,
		release_session: Optional[Callable[[], None]] = None,
		clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
	) -> None:
		self.connection_repo = connection_repo
		self.schedule_repo = schedule_repo
		self.run_repo = run_repo
		self.api_key_repo = api_key_repo
		self.project_repo = project_repo
		self.registry = registry
		self.cipher = cipher
		self.settings_service = settings_service
		self.dataset_importer = dataset_importer
		self.file_storage = file_storage
		self.detection_starter = detection_starter
		self.owner_validator = owner_validator
		self.rollback = rollback
		self.release_session = release_session
		self.clock = clock
		self.executor = PullExecutor(registry, file_storage)

	# ------------------------------------------------------------------ helpers
	def _policy(self) -> IngestionPolicyConfig:
		return self.settings_service.get_ingestion_policy()

	def _require_active_project(self, project_id: UUID) -> None:
		project = self.project_repo.get_by_id(project_id)
		if project is None:
			raise LookupError(f"Project '{project_id}' not found.")
		status = getattr(project.status, "value", project.status)
		if str(status) == ProjectStatus.ARCHIVED.value:
			raise ResourceConflictError(
				f"Không thể nạp dữ liệu vào dự án '{project.project_name}' vì dự án đang ở trạng thái ARCHIVED."
			)

	def _require_run(self, run_id: UUID) -> IngestionRun:
		run = self.run_repo.get_by_id(run_id)
		if run is None:
			raise LookupError(f"IngestionRun '{run_id}' not found.")
		return run

	def _applicable_connection(self, connection_id: UUID, project_id: Optional[UUID]) -> DataSourceConnection:
		conn = self.connection_repo.get_by_id(connection_id)
		if conn is None or (project_id is not None and conn.project_id not in (None, project_id)):
			raise LookupError(f"Data source connection '{connection_id}' not found.")
		return conn

	def _release(self) -> None:
		"""End the current DB transaction before external I/O so no connection / write lock is pinned (INV-008)."""
		if self.release_session is not None:
			self.release_session()

	def _decrypt(self, conn: DataSourceConnection) -> Dict[str, Any]:
		return self.cipher.decrypt(conn.encrypted_secret) if conn.encrypted_secret else {}

	# ------------------------------------------------------------------ connections (system_admin)
	def create_connection(
		self,
		name: str,
		connector_type: DataSourceType,
		user_id: UUID,
		non_secret_config: Dict[str, Any],
		secret: Optional[Dict[str, Any]] = None,
		project_id: Optional[UUID] = None,
	) -> DataSourceConnection:
		ctype = DataSourceType(connector_type)
		if ctype not in (DataSourceType.SQL_DATABASE, DataSourceType.EXTERNAL_S3):
			raise ValueError(f"Loại nguồn '{ctype.value}' không hỗ trợ kết nối kéo dữ liệu (pull).")
		self.registry.resolve(ctype)
		if not str(name or "").strip():
			raise ValueError("Tên kết nối không được để trống.")
		if project_id is not None and self.project_repo.get_by_id(project_id) is None:
			raise LookupError(f"Project '{project_id}' not found.")
		conn = DataSourceConnection(
			name=name.strip(),
			connector_type=ctype,
			user_id=user_id,
			project_id=project_id,
			non_secret_config=dict(non_secret_config or {}),
			encrypted_secret=self.cipher.encrypt(secret) if secret else None,
		)
		return self.connection_repo.save(conn)

	def update_connection(
		self,
		connection_id: UUID,
		name: Optional[str] = None,
		non_secret_config: Optional[Dict[str, Any]] = None,
		secret: Optional[Dict[str, Any]] = None,
		is_active: Optional[bool] = None,
	) -> DataSourceConnection:
		"""`secret=None` keeps the stored secret; an empty dict is treated the same (PATCH semantics)."""
		conn = self._applicable_connection(connection_id, None)
		if name is not None:
			conn.name = name.strip()
		if non_secret_config is not None:
			conn.non_secret_config = dict(non_secret_config)
		if secret:
			conn.encrypted_secret = self.cipher.encrypt(secret)
		if is_active is not None:
			conn.is_active = is_active
		conn.updated_at = self.clock()
		return self.connection_repo.save(conn)

	def delete_connection(self, connection_id: UUID) -> bool:
		self._applicable_connection(connection_id, None)
		if self.schedule_repo.count_enabled_by_connection(connection_id) > 0:
			raise ResourceConflictError("Kết nối đang được dùng bởi lịch nạp tự động đang bật; hãy tắt hoặc xóa lịch trước.")
		return self.connection_repo.delete(connection_id)

	def list_connections(self, project_id: Optional[UUID] = None, active_only: bool = False) -> List[DataSourceConnection]:
		return self.connection_repo.list_all(project_id=project_id, active_only=active_only)

	def get_connection(self, connection_id: UUID, project_id: Optional[UUID] = None) -> DataSourceConnection:
		return self._applicable_connection(connection_id, project_id)

	def _connector_args(self, conn: DataSourceConnection) -> Tuple[Any, Dict[str, Any], Dict[str, Any]]:
		policy = self._policy()
		config = {
			**conn.non_secret_config,
			"connect_timeout_seconds": policy.connect_timeout_seconds,
			"query_timeout_seconds": policy.query_timeout_seconds,
		}
		return self.registry.resolve(conn.connector_type), config, self._decrypt(conn)

	def test_connection(self, connection_id: UUID) -> ConnectorHealthResult:
		conn = self._applicable_connection(connection_id, None)
		connector, config, secret = self._connector_args(conn)
		self._release()
		try:
			return connector.test_connection(config, secret)
		except Exception as exc:
			return ConnectorHealthResult(ok=False, message=_scrub(f"{type(exc).__name__}: {exc}", secret))

	def list_resources(
		self,
		connection_id: UUID,
		project_id: Optional[UUID] = None,
		name_filter: Optional[str] = None,
	) -> List[SourceResourceInfo]:
		conn = self._applicable_connection(connection_id, project_id)
		if project_id is not None and not conn.is_active:
			raise ValueError("Kết nối nguồn dữ liệu đang bị vô hiệu hóa.")
		connector, config, secret = self._connector_args(conn)
		self._release()
		return connector.list_resources(config, secret, name_filter)

	def preview(
		self,
		connection_id: UUID,
		project_id: Optional[UUID],
		spec: Dict[str, Any],
		limit: int = 20,
	) -> SourcePreviewResult:
		conn = self._applicable_connection(connection_id, project_id)
		if project_id is not None and not conn.is_active:
			raise ValueError("Kết nối nguồn dữ liệu đang bị vô hiệu hóa.")
		connector, config, secret = self._connector_args(conn)
		self._release()
		return connector.preview(config, secret, spec, limit=max(1, min(int(limit), MAX_PREVIEW_ROWS)))

	# ------------------------------------------------------------------ schedules
	def _validate_watermark(self, connection: DataSourceConnection, column: Optional[str], wtype: Optional[WatermarkType]) -> None:
		if wtype is None:
			raise ValueError("watermark_type là bắt buộc cho lịch nạp tự động.")
		if connection.connector_type == DataSourceType.SQL_DATABASE:
			if wtype == WatermarkType.S3_LAST_MODIFIED:
				raise ValueError("SQL không hỗ trợ watermark S3_LAST_MODIFIED.")
			if not column:
				raise ValueError("watermark_column là bắt buộc cho nguồn SQL.")
		elif wtype != WatermarkType.S3_LAST_MODIFIED:
			raise ValueError("Nguồn External S3 chỉ hỗ trợ watermark S3_LAST_MODIFIED.")

	def _validate_interval(self, interval_minutes: int) -> int:
		minimum = self._policy().min_interval_minutes
		if int(interval_minutes) < minimum:
			raise ValueError(f"interval_minutes phải >= {minimum} (min_interval_minutes trong chính sách nạp dữ liệu).")
		return int(interval_minutes)

	def create_schedule(
		self,
		project_id: UUID,
		user_id: UUID,
		connection_id: UUID,
		name: str,
		resource_spec: Dict[str, Any],
		watermark_type: Optional[WatermarkType],
		watermark_column: Optional[str] = None,
		interval_minutes: Optional[int] = None,
		options: Optional[Dict[str, Any]] = None,
		is_enabled: bool = True,
	) -> IngestionSchedule:
		self._require_active_project(project_id)
		conn = self._applicable_connection(connection_id, project_id)
		if not conn.is_active:
			raise ValueError("Kết nối nguồn dữ liệu đang bị vô hiệu hóa.")
		wtype = WatermarkType(watermark_type) if watermark_type is not None else None
		self._validate_watermark(conn, watermark_column, wtype)
		interval = self._validate_interval(
			interval_minutes if interval_minutes is not None else self._policy().default_interval_minutes
		)
		schedule = IngestionSchedule(
			project_id=project_id,
			connection_id=connection_id,
			user_id=user_id,
			name=name.strip(),
			resource_spec=dict(resource_spec or {}),
			watermark_column=watermark_column,
			watermark_type=wtype,
			interval_minutes=interval,
			is_enabled=is_enabled,
			next_run_at=self.clock() + timedelta(minutes=interval),
			options=dict(options or {}),
		)
		return self.schedule_repo.save(schedule)

	def get_schedule(self, schedule_id: UUID, project_id: Optional[UUID] = None) -> IngestionSchedule:
		schedule = self.schedule_repo.get_by_id(schedule_id)
		if schedule is None or (project_id is not None and schedule.project_id != project_id):
			raise LookupError(f"IngestionSchedule '{schedule_id}' not found.")
		return schedule

	def list_schedules(self, project_id: UUID, owner_id: Optional[UUID] = None) -> List[IngestionSchedule]:
		return self.schedule_repo.list_by_project(project_id, owner_id=owner_id)

	def update_schedule(self, schedule_id: UUID, project_id: UUID, **changes: Any) -> IngestionSchedule:
		"""Update `name`, `resource_spec`, `options`, `interval_minutes`, `is_enabled`, `watermark_column`."""
		self._require_active_project(project_id)
		schedule = self.get_schedule(schedule_id, project_id)
		allowed = {"name", "resource_spec", "options", "interval_minutes", "is_enabled", "watermark_column"}
		unknown = set(changes) - allowed
		if unknown:
			raise ValueError(f"Trường không được phép cập nhật: {sorted(unknown)}")
		if (
			("resource_spec" in changes and changes["resource_spec"] is not None and changes["resource_spec"] != schedule.resource_spec)
			or ("watermark_column" in changes and changes["watermark_column"] is not None and changes["watermark_column"] != schedule.watermark_column)
		):
			if self.run_repo.has_live_run_for_schedule(schedule.schedule_id, self._stale_before(self.clock())):
				raise ResourceConflictError("Không thể thay đổi bảng nguồn hoặc cột watermark khi lịch đang có lượt nạp chưa hoàn tất.")
		if changes.get("watermark_column") is not None:
			conn = self.connection_repo.get_by_id(schedule.connection_id)
			if conn is not None:
				self._validate_watermark(conn, changes["watermark_column"], schedule.watermark_type)
		if changes.get("interval_minutes") is not None:
			schedule.interval_minutes = self._validate_interval(changes["interval_minutes"])
		if changes.get("is_enabled") is not None:
			enabling = bool(changes["is_enabled"]) and not schedule.is_enabled
			schedule.is_enabled = bool(changes["is_enabled"])
			if enabling:
				schedule.next_run_at = self.clock()
		for key in ("name", "resource_spec", "options", "watermark_column"):
			if changes.get(key) is not None:
				if key in ("resource_spec", "watermark_column") and changes[key] != getattr(schedule, key):
					schedule.last_watermark = None  # a stored watermark is meaningless for another table/column
				setattr(schedule, key, changes[key])
		schedule.updated_at = self.clock()
		return self.schedule_repo.save(schedule)

	def delete_schedule(self, schedule_id: UUID, project_id: UUID) -> bool:
		self.get_schedule(schedule_id, project_id)
		return self.schedule_repo.delete(schedule_id)

	# ------------------------------------------------------------------ run creation
	def _watermark_to(self, wtype: Optional[WatermarkType], now: datetime) -> Optional[str]:
		"""Upper bound only for time-based watermarks: `now - lag` avoids missing slow-committing rows."""
		if wtype in (WatermarkType.TIMESTAMP, WatermarkType.S3_LAST_MODIFIED):
			return (now - timedelta(seconds=self._policy().default_watermark_lag_seconds)).isoformat()
		return None

	def _new_run(self, **kwargs: Any) -> IngestionRun:
		run = IngestionRun(created_at=self.clock(), **kwargs)
		return self.run_repo.save(run)

	def _stale_before(self, now: datetime) -> datetime:
		return now - timedelta(minutes=self._policy().stale_run_timeout_minutes)

	def _schedule_run(self, schedule: IngestionSchedule, conn: Optional[DataSourceConnection], user_id: UUID, now: datetime) -> IngestionRun:
		options = {
			**schedule.options,
			"resource_spec": schedule.resource_spec,
			"watermark_column": schedule.watermark_column,
			"watermark_type": schedule.watermark_type.value if schedule.watermark_type else None,
			"schedule_name": schedule.name,
		}
		problem: Optional[str] = None
		try:
			self._require_active_project(schedule.project_id)
		except (LookupError, ResourceConflictError) as exc:
			problem = str(exc)
		if problem is None and (conn is None or not conn.is_active):
			problem = "Kết nối nguồn dữ liệu không tồn tại hoặc đã bị vô hiệu hóa."
		run = IngestionRun(
			created_at=now,
			project_id=schedule.project_id,
			user_id=user_id,
			source_type=conn.connector_type if conn else DataSourceType.SQL_DATABASE,
			connection_id=schedule.connection_id,
			schedule_id=schedule.schedule_id,
			watermark_from=schedule.last_watermark,
			watermark_to=self._watermark_to(schedule.watermark_type, now),
			options=options,
			status=IngestionRunStatus.FAILED if problem is not None else IngestionRunStatus.PENDING,
			error_message=problem,
			finished_at=now if problem is not None else None,
		)
		if problem is not None:
			return self.run_repo.save(run)
		return self.run_repo.create_active_run(run)

	def trigger_schedule(self, schedule_id: UUID, user_id: UUID, project_id: Optional[UUID] = None) -> IngestionRun:
		"""Manual 'run now'. Blocked while the schedule has a live run (same watermark_from would duplicate rows)."""
		schedule = self.get_schedule(schedule_id, project_id)
		self._require_active_project(schedule.project_id)
		now = self.clock()
		stale_before = self._stale_before(now)
		self.run_repo.expire_stale_runs_for_schedule(schedule.schedule_id, stale_before, now)
		if self.run_repo.has_live_run_for_schedule(schedule.schedule_id, stale_before):
			raise ResourceConflictError("Lịch này đang có lượt nạp chưa hoàn tất; vui lòng đợi lượt hiện tại kết thúc.")
		conn = self.connection_repo.get_by_id(schedule.connection_id)
		if conn is None or not conn.is_active:
			raise ValueError("Kết nối nguồn dữ liệu không tồn tại hoặc đã bị vô hiệu hóa.")
		return self._schedule_run(schedule, conn, user_id, now)

	def dispatch_due_schedules(self, limit: int = 50) -> List[IngestionRun]:
		"""Auto-Pull tick: atomically claim due schedules and create one run each. Caller enqueues PENDING runs."""
		policy = self._policy()
		if not policy.scheduler_enabled:
			return []
		now = self.clock()
		stale_before = self._stale_before(now)
		runs: List[IngestionRun] = []
		for schedule in self.schedule_repo.claim_due_schedules(now, stale_before, limit=limit):
			conn = self.connection_repo.get_by_id(schedule.connection_id)
			self.run_repo.expire_stale_runs_for_schedule(schedule.schedule_id, stale_before, now)
			try:
				runs.append(self._schedule_run(schedule, conn, schedule.user_id, now))
			except ResourceConflictError:
				continue
		return runs

	def trigger_pull(
		self,
		project_id: UUID,
		user_id: UUID,
		connection_id: UUID,
		resource_spec: Dict[str, Any],
		options: Optional[Dict[str, Any]] = None,
		watermark_column: Optional[str] = None,
		watermark_type: Optional[WatermarkType] = None,
		watermark_from: Optional[str] = None,
		watermark_to: Optional[str] = None,
	) -> IngestionRun:
		"""Ad-hoc pull. Without a watermark the whole resource is read (bounded by `max_pull_rows`)."""
		self._require_active_project(project_id)
		conn = self._applicable_connection(connection_id, project_id)
		if not conn.is_active:
			raise ValueError("Kết nối nguồn dữ liệu đang bị vô hiệu hóa.")
		wtype = WatermarkType(watermark_type) if watermark_type is not None else None
		if wtype is not None:
			self._validate_watermark(conn, watermark_column, wtype)
		return self._new_run(
			project_id=project_id,
			user_id=user_id,
			source_type=conn.connector_type,
			connection_id=connection_id,
			watermark_from=watermark_from,
			watermark_to=watermark_to,
			options={
				**(options or {}),
				"resource_spec": dict(resource_spec or {}),
				"watermark_column": watermark_column,
				"watermark_type": wtype.value if wtype else None,
			},
		)

	def register_push_run(
		self,
		project_id: UUID,
		user_id: UUID,
		staged_path: str,
		options: Dict[str, Any],
		idempotency_key: Optional[str],
		bytes_ingested: int,
	) -> Tuple[IngestionRun, bool]:
		"""Record a staged Push payload. Returns `(run, created)`; a repeated `idempotency_key` returns the old run."""
		try:
			self._require_active_project(project_id)
			if idempotency_key:
				existing = self.run_repo.get_by_idempotency_key(project_id, idempotency_key)
				if existing is not None:
					cleanup_staged_upload(self.file_storage, staged_path)
					return existing, False
		except Exception:
			cleanup_staged_upload(self.file_storage, staged_path)
			raise
		run = self._new_run(
			project_id=project_id,
			user_id=user_id,
			source_type=DataSourceType.PUSH_API,
			idempotency_key=idempotency_key,
			staged_path=staged_path,
			bytes_ingested=bytes_ingested,
			options=dict(options or {}),
		)
		return run, True

	# ------------------------------------------------------------------ execution (worker)
	def begin_run(self, run_id: UUID) -> Optional[PullPlan]:
		"""Phase 1 (short DB session): validate, mark RUNNING, decrypt the secret. `None` = nothing to execute."""
		run = self._require_run(run_id)
		if run.status != IngestionRunStatus.PENDING:
			return None
		try:
			self._require_active_project(run.project_id)
			if self.owner_validator is not None:  # schedules run as their owner: re-check ACTIVE + RBAC every run
				self.owner_validator(run.user_id, run.project_id, bool(run.options.get("auto_detect")))
			conn = self._applicable_connection(run.connection_id, run.project_id) if run.connection_id else None
			if conn is None or not conn.is_active:
				raise ValueError("Kết nối nguồn dữ liệu không tồn tại hoặc đã bị vô hiệu hóa.")
			policy = self._policy()
			_, config, secret = self._connector_args(conn)
		except Exception as exc:
			self.fail_run(run_id, f"{type(exc).__name__}: {exc}")
			return None
		run.status = IngestionRunStatus.RUNNING
		run.started_at = self.clock()
		self.run_repo.save(run)

		wtype = run.options.get("watermark_type")
		window = (
			WatermarkWindow(
				column=run.options.get("watermark_column") or _DEFAULT_WINDOW_COLUMN,
				type=WatermarkType(wtype),
				from_value=run.watermark_from,
				to_value=run.watermark_to,
			)
			if wtype
			else None
		)
		return PullPlan(
			run_id=run.run_id,
			project_id=run.project_id,
			connector_type=conn.connector_type.value,
			config=config,
			secret=secret,
			spec=dict(run.options.get("resource_spec") or {}),
			window=window,
			staged_path=f"uploads/source_ingest/{run.project_id}/{run.run_id}/data.parquet",
			max_bytes=policy.max_file_size_bytes,
			max_rows=policy.max_pull_rows,
			batch_size=policy.pull_batch_size,
		)

	def fail_run(self, run_id: UUID, reason: str) -> IngestionRun:
		"""Mark a non-terminal run FAILED and drop its staged payload. The schedule watermark is NOT advanced."""
		run = self._require_run(run_id)
		if run.status in _TERMINAL:
			return run
		run.status = IngestionRunStatus.FAILED
		run.error_message = str(reason)[:2000]
		run.finished_at = self.clock()
		self.run_repo.save(run)
		staged = run.staged_path or f"uploads/source_ingest/{run.project_id}/{run.run_id}/data.parquet"
		cleanup_staged_upload(self.file_storage, staged)
		return run

	def fail_if_stale(self, run_id: UUID) -> Optional[IngestionRun]:
		"""Fail a RUNNING run whose worker died (started longer ago than `stale_run_timeout_minutes`)."""
		run = self._require_run(run_id)
		now = self.clock()
		if run.status == IngestionRunStatus.RUNNING and run.started_at is not None and _aware(run.started_at) <= self._stale_before(now):
			return self.fail_run(run_id, "Lượt nạp bị treo (worker dừng đột ngột) nên đã bị đánh dấu thất bại.")
		return None

	def _dataset_name(self, run: IngestionRun, default_base: str) -> str:
		base = (str(run.options.get("dataset_name") or run.options.get("schedule_name") or default_base).strip() or default_base)[:75]
		return f"{base}_{run.created_at:%Y%m%dT%H%M%S}_{str(run.run_id)[:8]}"

	def _import_kwargs(self, run: IngestionRun, staged_path: str, default_base: str) -> Dict[str, Any]:
		options = run.options
		is_auto_detect = bool(options.get("auto_detect"))
		classification = None
		if options.get("data_classification"):
			try:
				classification = DataClassification(options["data_classification"])
			except ValueError:
				classification = DataClassification.INTERNAL
		return {
			"file_path": staged_path,
			"dataset_name": self._dataset_name(run, default_base),
			"display_name": options.get("display_name"),
			"description": options.get("description"),
			"project_id": run.project_id,
			"user_id": run.user_id,
			"contains_pii": bool(options.get("contains_pii", False)),
			"data_classification": classification,
			"user_name": str(options.get("user_name") or "ingestion"),
			"max_file_size": self._policy().max_file_size_bytes,
			"dataset_purpose": DatasetPurpose.INFERENCE if is_auto_detect else DatasetPurpose.TRAINING,
			"training_readiness": TrainingReadiness.PENDING_LABELS if is_auto_detect else TrainingReadiness.READY,
			"allow_lock_schema": not is_auto_detect,
		}

	def _import_run(self, run: IngestionRun, staged_path: str, default_base: str, auto_detect: bool) -> IngestionRun:
		try:
			dataset, artifact = self.dataset_importer.import_dataset(**self._import_kwargs(run, staged_path, default_base))
		except Exception as exc:
			if self.rollback is not None:  # drop half-applied project RAW-schema lock before recording the failure
				self.rollback()
			return self.fail_run(run.run_id, f"{type(exc).__name__}: {exc}")
		run.status = IngestionRunStatus.COMPLETED
		run.dataset_id = dataset.dataset_id
		run.artifact_id = artifact.artifact_id
		run.rows_ingested = int(artifact.row_count or 0)
		run.finished_at = self.clock()
		run = self.run_repo.save(run)
		return self.run_auto_detect(run.run_id) if auto_detect else run

	def prepare_push_import(self, run_id: UUID) -> Optional[Any]:
		"""Phase 1 (short OLTP session) for PUSH_API: validate project/run, mark RUNNING, and prepare Phase 2 payload."""
		run = self._require_run(run_id)
		if run.status != IngestionRunStatus.PENDING:
			return None
		try:
			self._require_active_project(run.project_id)
		except Exception as exc:
			self.fail_run(run_id, f"{type(exc).__name__}: {exc}")
			return None

		run.status = IngestionRunStatus.RUNNING
		run.started_at = self.clock()
		run = self.run_repo.save(run)
		staged_path = str(run.staged_path)
		default_base = Path(staged_path).stem or "push"
		try:
			return self.dataset_importer.prepare_import(**self._import_kwargs(run, staged_path, default_base))
		except Exception as exc:
			self.fail_run(run_id, f"{type(exc).__name__}: {exc}")
			return None

	def prepare_pull_import(
		self,
		run_id: UUID,
		result: ExtractResult,
		staged_path: Optional[str] = None,
	) -> Tuple[IngestionRun, Optional[Any]]:
		"""Short OLTP session between PullExecutor and DataIngestionExecutor: handle 0 rows or prepare Phase 2b."""
		run = self._require_run(run_id)
		path = staged_path or f"uploads/source_ingest/{run.project_id}/{run.run_id}/data.parquet"
		if run.status != IngestionRunStatus.RUNNING:
			cleanup_staged_upload(self.file_storage, path)
			return run, None
		if result.row_count <= 0:
			run.status = IngestionRunStatus.NO_NEW_DATA
			run.finished_at = self.clock()
			cleanup_staged_upload(self.file_storage, path)
			return self.run_repo.save(run), None
		run.bytes_ingested = int(result.bytes_written or 0)
		run = self.run_repo.save(run)
		try:
			prepared = self.dataset_importer.prepare_import(**self._import_kwargs(run, path, "pull"))
		except Exception as exc:
			run = self.fail_run(run.run_id, f"{type(exc).__name__}: {exc}")
			cleanup_staged_upload(self.file_storage, path)
			return run, None
		return run, prepared

	def complete_import_run(
		self,
		run_id: UUID,
		prepared: Any,
		import_result: Any,
		*,
		max_watermark: Optional[Any] = None,
		auto_detect: bool = False,
	) -> IngestionRun:
		"""Phase 3 (short OLTP commit) after Phase 2 DataIngestionExecutor: finalize dataset/artifact & advance watermark."""
		run = self._require_run(run_id)
		if run.status != IngestionRunStatus.RUNNING:
			return run
		try:
			dataset, artifact = self.dataset_importer.finalize_import(
				prepared,
				import_result,
				cleanup_staging=False,
			)
		except Exception as exc:
			if self.rollback is not None:
				self.rollback()
			return self.fail_run(run.run_id, f"{type(exc).__name__}: {exc}")

		run.status = IngestionRunStatus.COMPLETED
		run.dataset_id = dataset.dataset_id
		run.artifact_id = artifact.artifact_id
		run.rows_ingested = int(artifact.row_count or 0)
		run.finished_at = self.clock()
		if run.schedule_id and max_watermark is not None:
			schedule = self.schedule_repo.get_by_id(run.schedule_id)
			if schedule is not None:
				schedule.last_watermark = str(max_watermark)
				schedule.updated_at = self.clock()
				self.schedule_repo.save(schedule)
			run.watermark_to = str(max_watermark)
		run = self.run_repo.save(run)
		return self.run_auto_detect(run.run_id) if auto_detect else run

	def run_auto_detect(self, run_id: UUID) -> IngestionRun:
		"""Start the optional detection job for a COMPLETED run. Must run AFTER the run's transaction is committed
		so a queued worker can see the new artifact. Detector errors are recorded, never fail the ingested dataset."""
		run = self._require_run(run_id)
		if (
			run.status != IngestionRunStatus.COMPLETED
			or not run.options.get("auto_detect")
			or self.detection_starter is None
			or "detection_job_id" in run.result_meta
		):
			return run
		try:
			job_id = self.detection_starter(run)
			if job_id is not None:
				run.result_meta = {**run.result_meta, "detection_job_id": str(job_id)}
		except Exception as exc:  # detection must never fail an ingested dataset
			logger.warning("auto_detect failed for run %s: %s", run.run_id, exc)
			run.result_meta = {**run.result_meta, "detection_error": f"{type(exc).__name__}: {exc}"}
		return self.run_repo.save(run)

	def complete_pull_run(
		self,
		run_id: UUID,
		result: ExtractResult,
		staged_path: Optional[str] = None,
		auto_detect: bool = True,
	) -> IngestionRun:
		"""Phase 3 (short DB session): create Dataset/RAW artifact and advance the watermark, or mark NO_NEW_DATA."""
		run = self._require_run(run_id)
		if run.status != IngestionRunStatus.RUNNING:
			cleanup_staged_upload(self.file_storage, staged_path or f"uploads/source_ingest/{run.project_id}/{run.run_id}/data.parquet")
			return run
		path = staged_path or f"uploads/source_ingest/{run.project_id}/{run.run_id}/data.parquet"
		if result.row_count <= 0:
			run.status = IngestionRunStatus.NO_NEW_DATA
			run.finished_at = self.clock()
			cleanup_staged_upload(self.file_storage, path)
			return self.run_repo.save(run)
		run.bytes_ingested = int(result.bytes_written or 0)
		run = self._import_run(run, path, default_base="pull", auto_detect=False)
		if run.status == IngestionRunStatus.COMPLETED and run.schedule_id and result.max_watermark is not None:
			schedule = self.schedule_repo.get_by_id(run.schedule_id)
			if schedule is not None:
				schedule.last_watermark = str(result.max_watermark)
				schedule.updated_at = self.clock()
				self.schedule_repo.save(schedule)
			run.watermark_to = str(result.max_watermark)
			run = self.run_repo.save(run)
		return self.run_auto_detect(run.run_id) if auto_detect else run

	def run_pull(self, run_id: UUID) -> IngestionRun:
		"""All three phases on one set of repositories (sync dispatch and tests). Never raises for source errors."""
		plan = self.begin_run(run_id)
		if plan is None:
			return self._require_run(run_id)
		try:
			result = self.executor.execute(plan)
		except Exception as exc:
			return self.fail_run(run_id, _scrub(f"{type(exc).__name__}: {exc}", plan.secret))
		return self.complete_pull_run(run_id, result, plan.staged_path)

	def process_push_run(self, run_id: UUID, auto_detect: bool = True) -> IngestionRun:
		"""Import a staged Push payload. Idempotent on redelivery: only PENDING runs are processed."""
		run = self._require_run(run_id)
		if run.status != IngestionRunStatus.PENDING:
			return run
		try:
			self._require_active_project(run.project_id)
		except Exception as exc:
			return self.fail_run(run_id, f"{type(exc).__name__}: {exc}")
		run.status = IngestionRunStatus.RUNNING
		run.started_at = self.clock()
		self.run_repo.save(run)
		return self._import_run(
			run, str(run.staged_path), default_base=Path(str(run.staged_path)).stem or "push", auto_detect=auto_detect
		)

	def list_runs(
		self,
		project_id: UUID,
		owner_id: Optional[UUID] = None,
		schedule_id: Optional[UUID] = None,
		limit: int = 100,
	) -> List[IngestionRun]:
		return self.run_repo.list_by_project(project_id, owner_id=owner_id, schedule_id=schedule_id, limit=limit)

	def get_run(self, run_id: UUID, project_id: Optional[UUID] = None) -> IngestionRun:
		run = self._require_run(run_id)
		if project_id is not None and run.project_id != project_id:
			raise LookupError(f"IngestionRun '{run_id}' not found.")
		return run

	# ------------------------------------------------------------------ Push API keys
	def create_api_key(
		self,
		project_id: UUID,
		user_id: UUID,
		name: str,
		scopes: Optional[Iterable[str]] = None,
		expires_at: Optional[datetime] = None,
	) -> Tuple[IngestionApiKey, str]:
		"""Create a key. The plaintext is returned once; only its SHA-256 and a 12-char prefix are stored."""
		scope_list = list(dict.fromkeys(scopes or ["ingest:push"]))
		if "ingest:push" not in scope_list or any(s not in API_KEY_SCOPES for s in scope_list):
			raise ValueError(f"scopes phải chứa 'ingest:push' và chỉ thuộc {list(API_KEY_SCOPES)}.")
		self._require_active_project(project_id)
		raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
		key = IngestionApiKey(
			project_id=project_id,
			user_id=user_id,
			name=name.strip(),
			key_prefix=raw[:12],
			key_hash=_hash_key(raw),
			scopes=scope_list,
			expires_at=expires_at,
			created_at=self.clock(),
		)
		return self.api_key_repo.save(key), raw

	def list_api_keys(self, project_id: UUID) -> List[IngestionApiKey]:
		return self.api_key_repo.list_by_project(project_id)

	def revoke_api_key(self, key_id: UUID, project_id: UUID) -> IngestionApiKey:
		key = self.api_key_repo.get_by_id(key_id)
		if key is None or key.project_id != project_id:
			raise LookupError(f"API key '{key_id}' not found.")
		key.is_active = False
		return self.api_key_repo.save(key)

	def verify_api_key(self, raw_key: str) -> IngestionApiKey:
		"""Read-only check (no write): the key exists, is active and unexpired. Used before the body is read."""
		key = self.api_key_repo.get_by_hash(_hash_key(str(raw_key or "")))
		now = self.clock()
		if key is None or not key.is_active or (key.expires_at is not None and _aware(key.expires_at) <= now):
			raise AuthenticationError("API key không hợp lệ, đã hết hạn hoặc đã bị thu hồi.")
		return key

	def authenticate_api_key(self, raw_key: str, project_id: UUID, required_scopes: Iterable[str]) -> IngestionApiKey:
		"""INV-002: a key only works for its own project, while active and unexpired, with all required scopes."""
		key = self.verify_api_key(raw_key)
		now = self.clock()
		if key.project_id != project_id:
			raise PermissionDeniedError("API key không có quyền trên dự án này.")
		missing = [s for s in required_scopes if s not in key.scopes]
		if missing:
			raise PermissionDeniedError(f"API key thiếu scope: {missing}")
		key.last_used_at = now
		self.api_key_repo.save(key)
		return key


__all__ = ["SourceIngestionService", "PullExecutor", "PullPlan", "API_KEY_PREFIX", "API_KEY_SCOPES"]
