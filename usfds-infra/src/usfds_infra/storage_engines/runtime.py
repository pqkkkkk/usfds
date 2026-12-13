"""Runtime resolver for OLAP/Graph storage engine configuration, Fernet secrets, SSRF guard & workload inspection (ISS-074)."""
import ipaddress
import re
import socket
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	FeedbackJobStatus,
	GraphSyncStatus,
	IngestionRunStatus,
	OlapSyncStatus,
	TrainingRunStatus,
)
from usfds_core.domain.schemas.storage_engine_config import (
	MAINTENANCE_SETTINGS_KEY,
	OLAP_ENGINE_SETTINGS_KEY,
	GRAPH_ENGINE_SETTINGS_KEY,
	ActiveWorkloadSummary,
	ApacheAgeEngineConfig,
	ClickHouseEngineConfig,
	GraphStorageSettings,
	MaintenanceState,
	MaintenanceStatus,
	OlapStorageSettings,
	StorageEngineDomain,
	mask_db_url,
)
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
from usfds_core.services.data_management.ingestion_ports import ISecretCipher
from usfds_core.services.insight_report.olap_ports import AnalyticEngineRegistry
from usfds_core.services.investigation.graph_ports import GraphEngineRegistry
from usfds_core.services.system.storage_engine_ports import (
	EngineConnectionTestResult,
	IActiveWorkloadInspector,
	IStorageEngineRuntimeResolver,
)
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.analytics import ClickHouseConfig, build_analytic_engine_registry
from usfds_infra.database.models import (
	DetectionJobModel,
	GraphSyncStateModel,
	IngestionRunModel,
	LabelFeedbackJobModel,
	OlapSyncStateModel,
	TrainingRunModel,
)
from usfds_infra.graph import build_graph_engine_registry
from usfds_infra.ingestion.network_guard import (
	BLOCKED_HOSTNAMES,
	DEFAULT_BLOCKED_CIDRS,
	parse_blocked_cidrs,
)

_LOOPBACK_CIDRS = frozenset({"127.0.0.0/8", "::1/128"})
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")


def _sanitize_error(raw: Any) -> str:
	return _URL_CRED_RE.sub(r"\1***@", str(raw or ""))


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
	merged = dict(base)
	for key, val in (patch or {}).items():
		if isinstance(val, dict) and isinstance(merged.get(key), dict):
			merged[key] = _deep_merge(merged[key], val)
		elif val is not None:
			merged[key] = val
	return merged


def _validate_storage_host(
	host: str,
	*,
	allow_loopback: bool,
	allow_private_networks: bool,
	blocked_cidrs_csv: str,
	require_dns: bool = False,
) -> None:
	name = str(host or "").strip().strip("[]").rstrip(".").lower()
	if not name:
		raise ValueError("Thiếu địa chỉ host của động cơ lưu trữ.")
	if name in BLOCKED_HOSTNAMES:
		raise ValueError(f"Host '{name}' bị chặn (địa chỉ metadata của cloud).")
	if not allow_loopback and name == "localhost":
		raise ValueError("Host 'localhost' bị chặn khi USFDS_STORAGE_ENGINE_ALLOW_LOOPBACK=false.")

	extra_cidrs = parse_blocked_cidrs(blocked_cidrs_csv) if blocked_cidrs_csv else ()
	base_cidrs = tuple(dict.fromkeys(DEFAULT_BLOCKED_CIDRS + extra_cidrs))
	if allow_loopback:
		effective_cidrs = tuple(c for c in base_cidrs if c not in _LOOPBACK_CIDRS)
	else:
		effective_cidrs = base_cidrs
	networks = [ipaddress.ip_network(c, strict=False) for c in effective_cidrs]

	def _check_addr(addr: ipaddress._BaseAddress) -> None:
		unwrapped = addr.ipv4_mapped if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped else addr
		if unwrapped.is_unspecified:
			raise ValueError(f"Host '{name}' trỏ tới địa chỉ không xác định {unwrapped}.")
		for net in networks:
			if unwrapped.version == net.version and unwrapped in net:
				raise ValueError(f"Host '{name}' trỏ tới địa chỉ {unwrapped} nằm trong dải mạng bị chặn.")
		if not allow_loopback and unwrapped.is_loopback:
			raise ValueError(f"Host '{name}' trỏ tới địa chỉ loopback {unwrapped} bị chặn.")
		if not allow_private_networks and unwrapped.is_private and not unwrapped.is_loopback:
			raise ValueError(f"Host '{name}' trỏ tới địa chỉ mạng nội bộ {unwrapped} bị chặn.")

	try:
		ip_lit = ipaddress.ip_address(name.split("%")[0])
	except ValueError:
		ip_lit = None

	if ip_lit is not None:
		_check_addr(ip_lit)
		return

	try:
		infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
	except socket.gaierror:
		if require_dns:
			raise ValueError(f"Không phân giải được tên miền '{host}'.") from None
		return

	for info in infos:
		addr = ipaddress.ip_address(info[4][0].split("%")[0])
		_check_addr(addr)


def _extract_postgres_host(db_url: str) -> str:
	text = str(db_url or "").strip()
	lower = text.lower()
	if not (
		lower.startswith("postgresql://")
		or lower.startswith("postgresql+")
		or lower.startswith("postgres://")
	):
		raise ValueError("URL kết nối Apache AGE phải bắt đầu bằng postgresql:// hoặc postgresql+psycopg://.")
	normalized = "postgresql://" + text.split("://", 1)[1]
	parsed = urlparse(normalized)
	if not parsed.hostname:
		raise ValueError("URL kết nối Apache AGE thiếu tên host.")
	return parsed.hostname


class SqlActiveWorkloadInspector(IActiveWorkloadInspector):
	"""SQLAlchemy counter for live PENDING/RUNNING workloads and SYNCING engine jobs (PG-compatible)."""

	def __init__(self, session: Session) -> None:
		self.session = session

	def get_active_workloads(self) -> ActiveWorkloadSummary:
		training_cnt = int(
			self.session.execute(
				select(func.count())
				.select_from(TrainingRunModel)
				.where(
					TrainingRunModel.status.in_(
						[TrainingRunStatus.PENDING.value, TrainingRunStatus.RUNNING.value]
					)
				)
			).scalar_one()
			or 0
		)
		detection_cnt = int(
			self.session.execute(
				select(func.count())
				.select_from(DetectionJobModel)
				.where(
					DetectionJobModel.status.in_(
						[DetectionJobStatus.PENDING.value, DetectionJobStatus.RUNNING.value]
					)
				)
			).scalar_one()
			or 0
		)
		ingestion_cnt = int(
			self.session.execute(
				select(func.count())
				.select_from(IngestionRunModel)
				.where(
					IngestionRunModel.status.in_(
						[IngestionRunStatus.PENDING.value, IngestionRunStatus.RUNNING.value]
					)
				)
			).scalar_one()
			or 0
		)
		feedback_cnt = int(
			self.session.execute(
				select(func.count())
				.select_from(LabelFeedbackJobModel)
				.where(
					LabelFeedbackJobModel.status.in_(
						[FeedbackJobStatus.PENDING.value, FeedbackJobStatus.RUNNING.value]
					)
				)
			).scalar_one()
			or 0
		)
		olap_sync_cnt = int(
			self.session.execute(
				select(func.count())
				.select_from(OlapSyncStateModel)
				.where(OlapSyncStateModel.status == OlapSyncStatus.SYNCING.value)
			).scalar_one()
			or 0
		)
		graph_sync_cnt = int(
			self.session.execute(
				select(func.count())
				.select_from(GraphSyncStateModel)
				.where(GraphSyncStateModel.status == GraphSyncStatus.SYNCING.value)
			).scalar_one()
			or 0
		)
		return ActiveWorkloadSummary(
			training_runs=training_cnt,
			detection_jobs=detection_cnt,
			ingestion_runs=ingestion_cnt,
			label_feedback_jobs=feedback_cnt,
			olap_sync_jobs=olap_sync_cnt,
			graph_sync_jobs=graph_sync_cnt,
		)


class StorageEngineRuntimeResolver(IStorageEngineRuntimeResolver):
	"""Bridges `system_settings` + `.env` fallbacks + Fernet secrets + SSRF checks + engine factories."""

	def __init__(
		self,
		*,
		secret_cipher: Optional[ISecretCipher] = None,
		file_storage: Optional[IFileStorage] = None,
		primary_db_url: Optional[str] = None,
		auth_mode: str = "local_auto",
		has_encryption_key: bool = False,
		dispatch_backend: str = "sync",
		allow_private_networks: bool = True,
		allow_loopback: bool = False,
		blocked_cidrs_csv: str = "",
		olap_engine: str = "duckdb",
		clickhouse_host: str = "",
		clickhouse_port: int = 8123,
		clickhouse_user: str = "default",
		clickhouse_password: str = "",
		clickhouse_database: str = "usfds",
		clickhouse_secure: bool = False,
		olap_sync_batch_size: int = 20000,
		olap_sync_auto: bool = True,
		graph_engine: str = "ladybug",
		age_db_url: Optional[str] = None,
		age_graph_name: str = "usfds_graph",
		graph_sync_batch_size: int = 500,
		graph_sync_auto: bool = True,
		graph_cache_max_entries: int = 4,
		graph_cache_ttl_seconds: int = 600,
		graph_buffer_pool_mb: int = 256,
		graph_super_node_degree: int = 50,
		clickhouse_client_factory: Optional[Callable[[Optional[str]], Any]] = None,
	) -> None:
		self._secret_cipher = secret_cipher
		self._file_storage = file_storage
		self._primary_db_url = primary_db_url
		self._auth_mode = (auth_mode or "local_auto").strip().lower()
		self._has_encryption_key = bool(has_encryption_key)
		self._dispatch_backend = (dispatch_backend or "sync").strip().lower()
		self._allow_private_networks = bool(allow_private_networks)
		self._allow_loopback = bool(allow_loopback) or (self._auth_mode == "local_auto")
		self._blocked_cidrs_csv = blocked_cidrs_csv
		self._olap_engine = (olap_engine or "duckdb").strip().lower()
		self._clickhouse_host = (clickhouse_host or "").strip()
		self._clickhouse_port = int(clickhouse_port or 8123)
		self._clickhouse_user = (clickhouse_user or "default").strip()
		self._clickhouse_password = str(clickhouse_password or "")
		self._clickhouse_database = (clickhouse_database or "usfds").strip()
		self._clickhouse_secure = bool(clickhouse_secure)
		self._olap_sync_batch_size = int(olap_sync_batch_size or 20000)
		self._olap_sync_auto = bool(olap_sync_auto)
		self._graph_engine = (graph_engine or "ladybug").strip().lower()
		self._age_db_url = age_db_url.strip() if age_db_url else None
		self._age_graph_name = (age_graph_name or "usfds_graph").strip()
		self._graph_sync_batch_size = int(graph_sync_batch_size or 500)
		self._graph_sync_auto = bool(graph_sync_auto)
		self._graph_cache_max_entries = int(graph_cache_max_entries or 4)
		self._graph_cache_ttl_seconds = int(graph_cache_ttl_seconds or 600)
		self._graph_buffer_pool_mb = int(graph_buffer_pool_mb or 256)
		self._graph_super_node_degree = int(graph_super_node_degree or 50)
		self._clickhouse_client_factory = clickhouse_client_factory

	def get_olap_env_defaults(self) -> OlapStorageSettings:
		return OlapStorageSettings(
			active_engine_id=self._olap_engine,
			sync_auto=self._olap_sync_auto,
			sync_batch_size=self._olap_sync_batch_size,
			stale_sync_timeout_minutes=30,
			clickhouse=ClickHouseEngineConfig(
				host=self._clickhouse_host,
				port=self._clickhouse_port,
				username=self._clickhouse_user,
				database=self._clickhouse_database,
				secure=self._clickhouse_secure,
				encrypted_secret=None,
			),
		)

	def get_graph_env_defaults(self) -> GraphStorageSettings:
		use_primary = not bool(self._age_db_url)
		return GraphStorageSettings(
			active_engine_id=self._graph_engine,
			sync_auto=self._graph_sync_auto,
			sync_batch_size=self._graph_sync_batch_size,
			stale_sync_timeout_minutes=30,
			cache_max_entries=self._graph_cache_max_entries,
			cache_ttl_seconds=self._graph_cache_ttl_seconds,
			buffer_pool_mb=self._graph_buffer_pool_mb,
			super_node_degree=self._graph_super_node_degree,
			apache_age=ApacheAgeEngineConfig(
				graph_name=self._age_graph_name,
				use_primary_db=use_primary,
				encrypted_secret=None,
				masked_db_url=mask_db_url(self._age_db_url) if self._age_db_url else None,
			),
		)

	def has_env_clickhouse_secret(self) -> bool:
		return bool(self._clickhouse_password)

	def has_env_age_secret(self) -> bool:
		return bool(self._age_db_url)

	def get_masked_env_age_url(self) -> Optional[str]:
		return mask_db_url(self._age_db_url)

	def get_deployment_info(self) -> Dict[str, Any]:
		return {
			"dispatch_backend": self._dispatch_backend,
			"auth_mode": self._auth_mode,
			"has_encryption_key": self._has_encryption_key,
			"client_server_recommended": self._dispatch_backend == "queue",
		}

	def resolve_clickhouse_config(
		self,
		olap_settings: OlapStorageSettings,
		plain_password_override: Optional[str] = None,
	) -> ClickHouseConfig:
		password = self._clickhouse_password if olap_settings.clickhouse.host == self._clickhouse_host else ""
		if plain_password_override is not None:
			password = plain_password_override
		elif olap_settings.clickhouse.encrypted_secret and self._secret_cipher is not None:
			secret_dict = self._secret_cipher.decrypt(olap_settings.clickhouse.encrypted_secret)
			password = str(secret_dict.get("password") or "")
		return ClickHouseConfig(
			host=olap_settings.clickhouse.host,
			port=olap_settings.clickhouse.port,
			username=olap_settings.clickhouse.username,
			password=password,
			database=olap_settings.clickhouse.database,
			secure=olap_settings.clickhouse.secure,
			batch_size=olap_settings.sync_batch_size,
		)

	def resolve_age_db_url(
		self,
		graph_settings: GraphStorageSettings,
		plain_db_url_override: Optional[str] = None,
	) -> Optional[str]:
		if plain_db_url_override:
			return plain_db_url_override.strip()
		if graph_settings.apache_age.use_primary_db:
			return self._primary_db_url
		if graph_settings.apache_age.encrypted_secret and self._secret_cipher is not None:
			secret_dict = self._secret_cipher.decrypt(graph_settings.apache_age.encrypted_secret)
			decrypted = str(secret_dict.get("db_url") or "").strip()
			if decrypted:
				return decrypted
		return self._age_db_url or self._primary_db_url

	def validate_engine_target(
		self,
		domain: StorageEngineDomain,
		engine_id: str,
		settings_dict: Dict[str, Any],
		secret_patch: Optional[Dict[str, Any]] = None,
	) -> None:
		clean_id = (engine_id or "").strip().lower()
		if domain == StorageEngineDomain.OLAP:
			parsed = OlapStorageSettings.model_validate(settings_dict)
			reg = self.build_olap_registry(parsed)
			reg.resolve(clean_id)
			if parsed.clickhouse.host:
				_validate_storage_host(
					parsed.clickhouse.host,
					allow_loopback=self._allow_loopback,
					allow_private_networks=self._allow_private_networks,
					blocked_cidrs_csv=self._blocked_cidrs_csv,
					require_dns=False,
				)
			return

		parsed_g = GraphStorageSettings.model_validate(settings_dict)
		reg_g = self.build_graph_registry(parsed_g)
		reg_g.resolve(clean_id)
		if not parsed_g.apache_age.use_primary_db:
			candidate_url = str((secret_patch or {}).get("db_url") or "").strip()
			if not candidate_url and parsed_g.apache_age.encrypted_secret and self._secret_cipher is not None:
				candidate_url = str(self._secret_cipher.decrypt(parsed_g.apache_age.encrypted_secret).get("db_url") or "").strip()
			if not candidate_url:
				candidate_url = str(self._age_db_url or "").strip()
			if candidate_url:
				host = _extract_postgres_host(candidate_url)
				_validate_storage_host(
					host,
					allow_loopback=self._allow_loopback,
					allow_private_networks=self._allow_private_networks,
					blocked_cidrs_csv=self._blocked_cidrs_csv,
					require_dns=False,
				)

	def build_olap_registry(
		self,
		olap_settings: Optional[OlapStorageSettings] = None,
		*,
		plain_password_override: Optional[str] = None,
	) -> AnalyticEngineRegistry:
		eff = olap_settings or self.get_olap_env_defaults()
		ch_cfg = self.resolve_clickhouse_config(eff, plain_password_override=plain_password_override)
		return build_analytic_engine_registry(
			file_storage=self._file_storage,
			clickhouse_config=ch_cfg,
			clickhouse_client_factory=self._clickhouse_client_factory,
		)

	def build_graph_registry(
		self,
		graph_settings: Optional[GraphStorageSettings] = None,
		*,
		plain_db_url_override: Optional[str] = None,
	) -> GraphEngineRegistry:
		eff = graph_settings or self.get_graph_env_defaults()
		effective_age_url = self.resolve_age_db_url(eff, plain_db_url_override=plain_db_url_override)
		registry, _ = build_graph_engine_registry(
			file_storage=self._file_storage,  # type: ignore[arg-type]
			age_db_url=effective_age_url,
			fallback_db_url=self._primary_db_url,
			age_graph_name=eff.apache_age.graph_name,
			graph_sync_batch_size=eff.sync_batch_size,
			cache_max_entries=eff.cache_max_entries,
			cache_ttl_seconds=eff.cache_ttl_seconds,
			buffer_pool_mb=eff.buffer_pool_mb,
			super_node_degree_threshold=eff.super_node_degree,
		)
		return registry

	def test_engine_connection(
		self,
		domain: StorageEngineDomain,
		engine_id: str,
		settings_dict: Dict[str, Any],
		plain_secrets: Optional[Dict[str, Any]] = None,
	) -> EngineConnectionTestResult:
		clean_id = (engine_id or "").strip().lower()
		self.validate_engine_target(domain, clean_id, settings_dict, secret_patch=plain_secrets)
		start = time.monotonic()

		if domain == StorageEngineDomain.OLAP:
			parsed = OlapStorageSettings.model_validate(settings_dict)
			pw_override = plain_secrets.get("password") if plain_secrets and "password" in plain_secrets else None
			reg = self.build_olap_registry(parsed, plain_password_override=pw_override)
			eng = reg.resolve(clean_id)
			ok, reason = eng.health_check()
			elapsed = int((time.monotonic() - start) * 1000)
			msg = "Kết nối thành công." if ok else _sanitize_error(reason or f"Động cơ '{clean_id}' không khả dụng.")
			return EngineConnectionTestResult(ok=bool(ok), engine_id=clean_id, domain=domain.value, message=msg, latency_ms=elapsed)

		parsed_g = GraphStorageSettings.model_validate(settings_dict)
		url_override = plain_secrets.get("db_url") if plain_secrets and "db_url" in plain_secrets else None
		reg_g = self.build_graph_registry(parsed_g, plain_db_url_override=url_override)
		eng_g = reg_g.resolve(clean_id)
		status = eng_g.health_check()
		elapsed = int((time.monotonic() - start) * 1000)
		msg = (
			"Kết nối thành công."
			if status.available
			else _sanitize_error(status.unavailable_reason or f"Động cơ '{clean_id}' không khả dụng.")
		)
		return EngineConnectionTestResult(
			ok=bool(status.available),
			engine_id=clean_id,
			domain=domain.value,
			message=msg,
			latency_ms=elapsed,
		)


def read_maintenance_state(
	settings_repo: Optional[ISystemSettingsRepository],
	*,
	for_update: bool = False,
) -> MaintenanceState:
	if settings_repo is None:
		return MaintenanceState()
	row = (
		settings_repo.get_for_update(MAINTENANCE_SETTINGS_KEY)
		if for_update
		else settings_repo.get(MAINTENANCE_SETTINGS_KEY)
	)
	if row is None or not isinstance(row.value, dict):
		return MaintenanceState()
	return MaintenanceState.model_validate(row.value)


def is_active_migration(
	settings_repo: Optional[ISystemSettingsRepository],
	migration_id: Optional[str],
	*,
	for_update: bool = False,
) -> bool:
	"""Return True if no migration_id fencing is requested, or if migration_id matches live MIGRATING state."""
	if not migration_id:
		return True
	m_state = read_maintenance_state(settings_repo, for_update=for_update)
	return (
		m_state.status == MaintenanceStatus.MIGRATING
		and str(m_state.migration_id or "") == str(migration_id)
	)


def load_effective_olap_settings(
	settings_repo: Optional[ISystemSettingsRepository],
	resolver: StorageEngineRuntimeResolver,
	*,
	use_staged: bool = False,
) -> OlapStorageSettings:
	env_defaults = resolver.get_olap_env_defaults()
	if settings_repo is None:
		return env_defaults
	if use_staged:
		m_state = read_maintenance_state(settings_repo)
		if m_state.domain == StorageEngineDomain.OLAP and isinstance(m_state.staged_config, dict):
			merged_staged = _deep_merge(env_defaults.model_dump(), m_state.staged_config)
			return OlapStorageSettings.model_validate(merged_staged)
	row = settings_repo.get(OLAP_ENGINE_SETTINGS_KEY)
	if row is None or not isinstance(row.value, dict):
		return env_defaults
	merged = _deep_merge(env_defaults.model_dump(), row.value)
	return OlapStorageSettings.model_validate(merged)


def load_effective_graph_settings(
	settings_repo: Optional[ISystemSettingsRepository],
	resolver: StorageEngineRuntimeResolver,
	*,
	use_staged: bool = False,
) -> GraphStorageSettings:
	env_defaults = resolver.get_graph_env_defaults()
	if settings_repo is None:
		return env_defaults
	if use_staged:
		m_state = read_maintenance_state(settings_repo)
		if m_state.domain == StorageEngineDomain.GRAPH and isinstance(m_state.staged_config, dict):
			merged_staged = _deep_merge(env_defaults.model_dump(), m_state.staged_config)
			return GraphStorageSettings.model_validate(merged_staged)
	row = settings_repo.get(GRAPH_ENGINE_SETTINGS_KEY)
	if row is None or not isinstance(row.value, dict):
		return env_defaults
	merged = _deep_merge(env_defaults.model_dump(), row.value)
	return GraphStorageSettings.model_validate(merged)
