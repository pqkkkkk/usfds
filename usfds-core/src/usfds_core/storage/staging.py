"""Helpers for presigned/direct staged upload paths (`uploads/`, `staging/`)."""
import logging
from typing import Optional

from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)

STAGED_UPLOAD_PREFIXES = ("uploads/", "staging/")


def is_staged_upload_path(path: Optional[str]) -> bool:
	"""Return True if `path` points to a transient staged upload prefix."""
	if not path:
		return False
	normalized = str(path).replace("\\", "/").lstrip("/")
	return normalized.startswith(STAGED_UPLOAD_PREFIXES)


def cleanup_staged_upload(file_storage: Optional[IFileStorage], path: Optional[str]) -> bool:
	"""Best-effort deletion of a staged upload object after persistence or validation succeeds."""
	if file_storage is None or not is_staged_upload_path(path):
		return False
	try:
		return bool(file_storage.delete(str(path)))
	except Exception as exc:
		logger.debug("Best-effort cleanup of staged upload %r failed: %s", path, exc)
		return False
