"""Service for uploading, validating, packaging, and registering custom Model Plugins."""

import base64
from dataclasses import dataclass
import io
import json
import logging
from pathlib import Path
import shutil
import tempfile
from typing import Optional, Tuple, Union
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5
import zipfile

from usfds_core.domain.entities.enums import ExecutionType
from usfds_core.domain.entities.model import Model
from usfds_core.domain.schemas.compute_payloads import (
    PluginDryRunPayload,
    PluginDryRunResult,
)
from usfds_core.domain.schemas.model_plugin import ModelPluginManifest, PluginValidationResult
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.services.training.plugins.executor import (
    PluginDryRunExecutor,
    extract_zip_bytes_to_directory,
    package_directory_to_zip_bytes,
)
from usfds_core.services.training.plugins.runner_template import RUNNER_SCRIPT_FILENAME
from usfds_core.services.training.plugins.validator import (
    ModelPluginValidator,
    _is_ignored_archive_path,
    is_ignored_archive_path,
)
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.staging import cleanup_staged_upload

logger = logging.getLogger(__name__)


@dataclass
class PreparedPluginRegistrationPlan:
    """Phase 1 plan produced inside a short OLTP session for PluginDryRunExecutor."""

    payload: PluginDryRunPayload
    resolved_user_id: Optional[UUID]
    project_id: Optional[UUID]
    staged_zip_path: Optional[str] = None
    local_plugin_dir: Optional[Path] = None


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

    def prepare_plugin_registration(
        self,
        *,
        user_id: Optional[Union[UUID, str]] = None,
        project_id: Optional[UUID] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        staged_zip_path: Optional[str] = None,
        zip_bytes: Optional[bytes] = None,
        local_plugin_dir: Optional[Union[str, Path]] = None,
    ) -> PreparedPluginRegistrationPlan:
        """Phase 1: validate input location and pre-allocate `model_id` & `entrypoint_uri`."""
        model_id = uuid4()
        entrypoint_uri = f"models/{model_id}/plugin_source.zip"
        resolved_user_id = self._resolve_user_id(user_id)

        if zip_bytes is not None:
            zip_b64 = base64.b64encode(zip_bytes).decode("ascii")
            payload = PluginDryRunPayload(
                model_id=model_id,
                entrypoint_uri=entrypoint_uri,
                zip_base64=zip_b64,
                manifest_override=manifest_override,
            )
            return PreparedPluginRegistrationPlan(
                payload=payload,
                resolved_user_id=resolved_user_id,
                project_id=project_id,
            )

        if staged_zip_path is not None:
            if not self.file_storage.exists(staged_zip_path):
                raise ValueError(f"Model artifact at {staged_zip_path} not found.")
            payload = PluginDryRunPayload(
                model_id=model_id,
                entrypoint_uri=entrypoint_uri,
                staged_zip_path=staged_zip_path,
                manifest_override=manifest_override,
            )
            return PreparedPluginRegistrationPlan(
                payload=payload,
                resolved_user_id=resolved_user_id,
                project_id=project_id,
                staged_zip_path=staged_zip_path,
            )

        if local_plugin_dir is not None:
            resolved_dir = Path(local_plugin_dir).resolve()
            payload = PluginDryRunPayload(
                model_id=model_id,
                entrypoint_uri=entrypoint_uri,
                manifest_override=manifest_override,
            )
            return PreparedPluginRegistrationPlan(
                payload=payload,
                resolved_user_id=resolved_user_id,
                project_id=project_id,
                local_plugin_dir=resolved_dir,
            )

        raise ValueError("Either zip_bytes, staged_zip_path, or local_plugin_dir must be provided.")

    def finalize_plugin_registration(
        self,
        plan: PreparedPluginRegistrationPlan,
        result: PluginDryRunResult,
        *,
        cleanup_staging: bool = True,
    ) -> Tuple[Optional[Model], PluginValidationResult]:
        """Phase 3 (short OLTP commit): persist Model metadata and optionally clean up staging."""
        manifest = ModelPluginManifest.model_validate(result.manifest) if result.manifest else None
        if result.validation_result:
            validation_res = PluginValidationResult.model_validate(result.validation_result)
        else:
            validation_res = PluginValidationResult(
                is_valid=result.is_valid,
                static_check_passed=result.is_valid,
                dry_run_train_passed=result.is_valid,
                dry_run_inference_passed=result.is_valid,
                manifest=manifest,
                errors=list(result.errors or []),
            )

        if not result.is_valid or manifest is None:
            logger.warning(f"Plugin validation failed for {plan.payload.model_id}: {validation_res.errors}")
            return None, validation_res

        model = Model(
            model_id=result.model_id,
            project_id=plan.project_id,
            model_name=manifest.model_name,
            user_id=plan.resolved_user_id,
            display_name=manifest.display_name or manifest.model_name,
            description=manifest.description,
            execution_type=ExecutionType.SCRIPT,
            entrypoint_uri=result.entrypoint_uri,
            hyperparameter_schema=manifest.hyperparameter_schema,
            default_hyperparameters=manifest.default_hyperparameters,
        )
        try:
            self.model_repo.save(model)
        except Exception:
            try:
                self.file_storage.delete(result.entrypoint_uri)
            except Exception:
                pass
            raise

        if cleanup_staging and plan.staged_zip_path:
            cleanup_staged_upload(self.file_storage, plan.staged_zip_path)

        logger.info(
            f"Registered custom model plugin '{model.model_name}' (ID: {model.model_id}) at '{result.entrypoint_uri}'."
        )
        return model, validation_res

    def register_from_directory(
        self,
        plugin_dir: Union[str, Path],
        user_id: Optional[Union[UUID, str]] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        project_id: Optional[UUID] = None,
    ) -> Tuple[Optional[Model], PluginValidationResult]:
        """Validate a plugin directory and register it into the Model Registry if valid."""
        plan = self.prepare_plugin_registration(
            user_id=user_id,
            project_id=project_id,
            manifest_override=manifest_override,
            local_plugin_dir=plugin_dir,
        )
        assert plan.local_plugin_dir is not None
        executor = PluginDryRunExecutor(file_storage=self.file_storage, validator=self.validator)
        result = executor.validate_and_package_directory(plan.local_plugin_dir, plan.payload)
        return self.finalize_plugin_registration(plan, result, cleanup_staging=False)

    def register_from_zip(
        self,
        zip_bytes: bytes,
        user_id: Optional[Union[UUID, str]] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        project_id: Optional[UUID] = None,
    ) -> Tuple[Optional[Model], PluginValidationResult]:
        """Extract a ZIP archive of a user plugin, validate it, and register if valid."""
        plan = self.prepare_plugin_registration(
            user_id=user_id,
            project_id=project_id,
            manifest_override=manifest_override,
            zip_bytes=zip_bytes,
        )
        executor = PluginDryRunExecutor(file_storage=self.file_storage, validator=self.validator)
        result = executor.execute(plan.payload)
        return self.finalize_plugin_registration(plan, result, cleanup_staging=False)


__all__ = [
    "ModelPluginRegistrationService",
    "PreparedPluginRegistrationPlan",
    "extract_zip_bytes_to_directory",
    "package_directory_to_zip_bytes",
    "package_model_bundle_bytes",
]
