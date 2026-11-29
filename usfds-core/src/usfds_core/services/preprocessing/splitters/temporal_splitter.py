import math
from typing import Optional, Tuple
import pandas as pd

from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.services.preprocessing.splitters.base_splitter import BaseDataSplitter


class TemporalDataSplitter(BaseDataSplitter):
    """Splits dataset chronologically based on a time column to prevent future data leakage (lookahead bias)."""

    def split_train_test(self, df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """Chronologically splits the full DataFrame into train and test sets, retaining all columns.

        Characteristics:
        - Keeps all original columns intact (features, target/label, event_id, user_id, timestamp...).
        - Chronologically sorts rows by `time_column` before splitting according to `test_size`,
          strictly preventing future data leakage into the training set.
        - Primary usage: Stage FEATURE_ENGINEERED (FeatureEngineeringExecutionService) to generate
          complete tabular datasets (train_enriched.parquet, test_enriched.parquet) for Rule Engine,
          Investigation Workspace, and downstream model pipelines.

        Args:
            df: Input pandas DataFrame to split.

        Returns:
            Tuple of (train_df, test_df) with reset index.
        """
        time_col = (
            resolve_canonical_column(df, SystemColumn.TIMESTAMP, requested_col=self.config.time_column)
            if self.config.time_column
            else None
        )

        if time_col and time_col in df.columns:
            df_sorted = df.sort_values(by=time_col, kind="mergesort").reset_index(drop=True)
        else:
            df_sorted = df.reset_index(drop=True)

        if self.config.test_size <= 0:
            return df_sorted, pd.DataFrame(columns=df_sorted.columns)

        split_idx = int(len(df_sorted) * (1 - self.config.test_size))
        train_df = df_sorted.iloc[:split_idx].copy().reset_index(drop=True)
        test_df = df_sorted.iloc[split_idx:].copy().reset_index(drop=True)
        return train_df, test_df

    def split_train_val_test(
        self, df: pd.DataFrame
    ) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Chronologically splits the full DataFrame into train, validation, and test sets.

        Characteristics:
        - Keeps all original columns intact (features, target/label, identifiers, timestamp).
        - Validates `test_size >= 0`, `val_size >= 0`, and `test_size + val_size < 1.0`.
        - Uses stable chronological sort and preserves exact test-split parity with `split_train_test()`.

        Args:
            df: Input pandas DataFrame to split.

        Returns:
            Tuple of (train_df, val_df, test_df) with reset indices.

        Raises:
            ValueError: If split ratios are negative or leave no room for training data.
        """
        test_size = float(self.config.test_size)
        val_size = float(self.config.val_size) if self.config.val_size is not None else 0.0

        if (
            not math.isfinite(test_size)
            or not math.isfinite(val_size)
            or test_size < 0.0
            or val_size < 0.0
            or (test_size + val_size) >= 1.0
        ):
            raise ValueError(
                f"Invalid split ratios: test_size={test_size}, val_size={val_size}. "
                "Both must be finite, >= 0, and test_size + val_size must be < 1.0."
            )

        time_col = (
            resolve_canonical_column(df, SystemColumn.TIMESTAMP, requested_col=self.config.time_column)
            if self.config.time_column
            else None
        )

        if time_col and time_col in df.columns:
            df_sorted = df.sort_values(by=time_col, kind="mergesort").reset_index(drop=True)
        else:
            df_sorted = df.reset_index(drop=True)

        n_rows = len(df_sorted)
        val_end = n_rows if test_size <= 0.0 else int(n_rows * round(1.0 - test_size, 12))
        train_end = val_end if val_size <= 0.0 else int(n_rows * round(1.0 - test_size - val_size, 12))

        train_df = df_sorted.iloc[:train_end].copy().reset_index(drop=True)
        val_df = df_sorted.iloc[train_end:val_end].copy().reset_index(drop=True)
        test_df = df_sorted.iloc[val_end:].copy().reset_index(drop=True)
        return train_df, val_df, test_df

    def split_features_target(
        self, df: pd.DataFrame
    ) -> Tuple[pd.DataFrame, pd.DataFrame, pd.Series, pd.Series]:
        """Chronologically splits DataFrame into feature matrices and target series (X_train, X_test, y_train, y_test).

        Characteristics:
        - Separates the configured `target_column` from the feature matrix `X`, returning it as Series `y`.
        - Reuses the chronological partition logic from `split_train_test()`.
        - Primary usage: Stage PRE_PROCESSED (PreprocessingExecutionService) and model training pipelines
          following standard scikit-learn / imbalanced-learn interfaces (e.g. SMOTE resamplers, scalers).

        Args:
            df: Input pandas DataFrame to split.

        Returns:
            Tuple of (X_train, X_test, y_train, y_test).

        Raises:
            ValueError: If target_column is not found in DataFrame columns.
        """
        target_col = resolve_canonical_column(
            df,
            SystemColumn.LABEL,
            requested_col=self.config.target_column,
        )
        if not target_col or target_col not in df.columns:
            raise ValueError(
                f"Target column '{self.config.target_column}' not found in dataset columns: {list(df.columns)}"
            )

        # Reuse chronological split logic from split_train_test
        train_df, test_df = self.split_train_test(df)

        X_train = train_df.drop(columns=[target_col])
        y_train = train_df[target_col]
        X_test = test_df.drop(columns=[target_col])
        y_test = test_df[target_col]
        return X_train, X_test, y_train, y_test



