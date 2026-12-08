"""Test double for BullMQJobQueue: runs worker handlers in-process (no PostgreSQL, no BullMQ).

It exercises the same path as production queue mode, minus the transport:
	server router  ->  enqueue / enqueue_and_wait  ->  JSON round-trip  ->  worker handler map  ->  handler

Enable the fixtures in `tests/conftest.py`:
	pytest_plugins = ["usfds_infra.testing.pytest_plugin", "usfds_worker.testing"]
"""
import json
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest

from usfds_infra.job_queue import QUEUE_ANALYTICS, QUEUE_BATCH_INFERENCE, QUEUE_DATA_PIPELINE, QUEUE_TRAINING
from usfds_infra.job_queue.bullmq_queue import raise_from_failed_reason
from usfds_worker.handlers import WorkerContext
from usfds_worker.main import (
	ANALYTICS_QUEUE_HANDLERS,
	BATCH_INFERENCE_QUEUE_HANDLERS,
	DATA_PIPELINE_QUEUE_HANDLERS,
	NON_RETRYABLE_ERRORS,
	TRAINING_QUEUE_HANDLERS,
	_sync_terminal_failed_job_to_db,
)

_QUEUE_HANDLERS = {
	QUEUE_TRAINING: TRAINING_QUEUE_HANDLERS,
	QUEUE_BATCH_INFERENCE: BATCH_INFERENCE_QUEUE_HANDLERS,
	QUEUE_DATA_PIPELINE: DATA_PIPELINE_QUEUE_HANDLERS,
	QUEUE_ANALYTICS: ANALYTICS_QUEUE_HANDLERS,
}


class InlineJobQueue:
	"""Drop-in replacement for `BullMQJobQueue` (same `enqueue` / `enqueue_and_wait` signatures).

	- Payloads are JSON round-tripped exactly like BullMQ stores them, so non-serializable data fails here too.
	- Failures are converted with the same "<ExceptionType>: <message>" contract as the real worker + producer.
	- Every job is recorded in `self.jobs` for assertions.
	"""

	def __init__(self, context_factory: Callable[[], WorkerContext]):
		self._context_factory = context_factory
		self.jobs: List[Dict[str, Any]] = []

	def _prepare_record(self, queue_name: str, job_name: str, data: Dict[str, Any], **job_options: Any) -> Dict[str, Any]:
		handlers = _QUEUE_HANDLERS.get(queue_name)
		if handlers is None or job_name not in handlers:
			raise ValueError(f"Unknown job '{job_name}' on queue '{queue_name}'")
		payload = json.loads(json.dumps(data, allow_nan=False))
		record: Dict[str, Any] = {"queue": queue_name, "name": job_name, "data": payload, "state": "active", **job_options}
		self.jobs.append(record)
		return record

	def _execute_record(self, record: Dict[str, Any]) -> Any:
		handlers = _QUEUE_HANDLERS[record["queue"]]
		record["state"] = "active"
		record.pop("failed_reason", None)
		try:
			result = handlers[record["name"]](self._context_factory(), record["data"])
		except Exception as e:
			record["state"] = "failed"
			record["failed_reason"] = f"{type(e).__name__}: {e}"
			raise
		record["state"] = "completed"
		record["return_value"] = json.loads(json.dumps(result, allow_nan=False)) if result is not None else None
		return record["return_value"]

	def _run(self, queue_name: str, job_name: str, data: Dict[str, Any], **job_options: Any) -> Any:
		record = self._prepare_record(queue_name, job_name, data, **job_options)
		return self._execute_record(record)

	def enqueue(
		self,
		queue_name: str,
		job_name: str,
		data: Dict[str, Any],
		job_id: Optional[str] = None,
		attempts: int = 1,
		backoff_ms: int = 5000,
	) -> None:
		# Fire-and-forget in production: retry transient failures up to `attempts`,
		# stop early on NON_RETRYABLE_ERRORS, and mirror BullMQ terminal failure DB sync.
		del backoff_ms
		payload_json = json.loads(json.dumps(data, allow_nan=False))
		record = self._prepare_record(queue_name, job_name, payload_json, job_id=job_id, attempts=attempts)
		max_attempts = max(1, int(attempts))
		last_exc: Optional[Exception] = None
		for _attempt in range(max_attempts):
			try:
				self._execute_record(record)
				return
			except Exception as exc:
				last_exc = exc
				if isinstance(exc, NON_RETRYABLE_ERRORS):
					break
		if last_exc is not None:
			_sync_terminal_failed_job_to_db(
				self._context_factory(),
				SimpleNamespace(
					id=job_id,
					name=job_name,
					data=payload_json,
					deferredFailure=None,
					finishedOn=1,
					failedReason=f"{type(last_exc).__name__}: {last_exc}",
				),
				last_exc,
			)

	def enqueue_and_wait(
		self,
		queue_name: str,
		job_name: str,
		data: Dict[str, Any],
		job_id: Optional[str] = None,
		timeout_seconds: float = 300.0,
		poll_interval_seconds: float = 0.25,
		attempts: int = 1,
		backoff_ms: int = 5000,
	) -> Any:
		try:
			return self._run(queue_name, job_name, data, attempts=attempts, timeout_seconds=timeout_seconds)
		except Exception as e:
			raise_from_failed_reason(f"{type(e).__name__}: {e}")


@pytest.fixture
def worker_context(session_factory, local_storage) -> WorkerContext:
	return WorkerContext(session_factory=session_factory, storage=local_storage)


@pytest.fixture
def inline_job_queue(worker_context) -> InlineJobQueue:
	return InlineJobQueue(lambda: worker_context)
