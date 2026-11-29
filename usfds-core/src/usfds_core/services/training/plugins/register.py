"""Service for uploading, validating, packaging, and registering custom Model Plugins."""

import io
import json
import logging
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
from typing import Optional, Tuple, Union
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5
import zipfile

from usfds_core.domain.entities.enums import ExecutionType
from usfds_core.domain.entities.model import Model
from usfds_core.domain.schemas.model_plugin import ModelPluginManifest, PluginValidationResult
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.services.training.plugins.runner_template import RUNNER_SCRIPT_FILENAME
from usfds_core.services.training.plugins.validator import (
    ModelPluginValidator,
    _is_ignored_archive_path,
    is_ignored_archive_path,
)
from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)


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
    """Safely extract ZIP bytes into `target_dir`, filtering macOS metadata and blocking Zip Slip (ISS-064).

    If `flatten_single_root` is True and the archive has a single top-level directory, flatten it safely
    via a temporary staging directory (handles same-name nested dirs like `svm/svm`).
    """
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


def package_model_bundle_bytes(
    artifact_dir: Path,
    plugin_src_dir: Optional[Path] = None,
) -> bytes:
    """Package trained model + preprocessor artifacts (and optional plugin source code)
    into a self-contained `model_bundle.zip` archive for immutable ModelVersion storage.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if plugin_src_dir and plugin_src_dir.exists():
            for file_path in sorted(plugin_src_dir.rglob("*")):
                if file_path.is_dir():
                    continue
                rel_parts = file_path.relative_to(plugin_src_dir).parts
                if is_ignored_archive_path(rel_parts, for_packaging=True):
                    continue
                arcname = "src/" + "/".join(rel_parts)
                zf.write(file_path, arcname=arcname)

        if artifact_dir.exists():
            for file_path in sorted(artifact_dir.rglob("*")):
                if file_path.is_dir():
                    continue
                rel_parts = file_path.relative_to(artifact_dir).parts
                if is_ignored_archive_path(rel_parts, for_packaging=False):
                    continue
                arcname = "artifacts/" + "/".join(rel_parts)
                zf.write(file_path, arcname=arcname)

    return buf.getvalue()


class ModelPluginRegistrationService:
    """Orchestrates Step 1 -> Step 3 of the Model Plugin lifecycle:
    1. Receive user plugin source code (directory or zip archive).
    2. Validate via Static AST check + Dynamic Train & Inference Dry-Run.
    3. Persist source package to `IFileStorage` and save `Model` metadata to `IModelRepository`.
    """

    def __init__(
        self,
        model_repo: IModelRepository,
        file_storage: IFileStorage,
        validator: Optional[ModelPluginValidator] = None,
    ):
        self.model_repo = model_repo
        self.file_storage = file_storage
        self.validator = validator or ModelPluginValidator()

    @staticmethod
    def _resolve_user_id(user_id: Optional[Union[UUID, str]]) -> Optional[UUID]:
        if user_id is None:
            return None
        if isinstance(user_id, UUID):
            return user_id
        if isinstance(user_id, str) and user_id.strip():
            clean = user_id.strip()
            if clean == "system":
                return None
            try:
                return UUID(clean)
            except ValueError:
                return uuid5(NAMESPACE_DNS, clean)
        return None

    def register_from_directory(
        self,
        plugin_dir: Union[str, Path],
        user_id: Optional[Union[UUID, str]] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        project_id: Optional[UUID] = None,
    ) -> Tuple[Optional[Model], PluginValidationResult]:
        """Validate a plugin directory and register it into the Model Registry if valid."""
        resolved_user_id = self._resolve_user_id(user_id)
        source_path = Path(plugin_dir).resolve()
        validation_res = self.validator.validate(source_path, manifest=manifest_override)
        if not validation_res.is_valid or validation_res.manifest is None:
            logger.warning(f"Plugin validation failed for {source_path}: {validation_res.errors}")
            return None, validation_res

        manifest = validation_res.manifest
        model_id = uuid4()

        # Ensure plugin_manifest.json is included inside the packaged zip
        temp_pkg_dir = Path(tempfile.mkdtemp(prefix="usfds_pkg_"))
        try:
            staging_dir = temp_pkg_dir / "plugin"
            shutil.copytree(source_path, staging_dir)
            with open(staging_dir / "plugin_manifest.json", "w", encoding="utf-8") as f:
                json.dump(manifest.model_dump(mode="json"), f, indent=2)

            zip_bytes = package_directory_to_zip_bytes(staging_dir)
        finally:
            shutil.rmtree(temp_pkg_dir, ignore_errors=True)

        storage_uri = f"models/{model_id}/plugin_source.zip"
        self.file_storage.save_bytes(storage_uri, zip_bytes)

        model = Model(
            model_id=model_id,
            project_id=project_id,
            model_name=manifest.model_name,
            user_id=resolved_user_id,
            display_name=manifest.display_name or manifest.model_name,
            description=manifest.description,
            execution_type=ExecutionType.SCRIPT,
            entrypoint_uri=storage_uri,
            hyperparameter_schema=manifest.hyperparameter_schema,
            default_hyperparameters=manifest.default_hyperparameters,
        )
        self.model_repo.save(model)
        logger.info(
            f"Registered custom model plugin '{model.model_name}' (ID: {model.model_id}) at '{storage_uri}'."
        )
        return model, validation_res

    def register_from_zip(
        self,
        zip_bytes: bytes,
        user_id: Optional[Union[UUID, str]] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        project_id: Optional[UUID] = None,
    ) -> Tuple[Optional[Model], PluginValidationResult]:
        """Extract a ZIP archive of a user plugin, validate it, and register if valid."""
        temp_extract_dir = Path(tempfile.mkdtemp(prefix="usfds_zip_upload_"))
        try:
            extract_zip_bytes_to_directory(zip_bytes, temp_extract_dir)
            return self.register_from_directory(
                plugin_dir=temp_extract_dir,
                user_id=user_id,
                manifest_override=manifest_override,
                project_id=project_id,
            )
        finally:
            shutil.rmtree(temp_extract_dir, ignore_errors=True)
