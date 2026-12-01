"""FastAPI dependency providers for the `insight` domain (moved from dependencies.py, 26-11-14, ISS-026; pluggable OLAP ISS-067)."""

import logging
from typing import Callable, Optional

from fastapi import Depends

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.services.insight_report.olap_ports import (
	AnalyticEngineRegistry,
	IAnalyticEngineProvider,
)
from usfds_core.services.insight_report.olap_sync_service import OlapSyncService
from usfds_core.services.insight_report.service import InsightReportService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.analytics import ClickHouseConfig, build_analytic_engine_registry
from usfds_infra.database import (
	SqlCustomReportRepository,
	SqlOlapSyncRepository,
	SqliteDetectionJobRepository,
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteRuleRepository,
	SqliteRuleVersionRepository,
)
from usfds_infra.database.case_repositories import (
	SqliteAuditRepository,
	SqliteBlacklistRepository,
	SqliteCaseRepository,
)
from usfds_infra.job_queue import JOB_OLAP_SYNC, QUEUE_ANALYTICS
from usfds_server.config import settings
from usfds_server.dependencies import get_job_queue, get_storage
from usfds_server.providers.repos import (
	get_audit_repo,
	get_blacklist_repo,
	get_case_repo,
	get_custom_report_repo,
	get_detection_job_repo,
	get_model_repo,
	get_model_version_repo,
	get_olap_sync_repo,
	get_project_repo,
	get_rule_repo,
	get_rule_version_repo,
)

logger = logging.getLogger(__name__)


def get_analytic_engine_registry(
	storage: IFileStorage = Depends(get_storage),
) -> AnalyticEngineRegistry:
	"""Build the pluggable OLAP analytic engine registry from deployment settings (P-02, ISS-067)."""
	ch_config = ClickHouseConfig(
		host=settings.clickhouse_host,
		port=settings.clickhouse_port,
		username=settings.clickhouse_user,
		password=settings.clickhouse_password,
		database=settings.clickhouse_database,
		secure=settings.clickhouse_secure,
		batch_size=settings.olap_sync_batch_size,
	)
	return build_analytic_engine_registry(file_storage=storage, clickhouse_config=ch_config)


def get_active_analytic_engine(
	storage: IFileStorage = Depends(get_storage),
) -> IAnalyticEngineProvider:
	"""Resolve the active OLAP engine configured via USFDS_OLAP_ENGINE."""
	registry = get_analytic_engine_registry(storage=storage)
	return registry.resolve(settings.olap_engine)


def get_insight_report_service(
	project_repo: SqliteProjectRepository = Depends(get_project_repo),
	detection_job_repo: SqliteDetectionJobRepository = Depends(get_detection_job_repo),
	case_repo: SqliteCaseRepository = Depends(get_case_repo),
	blacklist_repo: SqliteBlacklistRepository = Depends(get_blacklist_repo),
	audit_repo: SqliteAuditRepository = Depends(get_audit_repo),
	rule_repo: SqliteRuleRepository = Depends(get_rule_repo),
	rule_version_repo: SqliteRuleVersionRepository = Depends(get_rule_version_repo),
	storage: IFileStorage = Depends(get_storage),
	model_version_repo: SqliteModelVersionRepository = Depends(get_model_version_repo),
	model_repo: SqliteModelRepository = Depends(get_model_repo),
	custom_report_repo: SqlCustomReportRepository = Depends(get_custom_report_repo),
) -> InsightReportService:
	return InsightReportService(
		project_repo=project_repo,
		detection_job_repo=detection_job_repo,
		case_repo=case_repo,
		blacklist_repo=blacklist_repo,
		audit_repo=audit_repo,
		rule_repo=rule_repo,
		rule_version_repo=rule_version_repo,
		file_storage=storage,
		model_version_repo=model_version_repo,
		model_repo=model_repo,
		analytic_engine=get_active_analytic_engine(storage=storage),
		custom_report_repo=custom_report_repo,
	)


def get_olap_sync_service(
	project_repo: SqliteProjectRepository = Depends(get_project_repo),
	detection_job_repo: SqliteDetectionJobRepository = Depends(get_detection_job_repo),
	olap_sync_repo: SqlOlapSyncRepository = Depends(get_olap_sync_repo),
	storage: IFileStorage = Depends(get_storage),
) -> OlapSyncService:
	return OlapSyncService(
		analytic_engine=get_active_analytic_engine(storage=storage),
		olap_sync_repo=olap_sync_repo,
		detection_job_repo=detection_job_repo,
		project_repo=project_repo,
		file_storage=storage,
	)


def build_olap_sync_trigger(
	project_repo: Optional[SqliteProjectRepository],
	detection_job_repo: Optional[SqliteDetectionJobRepository],
	olap_sync_repo: Optional[SqlOlapSyncRepository],
	storage: Optional[IFileStorage],
) -> Optional[Callable[[DetectionJob], None]]:
	"""Build a non-blocking post-inference OLAP sync callback when active engine requires_sync."""
	if not settings.olap_sync_auto or storage is None:
		return None
	engine = get_active_analytic_engine(storage=storage)
	if not engine.requires_sync:
		return None

	def _trigger(job: DetectionJob) -> None:
		sync_svc = OlapSyncService(
			analytic_engine=engine,
			olap_sync_repo=olap_sync_repo,
			detection_job_repo=detection_job_repo,
			project_repo=project_repo,
			file_storage=storage,
		)
		if settings.dispatch_backend == "queue":
			sync_svc.mark_job_pending(job)
			if olap_sync_repo is not None:
				olap_sync_repo.session.commit()
			get_job_queue().enqueue(
				QUEUE_ANALYTICS,
				JOB_OLAP_SYNC,
				{
					"project_id": str(job.project_id),
					"mode": "incremental",
					"job_id": str(job.job_id),
					"raise_on_failure": True,
				},
				job_id=f"olap-sync-{job.job_id}",
				attempts=3,
			)
		else:
			sync_svc.sync_job(job)

	return _trigger
