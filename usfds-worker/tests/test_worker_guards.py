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
