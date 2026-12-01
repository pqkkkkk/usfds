import json
from pathlib import Path
import shutil
import tempfile
import unittest
import numpy as np
import pandas as pd

from usfds_core.services.training.models.builtin_trainer import RandomForestTrainer, XGBoostTrainer
from usfds_core.services.training.models.trainer_factory import ModelTrainerFactory
from usfds_core.services.training.workspace import TrainingRunWorkspace


class TestBuiltinModelTrainer(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())
        self.workspace = TrainingRunWorkspace(run_id="test_builtin", base_dir=self.temp_dir)
        self.workspace.initialize()

        # Generate synthetic classification dataset
        np.random.seed(42)
        n_samples = 100
        df = pd.DataFrame({
            "feature1": np.random.randn(n_samples),
            "feature2": np.random.randn(n_samples),
            "feature3": np.random.randn(n_samples),
            "is_fraud": np.random.choice([0, 1], size=n_samples, p=[0.8, 0.2]),
        })

        df.iloc[:80].to_parquet(self.workspace.train_data_path)
        df.iloc[80:].to_parquet(self.workspace.test_data_path)

    def tearDown(self):
        self.workspace.cleanup()

    def test_random_forest_training(self):
        trainer = RandomForestTrainer()
        metrics = trainer.train(
            workspace=self.workspace,
            target_column="is_fraud",
            hyperparameters={"n_estimators": 10, "max_depth": 3},
        )

        self.assertIn("accuracy", metrics)
        self.assertIn("f1_score", metrics)
        self.assertIn("confusion_matrix", metrics)
        self.assertIn("threshold_tuning_grid", metrics)
        self.assertIn("recommended_thresholds", metrics)

        # Verify model artifact produced
        model_file = self.workspace.model_dir / "model.joblib"
        self.assertTrue(model_file.exists())
        self.assertGreater(model_file.stat().st_size, 0)

        # Verify eval_predictions.parquet produced
        self.assertTrue(self.workspace.eval_predictions_path.exists())
        df_eval_pred = pd.read_parquet(self.workspace.eval_predictions_path)
        self.assertIn("y_true", df_eval_pred.columns)
        self.assertIn("y_prob", df_eval_pred.columns)
        self.assertEqual(len(df_eval_pred), 20)

        # Verify metrics.json
        self.assertTrue(self.workspace.metrics_path.exists())
        with open(self.workspace.metrics_path, "r") as f:
            saved_metrics = json.load(f)
        self.assertEqual(saved_metrics["accuracy"], metrics["accuracy"])
        self.assertIn("threshold_tuning_grid", saved_metrics)
        self.assertIn("roc_curve", saved_metrics)

    def test_xgboost_training(self):
        trainer = XGBoostTrainer()
        metrics = trainer.train(
            workspace=self.workspace,
            target_column="is_fraud",
            hyperparameters={"n_estimators": 10, "max_depth": 3, "learning_rate": 0.1},
        )

        self.assertIn("accuracy", metrics)
        self.assertIn("f1_score", metrics)
        self.assertIn("roc_auc", metrics)
        self.assertIn("threshold_tuning_grid", metrics)

        # Verify model artifacts
        self.assertTrue((self.workspace.model_dir / "model.joblib").exists())
        self.assertTrue(self.workspace.metrics_path.exists())
        self.assertTrue(self.workspace.eval_predictions_path.exists())


    def test_factory_creation(self):
        rf_trainer = ModelTrainerFactory.create_trainer("BUILTIN", "random_forest")
        self.assertIsInstance(rf_trainer, RandomForestTrainer)

        xgb_trainer = ModelTrainerFactory.create_trainer("BUILTIN", "xgboost")
        self.assertIsInstance(xgb_trainer, XGBoostTrainer)

        with self.assertRaises(ValueError):
            ModelTrainerFactory.create_trainer("BUILTIN", "unsupported_algo")

    def test_missing_target_column_raises_error(self):
        trainer = RandomForestTrainer()
        with self.assertRaises(ValueError):
            trainer.train(
                workspace=self.workspace,
                target_column="non_existent_label",
                hyperparameters={},
            )


if __name__ == "__main__":
    unittest.main()


def _imbalanced_xy(n_neg: int, n_pos: int):
    X = pd.DataFrame({"a": np.arange(n_neg + n_pos, dtype=float), "b": np.random.RandomState(0).randn(n_neg + n_pos)})
    y = pd.Series([0] * n_neg + [1] * n_pos)
    return X, y


def test_xgboost_auto_scale_pos_weight_uses_train_imbalance_ratio():
    X, y = _imbalanced_xy(90, 10)

    model = XGBoostTrainer()._fit_model(X, y, {"n_estimators": 5, "scale_pos_weight": "auto"})

    assert model.get_params()["scale_pos_weight"] == 9.0
    explicit = XGBoostTrainer()._fit_model(X, y, {"n_estimators": 5, "scale_pos_weight": "2.5"})
    assert explicit.get_params()["scale_pos_weight"] == 2.5


def test_random_forest_auto_class_weight_balanced_when_imbalanced():
    X, y = _imbalanced_xy(90, 10)
    X_bal, y_bal = _imbalanced_xy(50, 50)

    imbalanced = RandomForestTrainer()._fit_model(X, y, {"n_estimators": 5, "class_weight": "auto"})
    balanced = RandomForestTrainer()._fit_model(X_bal, y_bal, {"n_estimators": 5, "class_weight": "auto"})
    disabled = RandomForestTrainer()._fit_model(X, y, {"n_estimators": 5, "class_weight": "none"})

    assert imbalanced.class_weight == "balanced"
    assert balanced.class_weight is None
    assert disabled.class_weight is None
