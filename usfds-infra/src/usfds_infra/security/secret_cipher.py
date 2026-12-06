"""Fernet-based encryption of data source connection secrets (INV-004, ISS-070)."""
import base64
import hashlib
import json
from typing import Any, Dict, Optional, Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from usfds_core.services.data_management.ingestion_ports import ISecretCipher

_DERIVE_CONTEXT = b"usfds-credentials-encryption-v1:"


def derive_fernet_key(secret: str) -> str:
	"""Deterministically derive a urlsafe-base64 32-byte Fernet key from an arbitrary secret string."""
	digest = hashlib.sha256(_DERIVE_CONTEXT + str(secret).encode("utf-8")).digest()
	return base64.urlsafe_b64encode(digest).decode("ascii")


def mask_secret(value: Any) -> str:
	"""Mask a secret for display; never reveals more than the first character of long values."""
	text = "" if value is None else str(value)
	if not text:
		return ""
	if len(text) < 8:
		return "***"
	return f"{text[0]}***"


class FernetSecretCipher(ISecretCipher):
	"""`MultiFernet` cipher: the first key encrypts, every key can decrypt (key rotation)."""

	def __init__(self, keys: Sequence[str]) -> None:
		cleaned = [str(k).strip() for k in keys if str(k).strip()]
		if not cleaned:
			raise ValueError("FernetSecretCipher cần ít nhất một khóa mã hóa.")
		try:
			self._fernet = MultiFernet([Fernet(k.encode("ascii")) for k in cleaned])
		except (ValueError, TypeError, UnicodeEncodeError):
			raise ValueError("Khóa Fernet không hợp lệ (cần urlsafe-base64 32 byte).") from None

	def encrypt(self, secret: Dict[str, Any]) -> str:
		payload = json.dumps(secret or {}, separators=(",", ":"), sort_keys=True).encode("utf-8")
		return self._fernet.encrypt(payload).decode("ascii")

	def decrypt(self, token: str) -> Dict[str, Any]:
		try:
			raw = self._fernet.decrypt(str(token).encode("ascii"))
			value = json.loads(raw.decode("utf-8"))
		except (InvalidToken, ValueError, UnicodeError):
			raise ValueError(
				"Không giải mã được secret (sai khóa USFDS_CREDENTIALS_ENCRYPTION_KEY hoặc dữ liệu bị hỏng)."
			) from None
		if not isinstance(value, dict):
			raise ValueError("Không giải mã được secret (định dạng không hợp lệ).")
		return value


class DisabledSecretCipher(ISecretCipher):
	"""Used when an explicit key is mandatory but missing: any attempt to store/read a secret fails."""

	_MESSAGE = (
		"USFDS_CREDENTIALS_ENCRYPTION_KEY chưa được cấu hình; "
		"không thể lưu hoặc đọc secret của kết nối nguồn dữ liệu."
	)

	def encrypt(self, secret: Dict[str, Any]) -> str:
		raise ValueError(self._MESSAGE)

	def decrypt(self, token: str) -> Dict[str, Any]:
		raise ValueError(self._MESSAGE)


def _as_fernet_key(value: str) -> str:
	"""Use `value` as a raw Fernet key when valid, otherwise derive a key from it."""
	try:
		Fernet(value.encode("ascii"))
		return value
	except (ValueError, TypeError, UnicodeEncodeError):
		return derive_fernet_key(value)


def build_secret_cipher(
	encryption_key: Optional[str],
	fallback_secret: str,
	require_explicit_key: bool,
) -> ISecretCipher:
	"""Build the cipher. `encryption_key` may be comma-separated (newest first) for key rotation."""
	keys = [k.strip() for k in str(encryption_key or "").split(",") if k.strip()]
	if not keys:
		if require_explicit_key:
			return DisabledSecretCipher()
		return FernetSecretCipher([derive_fernet_key(fallback_secret)])
	return FernetSecretCipher([_as_fernet_key(k) for k in keys])
