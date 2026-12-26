"""Shared domain exceptions for usfds-core."""


class ResourceConflictError(ValueError):
	"""Raised when an operation violates a resource lifecycle or state invariant (HTTP 409)."""


class RemoteComputeProviderError(RuntimeError):
	"""Raised when a remote compute provider rejects or fails to submit a job (HTTP 400)."""


__all__ = ["ResourceConflictError", "RemoteComputeProviderError"]
