"""Pure DB-free Model Plugin validation & packaging executor (P-03, INV-005)."""
import base64
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
from typing import Optional
import zipfile

from usfds_core.domain.schemas.compute_payloads import (
	PluginDryRunPayload,
	PluginDryRunResult,
)
from usfds_core.services.training.plugins.validator import (
	ModelPluginValidator,
	is_ignored_archive_path,
)
from usfds_core.storage.base_storage import IFileStorage


def package_directory_to_zip_bytes(source_dir: Path) -> bytes:
	"""Compress a directory into a clean in-memory ZIP archive (excluding __MACOSX, ._*, __pycache__, .venv)."""
	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
		for file_path in sorted(source_dir.rglob("*")):
			if file_path.is_dir():
				continue
			rel_parts = file_path.relative_to(source_dir).parts
			if is_ignored_archive_path(rel_parts, for_packaging=True):
				continue
			arcname = "/".join(rel_parts)
			zf.write(file_path, arcname=arcname)
	return buf.getvalue()


def extract_zip_bytes_to_directory(
	zip_bytes: bytes,
	target_dir: Path,
	*,
	flatten_single_root: bool = True,
) -> Path:
	"""Safely extract ZIP bytes into `target_dir`, filtering macOS metadata and blocking Zip Slip (ISS-064)."""
	target_dir.mkdir(parents=True, exist_ok=True)
	resolved_target = target_dir.resolve()

	with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
		for info in zf.infolist():
			raw_name = info.filename.replace("\\", "/")
			posix_path = PurePosixPath(raw_name)
			if (
				raw_name.startswith("/")
				or any(part == ".." for part in posix_path.parts)
				or (posix_path.parts and ":" in posix_path.parts[0])
			):
				raise ValueError(f"Unsafe ZIP entry path detected (Zip Slip): '{info.filename}'")

			mode = (info.external_attr >> 16) & 0o170000
			if mode == stat.S_IFLNK:
				raise ValueError(f"Symbolic link entry not permitted in ZIP archive: '{info.filename}'")

			parts = [p for p in posix_path.parts if p not in ("", ".")]
			if not parts or is_ignored_archive_path(parts):
				continue

			dest_path = (resolved_target / Path(*parts)).resolve()
			if not dest_path.is_relative_to(resolved_target):
				raise ValueError(f"Unsafe ZIP entry path escapes target directory: '{info.filename}'")

			if info.is_dir():
				dest_path.mkdir(parents=True, exist_ok=True)
			else:
				dest_path.parent.mkdir(parents=True, exist_ok=True)
				with zf.open(info, "r") as src, open(dest_path, "wb") as dst:
					shutil.copyfileobj(src, dst)

	if flatten_single_root:
		entries = [p for p in target_dir.iterdir() if not is_ignored_archive_path((p.name,))]
		if len(entries) == 1 and entries[0].is_dir():
			nested_root = entries[0]
			staging_dir = Path(tempfile.mkdtemp(prefix="_usfds_flatten_", dir=target_dir))
			try:
				for child in list(nested_root.iterdir()):
					shutil.move(str(child), str(staging_dir / child.name))
				shutil.rmtree(nested_root, ignore_errors=True)
				for child in list(staging_dir.iterdir()):
					shutil.move(str(child), str(target_dir / child.name))
			finally:
				shutil.rmtree(staging_dir, ignore_errors=True)

	return target_dir


class PluginDryRunExecutor:
	"""Phase 2 pure compute executor: AST check + dry-run validation + clean ZIP upload (0 DB, no staging delete)."""

	def __init__(
		self,
		file_storage: IFileStorage,
		validator: Optional[ModelPluginValidator] = None,
	) -> None:
		self.file_storage = file_storage
		self.validator = validator or ModelPluginValidator()

	def validate_and_package_directory(
		self,
		plugin_dir: Path,
		payload: PluginDryRunPayload,
	) -> PluginDryRunResult:
		"""Validate a local plugin directory and upload packaged zip to `payload.entrypoint_uri` if valid."""
		source_path = Path(plugin_dir).resolve()
		validation_res = self.validator.validate(source_path, manifest=payload.manifest_override)
		if not validation_res.is_valid or validation_res.manifest is None:
			return PluginDryRunResult(
				model_id=payload.model_id,
				entrypoint_uri=payload.entrypoint_uri,
				is_valid=False,
				manifest=validation_res.manifest.model_dump(mode="json") if validation_res.manifest else None,
				validation_result=validation_res.model_dump(mode="json"),
				errors=list(validation_res.errors or []),
				warnings=list(getattr(validation_res, "warnings", None) or []),
			)

		manifest = validation_res.manifest
		temp_pkg_dir = Path(tempfile.mkdtemp(prefix="usfds_pkg_"))
		try:
			staging_dir = temp_pkg_dir / "plugin"
			shutil.copytree(source_path, staging_dir)
			with open(staging_dir / "plugin_manifest.json", "w", encoding="utf-8") as f:
				json.dump(manifest.model_dump(mode="json"), f, indent=2)
			zip_bytes = package_directory_to_zip_bytes(staging_dir)
		finally:
			shutil.rmtree(temp_pkg_dir, ignore_errors=True)

		self.file_storage.save_bytes(payload.entrypoint_uri, zip_bytes)
		return PluginDryRunResult(
			model_id=payload.model_id,
			entrypoint_uri=payload.entrypoint_uri,
			is_valid=True,
			manifest=manifest.model_dump(mode="json"),
			validation_result=validation_res.model_dump(mode="json"),
			errors=[],
			warnings=list(getattr(validation_res, "warnings", None) or []),
		)

	def execute(self, payload: PluginDryRunPayload) -> PluginDryRunResult:
		"""Execute plugin validation & packaging strictly over storage/bytes without DB access."""
		zip_bytes: Optional[bytes] = None
		if payload.zip_base64:
			b64_str = str(payload.zip_base64).strip()
			if "," in b64_str and b64_str.startswith("data:"):
				b64_str = b64_str.split(",", 1)[1]
			zip_bytes = base64.b64decode(b64_str)
		elif payload.staged_zip_path:
			if not self.file_storage.exists(payload.staged_zip_path):
				raise FileNotFoundError(f"Model artifact at {payload.staged_zip_path} not found.")
			zip_bytes = self.file_storage.read_bytes(payload.staged_zip_path)
		else:
			raise ValueError("Either staged_zip_path or zip_base64 must be provided in PluginDryRunPayload.")

		temp_extract_dir = Path(tempfile.mkdtemp(prefix="usfds_zip_upload_"))
		try:
			extract_zip_bytes_to_directory(zip_bytes, temp_extract_dir)
			return self.validate_and_package_directory(temp_extract_dir, payload)
		finally:
			shutil.rmtree(temp_extract_dir, ignore_errors=True)


__all__ = [
	"PluginDryRunExecutor",
	"extract_zip_bytes_to_directory",
	"package_directory_to_zip_bytes",
]
