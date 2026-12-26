import io
import unittest
from uuid import uuid4
import pandas as pd

from usfds_core.domain.entities.dataset import DatasetArtifact
from usfds_core.domain.entities.enums import PipelineStage, ValidationStatus
from usfds_core.domain.schemas.preprocessing_config import (
    CleansingConfig,
    FeatureEngineeringConfig,
    MissingValueStrategy,
    PreprocessingConfig,
    SplitConfig,
    SystemColumn,
)
from usfds_core.services.preprocessing.feature_engineering.velocity_engineer import VelocityFeatureEngineer
from usfds_core.services.preprocessing.feature_engineering_service import FeatureEngineeringExecutionService
from usfds_core.storage.base_storage import IFileStorage


class InMemoryStorage(IFileStorage):
    def __init__(self):
        self.files = {}

    def save_bytes(self, file_path: str, data: bytes) -> str:
        self.files[file_path] = data
        return file_path

    def read_bytes(self, file_path: str) -> bytes:
        if file_path not in self.files:
            raise FileNotFoundError(f"File {file_path} not found")
        return self.files[file_path]

    def exists(self, file_path: str) -> bool:
        return file_path in self.files


class TestFeatureEngineeringExecutionService(unittest.TestCase):
    def setUp(self):
        self.storage = InMemoryStorage()
        self.service = FeatureEngineeringExecutionService(self.storage)
        self.parent_artifact = DatasetArtifact(
            dataset_id=uuid4(),
            storage_path="datasets/mapped",
            output_paths={"mapped": "datasets/mapped/mapped_dataset.parquet"},
            pipeline_stage=PipelineStage.MAPPED,
        )

        # Mapped dataset with system canonical columns
        self.mapped_df = pd.DataFrame({
            SystemColumn.EVENT_ID.value: [f"tx_{i}" for i in range(10)],
            SystemColumn.TIMESTAMP.value: [
                "2024-01-01 10:00:00",
                "2024-01-01 10:30:00",
                "2024-01-01 11:00:00",
                "2024-01-01 11:30:00",
                "2024-01-01 12:00:00",
                "2024-01-01 12:30:00",
                "2024-01-01 13:00:00",
                "2024-01-01 13:30:00",
                "2024-01-01 14:00:00",
                "2024-01-01 14:30:00",
            ],
            SystemColumn.AMOUNT.value: [100.0, 150.0, 200.0, 50.0, 300.0, 80.0, 120.0, 400.0, 250.0, 500.0],
            SystemColumn.USER_ID.value: ["u1", "u1", "u2", "u1", "u2", "u3", "u1", "u2", "u1", "u2"],
            "v1": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
            SystemColumn.LABEL.value: [0, 0, 0, 0, 1, 0, 0, 1, 0, 1],
        })

        pq_buffer = io.BytesIO()
        self.mapped_df.to_parquet(pq_buffer, index=False)
        self.storage.save_bytes(self.parent_artifact.output_paths["mapped"], pq_buffer.getvalue())

    def test_execute_feature_engineering_config(self):
        fe_config = FeatureEngineeringConfig(
            split=SplitConfig(
                time_column=SystemColumn.TIMESTAMP.value,
                target_column=SystemColumn.LABEL.value,
                test_size=0.2,
            ),
            cleansing=CleansingConfig(drop_duplicates=True),
            time_col=SystemColumn.TIMESTAMP.value,
            amount_col=SystemColumn.AMOUNT.value,
            user_id_col=SystemColumn.USER_ID.value,
            enable_amount_ratios=True,
            enable_hour_of_day=True,
            enable_velocity_features=True,
            velocity_windows=[1, 24],
        )

        result = self.service.execute(
            parent_artifact=self.parent_artifact,
            config=fe_config,
            user_name="ml_engineer",
        )

        self.assertIsInstance(result, DatasetArtifact)
        self.assertEqual(result.pipeline_stage, PipelineStage.FEATURE_ENGINEERED)
        self.assertEqual(result.parent_artifact_id, self.parent_artifact.artifact_id)
        self.assertEqual(result.dataset_id, self.parent_artifact.dataset_id)
        self.assertEqual(result.validation_status, ValidationStatus.PASSED)
        self.assertEqual(result.created_by, "ml_engineer")

        # Storage paths
        self.assertEqual(
            result.storage_path,
            f"datasets/{self.parent_artifact.dataset_id}/artifacts/{result.artifact_id}",
        )
        self.assertIn("train", result.output_paths)
        self.assertIn("test", result.output_paths)
        self.assertIn("fitted_engineers", result.output_paths)
        self.assertIn("train_enriched.parquet", result.output_paths["train"])
        self.assertIn("test_enriched.parquet", result.output_paths["test"])
        self.assertIn("fitted_feature_engineers.joblib", result.output_paths["fitted_engineers"])
        self.assertTrue(self.storage.exists(result.output_paths["train"]))
        self.assertTrue(self.storage.exists(result.output_paths["test"]))
        self.assertTrue(self.storage.exists(result.output_paths["fitted_engineers"]))

        # Check train parquet content
        train_pq_bytes = self.storage.read_bytes(result.output_paths["train"])
        train_df = pd.read_parquet(io.BytesIO(train_pq_bytes))

        # Check test parquet content
        test_pq_bytes = self.storage.read_bytes(result.output_paths["test"])
        test_df = pd.read_parquet(io.BytesIO(test_pq_bytes))

        # Verify row counts (10 rows, test_size=0.2 -> 8 train, 2 test)
        self.assertEqual(len(train_df), 8)
        self.assertEqual(len(test_df), 2)
        self.assertEqual(result.row_count, 8)

        # Check canonical business columns are preserved intact
        for col in [SystemColumn.EVENT_ID.value, SystemColumn.TIMESTAMP.value, SystemColumn.AMOUNT.value, SystemColumn.USER_ID.value, SystemColumn.LABEL.value]:
            self.assertIn(col, train_df.columns)
            self.assertIn(col, test_df.columns)

        # Check engineered features
        expected_fe_cols = ["hour_of_day", "amount_to_mean_ratio", "tx_freq_last_1h", "tx_sum_last_1h", "tx_freq_last_24h", "tx_sum_last_24h"]
        for col in expected_fe_cols:
            self.assertIn(col, train_df.columns)
            self.assertIn(col, test_df.columns)

    def test_execute_with_preprocessing_config_sync(self):
        prep_config = PreprocessingConfig(
            cleansing=CleansingConfig(missing_value_strategy=MissingValueStrategy.MEDIAN),
            split=SplitConfig(time_column="timestamp", test_size=0.3),
        )

        result = self.service.execute(
            parent_artifact=self.parent_artifact,
            config=prep_config.feature_engineering,
        )

        self.assertEqual(result.pipeline_stage, PipelineStage.FEATURE_ENGINEERED)
        self.assertEqual(result.validation_status, ValidationStatus.PASSED)
        self.assertEqual(result.row_count, 7)
        self.assertEqual(result.validation_report["test_rows"], 3)

    def test_execute_with_invalid_config_type_raises_type_error(self):
        prep_config = PreprocessingConfig()
        with self.assertRaises(TypeError) as ctx:
            self.service.execute(
                parent_artifact=self.parent_artifact,
                config=prep_config,  # type: ignore
            )
        self.assertIn("expects FeatureEngineeringConfig", str(ctx.exception))

    def test_empty_dataset_handling(self):
        empty_artifact = DatasetArtifact(
            dataset_id=uuid4(),
            storage_path="datasets/empty",
            output_paths={"mapped": "datasets/empty/mapped.parquet"},
            pipeline_stage=PipelineStage.MAPPED,
        )
        empty_df = pd.DataFrame()
        buf = io.BytesIO()
        empty_df.to_parquet(buf, index=False)
        self.storage.save_bytes(empty_artifact.output_paths["mapped"], buf.getvalue())

        fe_config = FeatureEngineeringConfig()
        result = self.service.execute(empty_artifact, fe_config)

        self.assertEqual(result.validation_status, ValidationStatus.FAILED)
        self.assertIn("empty", result.validation_report["error"])

    def test_invalid_parent_stage_raises_error(self):
        invalid_artifact = DatasetArtifact(
            dataset_id=uuid4(),
            storage_path="datasets/raw",
            output_paths={"raw": "datasets/raw/data.csv"},
            pipeline_stage=PipelineStage.RAW,
        )
        fe_config = FeatureEngineeringConfig()
        with self.assertRaises(ValueError) as ctx:
            self.service.execute(invalid_artifact, fe_config)
        self.assertIn("expects parent artifact at stage MAPPED", str(ctx.exception))

    def test_failed_parent_status_raises_error(self):
        failed_artifact = DatasetArtifact(
            dataset_id=uuid4(),
            storage_path="datasets/mapped",
            output_paths={"mapped": "datasets/mapped/mapped_dataset.parquet"},
            pipeline_stage=PipelineStage.MAPPED,
            validation_status=ValidationStatus.FAILED,
        )
        fe_config = FeatureEngineeringConfig()
        with self.assertRaises(ValueError) as ctx:
            self.service.execute(failed_artifact, fe_config)
        self.assertIn("validation status FAILED", str(ctx.exception))

    def test_missing_mapped_file_in_storage_raises_error(self):
        missing_file_artifact = DatasetArtifact(
            dataset_id=uuid4(),
            storage_path="datasets/mapped",
            output_paths={"mapped": "datasets/mapped/non_existent.parquet"},
            pipeline_stage=PipelineStage.MAPPED,
            validation_status=ValidationStatus.PASSED,
        )
        fe_config = FeatureEngineeringConfig()
        with self.assertRaises(ValueError) as ctx:
            self.service.execute(missing_file_artifact, fe_config)
        self.assertIn("Mapped dataset file not found", str(ctx.exception))


class TestVelocityFeatureEngineer(unittest.TestCase):
    def test_time_window_rolling_with_history(self):
        train_df = pd.DataFrame({
            "user_id": ["u1", "u1", "u2"],
            "timestamp": ["2024-01-01 10:00:00", "2024-01-01 10:30:00", "2024-01-01 10:15:00"],
            "amount": [100.0, 200.0, 50.0],
        })
        test_df = pd.DataFrame({
            "user_id": ["u1", "u2"],
            "timestamp": ["2024-01-01 10:45:00", "2024-01-01 12:00:00"],
            "amount": [300.0, 75.0],
        })

        engineer = VelocityFeatureEngineer(
            user_id_col="user_id",
            time_col="timestamp",
            amount_col="amount",
            windows=[1],
        )
        engineer.fit(train_df)

        # Transform train
        train_fe = engineer.transform(train_df)
        self.assertEqual(list(train_fe["tx_freq_last_1h"]), [1.0, 2.0, 1.0])
        self.assertEqual(list(train_fe["tx_sum_last_1h"]), [100.0, 300.0, 50.0])

        # Transform test with train history (10:45 for u1 is within 1h of 10:00 and 10:30)
        test_fe = engineer.transform(test_df)
        self.assertEqual(test_fe.loc[0, "tx_freq_last_1h"], 3.0)
        self.assertEqual(test_fe.loc[0, "tx_sum_last_1h"], 600.0)  # 100 + 200 + 300
        # 12:00 for u2 is > 1h after 10:15
        self.assertEqual(test_fe.loc[1, "tx_freq_last_1h"], 1.0)
        self.assertEqual(test_fe.loc[1, "tx_sum_last_1h"], 75.0)

    def test_numeric_seconds_and_column_aliases(self):
        df = pd.DataFrame({
            "CustomerId": ["c1", "c1", "c1"],
            "Time": [0, 1800, 7200],  # 0s, 30m, 2h
            "Amount": [10.0, 20.0, 30.0],
        })

        engineer = VelocityFeatureEngineer(
            user_id_col="user_id",  # should resolve to CustomerId
            time_col="timestamp",   # should resolve to Time
            amount_col="amount",    # should resolve to Amount
            windows=[1],
        )
        out = engineer.fit_transform(df)
        self.assertIn("tx_freq_last_1h", out.columns)
        self.assertIn("tx_sum_last_1h", out.columns)
        self.assertEqual(list(out["tx_freq_last_1h"]), [1.0, 2.0, 1.0])
        self.assertEqual(list(out["tx_sum_last_1h"]), [10.0, 30.0, 30.0])


def test_execute_fe_uses_explicit_or_latest_mapped_artifact():
    """ISS-063: DataManagementService.execute_feature_engineering picks latest MAPPED by default, respects explicit mapped_artifact_id, and rejects foreign/non-MAPPED IDs."""
    from datetime import datetime, timedelta, timezone
    import pytest
    from usfds_core.domain.entities.dataset import Dataset
    from usfds_core.repositories.in_memory_repos import (
        InMemoryDatasetArtifactRepository,
        InMemoryDatasetRepository,
    )
    from usfds_core.services.data_management.service import DataManagementService

    storage = InMemoryStorage()
    dataset_repo = InMemoryDatasetRepository()
    artifact_repo = InMemoryDatasetArtifactRepository()

    uid = uuid4()
    pid = uuid4()
    ds1 = Dataset(dataset_id=uuid4(), user_id=uid, project_id=pid, dataset_name="ds_primary", display_name="DS 1")
    ds2 = Dataset(dataset_id=uuid4(), user_id=uid, project_id=pid, dataset_name="ds_foreign", display_name="DS 2")
    dataset_repo.save(ds1)
    dataset_repo.save(ds2)

    base_ts = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)

    def _make_df(extra_col: str) -> bytes:
        df = pd.DataFrame({
            SystemColumn.EVENT_ID.value: [f"tx_{i}" for i in range(10)],
            SystemColumn.TIMESTAMP.value: pd.date_range("2026-01-01", periods=10, freq="h"),
            SystemColumn.AMOUNT.value: [float(100 + i * 10) for i in range(10)],
            SystemColumn.USER_ID.value: [f"u_{i % 3}" for i in range(10)],
            extra_col: [f"val_{i}" for i in range(10)],
            SystemColumn.LABEL.value: [i % 2 for i in range(10)],
        })
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        return buf.getvalue()

    old_mapped_path = f"datasets/{ds1.dataset_id}/mapped_old.parquet"
    new_mapped_path = f"datasets/{ds1.dataset_id}/mapped_new.parquet"
    foreign_mapped_path = f"datasets/{ds2.dataset_id}/mapped_foreign.parquet"
    storage.save_bytes(old_mapped_path, _make_df("legacy_col"))
    storage.save_bytes(new_mapped_path, _make_df("fresh_col"))
    storage.save_bytes(foreign_mapped_path, _make_df("foreign_col"))

    raw_art = DatasetArtifact(
        dataset_id=ds1.dataset_id,
        storage_path=f"datasets/{ds1.dataset_id}/raw.csv",
        pipeline_stage=PipelineStage.RAW,
        created_at=base_ts,
    )
    old_mapped = DatasetArtifact(
        dataset_id=ds1.dataset_id,
        parent_artifact_id=raw_art.artifact_id,
        storage_path=f"datasets/{ds1.dataset_id}/m_old",
        output_paths={"mapped": old_mapped_path},
        pipeline_stage=PipelineStage.MAPPED,
        created_at=base_ts + timedelta(minutes=1),
    )
    new_mapped = DatasetArtifact(
        dataset_id=ds1.dataset_id,
        parent_artifact_id=raw_art.artifact_id,
        storage_path=f"datasets/{ds1.dataset_id}/m_new",
        output_paths={"mapped": new_mapped_path},
        pipeline_stage=PipelineStage.MAPPED,
        created_at=base_ts + timedelta(minutes=10),
    )
    foreign_mapped = DatasetArtifact(
        dataset_id=ds2.dataset_id,
        storage_path=f"datasets/{ds2.dataset_id}/m_foreign",
        output_paths={"mapped": foreign_mapped_path},
        pipeline_stage=PipelineStage.MAPPED,
        created_at=base_ts + timedelta(minutes=20),
    )
    for art in (raw_art, old_mapped, new_mapped, foreign_mapped):
        artifact_repo.save(art)

    dm_service = DataManagementService(
        dataset_repo=dataset_repo,
        artifact_repo=artifact_repo,
        file_storage=storage,
    )

    # 1. No mapped_artifact_id -> selects LATEST MAPPED artifact (new_mapped)
    fe_default = dm_service.execute_feature_engineering(ds1.dataset_id, FeatureEngineeringConfig())
    assert fe_default.parent_artifact_id == new_mapped.artifact_id
    train_default = pd.read_parquet(io.BytesIO(storage.read_bytes(fe_default.output_paths["train"])))
    assert "fresh_col" in train_default.columns
    assert "legacy_col" not in train_default.columns

    # 2. Explicit mapped_artifact_id pointing to old_mapped -> uses old_mapped
    cfg_explicit = FeatureEngineeringConfig(mapped_artifact_id=str(old_mapped.artifact_id))
    assert cfg_explicit.mapped_artifact_id == str(old_mapped.artifact_id)
    fe_explicit = dm_service.execute_feature_engineering(ds1.dataset_id, cfg_explicit)
    assert fe_explicit.parent_artifact_id == old_mapped.artifact_id
    train_explicit = pd.read_parquet(io.BytesIO(storage.read_bytes(fe_explicit.output_paths["train"])))
    assert "legacy_col" in train_explicit.columns

    # 3. parent_artifact_id alias also works
    cfg_alias = FeatureEngineeringConfig(parent_artifact_id=str(old_mapped.artifact_id))
    assert cfg_alias.mapped_artifact_id == str(old_mapped.artifact_id)
    fe_alias = dm_service.execute_feature_engineering(ds1.dataset_id, cfg_alias)
    assert fe_alias.parent_artifact_id == old_mapped.artifact_id

    # 4. Foreign dataset's mapped_artifact_id -> raises ValueError
    with pytest.raises(ValueError):
        dm_service.execute_feature_engineering(
            ds1.dataset_id,
            FeatureEngineeringConfig(mapped_artifact_id=str(foreign_mapped.artifact_id)),
        )

    # 5. Non-MAPPED stage artifact (RAW) -> raises ValueError
    with pytest.raises(ValueError):
        dm_service.execute_feature_engineering(
            ds1.dataset_id,
            FeatureEngineeringConfig(mapped_artifact_id=str(raw_art.artifact_id)),
        )


def test_feature_compiler_transform_no_dataframe_fragmentation_warning():
    """ISS-087: CompiledFeaturePipeline.transform() batches missing tail columns and level outputs with 0 PerformanceWarning."""
    import warnings
    import numpy as np
    from usfds_core.domain.entities.enums import FeatureComputeKind, FeatureMegafamily, LogicalDataType
    from usfds_core.domain.entities.feature import Feature
    from usfds_core.services.features.compiler import CompiledFeaturePipeline

    base_cols = {
        "event_id": [f"E{i}" for i in range(6)],
        "user_id": ["U1", "U1", "U2", "U2", "U1", "U2"],
        "timestamp": pd.date_range("2026-10-01", periods=6, freq="h"),
        "amount": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
        "is_fraud": [0, 1, 0, 0, 1, 0],
    }
    wide_extra = {f"v_{i}": np.linspace(0.0, 1.0, 6) for i in range(400)}
    train_df = pd.DataFrame({**base_cols, **wide_extra})
    test_df = train_df.copy()
    test_df["timestamp"] = pd.date_range("2026-10-02", periods=6, freq="h")

    feats = [
        Feature(
            feature_key="hour_of_day",
            display_name="Hour",
            megafamily=FeatureMegafamily.ORDERS,
            compute_kind=FeatureComputeKind.EXPRESSION,
            output_type=LogicalDataType.NUMERIC,
            config_json={"expr": "extract_hour(timestamp)"},
            required_inputs=["timestamp"],
        ),
        Feature(
            feature_key="tx_cnt_1d",
            display_name="Tx count 1d",
            megafamily=FeatureMegafamily.ORDERS,
            compute_kind=FeatureComputeKind.VELOCITY,
            output_type=LogicalDataType.NUMERIC,
            config_json={"entity_key": "user_id", "agg_fn": "COUNT", "window": "24h"},
            required_inputs=["user_id", "timestamp"],
        ),
    ]
    pipeline = CompiledFeaturePipeline(feats, time_col="timestamp")
    pipeline.fit_transform(train_df)
    # train_history_tail only keeps velocity key columns, so all 400 wide columns are missing
    assert pipeline.train_history_tail is not None
    assert "v_0" not in pipeline.train_history_tail.columns

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", pd.errors.PerformanceWarning)
        out = pipeline.transform(test_df)

    perf_warnings = [w for w in caught if issubclass(w.category, pd.errors.PerformanceWarning)]
    assert perf_warnings == [], f"Unexpected PerformanceWarning(s): {[str(w.message) for w in perf_warnings]}"
    assert len(out) == len(test_df)
    assert "hour_of_day" in out.columns and "tx_cnt_1d" in out.columns
    assert np.allclose(out["hour_of_day"].to_numpy(), np.arange(6, dtype=float))


if __name__ == "__main__":
    unittest.main()
