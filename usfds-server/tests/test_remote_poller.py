"""Acceptance tests for in-server RemoteTrainingPoller (no usfds-worker / BullMQ required, ISS-009)."""
from typing import List, Optional, Tuple
from uuid import uuid4

from usfds_core.domain.entities.enums import (
	ExecutionType,
	ModelVersionStatus,
	TrainingRunStatus,
)
from usfds_core.domain.entities.model import Model, TrainingRun
from usfds_core.domain.entities.system import Project
from usfds_core.domain.schemas.training_payload import (
	RemoteJobStatus,
	RemoteTrainingJobSpec,
	TrainingRunResult,
)
from usfds_core.services.training.providers.base_provider import (
	IRemoteComputeProvider,
	RemoteProviderRegistry,
)
from usfds_infra.database import (
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteTrainingRunRepository,
	SqlUserRepository,
	session_scope,
)
from usfds_server.services.remote_poller import RemoteTrainingPoller


class _SequencedFakeProvider(IRemoteComputeProvider):
	def __init__(self, statuses: List[RemoteJobStatus]):
		self._statuses = list(statuses)
		self.poll_calls: List[str] = []

	@property
	def provider_id(self) -> str:
		return "modal"

	@property
	def display_name(self) -> str:
		return "Modal Serverless"

	def is_available(self) -> Tuple[bool, Optional[str]]:
		return True, None

	def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
		return "fc-1"

	def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
		self.poll_calls.append(external_job_id)
		if self._statuses:
			return self._statuses.pop(0)
		return RemoteJobStatus(state="RUNNING")


def test_remote_training_poller_syncs_running_jobs_without_worker(
	client,
	server_session_factory,
	monkeypatch,
):
	"""ISS-009: RemoteTrainingPoller polls RUNNING remote runs on the server and registers ModelVersion without worker."""
	# Seed project, model, 1 RUNNING remote run, 1 local RUNNING run (ignored), and 1 COMPLETED remote run (ignored)
	project_id = uuid4()
	model_id = uuid4()
	remote_run_id = uuid4()
	local_run_id = uuid4()
	done_run_id = uuid4()

	with session_scope(server_session_factory) as session:
		admin = SqlUserRepository(session).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=admin.user_id, project_name="PollerProj")
		)
		SqliteModelRepository(session).save(
			Model(
				model_id=model_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_name="random_forest",
				execution_type=ExecutionType.BUILTIN,
			)
		)
		run_repo = SqliteTrainingRunRepository(session)
		run_repo.save(
			TrainingRun(
				run_id=remote_run_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_id=model_id,
				run_name="remote-modal-run",
				status=TrainingRunStatus.RUNNING,
				compute_target="modal",
				external_job_id="fc-1",
				compute_metadata={"provider": "modal", "resolved_target": "modal"},
				created_by="admin",
			)
		)
		run_repo.save(
			TrainingRun(
				run_id=local_run_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_id=model_id,
				run_name="local-run",
				status=TrainingRunStatus.RUNNING,
				compute_target="local",
				external_job_id=None,
				created_by="admin",
			)
		)
		run_repo.save(
			TrainingRun(
				run_id=done_run_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_id=model_id,
				run_name="already-done-remote",
				status=TrainingRunStatus.COMPLETED,
				compute_target="modal",
				external_job_id="fc-old",
				compute_metadata={"provider": "modal", "resolved_target": "modal"},
				created_by="admin",
			)
		)

	completed_result = TrainingRunResult(
		run_id=remote_run_id,
		is_success=True,
		metrics={"accuracy": 0.94, "precision": 0.9, "recall": 0.88, "f1_score": 0.89},
		artifact_uri=f"models/{model_id}/runs/{remote_run_id}/model.joblib",
		checksum_sha256="deadbeef",
		framework="scikit-learn",
		duration_seconds=15,
	)
	fake_provider = _SequencedFakeProvider(
		statuses=[
			RemoteJobStatus(state="RUNNING"),
			RemoteJobStatus(state="COMPLETED", result=completed_result),
		]
	)
	registry = RemoteProviderRegistry()
	registry.register(fake_provider)

	poller = RemoteTrainingPoller(
		session_factory_getter=lambda: server_session_factory,
		provider_registry_getter=lambda: registry,
		interval_seconds=1.0,
	)

	# Tick 1: still RUNNING
	polled_1 = poller.poll_once()
	assert polled_1 == 1
	assert fake_provider.poll_calls == ["fc-1"]
	with session_scope(server_session_factory) as session:
		r1 = SqliteTrainingRunRepository(session).get_by_id(remote_run_id)
		assert r1 is not None and r1.status == TrainingRunStatus.RUNNING
		assert r1.version_id is None

	# Tick 2: COMPLETED + creates exactly 1 CANDIDATE ModelVersion
	polled_2 = poller.poll_once()
	assert polled_2 == 1
	assert fake_provider.poll_calls == ["fc-1", "fc-1"]
	with session_scope(server_session_factory) as session:
		r2 = SqliteTrainingRunRepository(session).get_by_id(remote_run_id)
		assert r2 is not None and r2.status == TrainingRunStatus.COMPLETED
		assert r2.version_id is not None
		versions = SqliteModelVersionRepository(session).list_by_model(model_id, project_id=project_id)
		assert len(versions) == 1
		assert versions[0].status == ModelVersionStatus.CANDIDATE

	# Tick 3: nothing left to poll
	polled_3 = poller.poll_once()
	assert polled_3 == 0
	assert len(fake_provider.poll_calls) == 2


def test_remote_training_poller_releases_db_session_before_provider_poll(server_session_factory):
	"""INV-008: RemoteTrainingPoller releases DB connections before calling provider.poll()."""
	from usfds_server import dependencies

	project_id = uuid4()
	model_id = uuid4()
	run_id = uuid4()
	observed_checkedout: list[int] = []

	class _SessionInspectingPollerProvider(IRemoteComputeProvider):
		@property
		def provider_id(self) -> str:
			return "modal"

		@property
		def display_name(self) -> str:
			return "Modal Serverless"

		def is_available(self) -> Tuple[bool, Optional[str]]:
			return True, None

		def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
			return "sb-poller-1"

		def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
			assert dependencies._engine is not None
			observed_checkedout.append(dependencies._engine.pool.checkedout())
			return RemoteJobStatus(
				state="COMPLETED",
				result=TrainingRunResult(
					run_id=run_id,
					is_success=True,
					metrics={"accuracy": 0.96, "f1_score": 0.94},
					artifact_uri=f"models/{model_id}/runs/{run_id}/model.joblib",
					checksum_sha256="cafebabe",
					framework="scikit-learn",
					duration_seconds=8,
				),
			)

	with session_scope(server_session_factory) as session:
		admin = SqlUserRepository(session).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=admin.user_id, project_name="PollerHygieneProj")
		)
		SqliteModelRepository(session).save(
			Model(
				model_id=model_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_name="random_forest",
				execution_type=ExecutionType.BUILTIN,
			)
		)
		SqliteTrainingRunRepository(session).save(
			TrainingRun(
				run_id=run_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_id=model_id,
				run_name="poller-hygiene-run",
				status=TrainingRunStatus.RUNNING,
				compute_target="modal",
				external_job_id="sb-poller-1",
				compute_metadata={"provider": "modal", "resolved_target": "modal"},
				created_by="admin",
			)
		)

	registry = RemoteProviderRegistry()
	registry.register(_SessionInspectingPollerProvider())
	poller = RemoteTrainingPoller(
		session_factory_getter=lambda: server_session_factory,
		provider_registry_getter=lambda: registry,
		interval_seconds=1.0,
	)

	assert poller.poll_once() == 1
	assert observed_checkedout == [0], (
		f"Expected 0 DB connections checked out during provider.poll(), got {observed_checkedout}"
	)
	with session_scope(server_session_factory) as session:
		run = SqliteTrainingRunRepository(session).get_by_id(run_id)
		assert run is not None and run.status == TrainingRunStatus.COMPLETED
		versions = SqliteModelVersionRepository(session).list_by_model(model_id, project_id=project_id)
		assert len(versions) == 1
		assert run.version_id == versions[0].version_id


def test_remote_poller_submits_pending_run_with_zero_db_session_and_handles_gpu_error(
	server_session_factory,
	local_storage,
):
	"""ISS-085 / ISS-086 / INV-008: RemoteTrainingPoller submits PENDING remote runs with 0 DB sessions held and handles errors."""
	from usfds_core.domain.exceptions import RemoteComputeProviderError
	from usfds_core.domain.schemas.training_payload import TrainingRunPayload
	from usfds_server import dependencies

	project_id = uuid4()
	model_id = uuid4()
	ok_run_id = uuid4()
	err_run_id = uuid4()
	observed_checkedout: list[int] = []

	ok_spec = RemoteTrainingJobSpec(
		payload=TrainingRunPayload(
			run_id=ok_run_id,
			model_id=model_id,
			model_name="random_forest",
			execution_type="BUILTIN",
			train_storage_path="datasets/p/train.parquet",
			compute_target="modal",
		),
		resource_tier="cpu",
		runtime_profile="tabular-sklearn",
		read_urls={"datasets/p/train.parquet": "https://example.com/train.parquet"},
		write_urls={},
		metadata={"provider": "modal"},
	)
	err_spec = RemoteTrainingJobSpec(
		payload=TrainingRunPayload(
			run_id=err_run_id,
			model_id=model_id,
			model_name="pytorch_mlp",
			execution_type="BUILTIN",
			train_storage_path="datasets/p/train.parquet",
			compute_target="modal",
		),
		resource_tier="gpu",
		runtime_profile="dl-pytorch-gpu",
		read_urls={"datasets/p/train.parquet": "https://example.com/train.parquet"},
		write_urls={},
		metadata={"provider": "modal"},
	)
	ok_spec_path = f"models/{model_id}/runs/{ok_run_id}/remote_job_spec.json"
	err_spec_path = f"models/{model_id}/runs/{err_run_id}/remote_job_spec.json"
	local_storage.save_bytes(ok_spec_path, ok_spec.model_dump_json().encode("utf-8"))
	local_storage.save_bytes(err_spec_path, err_spec.model_dump_json().encode("utf-8"))

	class _SubmitInspectingProvider(IRemoteComputeProvider):
		@property
		def provider_id(self) -> str:
			return "modal"

		@property
		def display_name(self) -> str:
			return "Modal Serverless"

		def is_available(self) -> Tuple[bool, Optional[str]]:
			return True, None

		def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
			assert dependencies._engine is not None
			observed_checkedout.append(dependencies._engine.pool.checkedout())
			if job_spec.payload.run_id == err_run_id:
				raise RemoteComputeProviderError("Tài khoản Modal chưa bật thanh toán GPU.")
			job_spec.metadata["effective_resource_tier"] = "cpu"
			return "sb-async-ok-1"

		def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
			return RemoteJobStatus(state="RUNNING")

	with session_scope(server_session_factory) as session:
		admin = SqlUserRepository(session).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=admin.user_id, project_name="AsyncSubmitProj")
		)
		SqliteModelRepository(session).save(
			Model(
				model_id=model_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_name="random_forest",
				execution_type=ExecutionType.BUILTIN,
			)
		)
		run_repo = SqliteTrainingRunRepository(session)
		run_repo.save(
			TrainingRun(
				run_id=ok_run_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_id=model_id,
				run_name="async-ok-run",
				status=TrainingRunStatus.PENDING,
				compute_target="modal",
				external_job_id=None,
				compute_metadata={
					"provider": "modal",
					"resolved_target": "modal",
					"spec_storage_path": ok_spec_path,
					"submission_state": "QUEUED",
				},
				created_by="admin",
			)
		)
		run_repo.save(
			TrainingRun(
				run_id=err_run_id,
				project_id=project_id,
				user_id=admin.user_id,
				model_id=model_id,
				run_name="async-gpu-err-run",
				status=TrainingRunStatus.PENDING,
				compute_target="modal",
				external_job_id=None,
				compute_metadata={
					"provider": "modal",
					"resolved_target": "modal",
					"spec_storage_path": err_spec_path,
					"submission_state": "QUEUED",
				},
				created_by="admin",
			)
		)

	registry = RemoteProviderRegistry()
	registry.register(_SubmitInspectingProvider())
	poller = RemoteTrainingPoller(
		session_factory_getter=lambda: server_session_factory,
		provider_registry_getter=lambda: registry,
		storage_getter=lambda: local_storage,
		interval_seconds=1.0,
	)

	submitted = poller.submit_pending_once()
	assert submitted == 2
	assert observed_checkedout == [0, 0], (
		f"Expected 0 DB connections checked out during provider.submit(), got {observed_checkedout}"
	)
	with session_scope(server_session_factory) as session:
		run_repo = SqliteTrainingRunRepository(session)
		r_ok = run_repo.get_by_id(ok_run_id)
		r_err = run_repo.get_by_id(err_run_id)
		assert r_ok is not None and r_ok.status == TrainingRunStatus.RUNNING
		assert r_ok.external_job_id == "sb-async-ok-1"
		assert r_ok.started_at is not None
		assert r_err is not None and r_err.status == TrainingRunStatus.FAILED
		assert r_err.error_message is not None and "thanh toán GPU" in r_err.error_message


