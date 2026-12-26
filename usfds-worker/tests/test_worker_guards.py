"""Automated worker queue & error-classification guards for usfds-worker (INV-008)."""
from usfds_infra import job_queue
from usfds_worker.main import (
	ANALYTICS_QUEUE_HANDLERS,
	BATCH_INFERENCE_QUEUE_HANDLERS,
	DATA_PIPELINE_QUEUE_HANDLERS,
	NON_RETRYABLE_ERRORS,
	TRAINING_QUEUE_HANDLERS,
	_QUEUE_NAME_BY_KEY,
)
from usfds_worker.testing import _QUEUE_HANDLERS


def test_every_infra_job_constant_is_registered_in_worker_and_inline_queue():
	"""INV-008: Keep job constants in usfds-infra, worker main handlers, and InlineJobQueue in sync."""
	infra_jobs = {
		getattr(job_queue, name)
		for name in dir(job_queue)
		if name.startswith("JOB_") and isinstance(getattr(job_queue, name), str)
	}
	worker_jobs = (
		set(TRAINING_QUEUE_HANDLERS)
		| set(BATCH_INFERENCE_QUEUE_HANDLERS)
		| set(DATA_PIPELINE_QUEUE_HANDLERS)
		| set(ANALYTICS_QUEUE_HANDLERS)
	)
	assert infra_jobs == worker_jobs, (
		f"Job mismatch between usfds_infra.job_queue and usfds_worker.main: "
		f"missing_in_worker={infra_jobs - worker_jobs}, extra_in_worker={worker_jobs - infra_jobs}"
	)

	inline_jobs = {
		job_name
		for handler_map in _QUEUE_HANDLERS.values()
		for job_name in handler_map
	}
	assert infra_jobs == inline_jobs, (
		f"Job mismatch between usfds_infra.job_queue and InlineJobQueue: "
		f"missing_in_inline={infra_jobs - inline_jobs}, extra_in_inline={inline_jobs - infra_jobs}"
	)


def test_every_infra_queue_constant_is_selectable_by_worker_settings():
	"""INV-008: Every QUEUE_* constant in usfds-infra must be exposed in usfds-worker queue selection."""
	infra_queues = {
		getattr(job_queue, name)
		for name in dir(job_queue)
		if name.startswith("QUEUE_") and isinstance(getattr(job_queue, name), str)
	}
	worker_queues = set(_QUEUE_NAME_BY_KEY.values())
	assert infra_queues == worker_queues


def test_non_retryable_errors_cover_deterministic_failures():
	"""INV-008 / ISS-021: Deterministic input/business errors must never be retried by BullMQ."""
	for err_type in (ValueError, LookupError, FileNotFoundError, TypeError, MemoryError):
		assert err_type in NON_RETRYABLE_ERRORS


def test_worker_guards_include_graph_sync_job():
	"""ISS-066 / INV-008: JOB_GRAPH_SYNC is registered 1:1 in usfds-infra, ANALYTICS_QUEUE_HANDLERS, and InlineJobQueue."""
	from usfds_infra.job_queue import JOB_GRAPH_SYNC, QUEUE_ANALYTICS

	assert JOB_GRAPH_SYNC == "graph_sync"
	assert JOB_GRAPH_SYNC in ANALYTICS_QUEUE_HANDLERS
	assert JOB_GRAPH_SYNC in _QUEUE_HANDLERS[QUEUE_ANALYTICS]


def test_worker_guards_include_olap_sync_job():
	"""ISS-067 / INV-008: JOB_OLAP_SYNC stays 1:1 synchronized across infra, worker main, and InlineJobQueue."""
	from usfds_core.domain.exceptions import ResourceConflictError
	from usfds_infra.job_queue import JOB_OLAP_SYNC, QUEUE_ANALYTICS

	assert JOB_OLAP_SYNC == "olap_sync"
	assert JOB_OLAP_SYNC in ANALYTICS_QUEUE_HANDLERS
	assert JOB_OLAP_SYNC in _QUEUE_HANDLERS[QUEUE_ANALYTICS]
	assert ResourceConflictError in NON_RETRYABLE_ERRORS


def test_worker_failed_listener_syncs_terminal_stalled_run_and_ignores_retry(
	session_factory,
	local_storage,
):
	"""ISS-061: BullMQ 'failed' listener ignores non-terminal retries and non-async jobs, and marks PENDING/RUNNING TrainingRun & DetectionJob FAILED on terminal failure."""
	import asyncio
	from types import SimpleNamespace
	from uuid import uuid4

	from bullmq import UnrecoverableError

	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import DetectionJobStatus, TrainingRunStatus
	from usfds_core.domain.entities.model import Model, TrainingRun
	from usfds_core.domain.entities.system import Project, User
	from usfds_infra.database import (
		SqlUserRepository,
		SqliteDetectionJobRepository,
		SqliteModelRepository,
		SqliteProjectRepository,
		SqliteTrainingRunRepository,
	)
	from usfds_infra.job_queue import (
		JOB_BATCH_INFERENCE,
		JOB_PLUGIN_DRY_RUN,
		JOB_RULE_BACKTEST,
		JOB_TRAINING_RUN,
	)
	from usfds_worker.handlers import WorkerContext
	from usfds_worker.main import _make_failed_listener

	ctx = WorkerContext(session_factory=session_factory, storage=local_storage)

	# Seed a RUNNING TrainingRun, a COMPLETED TrainingRun, and a RUNNING DetectionJob
	project_id = uuid4()
	user_id = uuid4()
	model_id = uuid4()
	running_run_id = uuid4()
	completed_run_id = uuid4()
	running_job_id = uuid4()

	with session_factory() as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="stall_tester", email="stall@test.local", password_hash="x")
		)
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=user_id, project_name="Stall Sync Proj")
		)
		SqliteModelRepository(session).save(
			Model(model_id=model_id, project_id=project_id, user_id=user_id, model_name="xgboost")
		)
		run_repo = SqliteTrainingRunRepository(session)
		run_repo.save(
			TrainingRun(
				run_id=running_run_id,
				project_id=project_id,
				user_id=user_id,
				model_id=model_id,
				run_name="stalled-run",
				status=TrainingRunStatus.RUNNING,
			)
		)
		run_repo.save(
			TrainingRun(
				run_id=completed_run_id,
				project_id=project_id,
				user_id=user_id,
				model_id=model_id,
				run_name="already-completed",
				status=TrainingRunStatus.COMPLETED,
			)
		)
		SqliteDetectionJobRepository(session).save(
			DetectionJob(
				job_id=running_job_id,
				project_id=project_id,
				user_id=user_id,
				input_path="datasets/in.parquet",
				status=DetectionJobStatus.RUNNING,
			)
		)
		session.commit()

	async def _exercise():
		pending_tasks: set[asyncio.Task] = set()
		listener = _make_failed_listener(ctx, pending_tasks)

		# 1. Intermediate retry (not terminal: deferredFailure=None, finishedOn=None, normal RuntimeError) -> MUST be ignored
		retry_job = SimpleNamespace(
			id=str(running_run_id),
			name=JOB_TRAINING_RUN,
			data={"run_id": str(running_run_id)},
			deferredFailure=None,
			finishedOn=None,
			failedReason="transient network error",
		)
		listener(retry_job, RuntimeError("transient network error"))
		if pending_tasks:
			await asyncio.gather(*list(pending_tasks))
		with session_factory() as session:
			run = SqliteTrainingRunRepository(session).get_by_id(running_run_id)
			assert run is not None and run.status == TrainingRunStatus.RUNNING

		# 2. Non-tracked synchronous jobs on the same queues (plugin_dry_run / rule_backtest) -> MUST be ignored
		for ignored_name in (JOB_PLUGIN_DRY_RUN, JOB_RULE_BACKTEST):
			ignored_job = SimpleNamespace(
				id=str(running_run_id),
				name=ignored_name,
				data={"run_id": str(running_run_id), "job_id": str(running_job_id)},
				deferredFailure="job stalled more than allowable limit",
				finishedOn=1700000000000,
				failedReason="job stalled more than allowable limit",
			)
			listener(ignored_job, UnrecoverableError("job stalled more than allowable limit"))
		if pending_tasks:
			await asyncio.gather(*list(pending_tasks))
		with session_factory() as session:
			run = SqliteTrainingRunRepository(session).get_by_id(running_run_id)
			det = SqliteDetectionJobRepository(session).get_by_id(running_job_id)
			assert run is not None and run.status == TrainingRunStatus.RUNNING
			assert det is not None and det.status == DetectionJobStatus.RUNNING

		# 3. Already-terminal DB run (COMPLETED) -> MUST NOT be overwritten to FAILED
		completed_job = SimpleNamespace(
			id=str(completed_run_id),
			name=JOB_TRAINING_RUN,
			data={"run_id": str(completed_run_id)},
			deferredFailure="job stalled more than allowable limit",
			finishedOn=1700000000000,
			failedReason="job stalled more than allowable limit",
		)
		listener(completed_job, UnrecoverableError("job stalled more than allowable limit"))
		if pending_tasks:
			await asyncio.gather(*list(pending_tasks))
		with session_factory() as session:
			run = SqliteTrainingRunRepository(session).get_by_id(completed_run_id)
			assert run is not None and run.status == TrainingRunStatus.COMPLETED

		# 4. Terminal stalled failure on RUNNING TrainingRun -> MUST mark DB FAILED with error message
		stalled_run_job = SimpleNamespace(
			id=str(running_run_id),
			name=JOB_TRAINING_RUN,
			data={"run_id": str(running_run_id)},
			deferredFailure="job stalled more than allowable limit",
			finishedOn=1700000000000,
			failedReason="job stalled more than allowable limit",
		)
		listener(stalled_run_job, UnrecoverableError("job stalled more than allowable limit"))

		# 5. Terminal failure (finishedOn set) on RUNNING DetectionJob -> MUST mark DB FAILED
		failed_det_job = SimpleNamespace(
			id=str(running_job_id),
			name=JOB_BATCH_INFERENCE,
			data={"job_id": str(running_job_id)},
			deferredFailure=None,
			finishedOn=1700000000001,
			failedReason="Worker OOM killed",
		)
		listener(failed_det_job, RuntimeError("Worker OOM killed"))

		assert len(pending_tasks) == 2
		await asyncio.gather(*list(pending_tasks))
		assert len(pending_tasks) == 0

	asyncio.run(_exercise())

	with session_factory() as session:
		run = SqliteTrainingRunRepository(session).get_by_id(running_run_id)
		assert run is not None
		assert run.status == TrainingRunStatus.FAILED
		assert "stalled" in (run.error_message or "")
		assert run.completed_at is not None

		det = SqliteDetectionJobRepository(session).get_by_id(running_job_id)
		assert det is not None
		assert det.status == DetectionJobStatus.FAILED
		assert "Worker OOM killed" in (det.error_message or "")
		assert det.completed_at is not None


def test_worker_guards_include_source_ingestion_job_and_terminal_failure_sync(session_factory, local_storage):
	"""ISS-070 / INV-008: JOB_SOURCE_INGESTION is registered 1:1 and a terminal BullMQ failure marks the IngestionRun FAILED (staged file removed)."""
	import asyncio
	from types import SimpleNamespace
	from uuid import uuid4

	from usfds_core.domain.entities.enums import DataSourceType, IngestionRunStatus
	from usfds_core.domain.entities.ingestion import IngestionRun
	from usfds_core.domain.entities.system import Project, User
	from usfds_infra.database import SqlIngestionRunRepository, SqlUserRepository, SqliteProjectRepository
	from usfds_infra.job_queue import JOB_SOURCE_INGESTION, QUEUE_DATA_PIPELINE
	from usfds_worker.handlers import WorkerContext
	from usfds_worker.main import _make_failed_listener

	assert JOB_SOURCE_INGESTION == "source_ingestion"
	assert JOB_SOURCE_INGESTION in DATA_PIPELINE_QUEUE_HANDLERS
	assert JOB_SOURCE_INGESTION in _QUEUE_HANDLERS[QUEUE_DATA_PIPELINE]

	project_id, user_id, run_id = uuid4(), uuid4(), uuid4()
	staged = f"uploads/push_ingest/{project_id}/{run_id}/x.csv"
	local_storage.save_bytes(staged, b"a,b\n1,2\n")
	with session_factory() as session:
		SqlUserRepository(session).save(User(user_id=user_id, username="ing_tester", email="ing@test.local", password_hash="x"))
		SqliteProjectRepository(session).save(Project(project_id=project_id, user_id=user_id, project_name="Ingest Sync Proj"))
		SqlIngestionRunRepository(session).save(
			IngestionRun(
				run_id=run_id,
				project_id=project_id,
				user_id=user_id,
				source_type=DataSourceType.PUSH_API,
				status=IngestionRunStatus.RUNNING,
				staged_path=staged,
			)
		)
		session.commit()

	ctx = WorkerContext(session_factory=session_factory, storage=local_storage)

	async def _exercise():
		pending_tasks: set[asyncio.Task] = set()
		listener = _make_failed_listener(ctx, pending_tasks)
		retry = SimpleNamespace(id=str(run_id), name=JOB_SOURCE_INGESTION, data={"run_id": str(run_id)}, deferredFailure=None, finishedOn=None, failedReason="x")
		listener(retry, RuntimeError("transient"))
		if pending_tasks:
			await asyncio.gather(*list(pending_tasks))
		with session_factory() as session:
			assert SqlIngestionRunRepository(session).get_by_id(run_id).status == IngestionRunStatus.RUNNING
		terminal = SimpleNamespace(id=str(run_id), name=JOB_SOURCE_INGESTION, data={"run_id": str(run_id)}, deferredFailure=None, finishedOn=1700000000000, failedReason="Worker OOM killed")
		listener(terminal, RuntimeError("Worker OOM killed"))
		await asyncio.gather(*list(pending_tasks))

	asyncio.run(_exercise())

	with session_factory() as session:
		run = SqlIngestionRunRepository(session).get_by_id(run_id)
		assert run.status == IngestionRunStatus.FAILED
		assert "OOM" in (run.error_message or "")
		assert run.finished_at is not None
	assert not local_storage.exists(staged)


def test_worker_guards_include_feedback_combine_and_terminal_failure_sync(
	session_factory,
	local_storage,
):
	"""ISS-071 / INV-008: Guard 1:1 DATA_PIPELINE handlers, preserve planned_artifact_id on retry,
	keep RUNNING on non-terminal retry, and release uq_active_feedback_job_per_dataset on terminal failure."""
	import asyncio
	from types import SimpleNamespace
	from uuid import uuid4
	from bullmq import UnrecoverableError
	from usfds_core.domain.entities.dataset import Dataset
	from usfds_core.domain.entities.enums import DatasetPurpose, FeedbackJobStatus, FeedbackTriggerSource, TrainingReadiness
	from usfds_core.domain.entities.feedback import LabelFeedbackJob
	from usfds_core.domain.entities.system import Project, User
	from usfds_infra.database import (
		SqlLabelFeedbackJobRepository,
		SqliteDatasetRepository,
		SqliteProjectRepository,
		SqlUserRepository,
	)
	from usfds_infra.job_queue import JOB_DATASET_COMBINE, JOB_LABEL_FEEDBACK_SYNC
	from usfds_worker.handlers import WorkerContext, handle_dataset_combine, handle_label_feedback_sync
	from usfds_worker.main import DATA_PIPELINE_QUEUE_HANDLERS, _TERMINAL_SYNC_JOB_NAMES, _make_failed_listener

	assert DATA_PIPELINE_QUEUE_HANDLERS.get(JOB_LABEL_FEEDBACK_SYNC) is handle_label_feedback_sync
	assert DATA_PIPELINE_QUEUE_HANDLERS.get(JOB_DATASET_COMBINE) is handle_dataset_combine
	assert JOB_LABEL_FEEDBACK_SYNC in _TERMINAL_SYNC_JOB_NAMES

	ctx = WorkerContext(session_factory=session_factory, storage=local_storage)

	user_id = uuid4()
	proj_id = uuid4()
	ds_id = uuid4()
	fb_job_id = uuid4()
	planned_art_id = uuid4()

	with session_factory() as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="w_fb", email="wfb@usfds.local", full_name="Worker FB", password_hash="h")
		)
		SqliteProjectRepository(session).save(Project(project_id=proj_id, user_id=user_id, project_name="W FB Proj"))
		SqliteDatasetRepository(session).save(
			Dataset(
				dataset_id=ds_id,
				project_id=proj_id,
				user_id=user_id,
				dataset_name="w_inf",
				dataset_purpose=DatasetPurpose.INFERENCE,
				training_readiness=TrainingReadiness.PENDING_LABELS,
			)
		)
		SqlLabelFeedbackJobRepository(session).create_active_job(
			LabelFeedbackJob(
				job_id=fb_job_id,
				project_id=proj_id,
				dataset_id=ds_id,
				trigger_source=FeedbackTriggerSource.AUTO_POLLER,
				status=FeedbackJobStatus.PENDING,
				source_watermark="wm-w1",
				planned_artifact_id=planned_art_id,
			)
		)
		session.commit()

	# Transient error inside handler after RUNNING lock acquisition MUST preserve RUNNING + planned_artifact_id for BullMQ retry
	from unittest.mock import patch
	from types import SimpleNamespace as _NS
	import pytest as _pytest

	fake_ctx = _NS(
		dataset=_NS(dataset_id=ds_id),
		planned_artifact_id=planned_art_id,
		raw_path="datasets/fake/raw.csv",
		predictions_path="datasets/fake/pred.parquet",
		detection_job=_NS(job_id=uuid4(), completed_at=None, created_at=None),
		cases=[],
		column_context=None,
		policy_config=None,
		previous_fingerprint=None,
		previous_mapped_path=None,
	)
	with (
		patch("usfds_worker.handlers.LabelFeedbackSyncService.prepare_execution", return_value=fake_ctx),
		patch("usfds_worker.handlers.DuckDBLabelFeedbackMaterializer.materialize_feedback_mapped", side_effect=RuntimeError("transient S3 glitch")),
	):
		with session_factory() as session:
			fb_repo = SqlLabelFeedbackJobRepository(session)
			fb = fb_repo.get_by_id(fb_job_id)
			assert fb is not None
			fb.status = FeedbackJobStatus.RUNNING
			fb_repo.save(fb)
			session.commit()
		with _pytest.raises(RuntimeError, match="transient S3 glitch"):
			handle_label_feedback_sync(ctx, {"job_id": str(fb_job_id)})

	with session_factory() as session:
		fb = SqlLabelFeedbackJobRepository(session).get_by_id(fb_job_id)
		assert fb is not None
		assert fb.status == FeedbackJobStatus.RUNNING
		assert fb.planned_artifact_id == planned_art_id
		assert "transient S3 glitch" in (fb.error_message or "")

	async def _run_listener():
		pending: set[asyncio.Task] = set()
		listener = _make_failed_listener(ctx, pending)

		# Non-terminal transient retry MUST preserve RUNNING lock
		listener(
			SimpleNamespace(
				id=str(fb_job_id),
				name=JOB_LABEL_FEEDBACK_SYNC,
				data={"job_id": str(fb_job_id)},
				deferredFailure=None,
				finishedOn=None,
				failedReason="temporary S3 timeout",
			),
			RuntimeError("temporary S3 timeout"),
		)
		if pending:
			await asyncio.gather(*list(pending))
		with session_factory() as session:
			fb = SqlLabelFeedbackJobRepository(session).get_by_id(fb_job_id)
			assert fb is not None and fb.status == FeedbackJobStatus.RUNNING
			assert fb.planned_artifact_id == planned_art_id

		# Terminal failure MUST mark DB FAILED and release uq_active_feedback_job_per_dataset
		listener(
			SimpleNamespace(
				id=str(fb_job_id),
				name=JOB_LABEL_FEEDBACK_SYNC,
				data={"job_id": str(fb_job_id)},
				deferredFailure="max retries exceeded",
				finishedOn=1700000000002,
				failedReason="max retries exceeded",
			),
			UnrecoverableError("max retries exceeded"),
		)
		assert len(pending) == 1
		await asyncio.gather(*list(pending))

	asyncio.run(_run_listener())

	with session_factory() as session:
		fb_repo = SqlLabelFeedbackJobRepository(session)
		fb = fb_repo.get_by_id(fb_job_id)
		assert fb is not None
		assert fb.status == FeedbackJobStatus.FAILED
		assert fb.completed_at is not None
		assert "max retries exceeded" in (fb.error_message or "")

		# New active job succeeds once lock released
		next_job = fb_repo.create_active_job(
			LabelFeedbackJob(
				job_id=uuid4(),
				project_id=proj_id,
				dataset_id=ds_id,
				trigger_source=FeedbackTriggerSource.MANUAL,
				status=FeedbackJobStatus.PENDING,
				source_watermark="wm-w1",
				planned_artifact_id=uuid4(),
			)
		)
		assert next_job.status == FeedbackJobStatus.PENDING
		session.commit()


def test_all_13_worker_handlers_hold_zero_oltp_sessions_during_phase2(
	session_factory,
	local_storage,
	tmp_path,
	monkeypatch,
):
	"""ISS-076 / INV-008: All 13/13 registered BullMQ worker handlers hold zero OLTP DB sessions during Phase 2."""
	from contextlib import contextmanager
	from datetime import datetime, timezone
	import io
	import sqlite3
	import time
	from types import SimpleNamespace
	from uuid import uuid4

	import pandas as pd

	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import (
		DataSourceType,
		DatasetPurpose,
		DetectionJobStatus,
		ExecutionType,
		FeedbackJobStatus,
		FeedbackTriggerSource,
		IngestionRunStatus,
		PipelineStage,
		RoleScope,
		TrainingReadiness,
		TrainingRunStatus,
		UserStatus,
		ValidationStatus,
	)
	from usfds_core.domain.entities.feedback import FeedbackPolicyConfig, LabelFeedbackJob
	from usfds_core.domain.entities.ingestion import DataSourceConnection, IngestionRun
	from usfds_core.domain.entities.model import Model, TrainingRun
	from usfds_core.domain.entities.system import Project, User
	from usfds_core.domain.schemas.compute_payloads import PluginDryRunResult
	from usfds_core.domain.schemas.inference_payload import BatchInferenceResult
	from usfds_core.domain.schemas.training_payload import TrainingRunResult
	from usfds_core.services.data_management.executor import DataIngestionExecutor, SchemaMappingExecutor
	from usfds_core.services.data_management.source_ingestion_service import PullExecutor
	from usfds_core.services.feedback.policies import FeedbackStats
	from usfds_core.services.feedback.ports import MaterializedFeedbackResult
	from usfds_core.services.feedback.sync_service import LabelFeedbackSyncService
	from usfds_core.services.inference.executor import BatchInferenceExecutor
	from usfds_core.services.insight_report.service import InsightReportService
	from usfds_core.services.investigation.graph_ports import GraphSyncStats
	from usfds_core.services.investigation.graph_sync_service import GraphSyncService
	from usfds_core.services.preprocessing.executor import FeatureEngineeringExecutor
	from usfds_core.services.rule_engine.executor import RuleExecutor
	from usfds_core.services.training.executor import TrainingRunExecutor
	from usfds_core.services.training.plugins.executor import PluginDryRunExecutor
	from usfds_infra.analytics import DuckDBAnalyticEngine
	from usfds_infra.database import (
		SqlDataSourceConnectionRepository,
		SqlIngestionRunRepository,
		SqlLabelFeedbackJobRepository,
		SqlProjectMemberRepository,
		SqlRoleRepository,
		SqlUserRepository,
		SqliteDatasetArtifactRepository,
		SqliteDatasetRepository,
		SqliteDetectionJobRepository,
		SqliteModelRepository,
		SqliteProjectRepository,
		SqliteTrainingRunRepository,
	)
	from usfds_infra.database.seed_rbac import seed_rbac
	from usfds_infra.feedback import DuckDBLabelFeedbackMaterializer
	from usfds_infra.job_queue import (
		JOB_BATCH_INFERENCE,
		JOB_DATASET_COMBINE,
		JOB_DATASET_INGESTION,
		JOB_FEATURE_ENGINEERING,
		JOB_GRAPH_SYNC,
		JOB_INSIGHT_REPORT,
		JOB_LABEL_FEEDBACK_SYNC,
		JOB_OLAP_SYNC,
		JOB_PLUGIN_DRY_RUN,
		JOB_RULE_BACKTEST,
		JOB_SCHEMA_MAPPING,
		JOB_SOURCE_INGESTION,
		JOB_TRAINING_RUN,
	)
	from usfds_worker.handlers import WorkerContext

	all_handlers = {
		**TRAINING_QUEUE_HANDLERS,
		**BATCH_INFERENCE_QUEUE_HANDLERS,
		**DATA_PIPELINE_QUEUE_HANDLERS,
		**ANALYTICS_QUEUE_HANDLERS,
	}
	assert len(all_handlers) == 13

	active_sessions = 0
	observed_phase2_sessions: dict[str, list[int]] = {}
	current_job: list[str] = ["unset"]

	@contextmanager
	def _spy_session_factory():
		nonlocal active_sessions
		active_sessions += 1
		try:
			with session_factory() as s:
				yield s
		finally:
			active_sessions -= 1

	def _record(job_name: str | None = None) -> None:
		name = job_name or current_job[0]
		observed_phase2_sessions.setdefault(name, []).append(active_sessions)

	user_id, project_id, model_id = uuid4(), uuid4(), uuid4()
	run_id, inf_job_id, completed_job_id = uuid4(), uuid4(), uuid4()
	fb_ds_id, fb_job_id, fb_raw_id, fb_prev_id, fb_plan_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

	src_db_path = tmp_path / "source_spy.db"
	sconn = sqlite3.connect(src_db_path)
	sconn.execute("CREATE TABLE events (tx_id TEXT, user TEXT, ts TEXT, amt REAL, fraud INTEGER)")
	sconn.executemany(
		"INSERT INTO events VALUES (?,?,?,?,?)",
		[(f"TX_{i}", f"U_{i % 2}", f"2026-12-01T00:0{i}:00Z", float(100 + i * 200), i % 2) for i in range(6)],
	)
	sconn.commit()
	sconn.close()

	pred_key = f"datasets/{project_id}/inferences/{completed_job_id}/predictions.parquet"
	pred_buf = io.BytesIO()
	pd.DataFrame([
		{"event_id": "EV1", "user_id": "U1", "timestamp": "2026-12-01T00:00:00Z", "amount": 900.0, "model_score": 0.9, "rule_action": "REJECT", "final_action": "REJECT", "is_flagged": 1, "triggered_rules": "[]", "label": 1},
		{"event_id": "EV2", "user_id": "U2", "timestamp": "2026-12-01T00:05:00Z", "amount": 20.0, "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW", "is_flagged": 0, "triggered_rules": "[]", "label": 0},
	]).to_parquet(pred_buf, index=False)
	local_storage.save_bytes(pred_key, pred_buf.getvalue())

	csv_rows = "\n".join(
		["tx_id,user,ts,amt,fraud"]
		+ [f"ev_{i},u_{i % 4},2026-01-01T00:{i:02d}:00Z,{1000 if i % 4 == 0 else 50},{1 if i % 4 == 0 else 0}" for i in range(24)]
	).encode("utf-8")
	local_storage.save_bytes("uploads/spy/raw1.csv", csv_rows)
	local_storage.save_bytes("uploads/spy/raw2.csv", csv_rows)

	with session_factory() as s:
		SqlUserRepository(s).save(User(user_id=user_id, username=f"spy_{user_id.hex[:6]}", email=f"{user_id.hex[:6]}@usfds.local", full_name="Spy", password_hash="h", status=UserStatus.ACTIVE))
		SqliteProjectRepository(s).save(Project(project_id=project_id, user_id=user_id, project_name="Spy Project"))
		s.flush()
		seed_rbac(s, bootstrap_password_hash="h")
		role_repo = SqlRoleRepository(s)
		sys_member = role_repo.get_by_scope_and_name(RoleScope.SYSTEM, "system_member")
		role_repo.set_system_user_roles(user_id, [sys_member.role_id])
		ds_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "data_scientist")
		member_repo = SqlProjectMemberRepository(s)
		member_repo.add_member(project_id, user_id, ds_role.role_id)

		SqliteModelRepository(s).save(Model(model_id=model_id, project_id=project_id, user_id=user_id, model_name="random_forest", execution_type=ExecutionType.BUILTIN))
		SqliteTrainingRunRepository(s).save(TrainingRun(run_id=run_id, run_name="spy-run", project_id=project_id, user_id=user_id, model_id=model_id, status=TrainingRunStatus.PENDING))

		det_repo = SqliteDetectionJobRepository(s)
		det_repo.save(DetectionJob(job_id=inf_job_id, project_id=project_id, user_id=user_id, job_name="spy-inf", status=DetectionJobStatus.PENDING, input_path="uploads/spy/raw1.csv", output_path="datasets/fake/out.parquet"))
		completed_job = det_repo.save(DetectionJob(job_id=completed_job_id, project_id=project_id, user_id=user_id, job_name="spy-done", status=DetectionJobStatus.COMPLETED, input_path="uploads/spy/raw1.csv", output_path=pred_key, total_records=2, fraud_records=1))

		conn_obj = SqlDataSourceConnectionRepository(s).save(
			DataSourceConnection(
				name="spy-sqlite",
				connector_type=DataSourceType.SQL_DATABASE,
				user_id=user_id,
				non_secret_config={"dialect": "sqlite", "database": str(src_db_path), "allowed_tables": ["events"]},
			)
		)
		src_run = SqlIngestionRunRepository(s).save(
			IngestionRun(
				project_id=project_id,
				user_id=user_id,
				source_type=DataSourceType.SQL_DATABASE,
				connection_id=conn_obj.connection_id,
				options={"resource_spec": {"table": "events"}, "dataset_name": "spy_src_ds"},
				status=IngestionRunStatus.PENDING,
			)
		)

		SqliteDatasetRepository(s).save(Dataset(dataset_id=fb_ds_id, project_id=project_id, user_id=user_id, dataset_name="spy_fb_ds", dataset_purpose=DatasetPurpose.INFERENCE, training_readiness=TrainingReadiness.PENDING_LABELS))
		art_repo = SqliteDatasetArtifactRepository(s)
		art_repo.save(DatasetArtifact(artifact_id=fb_raw_id, dataset_id=fb_ds_id, pipeline_stage=PipelineStage.RAW, storage_path="uploads/spy/raw1.csv", output_paths={"raw": "uploads/spy/raw1.csv"}))
		art_repo.save(DatasetArtifact(artifact_id=fb_prev_id, dataset_id=fb_ds_id, parent_artifact_id=fb_raw_id, pipeline_stage=PipelineStage.MAPPED, storage_path="uploads/spy/raw1.csv", output_paths={"mapped": "uploads/spy/raw1.csv"}))
		SqlLabelFeedbackJobRepository(s).create_active_job(
			LabelFeedbackJob(
				job_id=fb_job_id,
				project_id=project_id,
				dataset_id=fb_ds_id,
				trigger_source=FeedbackTriggerSource.MANUAL,
				status=FeedbackJobStatus.PENDING,
				source_watermark="wm-spy",
				planned_artifact_id=fb_plan_id,
			)
		)
		s.commit()

	# Spy wrappers around all Phase 2 execution boundaries
	orig_ingest = DataIngestionExecutor.execute
	orig_map = SchemaMappingExecutor.execute
	orig_fe = FeatureEngineeringExecutor.execute
	orig_backtest = RuleExecutor.backtest_from_storage
	orig_pull = PullExecutor.execute
	orig_combine = DuckDBLabelFeedbackMaterializer.combine_mapped_artifacts
	orig_insight = InsightReportService.execute_prepared_report

	def _spy_training(self, payload):
		_record(JOB_TRAINING_RUN)
		return TrainingRunResult(run_id=payload.run_id, is_success=True, metrics={"accuracy": 0.9, "f1_score": 0.85}, artifact_uri="models/spy/m.joblib")

	def _spy_inference(self, payload):
		_record(JOB_BATCH_INFERENCE)
		return BatchInferenceResult(job_id=payload.job_id, is_success=True, output_path=payload.output_storage_path, total_records=2, fraud_records=1, fraud_rate=0.5, warehouse_facts_written=True)

	def _spy_plugin(self, payload):
		_record(JOB_PLUGIN_DRY_RUN)
		return PluginDryRunResult(model_id=payload.model_id, entrypoint_uri=payload.entrypoint_uri, is_valid=True, manifest={"model_name": f"spy_plug_{uuid4().hex[:6]}", "entrypoint": "main.py", "framework": "scikit-learn"})

	def _spy_ingest(self, payload):
		_record()
		return orig_ingest(self, payload)

	def _spy_map(self, payload):
		_record(JOB_SCHEMA_MAPPING)
		return orig_map(self, payload)

	def _spy_fe(self, plan):
		_record(JOB_FEATURE_ENGINEERING)
		return orig_fe(self, plan)

	def _spy_backtest(self, payload, storage):
		_record(JOB_RULE_BACKTEST)
		return orig_backtest(self, payload, storage)

	def _spy_pull(self, plan):
		_record(JOB_SOURCE_INGESTION)
		return orig_pull(self, plan)

	def _spy_feedback(self, **kwargs):
		_record(JOB_LABEL_FEEDBACK_SYNC)
		return MaterializedFeedbackResult(
			skipped_identical=True,
			label_fingerprint="fp-spy",
			stats=FeedbackStats(
				has_completed_detection_job=True,
				validation_status=ValidationStatus.PASSED,
				total_raw_rows=24,
				verified_fraud_count=6,
				verified_legit_count=18,
				open_case_count=0,
				flagged_unsent_count=0,
				allow_matured_count=0,
				allow_unmatured_count=0,
				fallback_labeled_count=0,
				total_labeled_rows=24,
				positive_count=6,
				negative_count=18,
			),
			next_maturity_at=None,
		)

	def _spy_combine(self, **kwargs):
		_record(JOB_DATASET_COMBINE)
		return orig_combine(self, **kwargs)

	def _spy_graph(
		engine,
		fact_source,
		project_id,
		completed_jobs,
		mode="incremental",
		target_jobs=(),
		skip_purge=False,
	):
		_record(JOB_GRAPH_SYNC)
		return [(j, GraphSyncStats(nodes_synced=2, edges_synced=1), str(j.output_path or "")) for j in target_jobs], 2, 1

	def _spy_insight(cls, operation, analytic_engine=None, *, query_ctx=None, sar_ctx=None, **params):
		_record(JOB_INSIGHT_REPORT)
		return orig_insight(operation, analytic_engine, query_ctx=query_ctx, sar_ctx=sar_ctx, **params)

	class _SpyGraphEngine:
		engine_id = "stub_graph"
		requires_sync = True

	class _SpyOlapEngine:
		engine_id = "stub_olap"
		requires_sync = True

		def is_available(self):
			return True, None

		def ensure_schema(self):
			return None

		def purge_project(self, pid):
			return None

		def sync_job_facts(self, job, storage):
			_record(JOB_OLAP_SYNC)
			return 2

	fb_prep = SimpleNamespace(
		job=LabelFeedbackJob(job_id=fb_job_id, project_id=project_id, dataset_id=fb_ds_id, trigger_source=FeedbackTriggerSource.MANUAL, status=FeedbackJobStatus.RUNNING, source_watermark="wm-spy", planned_artifact_id=fb_plan_id),
		dataset=Dataset(dataset_id=fb_ds_id, project_id=project_id, user_id=user_id, dataset_name="spy_fb_ds", dataset_purpose=DatasetPurpose.INFERENCE, training_readiness=TrainingReadiness.PENDING_LABELS),
		raw_artifact=DatasetArtifact(artifact_id=fb_raw_id, dataset_id=fb_ds_id, pipeline_stage=PipelineStage.RAW, storage_path="uploads/spy/raw1.csv"),
		detection_job=completed_job,
		raw_path="uploads/spy/raw1.csv",
		predictions_path=pred_key,
		planned_artifact_id=fb_plan_id,
		column_context=None,
		policy_config=FeedbackPolicyConfig(),
		previous_fingerprint=None,
		previous_mapped_path=None,
		previous_artifact_id=fb_prev_id,
		cases=[],
		started_monotonic=time.monotonic(),
	)

	monkeypatch.setattr(TrainingRunExecutor, "run", _spy_training)
	monkeypatch.setattr(BatchInferenceExecutor, "run", _spy_inference)
	monkeypatch.setattr(PluginDryRunExecutor, "execute", _spy_plugin)
	monkeypatch.setattr(DataIngestionExecutor, "execute", _spy_ingest)
	monkeypatch.setattr(SchemaMappingExecutor, "execute", _spy_map)
	monkeypatch.setattr(FeatureEngineeringExecutor, "execute", _spy_fe)
	monkeypatch.setattr(RuleExecutor, "backtest_from_storage", _spy_backtest)
	monkeypatch.setattr(PullExecutor, "execute", _spy_pull)
	monkeypatch.setattr(LabelFeedbackSyncService, "prepare_execution", lambda self, jid: fb_prep)
	monkeypatch.setattr(DuckDBLabelFeedbackMaterializer, "materialize_feedback_mapped", _spy_feedback)
	monkeypatch.setattr(DuckDBLabelFeedbackMaterializer, "combine_mapped_artifacts", _spy_combine)
	monkeypatch.setattr(GraphSyncService, "execute_sync_io", staticmethod(_spy_graph))
	monkeypatch.setattr(InsightReportService, "execute_prepared_report", classmethod(_spy_insight))

	ctx = WorkerContext(
		session_factory=_spy_session_factory,
		storage=local_storage,
		analytic_engine=_SpyOlapEngine(),
		graph_engine_override=_SpyGraphEngine(),
		graph_sync_auto=False,
		olap_sync_auto=False,
		ingestion_allow_sqlite=True,
	)

	# 1. training_run
	current_job[0] = JOB_TRAINING_RUN
	all_handlers[JOB_TRAINING_RUN](ctx, {"run_id": str(run_id), "model_id": str(model_id), "model_name": "random_forest", "train_storage_path": "unused.parquet"})

	# 2. batch_inference
	current_job[0] = JOB_BATCH_INFERENCE
	all_handlers[JOB_BATCH_INFERENCE](ctx, {"job_id": str(inf_job_id), "project_id": str(project_id), "input_path": "uploads/spy/raw1.csv", "output_storage_path": "datasets/fake/out.parquet"})

	# 3. plugin_dry_run
	current_job[0] = JOB_PLUGIN_DRY_RUN
	import base64
	all_handlers[JOB_PLUGIN_DRY_RUN](ctx, {"zip_base64": base64.b64encode(b"fake").decode("ascii"), "user_id": str(user_id), "project_id": str(project_id)})

	# 4-6. dataset_ingestion -> schema_mapping -> feature_engineering -> rule_backtest
	current_job[0] = JOB_DATASET_INGESTION
	ds1 = all_handlers[JOB_DATASET_INGESTION](ctx, {"file_path": "uploads/spy/raw1.csv", "dataset_name": "spy_ds1", "project_id": str(project_id), "user_id": str(user_id)})
	ds2 = all_handlers[JOB_DATASET_INGESTION](ctx, {"file_path": "uploads/spy/raw2.csv", "dataset_name": "spy_ds2", "project_id": str(project_id), "user_id": str(user_id)})

	mapping_cfg = {"event_id_column": "tx_id", "user_id_column": "user", "time_column": "ts", "amount_column": "amt", "target_column": "fraud"}
	current_job[0] = JOB_SCHEMA_MAPPING
	map1 = all_handlers[JOB_SCHEMA_MAPPING](ctx, {"dataset_id": ds1["dataset_id"], "mapping_config": mapping_cfg})
	all_handlers[JOB_SCHEMA_MAPPING](ctx, {"dataset_id": ds2["dataset_id"], "mapping_config": mapping_cfg})

	current_job[0] = JOB_FEATURE_ENGINEERING
	all_handlers[JOB_FEATURE_ENGINEERING](ctx, {"dataset_id": ds1["dataset_id"], "config": {"enable_amount_ratios": False, "enable_hour_of_day": True, "enable_velocity_features": False}})

	# 7. rule_backtest
	current_job[0] = JOB_RULE_BACKTEST
	all_handlers[JOB_RULE_BACKTEST](ctx, {"dataset_artifact_id": map1["artifact_id"], "condition": {">": [{"var": "amount"}, 500]}, "action": "REJECT"})

	# 8. source_ingestion
	current_job[0] = JOB_SOURCE_INGESTION
	src_res = all_handlers[JOB_SOURCE_INGESTION](ctx, {"run_id": str(src_run.run_id)})
	assert src_res["status"] == IngestionRunStatus.COMPLETED.value, src_res

	# 9. label_feedback_sync
	current_job[0] = JOB_LABEL_FEEDBACK_SYNC
	all_handlers[JOB_LABEL_FEEDBACK_SYNC](ctx, {"job_id": str(fb_job_id)})

	# 10. dataset_combine
	current_job[0] = JOB_DATASET_COMBINE
	all_handlers[JOB_DATASET_COMBINE](ctx, {"project_id": str(project_id), "dataset_ids": [ds1["dataset_id"], ds2["dataset_id"]], "dataset_name": "spy_combined", "user_id": str(user_id)})

	# 11. graph_sync
	current_job[0] = JOB_GRAPH_SYNC
	all_handlers[JOB_GRAPH_SYNC](ctx, {"project_id": str(project_id), "mode": "incremental", "job_id": str(completed_job_id)})

	# 12. olap_sync
	current_job[0] = JOB_OLAP_SYNC
	all_handlers[JOB_OLAP_SYNC](ctx, {"project_id": str(project_id), "mode": "incremental", "job_id": str(completed_job_id)})

	# 13. insight_report
	ctx.analytic_engine = DuckDBAnalyticEngine(local_storage)
	current_job[0] = JOB_INSIGHT_REPORT
	all_handlers[JOB_INSIGHT_REPORT](ctx, {"operation": "overview", "params": {"project_id": str(project_id)}})

	assert set(observed_phase2_sessions) == set(all_handlers), (
		f"Missing Phase 2 coverage for jobs: {set(all_handlers) - set(observed_phase2_sessions)}"
	)
	for job_name, counts in observed_phase2_sessions.items():
		assert counts, f"Handler '{job_name}' never hit Phase 2 boundary"
		assert all(c == 0 for c in counts), f"Handler '{job_name}' held open OLTP session(s) during Phase 2: {counts}"
	assert active_sessions == 0


def test_worker_failed_listener_queues_include_analytics_for_storage_sync():
	"""INV-008 / ISS-074: _serve() must attach failed listener to QUEUE_ANALYTICS (JOB_OLAP_SYNC / JOB_GRAPH_SYNC) and all other terminal sync queues."""
	from usfds_infra.job_queue import (
		JOB_BATCH_INFERENCE,
		JOB_GRAPH_SYNC,
		JOB_LABEL_FEEDBACK_SYNC,
		JOB_OLAP_SYNC,
		JOB_SOURCE_INGESTION,
		JOB_TRAINING_RUN,
		QUEUE_ANALYTICS,
		QUEUE_BATCH_INFERENCE,
		QUEUE_DATA_PIPELINE,
		QUEUE_TRAINING,
	)
	from usfds_worker.main import _TERMINAL_FAILED_LISTENER_QUEUES, _TERMINAL_SYNC_JOB_NAMES

	assert JOB_OLAP_SYNC in _TERMINAL_SYNC_JOB_NAMES
	assert JOB_GRAPH_SYNC in _TERMINAL_SYNC_JOB_NAMES
	for expected_queue in (QUEUE_TRAINING, QUEUE_BATCH_INFERENCE, QUEUE_DATA_PIPELINE, QUEUE_ANALYTICS):
		assert expected_queue in _TERMINAL_FAILED_LISTENER_QUEUES
	assert {
		JOB_TRAINING_RUN,
		JOB_BATCH_INFERENCE,
		JOB_SOURCE_INGESTION,
		JOB_LABEL_FEEDBACK_SYNC,
		JOB_OLAP_SYNC,
		JOB_GRAPH_SYNC,
	}.issubset(set(_TERMINAL_SYNC_JOB_NAMES))


def test_worker_batch_inference_concurrency_env_override(monkeypatch):
	"""ISS-088: USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY overrides concurrency strictly for batch_inference."""
	from usfds_worker.config import WorkerSettings

	monkeypatch.setenv("USFDS_DB_URL", "postgresql+psycopg://u:p@localhost:5432/db")
	monkeypatch.setenv("USFDS_S3_ENDPOINT_URL", "http://localhost:9000")
	monkeypatch.setenv("USFDS_S3_ACCESS_KEY", "ak")
	monkeypatch.setenv("USFDS_S3_SECRET_KEY", "sk")
	monkeypatch.setenv("USFDS_WORKER_CONCURRENCY", "2")
	monkeypatch.setenv("USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY", "1")

	settings = WorkerSettings.from_env()
	assert settings.concurrency == 2
	assert settings.batch_inference_concurrency == 1

	monkeypatch.setenv("USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY", "0")
	settings_clamped = WorkerSettings.from_env()
	assert settings_clamped.batch_inference_concurrency == 1

