import unittest

from usfds_core.services.training.evaluators.metric_evaluator import MetricEvaluator


class TestMetricEvaluator(unittest.TestCase):
    def test_perfect_predictions(self):
        y_true = [0, 0, 1, 1]
        y_pred = [0, 0, 1, 1]
        y_prob = [0.1, 0.2, 0.8, 0.9]

        metrics = MetricEvaluator.evaluate(y_true, y_pred, y_prob)

        self.assertEqual(metrics["accuracy"], 1.0)
        self.assertEqual(metrics["precision"], 1.0)
        self.assertEqual(metrics["recall"], 1.0)
        self.assertEqual(metrics["f1_score"], 1.0)
        self.assertEqual(metrics["f2_score"], 1.0)
        self.assertEqual(metrics["roc_auc"], 1.0)
        self.assertEqual(metrics["pr_auc"], 1.0)
        self.assertEqual(metrics["confusion_matrix"], {"tn": 2, "fp": 0, "fn": 0, "tp": 2})

    def test_imbalanced_f2_weighting(self):
        # Case where recall is high (1.0) but precision is moderate (0.5)
        # TP = 2, FP = 2, FN = 0, TN = 6
        y_true = [0, 0, 0, 0, 0, 0, 1, 1]
        y_pred = [0, 0, 0, 0, 1, 1, 1, 1]  # 2 false positives, 0 false negatives
        y_prob = [0.1, 0.1, 0.2, 0.2, 0.6, 0.7, 0.8, 0.9]

        metrics = MetricEvaluator.evaluate(y_true, y_pred, y_prob)
        self.assertEqual(metrics["recall"], 1.0)
        self.assertEqual(metrics["precision"], 0.5)
        # F2-score should be higher than F1-score because recall = 1.0
        self.assertGreater(metrics["f2_score"], metrics["f1_score"])
        self.assertEqual(metrics["confusion_matrix"]["tp"], 2)
        self.assertEqual(metrics["confusion_matrix"]["fp"], 2)
        self.assertEqual(metrics["confusion_matrix"]["fn"], 0)
        self.assertEqual(metrics["confusion_matrix"]["tn"], 4)

    def test_without_probabilities(self):
        y_true = [0, 1, 0, 1]
        y_pred = [0, 1, 1, 0]

        metrics = MetricEvaluator.evaluate(y_true, y_pred)
        self.assertNotIn("roc_auc", metrics)
        self.assertNotIn("pr_auc", metrics)
        self.assertIn("f1_score", metrics)
        self.assertIn("confusion_matrix", metrics)

    def test_single_class_edge_case(self):
        # All negatives
        y_true = [0, 0, 0, 0]
        y_pred = [0, 0, 0, 0]
        y_prob = [0.1, 0.2, 0.1, 0.3]

        metrics = MetricEvaluator.evaluate(y_true, y_pred, y_prob)
        self.assertEqual(metrics["accuracy"], 1.0)
        self.assertIsNone(metrics["roc_auc"])
        self.assertIsNone(metrics["pr_auc"])

    def test_visual_metrics_and_curves(self):
        y_true = [0, 0, 0, 0, 1, 1, 1, 1]
        y_pred = [0, 0, 0, 1, 0, 1, 1, 1]
        y_prob = [0.1, 0.15, 0.3, 0.6, 0.45, 0.75, 0.85, 0.9]

        metrics = MetricEvaluator.evaluate(y_true, y_pred, y_prob)

        # Verify threshold tuning grid
        self.assertIn("threshold_tuning_grid", metrics)
        grid = metrics["threshold_tuning_grid"]
        self.assertEqual(len(grid), 100)
        first_step = grid[0]
        self.assertIn("threshold", first_step)
        self.assertIn("precision", first_step)
        self.assertIn("recall", first_step)
        self.assertIn("f1_score", first_step)
        self.assertIn("tp", first_step)
        self.assertIn("fp", first_step)
        self.assertIn("fn", first_step)
        self.assertIn("tn", first_step)

        # Verify recommended thresholds
        self.assertIn("recommended_thresholds", metrics)
        recs = metrics["recommended_thresholds"]
        self.assertIn("best_f1", recs)
        self.assertIn("best_f2", recs)
        self.assertIn("best_mcc", recs)
        self.assertNotIn("youden_j", recs)
        self.assertNotIn("high_recall_90", recs)
        self.assertNotIn("high_recall_95", recs)

        # Verify ROC curve
        self.assertIn("roc_curve", metrics)
        roc = metrics["roc_curve"]
        self.assertIn("fpr", roc)
        self.assertIn("tpr", roc)
        self.assertIn("thresholds", roc)
        self.assertEqual(len(roc["fpr"]), len(roc["tpr"]))
        for t in roc["thresholds"]:
            self.assertGreaterEqual(t, 0.0)
            self.assertLessEqual(t, 1.0)

        import json
        # Must serialize cleanly under strict RFC 8259 JSON (no Infinity/NaN for PostgreSQL JSON)
        json.dumps(metrics, allow_nan=False)

        # Verify PR curve
        self.assertIn("pr_curve", metrics)
        pr = metrics["pr_curve"]
        self.assertIn("precision", pr)
        self.assertIn("recall", pr)

        # Dropped legacy metrics must be absent (TASK-105)
        for dropped in ("score_distribution", "log_loss", "loss", "ks_statistic", "inference_latency_ms"):
            self.assertNotIn(dropped, metrics)

    def test_evaluate_at_threshold(self):
        y_true = [0, 0, 1, 1]
        y_prob = [0.2, 0.4, 0.6, 0.8]

        # At threshold 0.5: predictions are [0, 0, 1, 1] -> perfect
        res_05 = MetricEvaluator.evaluate_at_threshold(y_true, y_prob, threshold=0.5)
        self.assertEqual(res_05["precision"], 1.0)
        self.assertEqual(res_05["recall"], 1.0)
        self.assertEqual(res_05["confusion_matrix"]["tp"], 2)

        # At threshold 0.7: predictions are [0, 0, 0, 1] -> recall drops to 0.5
        res_07 = MetricEvaluator.evaluate_at_threshold(y_true, y_prob, threshold=0.7)
        self.assertEqual(res_07["recall"], 0.5)
        self.assertEqual(res_07["confusion_matrix"]["tp"], 1)
        self.assertEqual(res_07["confusion_matrix"]["fn"], 1)

        # At threshold 0.3: predictions are [0, 1, 1, 1] -> false positive increases, precision drops
        res_03 = MetricEvaluator.evaluate_at_threshold(y_true, y_prob, threshold=0.3)
        self.assertEqual(res_03["recall"], 1.0)
        self.assertAlmostEqual(res_03["precision"], 2 / 3, places=3)
        self.assertEqual(res_03["confusion_matrix"]["fp"], 1)

    def test_mcc_precision_at_k_daily_min_k_and_partial_auc_pr(self):
        import json

        # Day 1 has 4 transactions (n_day < k=50), Day 2 has 4 transactions
        y_true = [1, 1, 0, 0, 1, 0, 0, 0]
        y_prob = [0.95, 0.85, 0.40, 0.10, 0.90, 0.60, 0.30, 0.05]
        y_pred = [1 if p >= 0.5 else 0 for p in y_prob]
        timestamps = [
            "2026-10-01 01:00:00",
            "2026-10-01 02:00:00",
            "2026-10-01 03:00:00",
            "2026-10-01 04:00:00",
            "2026-10-02 01:00:00",
            "2026-10-02 02:00:00",
            "2026-10-02 03:00:00",
            "2026-10-02 04:00:00",
        ]

        metrics = MetricEvaluator.evaluate(
            y_true, y_pred, y_prob, timestamps=timestamps
        )
        json.dumps(metrics, allow_nan=False)

        # MCC present and bounded in [-1, 1]; best_mcc >= mcc
        self.assertIn("mcc", metrics)
        self.assertGreater(metrics["mcc"], 0.5)
        self.assertGreaterEqual(metrics["best_mcc"], metrics["mcc"])

        # Daily P@100 with n_day=4 uses min(100, 4)=4 denominator: Day1=2/4=0.5, Day2=1/4=0.25 -> avg=0.375
        p_at_k = metrics["precision_at_k"]
        self.assertEqual(set(p_at_k.keys()), {"50", "100", "200", "500"})
        self.assertAlmostEqual(p_at_k["100"]["overall"], 3 / 8, places=4)
        self.assertAlmostEqual(p_at_k["100"]["daily_avg"], 0.375, places=4)
        self.assertEqual(p_at_k["100"]["days_evaluated"], 2)
        self.assertAlmostEqual(metrics["precision_at_100"], 0.375, places=4)

        # Partial AUC-PR up to 0.2 recall (top prediction is true fraud -> precision=1.0 over [0, 0.2])
        self.assertAlmostEqual(metrics["precision_at_0_2_recall"], 1.0, places=4)

    def test_card_level_metrics_and_missing_card_graceful_null(self):
        import json

        # Card C1 has 1 fraud + 1 legit tx (card label = 1, max score = 0.9)
        # Card C2 has 2 legit tx (card label = 0, max score = 0.3)
        # Card C3 has 1 fraud tx (card label = 1, max score = 0.8)
        # Card C4 has 1 legit tx (card label = 0, max score = 0.2)
        y_true = [1, 0, 0, 0, 1, 0]
        y_prob = [0.9, 0.2, 0.3, 0.1, 0.8, 0.2]
        y_pred = [1 if p >= 0.5 else 0 for p in y_prob]
        card_ids = ["C1", "C1", "C2", "C2", "C3", "C4"]
        timestamps = [
            "2026-10-01 08:00:00",
            "2026-10-01 09:00:00",
            "2026-10-01 10:00:00",
            "2026-10-01 11:00:00",
            "2026-10-02 08:00:00",
            "2026-10-02 09:00:00",
        ]

        m_card = MetricEvaluator.evaluate(
            y_true, y_pred, y_prob, card_ids=card_ids, timestamps=timestamps, card_column="card_id"
        )
        json.dumps(m_card, allow_nan=False)
        self.assertAlmostEqual(m_card["auc_pr_card"], 1.0, places=4)
        self.assertIsNotNone(m_card["pr_curve_card"])
        self.assertEqual(m_card["card_metrics_meta"]["available"], True)
        self.assertEqual(m_card["card_metrics_meta"]["card_column"], "card_id")
        self.assertEqual(m_card["card_metrics_meta"]["unique_cards"], 4)
        self.assertEqual(m_card["card_metrics_meta"]["fraud_cards"], 2)
        self.assertAlmostEqual(m_card["card_precision_at_k"]["100"]["overall"], 0.5, places=4)
        self.assertAlmostEqual(m_card["cp_at_100"], 0.5, places=4)

        m_none = MetricEvaluator.evaluate(y_true, y_pred, y_prob)
        json.dumps(m_none, allow_nan=False)
        self.assertIsNone(m_none["auc_pr_card"])
        self.assertIsNone(m_none["pr_curve_card"])
        self.assertIsNone(m_none["card_precision_at_k"])
        self.assertIsNone(m_none["cp_at_100"])
        self.assertFalse(m_none["card_metrics_meta"]["available"])
        self.assertIsNone(m_none["card_metrics_meta"]["card_column"])

    def test_builtin_and_plugin_extract_card_fallback_and_timestamps(self):
        from pathlib import Path
        import tempfile
        import pandas as pd
        from usfds_core.services.training.models.builtin_trainer import RandomForestTrainer
        from usfds_core.services.training.models.script_trainer import ScriptPluginTrainer
        from usfds_core.services.training.workspace import TrainingRunWorkspace

        with tempfile.TemporaryDirectory() as tmp:
            ws = TrainingRunWorkspace(run_id="task105_rf", base_dir=Path(tmp))
            ws.initialize()
            df = pd.DataFrame(
                {
                    "event_id": [f"E{i}" for i in range(20)],
                    "timestamp": [f"2026-10-0{(i % 2) + 1} 10:00:00" for i in range(20)],
                    "user_id": [f"U{i % 6}" for i in range(20)],
                    "amount": [10.0 + (i % 4) * 100.0 for i in range(20)],
                    "is_fraud": [1 if i % 4 == 3 else 0 for i in range(20)],
                }
            )
            df.to_parquet(ws.train_data_path, index=False)
            df.to_parquet(ws.test_data_path, index=False)

            rf_metrics = RandomForestTrainer().train(
                workspace=ws,
                target_column="is_fraud",
                hyperparameters={"n_estimators": 4, "max_depth": 2},
            )
            self.assertIn("mcc", rf_metrics)
            self.assertIn("precision_at_100", rf_metrics)
            self.assertEqual(rf_metrics["card_metrics_meta"]["card_column"], "user_id")
            self.assertIsNotNone(rf_metrics["cp_at_100"])
            self.assertEqual(rf_metrics["precision_at_k"]["100"]["days_evaluated"], 2)

            # ScriptPluginTrainer with customer_id fallback
            ws_p = TrainingRunWorkspace(run_id="task105_plugin", base_dir=Path(tmp))
            ws_p.initialize()
            df_cust = df.rename(columns={"user_id": "customer_id"})
            df_cust.to_parquet(ws_p.train_data_path, index=False)
            df_cust.to_parquet(ws_p.test_data_path, index=False)
            plugin_script = Path(tmp) / "plugin_main.py"
            plugin_script.write_text(
                "from pathlib import Path\n"
                "import pandas as pd\n"
                "def run_training(train_file, test_file, artifact_dir, target_column, hyperparameters):\n"
                "    df = pd.read_parquet(test_file)\n"
                "    (Path(artifact_dir) / 'model.joblib').write_bytes(b'stub')\n"
                "    y_prob = [0.9 if y == 1 else 0.1 for y in df[target_column].tolist()]\n"
                "    return {'y_true': df[target_column].tolist(), 'y_prob': y_prob}\n",
                encoding="utf-8",
            )
            p_metrics = ScriptPluginTrainer(entrypoint_uri=str(plugin_script)).train(
                workspace=ws_p,
                target_column="is_fraud",
                hyperparameters={},
            )
            self.assertIn("mcc", p_metrics)
            self.assertNotIn("loss", p_metrics)
            self.assertEqual(p_metrics["card_metrics_meta"]["card_column"], "customer_id")
            self.assertIsNotNone(p_metrics["cp_at_100"])

    def test_runner_template_downsamples_full_pr_curves_beyond_100_points(self):
        import numpy as np
        from usfds_core.services.training.plugins.runner_template import RUNNER_SCRIPT_TEMPLATE

        ns: dict = {}
        exec(compile(RUNNER_SCRIPT_TEMPLATE, "_usfds_runner.py", "exec"), ns)
        n = 250
        y_true = np.array([1 if i % 5 == 0 else 0 for i in range(n)], dtype=int)
        y_prob = np.linspace(0.01, 0.99, n)
        card_ids = [f"C{i}" for i in range(n)]

        metrics = ns["_compute_standard_metrics"](y_true, y_prob, card_ids=card_ids)
        for curve_key in ("pr_curve", "pr_curve_card"):
            curve = metrics[curve_key]
            self.assertIsNotNone(curve)
            self.assertEqual(len(curve["recall"]), 100)
            self.assertEqual(curve["recall"][0], 1.0)
            self.assertEqual(curve["recall"][-1], 0.0)



if __name__ == "__main__":
    unittest.main()

