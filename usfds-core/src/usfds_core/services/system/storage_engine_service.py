"""Core domain services for OLAP/Graph storage engine configuration & maintenance migration (ISS-074)."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	GraphSyncStatus,
	OlapSyncStatus,
	ProjectStatus,
)
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.storage_engine_config import (
	GRAPH_ENGINE_SETTINGS_CATEGORY,
	GRAPH_ENGINE_SETTINGS_KEY,
	MAINTENANCE_SETTINGS_CATEGORY,
	MAINTENANCE_SETTINGS_KEY,
	OLAP_ENGINE_SETTINGS_CATEGORY,
	OLAP_ENGINE_SETTINGS_KEY,
	ActiveWorkloadSummary,
	GraphStorageSettings,
	MaintenanceState,
	MaintenanceStatus,
	MigrationProgressSummary,
	OlapStorageSettings,
	StorageEngineDomain,
	mask_db_url,
	sanitize_error_message,
)
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_graph_sync_repo import IGraphSyncRepository
from usfds_core.repositories.base_olap_sync_repo import IOlapSyncRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
from usfds_core.services.data_management.ingestion_ports import ISecretCipher
from usfds_core.services.system.storage_engine_ports import (
	EngineConnectionTestResult,
	IActiveWorkloadInspector,
	IStorageEngineRuntimeResolver,
)


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
	merged = dict(base)
	for key, val in (patch or {}).items():
		if isinstance(val, dict) and isinstance(merged.get(key), dict):
			merged[key] = _deep_merge(merged[key], val)
		elif val is not None:
			merged[key] = val
	return merged


def _is_completed_job(job: DetectionJob) -> bool:
	status = job.status.value if hasattr(job.status, "value") else str(job.status)
	return status == DetectionJobStatus.COMPLETED.value and bool(job.output_path)


def _safe_str(val: Any) -> str:
	return val.value if hasattr(val, "value") else str(val)


@dataclass
class MigrationDispatchPlan:
	"""Result of evaluating drain or retry readiness for a system migration."""

	action: str  # "NOOP" | "WAIT" | "DISPATCH" | "COMPLETED" | "FAILED"
	state: MaintenanceState
	jobs: List[Tuple[UUID, UUID]] = field(default_factory=list)


class StorageEngineConfigService:
	"""Reads, masks, validates and persists OLAP/Graph storage engine config in `system_settings`."""

	def __init__(
		self,
		settings_repo: ISystemSettingsRepository,
		runtime_resolver: IStorageEngineRuntimeResolver,
		secret_cipher: Optional[ISecretCipher] = None,
	) -> None:
		self.settings_repo = settings_repo
		self.runtime_resolver = runtime_resolver
		self.secret_cipher = secret_cipher

	def get_olap_settings(self) -> OlapStorageSettings:
		env_defaults = self.runtime_resolver.get_olap_env_defaults()
		row = self.settings_repo.get(OLAP_ENGINE_SETTINGS_KEY)
		if row is None or not isinstance(row.value, dict):
			return env_defaults
		merged = _deep_merge(env_defaults.model_dump(), row.value)
		return OlapStorageSettings.model_validate(merged)

	def get_graph_settings(self) -> GraphStorageSettings:
		env_defaults = self.runtime_resolver.get_graph_env_defaults()
		row = self.settings_repo.get(GRAPH_ENGINE_SETTINGS_KEY)
		if row is None or not isinstance(row.value, dict):
			return env_defaults
		merged = _deep_merge(env_defaults.model_dump(), row.value)
		return GraphStorageSettings.model_validate(merged)

	def get_maintenance_state(self, *, for_update: bool = False) -> MaintenanceState:
		row = (
			self.settings_repo.get_for_update(MAINTENANCE_SETTINGS_KEY)
			if for_update
			else self.settings_repo.get(MAINTENANCE_SETTINGS_KEY)
		)
		if row is None or not isinstance(row.value, dict):
			return MaintenanceState()
		return MaintenanceState.model_validate(row.value)

	def is_maintenance_active(self) -> bool:
		return self.get_maintenance_state().status != MaintenanceStatus.IDLE

	def get_staged_olap_settings(self) -> Optional[OlapStorageSettings]:
		state = self.get_maintenance_state()
		if state.domain == StorageEngineDomain.OLAP and isinstance(state.staged_config, dict):
			return OlapStorageSettings.model_validate(state.staged_config)
		return None

	def get_staged_graph_settings(self) -> Optional[GraphStorageSettings]:
		state = self.get_maintenance_state()
		if state.domain == StorageEngineDomain.GRAPH and isinstance(state.staged_config, dict):
			return GraphStorageSettings.model_validate(state.staged_config)
		return None

	def save_olap_settings(
		self,
		settings: OlapStorageSettings,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> OlapStorageSettings:
		now = datetime.now(timezone.utc)
		existing = self.settings_repo.get(OLAP_ENGINE_SETTINGS_KEY)
		self.settings_repo.upsert(
			SystemSetting(
				setting_key=OLAP_ENGINE_SETTINGS_KEY,
				category=OLAP_ENGINE_SETTINGS_CATEGORY,
				value=settings.model_dump(mode="json"),
				description="Runtime OLAP storage engine settings",
				updated_by=actor_username,
				updated_by_user_id=updated_by_user_id,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
		)
		return settings

	def save_graph_settings(
		self,
		settings: GraphStorageSettings,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> GraphStorageSettings:
		now = datetime.now(timezone.utc)
		existing = self.settings_repo.get(GRAPH_ENGINE_SETTINGS_KEY)
		self.settings_repo.upsert(
			SystemSetting(
				setting_key=GRAPH_ENGINE_SETTINGS_KEY,
				category=GRAPH_ENGINE_SETTINGS_CATEGORY,
				value=settings.model_dump(mode="json"),
				description="Runtime Graph storage engine settings",
				updated_by=actor_username,
				updated_by_user_id=updated_by_user_id,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
		)
		return settings

	def save_maintenance_state(
		self,
		state: MaintenanceState,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MaintenanceState:
		now = datetime.now(timezone.utc)
		state.updated_at = now
		existing = self.settings_repo.get(MAINTENANCE_SETTINGS_KEY)
		self.settings_repo.upsert(
			SystemSetting(
				setting_key=MAINTENANCE_SETTINGS_KEY,
				category=MAINTENANCE_SETTINGS_CATEGORY,
				value=state.model_dump(mode="json"),
				description="System maintenance mode and storage engine migration state",
				updated_by=actor_username,
				updated_by_user_id=updated_by_user_id,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
		)
		return state

	def merge_domain_settings(
		self,
		domain: StorageEngineDomain,
		updates: Optional[Dict[str, Any]] = None,
		secret_updates: Optional[Dict[str, Any]] = None,
		*,
		target_engine_id: Optional[str] = None,
	) -> Tuple[Dict[str, Any], Dict[str, Any]]:
		"""Merge config & secret patches into current domain settings, validating SSRF & encrypting secrets."""
		raw_updates = dict(updates or {})
		secrets = dict(secret_updates or {})

		if domain == StorageEngineDomain.OLAP:
			current = self.get_olap_settings().model_dump()
			ch_patch = dict(raw_updates.get("clickhouse") or {})
			# Never accept raw encrypted_secret directly from caller input.
			ch_patch.pop("encrypted_secret", None)
			if ch_patch:
				raw_updates["clickhouse"] = ch_patch
			merged = _deep_merge(current, raw_updates)
			if target_engine_id is not None:
				merged["active_engine_id"] = target_engine_id.strip().lower()

			plain_secrets: Dict[str, Any] = {}
			new_pw = str(secrets.get("password") or "")
			if secrets.get("clear_password"):
				merged["clickhouse"]["encrypted_secret"] = None
			elif new_pw.strip():
				if self.secret_cipher is None:
					raise ValueError("Secret cipher chưa được cấu hình để mã hóa mật khẩu ClickHouse.")
				merged["clickhouse"]["encrypted_secret"] = self.secret_cipher.encrypt({"password": new_pw})
				plain_secrets["password"] = new_pw
			elif merged["clickhouse"].get("encrypted_secret") and self.secret_cipher is not None:
				plain_secrets.update(self.secret_cipher.decrypt(merged["clickhouse"]["encrypted_secret"]))

			validated = OlapStorageSettings.model_validate(merged)
			self.runtime_resolver.validate_engine_target(
				domain,
				validated.active_engine_id,
				validated.model_dump(),
				secret_patch=plain_secrets,
			)
			return validated.model_dump(), plain_secrets

		current = self.get_graph_settings().model_dump()
		age_patch = dict(raw_updates.get("apache_age") or {})
		age_patch.pop("encrypted_secret", None)
		age_patch.pop("masked_db_url", None)
		if age_patch:
			raw_updates["apache_age"] = age_patch
		merged = _deep_merge(current, raw_updates)
		if target_engine_id is not None:
			merged["active_engine_id"] = target_engine_id.strip().lower()

		plain_secrets = {}
		new_url = str(secrets.get("db_url") or "").strip()
		if secrets.get("clear_db_url"):
			merged["apache_age"]["encrypted_secret"] = None
			merged["apache_age"]["masked_db_url"] = None
		elif new_url:
			if self.secret_cipher is None:
				raise ValueError("Secret cipher chưa được cấu hình để mã hóa kết nối Apache AGE.")
			merged["apache_age"]["encrypted_secret"] = self.secret_cipher.encrypt({"db_url": new_url})
			merged["apache_age"]["masked_db_url"] = mask_db_url(new_url)
			plain_secrets["db_url"] = new_url
		elif merged["apache_age"].get("encrypted_secret") and self.secret_cipher is not None:
			plain_secrets.update(self.secret_cipher.decrypt(merged["apache_age"]["encrypted_secret"]))

		validated_g = GraphStorageSettings.model_validate(merged)
		self.runtime_resolver.validate_engine_target(
			domain,
			validated_g.active_engine_id,
			validated_g.model_dump(),
			secret_patch=plain_secrets,
		)
		return validated_g.model_dump(), plain_secrets

	def update_config(
		self,
		domain: StorageEngineDomain,
		updates: Optional[Dict[str, Any]] = None,
		secret_updates: Optional[Dict[str, Any]] = None,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> Dict[str, Any]:
		"""Update non-switching engine config; blocks active_engine_id changes & active maintenance edits."""
		if self.get_maintenance_state(for_update=True).status != MaintenanceStatus.IDLE:
			raise ResourceConflictError(
				"Hệ thống đang trong chế độ bảo trì chuyển đổi động cơ, không thể sửa cấu hình."
			)
		clean_updates = dict(updates or {})
		if "active_engine_id" in clean_updates and clean_updates["active_engine_id"] is not None:
			raise ValueError(
				"Không thể thay đổi active_engine_id trực tiếp qua config; hãy sử dụng quy trình migrate để đảm bảo đồng bộ dữ liệu."
			)
		merged, _ = self.merge_domain_settings(domain, clean_updates, secret_updates)
		if domain == StorageEngineDomain.OLAP:
			self.save_olap_settings(
				OlapStorageSettings.model_validate(merged),
				updated_by_user_id=updated_by_user_id,
				actor_username=actor_username,
			)
		else:
			self.save_graph_settings(
				GraphStorageSettings.model_validate(merged),
				updated_by_user_id=updated_by_user_id,
				actor_username=actor_username,
			)
		return self.get_admin_config_view(check_availability=False)

	def prepare_test_connection(
		self,
		domain: StorageEngineDomain,
		engine_id: str,
		config_patch: Optional[Dict[str, Any]] = None,
		secret_patch: Optional[Dict[str, Any]] = None,
	) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
		"""Phase 1 (DB read only): validate & merge config + decrypted secrets without persisting."""
		clean_id = (engine_id or "").strip().lower()
		merged, plain_secrets = self.merge_domain_settings(
			domain,
			config_patch,
			secret_patch,
			target_engine_id=clean_id,
		)
		return clean_id, merged, plain_secrets

	def get_public_maintenance_status(
		self,
		workload_inspector: Optional[IActiveWorkloadInspector] = None,
	) -> Dict[str, Any]:
		state = self.get_maintenance_state()
		olap = self.get_olap_settings()
		graph = self.get_graph_settings()
		workloads = workload_inspector.get_active_workloads() if workload_inspector is not None else ActiveWorkloadSummary()
		payload = state.to_public_dict(workloads)
		payload["active_olap_engine_id"] = olap.active_engine_id
		payload["active_graph_engine_id"] = graph.active_engine_id
		return payload

	def _build_olap_sync_overview(
		self,
		olap_engines: List[Any],
		project_repo: Optional[IProjectRepository],
		detection_job_repo: Optional[IDetectionJobRepository],
		olap_sync_repo: Optional[IOlapSyncRepository],
	) -> Dict[str, Any]:
		if project_repo is None or detection_job_repo is None or olap_sync_repo is None:
			return {"total_projects": 0, "total_completed_jobs": 0, "by_engine": {}, "projects": []}

		projects = project_repo.list_all(include_archived=True)
		by_engine_totals: Dict[str, Dict[str, int]] = {
			eng.engine_id: {"synced": 0, "pending": 0, "syncing": 0, "failed": 0}
			for eng in olap_engines
		}
		records_by_engine: Dict[str, Dict[Tuple[UUID, UUID], OlapSyncRecord]] = {}
		for eng in olap_engines:
			if eng.requires_sync:
				recs = olap_sync_repo.list_by_engine(eng.engine_id)
				records_by_engine[eng.engine_id] = {(r.project_id, r.detection_job_id): r for r in recs}

		total_completed_jobs = 0
		project_rows: List[Dict[str, Any]] = []
		for proj in projects:
			completed = [j for j in detection_job_repo.list_by_project(proj.project_id) if _is_completed_job(j)]
			total_completed_jobs += len(completed)
			proj_engines: Dict[str, Dict[str, int]] = {}
			for eng in olap_engines:
				if not eng.requires_sync:
					counts = {"synced": len(completed), "pending": 0, "syncing": 0, "failed": 0}
				else:
					counts = {"synced": 0, "pending": 0, "syncing": 0, "failed": 0}
					rec_map = records_by_engine.get(eng.engine_id, {})
					for job in completed:
						rec = rec_map.get((proj.project_id, job.job_id))
						if rec is None:
							counts["pending"] += 1
						else:
							st = _safe_str(rec.status)
							if st == OlapSyncStatus.SYNCED.value:
								counts["synced"] += 1
							elif st == OlapSyncStatus.SYNCING.value:
								counts["syncing"] += 1
							elif st == OlapSyncStatus.FAILED.value:
								counts["failed"] += 1
							else:
								counts["pending"] += 1
				proj_engines[eng.engine_id] = counts
				for key in ("synced", "pending", "syncing", "failed"):
					by_engine_totals[eng.engine_id][key] += counts[key]

			project_rows.append(
				{
					"project_id": str(proj.project_id),
					"project_name": proj.project_name,
					"status": _safe_str(proj.status),
					"total_completed_jobs": len(completed),
					"by_engine": proj_engines,
				}
			)

		return {
			"total_projects": len(projects),
			"total_completed_jobs": total_completed_jobs,
			"by_engine": by_engine_totals,
			"projects": project_rows,
		}

	def _build_graph_sync_overview(
		self,
		graph_engines: List[Any],
		project_repo: Optional[IProjectRepository],
		detection_job_repo: Optional[IDetectionJobRepository],
		graph_sync_repo: Optional[IGraphSyncRepository],
	) -> Dict[str, Any]:
		if project_repo is None or detection_job_repo is None or graph_sync_repo is None:
			return {"total_projects": 0, "total_completed_jobs": 0, "by_engine": {}, "projects": []}

		projects = project_repo.list_all(include_archived=True)
		by_engine_totals: Dict[str, Dict[str, int]] = {
			eng.engine_id: {"synced": 0, "pending": 0, "syncing": 0, "failed": 0}
			for eng in graph_engines
		}
		records_by_engine: Dict[str, Dict[Tuple[UUID, UUID], GraphSyncRecord]] = {}
		for eng in graph_engines:
			if eng.requires_sync:
				recs = graph_sync_repo.list_by_engine(eng.engine_id)
				records_by_engine[eng.engine_id] = {(r.project_id, r.detection_job_id): r for r in recs}

		total_completed_jobs = 0
		project_rows: List[Dict[str, Any]] = []
		for proj in projects:
			completed = [j for j in detection_job_repo.list_by_project(proj.project_id) if _is_completed_job(j)]
			total_completed_jobs += len(completed)
			proj_engines: Dict[str, Dict[str, int]] = {}
			for eng in graph_engines:
				if not eng.requires_sync:
					counts = {"synced": len(completed), "pending": 0, "syncing": 0, "failed": 0}
				else:
					counts = {"synced": 0, "pending": 0, "syncing": 0, "failed": 0}
					rec_map = records_by_engine.get(eng.engine_id, {})
					for job in completed:
						rec = rec_map.get((proj.project_id, job.job_id))
						if rec is None:
							counts["pending"] += 1
						else:
							st = _safe_str(rec.status)
							if st == GraphSyncStatus.SYNCED.value:
								counts["synced"] += 1
							elif st == GraphSyncStatus.SYNCING.value:
								counts["syncing"] += 1
							elif st == GraphSyncStatus.FAILED.value:
								counts["failed"] += 1
							else:
								counts["pending"] += 1
				proj_engines[eng.engine_id] = counts
				for key in ("synced", "pending", "syncing", "failed"):
					by_engine_totals[eng.engine_id][key] += counts[key]

			project_rows.append(
				{
					"project_id": str(proj.project_id),
					"project_name": proj.project_name,
					"status": _safe_str(proj.status),
					"total_completed_jobs": len(completed),
					"by_engine": proj_engines,
				}
			)

		return {
			"total_projects": len(projects),
			"total_completed_jobs": total_completed_jobs,
			"by_engine": by_engine_totals,
			"projects": project_rows,
		}

	def get_admin_config_view(
		self,
		project_repo: Optional[IProjectRepository] = None,
		detection_job_repo: Optional[IDetectionJobRepository] = None,
		olap_sync_repo: Optional[IOlapSyncRepository] = None,
		graph_sync_repo: Optional[IGraphSyncRepository] = None,
		workload_inspector: Optional[IActiveWorkloadInspector] = None,
		*,
		check_availability: bool = False,
		olap_availability: Optional[Dict[str, Tuple[bool, Optional[str]]]] = None,
		graph_availability: Optional[Dict[str, Tuple[bool, Optional[str]]]] = None,
	) -> Dict[str, Any]:
		olap = self.get_olap_settings()
		graph = self.get_graph_settings()

		olap_reg = self.runtime_resolver.build_olap_registry(olap)
		graph_reg = self.runtime_resolver.build_graph_registry(graph)
		olap_engines = olap_reg.list_engines()
		graph_engines = graph_reg.list_engines()

		olap_engine_list = []
		for eng in olap_engines:
			if olap_availability and eng.engine_id in olap_availability:
				avail, reason = olap_availability[eng.engine_id]
			elif check_availability or not eng.requires_sync:
				avail, reason = eng.is_available()
			else:
				avail, reason = (False, "Chưa kiểm tra kết nối")
			olap_engine_list.append(
				{
					"engine_id": eng.engine_id,
					"display_name": eng.display_name,
					"requires_sync": eng.requires_sync,
					"available": avail,
					"unavailable_reason": reason,
				}
			)

		graph_engine_list = []
		for eng in graph_engines:
			if graph_availability and eng.engine_id in graph_availability:
				avail, reason = graph_availability[eng.engine_id]
			elif check_availability or not eng.requires_sync:
				avail, reason = eng.is_available()
			else:
				avail, reason = (False, "Chưa kiểm tra kết nối")
			graph_engine_list.append(
				{
					"engine_id": eng.engine_id,
					"display_name": eng.display_name,
					"requires_sync": eng.requires_sync,
					"available": avail,
					"unavailable_reason": reason,
				}
			)

		age_has_secret = bool(graph.apache_age.encrypted_secret) or (
			not graph.apache_age.use_primary_db and self.runtime_resolver.has_env_age_secret()
		)
		age_masked_url = graph.apache_age.masked_db_url or (
			None if graph.apache_age.use_primary_db else self.runtime_resolver.get_masked_env_age_url()
		)
		env_olap_defaults = self.runtime_resolver.get_olap_env_defaults()
		ch_has_secret = bool(olap.clickhouse.encrypted_secret) or (
			olap.clickhouse.host == env_olap_defaults.clickhouse.host
			and self.runtime_resolver.has_env_clickhouse_secret()
		)

		return {
			"olap": {
				"active_engine_id": olap.active_engine_id,
				"sync_auto": olap.sync_auto,
				"sync_batch_size": olap.sync_batch_size,
				"stale_sync_timeout_minutes": olap.stale_sync_timeout_minutes,
				"clickhouse": {
					"host": olap.clickhouse.host,
					"port": olap.clickhouse.port,
					"username": olap.clickhouse.username,
					"database": olap.clickhouse.database,
					"secure": olap.clickhouse.secure,
					"has_secret": ch_has_secret,
				},
				"engines": olap_engine_list,
				"sync_overview": self._build_olap_sync_overview(olap_engines, project_repo, detection_job_repo, olap_sync_repo),
			},
			"graph": {
				"active_engine_id": graph.active_engine_id,
				"sync_auto": graph.sync_auto,
				"sync_batch_size": graph.sync_batch_size,
				"stale_sync_timeout_minutes": graph.stale_sync_timeout_minutes,
				"cache_max_entries": graph.cache_max_entries,
				"cache_ttl_seconds": graph.cache_ttl_seconds,
				"buffer_pool_mb": graph.buffer_pool_mb,
				"super_node_degree": graph.super_node_degree,
				"apache_age": {
					"graph_name": graph.apache_age.graph_name,
					"use_primary_db": graph.apache_age.use_primary_db,
					"masked_db_url": age_masked_url,
					"has_secret": age_has_secret,
				},
				"engines": graph_engine_list,
				"sync_overview": self._build_graph_sync_overview(graph_engines, project_repo, detection_job_repo, graph_sync_repo),
			},
			"maintenance": self.get_public_maintenance_status(workload_inspector),
			"deployment": self.runtime_resolver.get_deployment_info(),
		}


class StorageMigrationService:
	"""Coordinates the system maintenance & engine cutover state machine (IDLE -> DRAINING -> MIGRATING -> IDLE | FAILED)."""

	def __init__(
		self,
		config_service: StorageEngineConfigService,
		settings_repo: ISystemSettingsRepository,
		runtime_resolver: IStorageEngineRuntimeResolver,
		secret_cipher: Optional[ISecretCipher],
		olap_sync_repo: IOlapSyncRepository,
		graph_sync_repo: IGraphSyncRepository,
		project_repo: IProjectRepository,
		detection_job_repo: IDetectionJobRepository,
		workload_inspector: IActiveWorkloadInspector,
	) -> None:
		self.config_service = config_service
		self.settings_repo = settings_repo
		self.runtime_resolver = runtime_resolver
		self.secret_cipher = secret_cipher
		self.olap_sync_repo = olap_sync_repo
		self.graph_sync_repo = graph_sync_repo
		self.project_repo = project_repo
		self.detection_job_repo = detection_job_repo
		self.workload_inspector = workload_inspector

	def _resolve_target_engine(self, domain: StorageEngineDomain, target_engine_id: str, staged_dict: Dict[str, Any]):
		if domain == StorageEngineDomain.OLAP:
			reg = self.runtime_resolver.build_olap_registry(OlapStorageSettings.model_validate(staged_dict))
			return reg.resolve(target_engine_id)
		reg = self.runtime_resolver.build_graph_registry(GraphStorageSettings.model_validate(staged_dict))
		return reg.resolve(target_engine_id)

	def _promote_staged_config(
		self,
		state: MaintenanceState,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> None:
		if not state.staged_config or state.domain is None or not state.target_engine_id:
			return
		payload = dict(state.staged_config)
		payload["active_engine_id"] = state.target_engine_id
		if state.domain == StorageEngineDomain.OLAP:
			self.config_service.save_olap_settings(
				OlapStorageSettings.model_validate(payload),
				updated_by_user_id=updated_by_user_id,
				actor_username=actor_username,
			)
		else:
			self.config_service.save_graph_settings(
				GraphStorageSettings.model_validate(payload),
				updated_by_user_id=updated_by_user_id,
				actor_username=actor_username,
			)

	def _mark_target_jobs_pending(
		self,
		domain: StorageEngineDomain,
		engine_id: str,
		jobs_by_pair: List[Tuple[UUID, UUID, str]],
	) -> None:
		now = datetime.now(timezone.utc)
		if domain == StorageEngineDomain.OLAP:
			for proj_id, job_id, fingerprint in jobs_by_pair:
				existing = self.olap_sync_repo.get_by_project_engine_job(proj_id, engine_id, job_id)
				self.olap_sync_repo.upsert(
					OlapSyncRecord(
						sync_id=existing.sync_id if existing else uuid4(),
						project_id=proj_id,
						engine_id=engine_id,
						detection_job_id=job_id,
						status=OlapSyncStatus.PENDING,
						records_synced=existing.records_synced if existing else 0,
						source_fingerprint=fingerprint,
						error_message=None,
						attempt_count=existing.attempt_count if existing else 0,
						synced_at=existing.synced_at if existing else None,
						created_at=existing.created_at if existing else now,
						updated_at=now,
					)
				)
		else:
			for proj_id, job_id, _fingerprint in jobs_by_pair:
				existing = self.graph_sync_repo.get_by_key(proj_id, engine_id, job_id)
				self.graph_sync_repo.upsert(
					GraphSyncRecord(
						sync_id=existing.sync_id if existing else uuid4(),
						project_id=proj_id,
						engine_id=engine_id,
						detection_job_id=job_id,
						status=GraphSyncStatus.PENDING,
						nodes_synced=existing.nodes_synced if existing else 0,
						edges_synced=existing.edges_synced if existing else 0,
						source_fingerprint=existing.source_fingerprint if existing else None,
						error_message=None,
						attempt_count=existing.attempt_count if existing else 0,
						synced_at=existing.synced_at if existing else None,
						created_at=existing.created_at if existing else now,
						updated_at=now,
					)
				)

	def start_migration(
		self,
		domain: StorageEngineDomain,
		target_engine_id: str,
		config_patch: Optional[Dict[str, Any]] = None,
		secret_patch: Optional[Dict[str, Any]] = None,
		*,
		sync_mode: str = "incremental",
		include_archived: bool = True,
		reason: Optional[str] = None,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MaintenanceState:
		current_state = self.config_service.get_maintenance_state(for_update=True)
		if current_state.status != MaintenanceStatus.IDLE:
			raise ResourceConflictError(
				f"Hệ thống đang ở trạng thái bảo trì '{current_state.status.value}', không thể bắt đầu chuyển đổi mới."
			)
		norm_mode = (sync_mode or "incremental").strip().lower()
		if norm_mode not in ("incremental", "full_rebuild"):
			raise ValueError(f"Chế độ đồng bộ không hợp lệ: '{sync_mode}'.")

		clean_target = (target_engine_id or "").strip().lower()
		source_id = (
			self.config_service.get_olap_settings().active_engine_id
			if domain == StorageEngineDomain.OLAP
			else self.config_service.get_graph_settings().active_engine_id
		)
		staged_dict, _ = self.config_service.merge_domain_settings(
			domain,
			config_patch,
			secret_patch,
			target_engine_id=clean_target,
		)
		# Verify engine exists in registry
		self._resolve_target_engine(domain, clean_target, staged_dict)

		now = datetime.now(timezone.utc)
		new_state = MaintenanceState(
			status=MaintenanceStatus.DRAINING,
			migration_id=str(uuid4()),
			domain=domain,
			source_engine_id=source_id,
			target_engine_id=clean_target,
			sync_mode=norm_mode,
			include_archived=bool(include_archived),
			purge_completed=(norm_mode != "full_rebuild"),
			staged_config=staged_dict,
			target_job_refs=[],
			reason=reason or f"Chuyển đổi {domain.value} từ {source_id} sang {clean_target}",
			error_message=None,
			started_by=actor_username,
			started_at=now,
			drain_completed_at=None,
			completed_at=None,
			updated_at=now,
			progress=MigrationProgressSummary(),
		)
		return self.config_service.save_maintenance_state(
			new_state,
			updated_by_user_id=updated_by_user_id,
			actor_username=actor_username,
		)

	def evaluate_drain_and_plan(
		self,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MigrationDispatchPlan:
		state = self.config_service.get_maintenance_state(for_update=True)
		if state.status != MaintenanceStatus.DRAINING:
			return MigrationDispatchPlan(action="NOOP", state=state)

		now_drain = datetime.now(timezone.utc)
		olap_timeout = max(1, int(self.config_service.get_olap_settings().stale_sync_timeout_minutes or 30))
		graph_timeout = max(1, int(self.config_service.get_graph_settings().stale_sync_timeout_minutes or 30))
		self.olap_sync_repo.fail_stale_syncing(
			None,
			now_drain - timedelta(minutes=olap_timeout),
			f"Tác vụ đồng bộ OLAP quá hạn ({olap_timeout} phút trong trạng thái SYNCING).",
		)
		self.graph_sync_repo.fail_stale_syncing(
			None,
			now_drain - timedelta(minutes=graph_timeout),
			f"Tác vụ đồng bộ đồ thị quá hạn ({graph_timeout} phút trong trạng thái SYNCING).",
		)

		workloads = self.workload_inspector.get_active_workloads()
		if workloads.total > 0:
			return MigrationDispatchPlan(action="WAIT", state=state)

		if state.domain is None or not state.target_engine_id or not state.staged_config:
			state.status = MaintenanceStatus.FAILED
			state.error_message = "Thiếu thông tin staged_config để tiếp tục chuyển đổi."
			saved = self.config_service.save_maintenance_state(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			return MigrationDispatchPlan(action="FAILED", state=saved)

		target_engine = self._resolve_target_engine(state.domain, state.target_engine_id, state.staged_config)
		now = datetime.now(timezone.utc)

		if not target_engine.requires_sync:
			self._promote_staged_config(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			state.status = MaintenanceStatus.IDLE
			state.purge_completed = False
			state.staged_config = None
			state.target_job_refs = []
			state.drain_completed_at = now
			state.completed_at = now
			state.error_message = None
			saved = self.config_service.save_maintenance_state(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			return MigrationDispatchPlan(action="COMPLETED", state=saved)

		projects = self.project_repo.list_all(include_archived=state.include_archived)
		all_completed: List[Tuple[UUID, UUID, str]] = []
		target_jobs: List[Tuple[UUID, UUID, str]] = []
		target_project_ids: set[UUID] = set()

		existing_olap: Dict[Tuple[UUID, UUID], OlapSyncRecord] = {}
		existing_graph: Dict[Tuple[UUID, UUID], GraphSyncRecord] = {}
		if state.domain == StorageEngineDomain.OLAP:
			for rec in self.olap_sync_repo.list_by_engine(state.target_engine_id):
				existing_olap[(rec.project_id, rec.detection_job_id)] = rec
		else:
			for rec in self.graph_sync_repo.list_by_engine(state.target_engine_id):
				existing_graph[(rec.project_id, rec.detection_job_id)] = rec

		for proj in projects:
			jobs = self.detection_job_repo.list_by_project(proj.project_id)
			for job in jobs:
				if not _is_completed_job(job):
					continue
				fp = str(job.output_path or "")
				all_completed.append((proj.project_id, job.job_id, fp))
				if state.sync_mode == "full_rebuild":
					target_jobs.append((proj.project_id, job.job_id, fp))
					target_project_ids.add(proj.project_id)
				else:
					if state.domain == StorageEngineDomain.OLAP:
						rec = existing_olap.get((proj.project_id, job.job_id))
						if rec is None or _safe_str(rec.status) != OlapSyncStatus.SYNCED.value or (rec.source_fingerprint and rec.source_fingerprint != fp):
							target_jobs.append((proj.project_id, job.job_id, fp))
							target_project_ids.add(proj.project_id)
					else:
						grec = existing_graph.get((proj.project_id, job.job_id))
						if grec is None or _safe_str(grec.status) != GraphSyncStatus.SYNCED.value:
							target_jobs.append((proj.project_id, job.job_id, fp))
							target_project_ids.add(proj.project_id)

		if not target_jobs:
			self._promote_staged_config(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			state.status = MaintenanceStatus.IDLE
			state.purge_completed = False
			state.staged_config = None
			state.target_job_refs = []
			state.drain_completed_at = now
			state.completed_at = now
			state.error_message = None
			state.progress = MigrationProgressSummary(
				total_projects=len(projects),
				total_jobs=0,
				synced_jobs=0,
				pending_jobs=0,
				syncing_jobs=0,
				failed_jobs=0,
			)
			saved = self.config_service.save_maintenance_state(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			return MigrationDispatchPlan(action="COMPLETED", state=saved)

		self._mark_target_jobs_pending(state.domain, state.target_engine_id, target_jobs)
		state.status = MaintenanceStatus.MIGRATING
		state.purge_completed = (state.sync_mode != "full_rebuild")
		state.drain_completed_at = now
		state.target_job_refs = [{"project_id": str(pid), "job_id": str(jid)} for pid, jid, _ in target_jobs]
		state.progress = MigrationProgressSummary(
			total_projects=len(target_project_ids),
			total_jobs=len(target_jobs),
			synced_jobs=0,
			pending_jobs=len(target_jobs),
			syncing_jobs=0,
			failed_jobs=0,
		)
		saved = self.config_service.save_maintenance_state(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
		return MigrationDispatchPlan(
			action="DISPATCH",
			state=saved,
			jobs=[(pid, jid) for pid, jid, _ in target_jobs],
		)

	def mark_purge_completed(
		self,
		*,
		expected_migration_id: Optional[str] = None,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MaintenanceState:
		"""Record that target project purge finished cleanly during full_rebuild."""
		state = self.config_service.get_maintenance_state(for_update=True)
		if expected_migration_id is not None and (
			state.status != MaintenanceStatus.MIGRATING
			or str(state.migration_id or "") != str(expected_migration_id)
		):
			return state
		state.purge_completed = True
		return self.config_service.save_maintenance_state(
			state,
			updated_by_user_id=updated_by_user_id,
			actor_username=actor_username,
		)

	def reset_target_jobs_pending(self, project_ids: Optional[List[UUID]] = None) -> None:
		"""Ensure target job rows remain PENDING after a full_rebuild project purge."""
		state = self.config_service.get_maintenance_state()
		if state.domain is None or not state.target_engine_id:
			return
		allowed = {str(p) for p in project_ids} if project_ids is not None else None
		pairs: List[Tuple[UUID, UUID, str]] = []
		for ref in state.target_job_refs:
			if allowed is not None and ref["project_id"] not in allowed:
				continue
			job = self.detection_job_repo.get_by_id(UUID(ref["job_id"]))
			fp = str(job.output_path or "") if job else ""
			pairs.append((UUID(ref["project_id"]), UUID(ref["job_id"]), fp))
		self._mark_target_jobs_pending(state.domain, state.target_engine_id, pairs)

	def reconcile_migrating_progress(
		self,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MaintenanceState:
		state = self.config_service.get_maintenance_state(for_update=True)
		if state.status != MaintenanceStatus.MIGRATING or state.domain is None or not state.target_engine_id:
			return state

		timeout_minutes = 30
		if isinstance(state.staged_config, dict):
			timeout_minutes = int(state.staged_config.get("stale_sync_timeout_minutes") or 30)
		now = datetime.now(timezone.utc)
		cutoff = now - timedelta(minutes=max(1, timeout_minutes))
		stale_msg = f"Tác vụ đồng bộ bị quá thời gian chờ ({timeout_minutes} phút trong trạng thái SYNCING)."

		if state.domain == StorageEngineDomain.OLAP:
			self.olap_sync_repo.fail_stale_syncing(state.target_engine_id, cutoff, stale_msg)
			recs = self.olap_sync_repo.list_by_engine(state.target_engine_id)
			by_key = {(str(r.project_id), str(r.detection_job_id)): r for r in recs}
			synced_val = OlapSyncStatus.SYNCED.value
			syncing_val = OlapSyncStatus.SYNCING.value
			failed_val = OlapSyncStatus.FAILED.value
		else:
			self.graph_sync_repo.fail_stale_syncing(state.target_engine_id, cutoff, stale_msg)
			grecs = self.graph_sync_repo.list_by_engine(state.target_engine_id)
			by_key = {(str(r.project_id), str(r.detection_job_id)): r for r in grecs}
			synced_val = GraphSyncStatus.SYNCED.value
			syncing_val = GraphSyncStatus.SYNCING.value
			failed_val = GraphSyncStatus.FAILED.value

		synced = 0
		pending = 0
		syncing = 0
		failed = 0
		first_error: Optional[str] = None
		project_ids: set[str] = set()

		for ref in state.target_job_refs:
			pid_s, jid_s = ref["project_id"], ref["job_id"]
			project_ids.add(pid_s)
			rec = by_key.get((pid_s, jid_s))
			if rec is None:
				pending += 1
				continue
			st = _safe_str(rec.status)
			if st == synced_val:
				synced += 1
			elif st == syncing_val:
				syncing += 1
			elif st == failed_val:
				failed += 1
				if first_error is None and getattr(rec, "error_message", None):
					first_error = sanitize_error_message(str(rec.error_message))
			else:
				pending += 1

		state.progress = MigrationProgressSummary(
			total_projects=len(project_ids),
			total_jobs=len(state.target_job_refs),
			synced_jobs=synced,
			pending_jobs=pending,
			syncing_jobs=syncing,
			failed_jobs=failed,
		)

		if pending == 0 and syncing == 0:
			if failed == 0:
				self._promote_staged_config(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
				state.status = MaintenanceStatus.IDLE
				state.purge_completed = False
				state.staged_config = None
				state.completed_at = now
				state.error_message = None
			else:
				state.status = MaintenanceStatus.FAILED
				state.error_message = first_error or f"{failed} tác vụ đồng bộ thất bại."

		return self.config_service.save_maintenance_state(
			state,
			updated_by_user_id=updated_by_user_id,
			actor_username=actor_username,
		)

	def retry_migration(
		self,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MigrationDispatchPlan:
		state = self.config_service.get_maintenance_state(for_update=True)
		if state.status != MaintenanceStatus.FAILED:
			raise ResourceConflictError(
				f"Chỉ có thể thử lại khi quá trình chuyển đổi đang ở trạng thái FAILED (hiện tại: {state.status.value})."
			)
		if state.domain is None or not state.target_engine_id:
			raise ValueError("Thiếu thông tin migration để thử lại.")

		if state.domain == StorageEngineDomain.OLAP:
			recs = self.olap_sync_repo.list_by_engine(state.target_engine_id)
			by_key = {(str(r.project_id), str(r.detection_job_id)): r for r in recs}
			synced_val = OlapSyncStatus.SYNCED.value
			syncing_val = OlapSyncStatus.SYNCING.value
		else:
			grecs = self.graph_sync_repo.list_by_engine(state.target_engine_id)
			by_key = {(str(r.project_id), str(r.detection_job_id)): r for r in grecs}
			synced_val = GraphSyncStatus.SYNCED.value
			syncing_val = GraphSyncStatus.SYNCING.value

		syncing_count = 0
		failed_pairs: List[Tuple[UUID, UUID, str]] = []
		for ref in state.target_job_refs:
			pid_s, jid_s = ref["project_id"], ref["job_id"]
			rec = by_key.get((pid_s, jid_s))
			st = _safe_str(rec.status) if rec is not None else None
			if st == syncing_val:
				syncing_count += 1
			elif st != synced_val:
				job = self.detection_job_repo.get_by_id(UUID(jid_s))
				fp = str(job.output_path or "") if job else ""
				failed_pairs.append((UUID(pid_s), UUID(jid_s), fp))

		if syncing_count > 0:
			raise ResourceConflictError(
				f"Còn {syncing_count} tác vụ đang đồng bộ (SYNCING), vui lòng đợi hoàn tất hoặc quá hạn trước khi thử lại."
			)

		if not failed_pairs:
			self._promote_staged_config(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			now = datetime.now(timezone.utc)
			state.status = MaintenanceStatus.IDLE
			state.purge_completed = False
			state.staged_config = None
			state.completed_at = now
			state.error_message = None
			saved = self.config_service.save_maintenance_state(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
			return MigrationDispatchPlan(action="COMPLETED", state=saved)

		self._mark_target_jobs_pending(state.domain, state.target_engine_id, failed_pairs)
		state.migration_id = str(uuid4())
		state.status = MaintenanceStatus.MIGRATING
		state.error_message = None
		state.progress.failed_jobs = 0
		state.progress.pending_jobs = len(failed_pairs)
		saved = self.config_service.save_maintenance_state(state, updated_by_user_id=updated_by_user_id, actor_username=actor_username)
		return MigrationDispatchPlan(
			action="DISPATCH",
			state=saved,
			jobs=[(pid, jid) for pid, jid, _ in failed_pairs],
		)

	def cancel_migration(
		self,
		*,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MaintenanceState:
		state = self.config_service.get_maintenance_state(for_update=True)
		if state.status not in (
			MaintenanceStatus.DRAINING,
			MaintenanceStatus.MIGRATING,
			MaintenanceStatus.FAILED,
		):
			raise ResourceConflictError(
				f"Chỉ có thể hủy bảo trì khi đang ở trạng thái DRAINING, MIGRATING hoặc FAILED (hiện tại: {state.status.value})."
			)
		now = datetime.now(timezone.utc)
		state.status = MaintenanceStatus.IDLE
		state.purge_completed = False
		state.staged_config = None
		state.target_job_refs = []
		state.error_message = None
		state.completed_at = now
		return self.config_service.save_maintenance_state(
			state,
			updated_by_user_id=updated_by_user_id,
			actor_username=actor_username,
		)

	def fail_migration(
		self,
		error_message: str,
		*,
		expected_migration_id: Optional[str] = None,
		updated_by_user_id: Optional[UUID] = None,
		actor_username: Optional[str] = None,
	) -> MaintenanceState:
		state = self.config_service.get_maintenance_state(for_update=True)
		if state.status == MaintenanceStatus.IDLE:
			return state
		if expected_migration_id is not None and (
			state.status != MaintenanceStatus.MIGRATING
			or str(state.migration_id or "") != str(expected_migration_id)
		):
			return state
		state.status = MaintenanceStatus.FAILED
		state.error_message = sanitize_error_message(error_message or "Chuyển đổi động cơ lưu trữ thất bại.")
		return self.config_service.save_maintenance_state(
			state,
			updated_by_user_id=updated_by_user_id,
			actor_username=actor_username,
		)
