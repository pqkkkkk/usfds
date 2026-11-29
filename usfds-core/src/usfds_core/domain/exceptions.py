"""Shared domain exceptions for usfds-core."""


class ResourceConflictError(ValueError):
	"""Raised when an operation violates a resource lifecycle or state invariant (HTTP 409)."""


__all__ = ["ResourceConflictError"]
