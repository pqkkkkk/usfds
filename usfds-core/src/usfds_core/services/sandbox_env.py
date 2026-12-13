"""Allowlist-based environment sanitization for user-code subprocesses (INV-004)."""
import os
from typing import Dict, Mapping, Optional

_ALLOWED_EXACT_ENV_KEYS: frozenset[str] = frozenset({
	"PATH",
	"PYTHONPATH",
	"PYTHONHOME",
	"PYTHONIOENCODING",
	"PYTHONUTF8",
	"PYTHONNOUSERSITE",
	"VIRTUAL_ENV",
	"CONDA_PREFIX",
	"HOME",
	"USER",
	"LOGNAME",
	"TMPDIR",
	"TEMP",
	"TMP",
	"LANG",
	"TZ",
	"OMP_NUM_THREADS",
	"OPENBLAS_NUM_THREADS",
	"MKL_NUM_THREADS",
	"NUMEXPR_NUM_THREADS",
	"VECLIB_MAXIMUM_THREADS",
	"SYSTEMROOT",
	"COMSPEC",
	"PATHEXT",
	"WINDIR",
})

_BLOCKED_PREFIXES: tuple[str, ...] = (
	"USFDS_",
	"POSTGRES_",
	"RUSTFS_",
	"MODAL_",
	"AWS_",
	"CLICKHOUSE_",
	"BULLMQ_",
	"REDIS_",
	"S3_",
)

_BLOCKED_SUBSTRINGS: tuple[str, ...] = (
	"SECRET",
	"KEY",
	"TOKEN",
	"PASSWORD",
	"CREDENTIAL",
	"DSN",
	"DB_URL",
)


def _is_safe_env_key(key: str) -> bool:
	upper = key.upper()
	if upper.startswith(_BLOCKED_PREFIXES):
		return False
	if any(marker in upper for marker in _BLOCKED_SUBSTRINGS):
		return False
	return upper in _ALLOWED_EXACT_ENV_KEYS or upper.startswith("LC_")


def build_sanitized_subprocess_env(
	extra: Optional[Mapping[str, str]] = None,
	source_env: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
	"""Return a minimal subprocess env keeping runtime vars and stripping USFDS/DB/S3 secrets."""
	base = os.environ if source_env is None else source_env
	sanitized: Dict[str, str] = {
		str(k): str(v)
		for k, v in base.items()
		if _is_safe_env_key(str(k))
	}
	if extra:
		for k, v in extra.items():
			if _is_safe_env_key(str(k)):
				sanitized[str(k)] = str(v)
	return sanitized


__all__ = ["build_sanitized_subprocess_env"]
