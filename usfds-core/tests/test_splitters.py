import unittest
import pandas as pd

from usfds_core.domain.schemas.preprocessing_config import SplitConfig
from usfds_core.services.preprocessing.splitters.temporal_splitter import TemporalDataSplitter


class TestTemporalDataSplitter(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame({
            "Time": [10, 50, 20, 40, 30, 60, 70, 80, 90, 100],
            "Amount": [100, 500, 200, 400, 300, 600, 700, 800, 900, 1000],
            "Class": [0, 0, 0, 0, 1, 0, 0, 1, 0, 0],
        })

    def test_temporal_order_preservation(self):
        config = SplitConfig(time_column="Time", target_column="Class", test_size=0.3)
        splitter = TemporalDataSplitter(config)
        X_train, X_test, y_train, y_test = splitter.split_features_target(self.df)

        # Total 10 rows: 70% train = 7 rows, 30% test = 3 rows
        self.assertEqual(len(X_train), 7)
        self.assertEqual(len(X_test), 3)
        self.assertEqual(len(y_train), 7)
        self.assertEqual(len(y_test), 3)

        # Check temporal order: Train max time <= Test min time
        self.assertLessEqual(X_train["Time"].max(), X_test["Time"].min())
        self.assertEqual(list(X_train["Time"]), [10, 20, 30, 40, 50, 60, 70])
        self.assertEqual(list(X_test["Time"]), [80, 90, 100])

    def test_split_train_test(self):
        config = SplitConfig(time_column="Time", target_column="Class", test_size=0.3)
        splitter = TemporalDataSplitter(config)
        train_df, test_df = splitter.split_train_test(self.df)

        self.assertEqual(len(train_df), 7)
        self.assertEqual(len(test_df), 3)
        # Verify Class column is retained in both
        self.assertIn("Class", train_df.columns)
        self.assertIn("Class", test_df.columns)
        self.assertEqual(list(train_df["Time"]), [10, 20, 30, 40, 50, 60, 70])
        self.assertEqual(list(test_df["Time"]), [80, 90, 100])

    def test_missing_target_column_raises_error(self):
        config = SplitConfig(time_column="Time", target_column="NonExistentTarget", test_size=0.2)
        splitter = TemporalDataSplitter(config)
        with self.assertRaises(ValueError):
            splitter.split_features_target(self.df)

    def test_temporal_splitter_three_way_preserves_chronological_order(self):
        """ISS-060 / INV-009: 3-way temporal split preserves chronology, 70/15/15 sizes, and test parity."""
        timestamps = list(range(100, 0, -1))
        df = pd.DataFrame({
            "event_id": [f"e_{i}" for i in range(100)],
            "user_id": [f"u_{i % 10}" for i in range(100)],
            "timestamp": timestamps,
            "amount": [float(i * 10) for i in range(100)],
            "label": [1 if i % 10 == 0 else 0 for i in range(100)],
        })
        config = SplitConfig(time_column="timestamp", target_column="label", test_size=0.15, val_size=0.15)
        splitter = TemporalDataSplitter(config)

        train_df, val_df, test_df = splitter.split_train_val_test(df)
        _, two_way_test_df = splitter.split_train_test(df)

        self.assertEqual(len(train_df), 70)
        self.assertEqual(len(val_df), 15)
        self.assertEqual(len(test_df), 15)
        self.assertLessEqual(train_df["timestamp"].max(), val_df["timestamp"].min())
        self.assertLessEqual(val_df["timestamp"].max(), test_df["timestamp"].min())
        self.assertEqual(list(train_df.columns), list(df.columns))
        self.assertEqual(list(val_df.columns), list(df.columns))
        self.assertEqual(list(test_df.columns), list(df.columns))
        pd.testing.assert_frame_equal(test_df, two_way_test_df)

    def test_temporal_splitter_rejects_invalid_val_test_ratios(self):
        """ISS-060: split_train_val_test fails fast when ratios are negative or sum >= 1.0."""
        invalid_configs = [
            SplitConfig(time_column="Time", target_column="Class", test_size=0.6, val_size=0.5),
            SplitConfig(time_column="Time", target_column="Class", test_size=0.5, val_size=0.5),
            SplitConfig(time_column="Time", target_column="Class", test_size=0.2, val_size=-0.1),
            SplitConfig(time_column="Time", target_column="Class", test_size=-0.1, val_size=0.1),
            SplitConfig(time_column="Time", target_column="Class", test_size=float("nan"), val_size=0.1),
        ]
        for cfg in invalid_configs:
            splitter = TemporalDataSplitter(cfg)
            with self.assertRaises(ValueError):
                splitter.split_train_val_test(self.df)

        # Tied-timestamp stability parity between 2-way and 3-way splitters
        tied_df = pd.DataFrame({
            "event_id": [f"e_{i}" for i in range(20)],
            "timestamp": [100] * 10 + [200] * 10,
            "label": [i % 2 for i in range(20)],
        })
        tied_splitter = TemporalDataSplitter(
            SplitConfig(time_column="timestamp", target_column="label", test_size=0.2, val_size=0.2)
        )
        _, _, test_3way = tied_splitter.split_train_val_test(tied_df)
        _, test_2way = tied_splitter.split_train_test(tied_df)
        pd.testing.assert_frame_equal(test_3way, test_2way)


if __name__ == "__main__":
    unittest.main()

