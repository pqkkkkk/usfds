"""ISS-068: built-in model catalog is the single source for factory, registration and compute routing (P-02, P-03)."""
import subprocess
import sys

import pytest

from usfds_core.domain.entities.enums import ExecutionType
from usfds_core.domain.entities.model import Model
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.training.models.builtin_catalog import BUILTIN_MODEL_CATALOG, get_builtin_spec
from usfds_core.services.training.models.trainer_factory import ModelTrainerFactory
from usfds_core.services.training.training_service import TrainingOrchestrationService


class _NoopDispatcher:
	def dispatch(self, payload):  # pragma: no cover - never called in these tests
		raise AssertionError("dispatch must not be called")


def _service() -> TrainingOrchestrationService:
	return TrainingOrchestrationService(
		dispatcher=_NoopDispatcher(),
		training_run_repo=InMemoryTrainingRunRepository(),
		model_version_repo=InMemoryModelVersionRepository(),
		model_repo=InMemoryModelRepository(),
		dataset_artifact_repo=InMemoryDatasetArtifactRepository(),
	)


def test_catalog_is_single_source_for_factory_and_registration():
	service = _service()
	names = {spec.model_name for spec in BUILTIN_MODEL_CATALOG}
	assert {"random_forest", "xgboost", "ffnn"} <= names
	assert len(names) == len(BUILTIN_MODEL_CATALOG)

	for spec in BUILTIN_MODEL_CATALOG:
		trainer_cls = spec.load_trainer_class()
		for name in (spec.model_name, *spec.aliases):
			assert get_builtin_spec(name) is spec
			assert get_builtin_spec(f"  {name.upper()} ") is spec
			trainer = ModelTrainerFactory.create_trainer(ExecutionType.BUILTIN, name)
			assert isinstance(trainer, trainer_cls)
			model = service.register_builtin_model(model_name=name)
			assert model.execution_type == ExecutionType.BUILTIN

	assert get_builtin_spec("not_a_model") is None
	with pytest.raises(ValueError):
		ModelTrainerFactory.create_trainer(ExecutionType.BUILTIN, "not_a_model")
	with pytest.raises(ValueError):
		service.register_builtin_model(model_name="not_a_model")


def test_importing_catalog_and_factory_does_not_import_torch():
	code = (
		"import sys\n"
		"import usfds_core.services.training.models.builtin_catalog\n"
		"import usfds_core.services.training.models.trainer_factory\n"
		"import usfds_core.services.training.training_service\n"
		"print('torch' in sys.modules, 'torch_geometric' in sys.modules)\n"
	)
	out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
	assert out.stdout.strip() == "False False"


@pytest.mark.parametrize(
	"model_name, expected_profile",
	[
		("ffnn", "dl-pytorch-gpu"),
		("cnn", "dl-pytorch-gpu"),
		("lstm", "dl-pytorch-gpu"),
		("gnn_temporal", "dl-pyg-gpu"),
		("gnn_bipartite", "dl-pyg-gpu"),
		("random_forest", "tabular-sklearn"),
		("xgboost", "tabular-gbdt"),
	],
)
def test_compute_policy_routes_deep_builtins_to_dl_profiles(model_name, expected_profile):
	service = _service()
	model = Model(model_name=model_name, user_id=None, execution_type=ExecutionType.BUILTIN)
	service.model_repo.save(model)

	_, recommendation = service.recommend_compute_target(model_id=model.model_id, requested_target="local")

	assert recommendation.runtime_profile == expected_profile
