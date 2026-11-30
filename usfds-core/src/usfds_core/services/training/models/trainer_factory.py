from typing import Optional, Union

from usfds_core.domain.entities.enums import ExecutionType
from usfds_core.services.training.models.base_trainer import BaseTrainer
from usfds_core.services.training.models.builtin_catalog import get_builtin_spec, supported_builtin_names
from usfds_core.services.training.models.script_trainer import ScriptPluginTrainer


class ModelTrainerFactory:
    """Factory to instantiate the appropriate BaseTrainer based on Model configuration."""

    @staticmethod
    def create_trainer(
        execution_type: Union[ExecutionType, str] = ExecutionType.BUILTIN,
        model_name: str = "random_forest",
        entrypoint_uri: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
    ) -> BaseTrainer:
        """Create a BaseTrainer instance according to execution type and model specification."""
        exec_type_str = str(execution_type).upper()

        if exec_type_str == ExecutionType.BUILTIN.value:
            spec = get_builtin_spec(model_name)
            if spec is None:
                raise ValueError(
                    f"Unsupported builtin model: '{model_name}'. Supported algorithms: {list(supported_builtin_names())}."
                )
            return spec.load_trainer_class()()

        elif exec_type_str == ExecutionType.SCRIPT.value:
            if not entrypoint_uri:
                raise ValueError("entrypoint_uri must be provided when execution_type is SCRIPT.")
            if timeout_seconds is not None:
                return ScriptPluginTrainer(
                    entrypoint_uri=entrypoint_uri,
                    timeout_seconds=timeout_seconds,
                )
            return ScriptPluginTrainer(entrypoint_uri=entrypoint_uri)

        elif exec_type_str == ExecutionType.DOCKER_IMAGE.value:
            raise NotImplementedError(
                "DOCKER_IMAGE execution type is planned for Cloud/Kubernetes orchestration."
            )

        else:
            raise ValueError(f"Unsupported execution type: '{execution_type}'.")
