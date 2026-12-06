import pytest
from cryptography.fernet import Fernet

from usfds_infra.security import (
	DisabledSecretCipher,
	FernetSecretCipher,
	build_secret_cipher,
	derive_fernet_key,
	mask_secret,
)


def test_fernet_secret_cipher_roundtrip_and_masking():
	cipher = FernetSecretCipher([derive_fernet_key("unit-test-secret")])
	token = cipher.encrypt({"password": "s3cr3t-pass", "secret_key": "abc"})
	assert "s3cr3t-pass" not in token
	assert cipher.decrypt(token) == {"password": "s3cr3t-pass", "secret_key": "abc"}
	assert derive_fernet_key("a") == derive_fernet_key("a")
	assert derive_fernet_key("a") != derive_fernet_key("b")
	assert mask_secret("s3cr3t-pass") == "s***"
	assert mask_secret("abc") == "***"
	assert mask_secret(None) == ""
	assert "3cr3t" not in mask_secret("s3cr3t-pass")


def test_fernet_secret_cipher_key_rotation_and_wrong_key():
	old_key, new_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
	old_token = FernetSecretCipher([old_key]).encrypt({"password": "p"})
	rotated = build_secret_cipher(f"{new_key}, {old_key}", "fallback", require_explicit_key=True)
	assert rotated.decrypt(old_token) == {"password": "p"}
	new_token = rotated.encrypt({"password": "q"})
	assert FernetSecretCipher([new_key]).decrypt(new_token) == {"password": "q"}
	with pytest.raises(ValueError) as exc:
		FernetSecretCipher([old_key]).decrypt(new_token)
	assert new_token not in str(exc.value)
	assert old_key not in str(exc.value)
	assert "Không giải mã được secret" in str(exc.value)


def test_build_secret_cipher_explicit_key_requirement():
	disabled = build_secret_cipher("  ", "fallback", require_explicit_key=True)
	assert isinstance(disabled, DisabledSecretCipher)
	with pytest.raises(ValueError, match="USFDS_CREDENTIALS_ENCRYPTION_KEY"):
		disabled.encrypt({"password": "p"})
	with pytest.raises(ValueError, match="USFDS_CREDENTIALS_ENCRYPTION_KEY"):
		disabled.decrypt("x")

	derived = build_secret_cipher(None, "fallback", require_explicit_key=False)
	assert derived.decrypt(derived.encrypt({"a": 1})) == {"a": 1}
	# A non-Fernet passphrase is derived deterministically.
	passphrase = build_secret_cipher("my passphrase", "fallback", require_explicit_key=True)
	assert build_secret_cipher("my passphrase", "x", True).decrypt(passphrase.encrypt({"a": 1})) == {"a": 1}
