"""FastAPI providers for pluggable data source ingestion (ISS-070)."""
from dataclasses import dataclass
from typing import Any, Optional, Tuple
from uuid import UUID

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from usfds_core.domain.entities.auth import ActorContext, AuthenticationError
from usfds_core.domain.entities.ingestion import IngestionApiKey
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.data_management.ingestion_ports import DataSourceConnectorRegistry, ISecretCipher
from usfds_core.services.data_management.source_ingestion_service import SourceIngestionService
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database.repos.system_settings import SqlSystemSettingsRepository
from usfds_infra.ingestion.runner import build_ingestion_runtime, build_source_ingestion_service
from usfds_server.config import settings
from usfds_server.dependencies import get_db, get_job_queue, get_storage
from usfds_core.domain.entities.system import User
from usfds_core.services.auth.auth_service import AuthService
from usfds_infra.database.repos.auth import SqlUserRepository
from usfds_server.providers.auth import get_auth_service, get_authz_service, get_current_user, get_user_repo
from usfds_server.providers.repos import get_system_settings_repo

API_KEY_HEADER_SCHEME = "apikey"


def _own_database_urls() -> Tuple[str, ...]:
	"""USFDS's own OLTP database, which no connector may read."""
	if settings.db_url:
		return (settings.db_url,)
	from pathlib import Path

	return (f"sqlite:///{Path(settings.db_path).resolve()}", f"sqlite:///{settings.db_path}")


def get_ingestion_runtime() -> Tuple[ISecretCipher, DataSourceConnectorRegistry]:
	return build_ingestion_runtime(
		encryption_key=settings.credentials_encryption_key,
		jwt_secret=settings.jwt_secret,
		auth_mode=settings.auth_mode,
		allow_private_networks=settings.ingestion_allow_private_networks,
		blocked_cidrs_csv=settings.ingestion_blocked_cidrs,
		allow_sqlite=settings.ingestion_allow_sqlite,
		own_database_urls=_own_database_urls(),
	)


def get_system_settings_service(
	repo: SqlSystemSettingsRepository = Depends(get_system_settings_repo),
) -> SystemSettingsService:
	return SystemSettingsService(settings_repo=repo)


def ingestion_job_queue() -> Optional[Any]:
	return get_job_queue() if settings.dispatch_backend == "queue" else None


def get_source_ingestion_service(
	db: Session = Depends(get_db),
	storage: IFileStorage = Depends(get_storage),
) -> SourceIngestionService:
	cipher, registry = get_ingestion_runtime()
	return build_source_ingestion_service(db, storage, cipher, registry, job_queue=ingestion_job_queue())


@dataclass
class PushAuthContext:
	"""Credentials of a Push API caller, resolved lazily because `project_id` arrives in the request body/headers."""

	service: SourceIngestionService
	authz: AuthzService
	raw_api_key: Optional[str] = None
	jwt_actor_user_id: Optional[UUID] = None

	def authorize(self, project_id: UUID, auto_detect: bool = False) -> ActorContext:
		"""Return the acting user after verifying key scope/project (INV-002) and the user's current RBAC.

		The run is attributed to the key creator, whose account must still be ACTIVE and still hold
		`dataset:create` (and `detection:create` for auto_detect) on the project (INV-001..003).
		"""
		if self.raw_api_key:
			scopes = ["ingest:push"] + (["detection:trigger"] if auto_detect else [])
			key: IngestionApiKey = self.service.authenticate_api_key(self.raw_api_key, project_id, scopes)
			user_id = key.user_id
		else:
			assert self.jwt_actor_user_id is not None
			user_id = self.jwt_actor_user_id
		actor = self.authz.get_actor_context(user_id)  # raises AuthenticationError for disabled users
		self.authz.require_project_permission(actor, "dataset:create", project_id, action="create")
		if auto_detect:
			self.authz.require_project_permission(actor, "detection:create", project_id, action="create")
		return actor


def _extract_api_key(x_api_key: Optional[str], authorization: Optional[str]) -> Optional[str]:
	if x_api_key and x_api_key.strip():
		return x_api_key.strip()
	if authorization:
		scheme, _, value = authorization.partition(" ")
		if scheme.lower() == API_KEY_HEADER_SCHEME and value.strip():
			return value.strip()
	return None


def _optional_current_user(
	x_api_key: Optional[str] = Header(default=None),
	authorization: Optional[str] = Header(default=None),
	auth_service: AuthService = Depends(get_auth_service),
	user_repo: SqlUserRepository = Depends(get_user_repo),
) -> Optional[User]:
	"""Resolve the JWT user unless the caller presented a Push API key."""
	if _extract_api_key(x_api_key, authorization):
		return None
	return get_current_user(authorization=authorization, auth_service=auth_service, user_repo=user_repo)


def get_push_auth_context(
	x_api_key: Optional[str] = Header(default=None),
	authorization: Optional[str] = Header(default=None),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
	authz: AuthzService = Depends(get_authz_service),
	jwt_user: Optional[User] = Depends(_optional_current_user),
) -> PushAuthContext:
	"""Authenticate a Push API call by `X-API-Key` / `Authorization: ApiKey ...`, or by a normal Bearer JWT."""
	raw_key = _extract_api_key(x_api_key, authorization)
	if raw_key:
		service.verify_api_key(raw_key)  # reject junk keys before any request body is read (INV-001)
		return PushAuthContext(service=service, authz=authz, raw_api_key=raw_key)
	if jwt_user is None:
		raise AuthenticationError("Authentication required")
	return PushAuthContext(service=service, authz=authz, jwt_actor_user_id=jwt_user.user_id)
