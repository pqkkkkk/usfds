import unittest
from uuid import uuid4

from usfds_core.domain.entities.enums import RuleAction, RuleStatus
from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.domain.schemas.rule_schemas import RuleExecutionContext, RuleExecutionResult
from usfds_core.services.rule_engine.executor import JsonLogicEvaluator, RuleExecutor
from usfds_core.services.rule_engine.manager import RuleManager


class TestJsonLogicEvaluator(unittest.TestCase):
    """Unit tests covering the JsonLogicEvaluator engine."""

    def test_var_extraction(self):
        data = {
            "amount": 100,
            "user": {"profile": {"age": 25, "country": "VN"}},
            "tags": ["vip", "mobile"],
        }
        self.assertEqual(JsonLogicEvaluator.evaluate({"var": "amount"}, data), 100)
        self.assertEqual(JsonLogicEvaluator.evaluate({"var": "user.profile.age"}, data), 25)
        self.assertEqual(JsonLogicEvaluator.evaluate({"var": "user.profile.country"}, data), "VN")
        self.assertIsNone(JsonLogicEvaluator.evaluate({"var": "user.non_existing"}, data))
        # Default value fallback
        self.assertEqual(JsonLogicEvaluator.evaluate({"var": ["missing", 999]}, data), 999)

    def test_comparisons(self):
        data = {"amount": 500, "code": "ABC"}
        self.assertTrue(JsonLogicEvaluator.evaluate({">": [{"var": "amount"}, 100]}, data))
        self.assertFalse(JsonLogicEvaluator.evaluate({">": [{"var": "amount"}, 1000]}, data))
        self.assertTrue(JsonLogicEvaluator.evaluate({">=": [{"var": "amount"}, 500]}, data))
        self.assertTrue(JsonLogicEvaluator.evaluate({"<": [{"var": "amount"}, 600]}, data))
        self.assertTrue(JsonLogicEvaluator.evaluate({"<=": [{"var": "amount"}, 500]}, data))
        self.assertTrue(JsonLogicEvaluator.evaluate({"==": [{"var": "code"}, "ABC"]}, data))
        self.assertTrue(JsonLogicEvaluator.evaluate({"!=": [{"var": "code"}, "XYZ"]}, data))

    def test_between_comparison(self):
        data = {"amount": 250}
        # 100 < amount < 300
        self.assertTrue(JsonLogicEvaluator.evaluate({"<": [100, {"var": "amount"}, 300]}, data))
        self.assertFalse(JsonLogicEvaluator.evaluate({"<": [300, {"var": "amount"}, 500]}, data))

    def test_logical_operators(self):
        data = {"amount": 1000, "channel": "ONLINE", "is_flagged": False}
        # AND
        rule_and = {
            "and": [
                {">": [{"var": "amount"}, 500]},
                {"==": [{"var": "channel"}, "ONLINE"]},
            ]
        }
        self.assertTrue(JsonLogicEvaluator.evaluate(rule_and, data))

        # OR
        rule_or = {
            "or": [
                {"==": [{"var": "channel"}, "POS"]},
                {">": [{"var": "amount"}, 500]},
            ]
        }
        self.assertTrue(JsonLogicEvaluator.evaluate(rule_or, data))

        # NOT (!)
        self.assertTrue(JsonLogicEvaluator.evaluate({"!": {"var": "is_flagged"}}, data))

    def test_in_operator(self):
        data = {"channel": "ONLINE", "email": "fraudster@tempmail.com"}
        self.assertTrue(JsonLogicEvaluator.evaluate({"in": [{"var": "channel"}, ["ONLINE", "MOBILE"]]}, data))
        self.assertFalse(JsonLogicEvaluator.evaluate({"in": [{"var": "channel"}, ["ATM", "POS"]]}, data))
        # Substring in string
        self.assertTrue(JsonLogicEvaluator.evaluate({"in": ["tempmail.com", {"var": "email"}]}, data))

    def test_regex_operator(self):
        data = {"bin": "411111", "email": "test@gmail.com"}
        # Visa BIN pattern
        self.assertTrue(JsonLogicEvaluator.evaluate({"regex": ["^4[0-9]{5}", {"var": "bin"}]}, data))
        self.assertFalse(JsonLogicEvaluator.evaluate({"regex": ["^5[1-5][0-9]{4}", {"var": "bin"}]}, data))


class TestRuleExecutor(unittest.TestCase):
    """Unit tests for RuleExecutor evaluate_rule and evaluate_rules."""

    def setUp(self):
        self.executor = RuleExecutor()
        self.project_id = uuid4()
        self.rule = Rule(
            project_id=self.project_id,
            rule_code="R_ONLINE_HIGH_AMOUNT",
            name="High Amount Online Transaction",
            description="Trigger review for online transactions exceeding 50M",
            status=RuleStatus.ACTIVE,
        )
        self.version = RuleVersion(
            rule_id=self.rule.rule_id,
            version_number=1,
            condition={
                "and": [
                    {">": [{"var": "mapped.amount"}, 50000000]},
                    {"in": [{"var": "mapped.channel"}, ["ONLINE", "MOBILE"]]},
                ]
            },
            action=RuleAction.REJECT,
        )

    def test_single_rule_evaluation_triggered(self):
        ctx = RuleExecutionContext(
            transaction_id="TX_1001",
            mapped_features={"amount": 75000000, "channel": "ONLINE"},
            enriched_features={},
        )
        result: RuleExecutionResult = self.executor.evaluate_rule(self.rule, self.version, ctx)

        self.assertEqual(result.rule_id, str(self.rule.rule_id))
        self.assertEqual(result.rule_version_id, str(self.version.rule_version_id))
        self.assertEqual(result.version_number, 1)
        self.assertEqual(result.rule_code, "R_ONLINE_HIGH_AMOUNT")
        self.assertTrue(result.is_triggered)
        self.assertEqual(result.action, RuleAction.REJECT)
        self.assertIn("triggered", result.trigger_reason)
        self.assertGreater(result.execution_time_ms, 0.0)

    def test_single_rule_evaluation_not_triggered(self):
        ctx = RuleExecutionContext(
            transaction_id="TX_1002",
            mapped_features={"amount": 10000000, "channel": "ONLINE"},
            enriched_features={},
        )
        result = self.executor.evaluate_rule(self.rule, self.version, ctx)

        self.assertFalse(result.is_triggered)
        self.assertEqual(result.action, RuleAction.REJECT)
        self.assertIn("not satisfied", result.trigger_reason)

    def test_multiple_rules_evaluation(self):
        rule2 = Rule(
            project_id=self.project_id,
            rule_code="R_SUSPICIOUS_VELOCITY",
            name="Suspicious 1-Hour Velocity",
            description="Trigger alert if transactions in 1 hour > 5",
            status=RuleStatus.ACTIVE,
        )
        version2 = RuleVersion(
            rule_id=rule2.rule_id,
            version_number=1,
            condition={">": [{"var": "enriched.tx_count_1h"}, 5]},
            action=RuleAction.REVIEW,
        )

        ctx = RuleExecutionContext(
            transaction_id="TX_1003",
            mapped_features={"amount": 20000000, "channel": "ONLINE"},  # Rule 1 fails (amount < 50M)
            enriched_features={"tx_count_1h": 8},                      # Rule 2 passes (8 > 5)
        )

        pairs = [(self.rule, self.version), (rule2, version2)]
        results = self.executor.evaluate_rules(pairs, ctx)

        self.assertEqual(len(results), 2)
        # Rule 1
        self.assertFalse(results[0].is_triggered)
        self.assertEqual(results[0].rule_code, "R_ONLINE_HIGH_AMOUNT")
        # Rule 2
        self.assertTrue(results[1].is_triggered)
        self.assertEqual(results[1].rule_code, "R_SUSPICIOUS_VELOCITY")
        self.assertEqual(results[1].action, RuleAction.REVIEW)

    def test_context_flat_fallback(self):
        # Test rules that use flat keys {"var": "amount"} instead of {"var": "mapped.amount"}
        flat_rule = Rule(
            project_id=self.project_id,
            rule_code="R_FLAT_KEY",
            name="Flat Key Access",
            description="Access amount directly",
        )
        flat_version = RuleVersion(
            rule_id=flat_rule.rule_id,
            version_number=1,
            condition={">": [{"var": "amount"}, 500]},
            action=RuleAction.REVIEW,
        )
        ctx = RuleExecutionContext(
            transaction_id="TX_1004",
            mapped_features={"amount": 1000},
            enriched_features={},
        )
        res = self.executor.evaluate_rule(flat_rule, flat_version, ctx)
        self.assertTrue(res.is_triggered)

    def test_backtest_dataframe_with_ground_truth(self):
        import pandas as pd

        df = pd.DataFrame(
            [
                {"event_id": "TX-1", "timestamp": "2026-10-01 01:00:00", "user_id": "U1", "amount": 5000.0, "channel": "ONLINE", "is_fraud": 1},
                {"event_id": "TX-2", "timestamp": "2026-10-01 02:00:00", "user_id": "U2", "amount": 3000.0, "channel": "ONLINE", "is_fraud": 0},
                {"event_id": "TX-3", "timestamp": "2026-10-01 03:00:00", "user_id": "U3", "amount": 500.0, "channel": "POS", "is_fraud": 1},
                {"event_id": "TX-4", "timestamp": "2026-10-01 04:00:00", "user_id": "U4", "amount": 200.0, "channel": "ONLINE", "is_fraud": 0},
            ]
        )
        condition = {
            "and": [
                {">": [{"var": "amount"}, 2000]},
                {"==": [{"var": "channel"}, "ONLINE"]},
            ]
        }
        bt = self.executor.backtest_dataframe(
            df=df,
            condition=condition,
            action=RuleAction.REJECT,
            dataset_artifact_id="art-001",
            rule_code="R-TEST-BT",
            rule_name="Test Backtest Rule",
        )
        self.assertEqual(bt.total_transactions, 4)
        self.assertEqual(bt.total_hits, 2)
        self.assertAlmostEqual(bt.hit_rate, 0.5)
        self.assertTrue(bt.has_ground_truth)
        self.assertEqual(bt.tp, 1)
        self.assertEqual(bt.fp, 1)
        self.assertEqual(bt.tn, 1)
        self.assertEqual(bt.fn, 1)
        self.assertAlmostEqual(bt.precision, 0.5)
        self.assertAlmostEqual(bt.recall, 0.5)
        self.assertAlmostEqual(bt.fpr, 0.5)
        self.assertAlmostEqual(bt.fraud_amount_caught, 5000.0)
        self.assertEqual(len(bt.sample_hits), 2)
        self.assertEqual(bt.sample_hits[0].event_id, "TX-1")
        self.assertIn("amount > 2000", bt.sample_hits[0].matched_clauses)

    def test_warehouse_and_rule_backtest_apply_explicit_label_mapping(self):
        """ISS-047: RuleExecutor.backtest_dataframe uses explicit label_value_mapping and strict canonical binary when omitted."""
        import pandas as pd

        df = pd.DataFrame(
            [
                {"event_id": "TX-1", "timestamp": "2026-10-01 01:00:00", "user_id": "U1", "amount": 5000.0, "is_fraud": "fraud"},
                {"event_id": "TX-2", "timestamp": "2026-10-01 02:00:00", "user_id": "U2", "amount": 3000.0, "is_fraud": "legit"},
                {"event_id": "TX-3", "timestamp": "2026-10-01 03:00:00", "user_id": "U3", "amount": 500.0, "is_fraud": "fraud"},
                {"event_id": "TX-4", "timestamp": "2026-10-01 04:00:00", "user_id": "U4", "amount": 200.0, "is_fraud": "legit"},
            ]
        )
        condition = {">": [{"var": "amount"}, 2000]}

        bt_explicit = self.executor.backtest_dataframe(
            df=df,
            condition=condition,
            action=RuleAction.REJECT,
            label_value_mapping={"fraud": 1, "legit": 0},
        )
        self.assertEqual(bt_explicit.tp, 1)
        self.assertEqual(bt_explicit.fp, 1)
        self.assertEqual(bt_explicit.tn, 1)
        self.assertEqual(bt_explicit.fn, 1)

        # Without label_value_mapping, string labels ('fraud'/'legit') are not coerced to 0/1
        bt_strict_none = self.executor.backtest_dataframe(
            df=df,
            condition=condition,
            action=RuleAction.REJECT,
        )
        self.assertEqual((bt_strict_none.tp, bt_strict_none.fp, bt_strict_none.tn, bt_strict_none.fn), (0, 0, 0, 0))

    def test_archive_rule_lifecycle_and_model_score_parity(self):
        from usfds_core.domain.entities.detection import DetectionJob
        from usfds_core.domain.entities.enums import DetectionJobStatus
        from usfds_core.repositories.in_memory_repos import (
            InMemoryDetectionJobRepository,
            InMemoryRuleRepository,
            InMemoryRuleVersionRepository,
        )
        from usfds_core.services.rule_engine.manager import RuleInUseError

        rule_repo = InMemoryRuleRepository()
        version_repo = InMemoryRuleVersionRepository()
        job_repo = InMemoryDetectionJobRepository()
        manager = RuleManager(
            rule_repo=rule_repo,
            version_repo=version_repo,
            detection_job_repo=job_repo,
        )

        project_id = uuid4()
        rule, version = manager.create_rule(
            project_id=project_id,
            rule_code="R_MODEL_HYBRID",
            name="Hybrid Model Rule",
            description="",
            condition={
                "and": [
                    {">": [{"var": "mapped.amount"}, 1000]},
                    {">=": [{"var": "model.score"}, 0.85]},
                    {">=": [{"var": "model_score"}, 0.85]},
                ]
            },
            action=RuleAction.REJECT,
            status=RuleStatus.ACTIVE,
        )

        res = self.executor.evaluate_rule(
            rule,
            version,
            RuleExecutionContext(
                transaction_id="TX-HYBRID",
                mapped_features={"amount": 2500.0},
                model_score=0.91,
            ),
        )
        self.assertTrue(res.is_triggered)

        # Cannot archive ACTIVE rule
        with self.assertRaises(RuleInUseError):
            manager.archive_rule(rule.rule_id)
        with self.assertRaises(RuleInUseError):
            manager.set_rule_status(rule.rule_id, RuleStatus.ARCHIVED)

        # Deactivate rule, but block archive while active DetectionJob(use_rules=True) runs
        manager.set_rule_status(rule.rule_id, RuleStatus.INACTIVE)
        running_job = DetectionJob(
            project_id=project_id,
            deployment_id=uuid4(),
            input_path="dummy.csv",
            use_rules=True,
            status=DetectionJobStatus.RUNNING,
        )
        job_repo.save(running_job)
        with self.assertRaises(RuleInUseError):
            manager.archive_rule(rule.rule_id)

        # Complete job -> soft archive succeeds
        running_job.status = DetectionJobStatus.COMPLETED
        job_repo.save(running_job)
        archived_res = manager.archive_rule(rule.rule_id)
        self.assertEqual(archived_res.status, RuleStatus.ARCHIVED)
        self.assertEqual(archived_res.archived_from_status, RuleStatus.INACTIVE)

        archived = rule_repo.get_by_id(rule.rule_id)
        self.assertIsNotNone(archived)
        self.assertEqual(archived.status, RuleStatus.ARCHIVED)
        self.assertEqual(manager.get_rules_by_project(project_id), [])
        self.assertEqual(
            [r.rule_id for r in manager.get_rules_by_project(project_id, status=RuleStatus.ARCHIVED)],
            [rule.rule_id],
        )

        # Archived rules are strictly read-only
        with self.assertRaises(ValueError):
            manager.update_rule(rule.rule_id, name="Mutated")
        with self.assertRaises(ValueError):
            manager.set_rule_status(rule.rule_id, RuleStatus.ACTIVE)

    def test_rule_backtest_serializes_timestamp_nat_na_inf_strict_json(self):
        """ISS-062: RuleExecutor.backtest_dataframe serializes Timestamp, NaT, NA, Inf, Decimal, UUID, bytes cleanly for strict JSON (allow_nan=False)."""
        from dataclasses import asdict
        from datetime import date, datetime, timezone
        from decimal import Decimal
        import json
        import numpy as np
        import pandas as pd

        uid = uuid4()
        df = pd.DataFrame(
            {
                "event_id": ["TX-1", "TX-2"],
                "timestamp": [pd.Timestamp("2026-10-01 12:30:00", tz="UTC"), pd.NaT],
                "user_id": [uid, uid],
                "amount": [float("inf"), 2500.0],
                "extra_dec": [Decimal("123.45"), Decimal("NaN")],
                "extra_na": pd.Series([pd.NA, "ok"], dtype="object"),
                "extra_date": [date(2026, 10, 1), datetime(2026, 10, 2, 8, 0, tzinfo=timezone.utc)],
                "extra_inf": [float("-inf"), np.float64("nan")],
                "extra_bytes": [b"hello", b"\xff\xfe"],
                "extra_arr": [np.array([1.0, float("nan")]), [pd.Timestamp("2026-10-02"), pd.NaT]],
                "trigger_flag": [1, 1],
                "is_fraud": [1, 0],
            }
        )
        condition = {"==": [{"var": "trigger_flag"}, 1]}
        bt = self.executor.backtest_dataframe(
            df=df,
            condition=condition,
            action=RuleAction.REVIEW,
            dataset_artifact_id="art-ts",
            rule_code="R-TS-JSON",
            rule_name="Timestamp Strict JSON Test",
        )

        # Must serialize cleanly under BullMQ's strict json.dumps(..., allow_nan=False)
        serialized = json.dumps(asdict(bt), allow_nan=False)
        parsed = json.loads(serialized)

        self.assertEqual(parsed["total_hits"], 2)
        self.assertEqual(parsed["fraud_amount_caught"], 0.0)
        hit0 = parsed["sample_hits"][0]
        hit1 = parsed["sample_hits"][1]
        self.assertEqual(hit0["features"]["timestamp"], "2026-10-01T12:30:00+00:00")
        self.assertIsNone(hit1["features"]["timestamp"])
        self.assertIsNone(hit0["features"]["amount"])
        self.assertEqual(hit0["amount"], 0.0)
        self.assertEqual(hit1["amount"], 2500.0)
        self.assertAlmostEqual(hit0["features"]["extra_dec"], 123.45)
        self.assertIsNone(hit1["features"]["extra_dec"])
        self.assertIsNone(hit0["features"]["extra_na"])
        self.assertEqual(hit0["features"]["user_id"], str(uid))
        self.assertIsNone(hit0["features"]["extra_inf"])
        self.assertIsNone(hit1["features"]["extra_inf"])
        self.assertEqual(hit0["features"]["extra_date"], "2026-10-01")
        self.assertEqual(hit0["features"]["extra_bytes"], "hello")
        self.assertEqual(hit0["features"]["extra_arr"], [1.0, None])
        self.assertEqual(hit1["features"]["extra_arr"], ["2026-10-02T00:00:00", None])

        # Extreme amount sum overflow + float32 inf + timedelta64 must remain strict-JSON safe
        overflow_df = pd.DataFrame(
            {
                "event_id": ["OV-1", "OV-2"],
                "timestamp": [pd.Timestamp("2026-10-01"), pd.NaT],
                "amount": [1e308, 1e308],
                "f32_inf": np.array([np.float32("inf"), np.float32("-inf")], dtype=np.float32),
                "td64": [np.timedelta64(5, "s"), np.timedelta64("NaT", "s")],
                "trigger_flag": [1, 1],
                "is_fraud": [1, 1],
            }
        )
        bt_overflow = self.executor.backtest_dataframe(
            df=overflow_df,
            condition={"==": [{"var": "trigger_flag"}, 1]},
            action=RuleAction.REVIEW,
            dataset_artifact_id="art-ov",
            rule_code="R-OV",
            rule_name="Overflow Test",
        )
        overflow_parsed = json.loads(json.dumps(asdict(bt_overflow), allow_nan=False))
        self.assertEqual(overflow_parsed["total_hits"], 2)
        self.assertIsNone(overflow_parsed["sample_hits"][0]["features"]["f32_inf"])
        self.assertIsNone(overflow_parsed["sample_hits"][1]["features"]["td64"])

    def test_schema_validator_accepts_multimodel_jsonlogic_vars(self):
        from usfds_core.domain.entities.enums import LogicalDataType
        from usfds_core.domain.schemas.project_schema import ColumnSchemaSpec, ProjectRawSchema
        from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator

        schema = ProjectRawSchema(
            columns={
                "amount": ColumnSchemaSpec(
                    logical_type=LogicalDataType.NUMERIC,
                    physical_dtype="float64",
                    nullable=False,
                ),
            }
        )
        ok_cond = {
            "and": [
                {">=": [{"var": "model.ensemble_score"}, 0.75]},
                {">=": [{"var": "model.xgboost.score"}, 0.8]},
                {">=": [{"var": "model.lstm_v2.calibrated_score"}, 0.6]},
            ]
        }
        self.assertEqual(ProjectSchemaValidator.validate_rule_condition(ok_cond, schema), [])

        bad_cond = {"==": [{"var": "model.xgboost.score"}, "HIGH"]}
        errs = ProjectSchemaValidator.validate_rule_condition(bad_cond, schema)
        self.assertEqual(len(errs), 1)

    def test_rule_validator_hints_enriched_prefix_for_bare_active_feature(self):
        """ISS-084: Referencing an active Feature Management key without 'enriched.' yields an actionable hint."""
        from types import SimpleNamespace
        from usfds_core.domain.entities.enums import LogicalDataType
        from usfds_core.domain.schemas.project_schema import ColumnSchemaSpec, ProjectRawSchema
        from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator

        schema = ProjectRawSchema(
            columns={
                "amount": ColumnSchemaSpec(
                    logical_type=LogicalDataType.NUMERIC,
                    physical_dtype="float64",
                    nullable=False,
                ),
            }
        )
        is_night_feat = SimpleNamespace(feature_key="is_night", output_type=LogicalDataType.BOOLEAN)

        bare_errors = ProjectSchemaValidator.validate_rule_condition(
            {"==": [{"var": "is_night"}, 1]}, schema, active_features=[is_night_feat]
        )
        self.assertEqual(len(bare_errors), 1)
        self.assertIn("enriched.is_night", bare_errors[0])

        prefixed_errors = ProjectSchemaValidator.validate_rule_condition(
            {"==": [{"var": "enriched.is_night"}, 1]}, schema, active_features=[is_night_feat]
        )
        self.assertEqual(prefixed_errors, [])

    def test_backtest_from_storage_duckdb_pushdown_matches_python_evaluator(self):
        """ISS-083 / INV-010: DuckDB SQL pushdown matches Python evaluator across operators and label mappings."""
        import tempfile
        from pathlib import Path
        import pandas as pd
        from usfds_core.domain.schemas.compute_payloads import RuleBacktestPayload
        from usfds_core.storage.in_memory_storage import InMemoryFileStorage

        df = pd.DataFrame(
            {
                "event_id": [f"E{i}" for i in range(10)],
                "timestamp": [f"2026-10-01 0{i}:00:00" for i in range(10)],
                "user_id": [f"U{i % 3}" for i in range(10)],
                "amount": [100.0, 600.0, 1200.0, None, 750.0, 50.0, 2000.0, 900.0, 400.0, 1500.0],
                "flag": [True, False, True, False, True, False, False, True, False, True],
                "channel": ["web", "mobile", "atm", "web", "mobile", "pos", "web", "atm", "pos", "mobile"],
                "note": ["ok", "urgent wire", "normal", "vip", "urgent", "ok", "test urgent", "ok", "ok", "ok"],
                "is_fraud": ["legit", "fraud", "fraud", "legit", "legit", "legit", "fraud", "fraud", "legit", "fraud"],
            }
        )
        storage = InMemoryFileStorage()
        with tempfile.TemporaryDirectory() as td:
            pq_path = Path(td) / "sample.parquet"
            df.to_parquet(pq_path, index=False)
            storage.save_bytes("datasets/d1/sample.parquet", pq_path.read_bytes())

        conditions = [
            {">": [{"var": "amount"}, 700]},
            {"and": [{">=": [{"var": "raw.amount"}, 600]}, {"in": [{"var": "mapped.channel"}, ["web", "mobile"]]}]},
            {"!": {"in": [{"var": "channel"}, ["pos", "atm"]]}},
            {"regex": ["urgent", {"var": "note"}]},
            {"or": [{"==": [{"var": "channel"}, "atm"]}, {"<": [1000, {"var": "amount"}, 1600]}]},
            {"in": [{"var": "channel"}, "web,mobile"]},
            {"in": [{"var": "amount"}, [None, 600.0]]},
            {"==": [{"var": "flag"}, True]},
            {"==": [{"var": "flag"}, 1]},
            {"==": [{"var": "amount"}, 100]},
            {"==": [{"var": "amount"}, "100.00"]},
        ]
        mapping = {"fraud": 1, "legit": 0}
        for idx, cond in enumerate(conditions):
            ref = self.executor.backtest_dataframe(
                df=df,
                condition=cond,
                dataset_artifact_id="art-1",
                rule_code=f"R{idx}",
                label_value_mapping=mapping,
            )
            payload = RuleBacktestPayload(
                dataset_artifact_id="art-1",
                artifact_paths=["datasets/d1/sample.parquet"],
                condition=cond,
                action="REVIEW",
                rule_code=f"R{idx}",
                label_value_mapping=mapping,
            )
            got = self.executor.backtest_from_storage(payload, storage)
            self.assertEqual(got.total_transactions, ref.total_transactions, cond)
            self.assertEqual(got.total_hits, ref.total_hits, cond)
            self.assertEqual((got.tp, got.fp, got.tn, got.fn), (ref.tp, ref.fp, ref.tn, ref.fn), cond)
            self.assertAlmostEqual(got.fraud_amount_caught, ref.fraud_amount_caught, places=2, msg=str(cond))
            self.assertEqual(len(got.sample_hits), len(ref.sample_hits), cond)

    def test_backtest_from_storage_falls_back_to_pyarrow_batches_for_complex_ops(self):
        """ISS-083 / INV-016: Unsupported JsonLogic ops fall back to streamed PyArrow batches without full to_dict."""
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import pandas as pd
        from usfds_core.domain.schemas.compute_payloads import RuleBacktestPayload
        from usfds_core.storage.in_memory_storage import InMemoryFileStorage

        df = pd.DataFrame(
            {
                "event_id": [f"E{i}" for i in range(6)],
                "timestamp": [f"2026-10-01 10:0{i}:00" for i in range(6)],
                "user_id": [f"U{i}" for i in range(6)],
                "amount": [10.0, 200.0, 50.0, 300.0, 400.0, 5.0],
                "is_fraud": [0, 1, 0, 0, 1, 0],
            }
        )
        storage = InMemoryFileStorage()
        with tempfile.TemporaryDirectory() as td:
            pq_path = Path(td) / "complex.parquet"
            df.to_parquet(pq_path, index=False)
            storage.save_bytes("datasets/d2/complex.parquet", pq_path.read_bytes())

        # {"var": ["amount", 0]} triggers default-var fallback to PyArrow batches
        cond = {">": [{"var": ["amount", 0]}, 150]}
        payload = RuleBacktestPayload(
            dataset_artifact_id="art-2",
            artifact_paths=["datasets/d2/complex.parquet"],
            condition=cond,
            action="REJECT",
            rule_code="R_COMPLEX",
        )
        with patch.object(pd.DataFrame, "to_dict", side_effect=AssertionError("Must not call to_dict")):
            got = self.executor.backtest_from_storage(payload, storage)

        self.assertEqual(got.total_transactions, 6)
        self.assertEqual(got.total_hits, 3)
        self.assertEqual((got.tp, got.fp, got.tn, got.fn), (2, 1, 3, 0))
        self.assertAlmostEqual(got.fraud_amount_caught, 600.0, places=2)

    def test_backtest_from_storage_with_enriched_features_succeeds(self):
        """ISS-083 / ISS-084: backtest_from_storage evaluates enriched.* both when precomputed and when materialized."""
        import tempfile
        from pathlib import Path
        import pandas as pd
        from usfds_core.domain.schemas.compute_payloads import RuleBacktestPayload
        from usfds_core.services.features.builtin_catalog import build_builtin_features_and_sets
        from usfds_core.storage.in_memory_storage import InMemoryFileStorage

        storage = InMemoryFileStorage()
        precomp_df = pd.DataFrame(
            {
                "event_id": ["E1", "E2", "E3"],
                "timestamp": ["2026-10-01 02:00:00", "2026-10-01 12:00:00", "2026-10-01 04:30:00"],
                "user_id": ["U1", "U2", "U3"],
                "amount": [100.0, 200.0, 300.0],
                "is_night": [True, False, True],
                "is_fraud": [1, 0, 0],
            }
        )
        raw_df = precomp_df.drop(columns=["is_night"])
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "fe.parquet"
            p2 = Path(td) / "mapped.parquet"
            precomp_df.to_parquet(p1, index=False)
            raw_df.to_parquet(p2, index=False)
            storage.save_bytes("datasets/d3/fe.parquet", p1.read_bytes())
            storage.save_bytes("datasets/d3/mapped.parquet", p2.read_bytes())

        cond = {"==": [{"var": "enriched.is_night"}, True]}
        got_precomp = self.executor.backtest_from_storage(
            RuleBacktestPayload(
                dataset_artifact_id="art-fe",
                artifact_paths=["datasets/d3/fe.parquet"],
                condition=cond,
                action="REVIEW",
                rule_code="R_NIGHT_FE",
            ),
            storage,
        )
        self.assertEqual(got_precomp.total_hits, 2)
        self.assertEqual((got_precomp.tp, got_precomp.fp), (1, 1))

        builtin_feats, _ = build_builtin_features_and_sets()
        is_night_defs = [f.to_dict() for f in builtin_feats if f.feature_key == "is_night"]
        self.assertTrue(is_night_defs)
        got_mat = self.executor.backtest_from_storage(
            RuleBacktestPayload(
                dataset_artifact_id="art-mapped",
                artifact_paths=["datasets/d3/mapped.parquet"],
                condition=cond,
                action="REVIEW",
                rule_code="R_NIGHT_MAT",
                feature_definitions=is_night_defs,
            ),
            storage,
        )
        self.assertEqual(got_mat.total_hits, 2)
        self.assertEqual((got_mat.tp, got_mat.fp), (1, 1))

    def test_backtest_dataframe_avoids_full_to_dict_records_and_preserves_json_primitives(self):
        """ISS-083 / ISS-062: backtest_dataframe does not call to_dict(orient='records') and emits strict JSON primitives."""
        from dataclasses import asdict
        import json
        from unittest.mock import patch
        import numpy as np
        import pandas as pd

        df = pd.DataFrame(
            {
                "event_id": ["TX-1", "TX-2", "TX-3"],
                "timestamp": [pd.Timestamp("2026-10-01 08:00:00", tz="UTC"), pd.NaT, pd.Timestamp("2026-10-01 09:00:00")],
                "user_id": ["U1", "U2", "U3"],
                "amount": [np.float64(150.0), float("inf"), float("nan")],
                "flag": [np.int64(1), np.int64(1), np.int64(0)],
                "is_fraud": [1, 0, 0],
            }
        )
        with patch.object(pd.DataFrame, "to_dict", side_effect=AssertionError("Must not call to_dict(orient='records')")):
            bt = self.executor.backtest_dataframe(
                df=df,
                condition={"==": [{"var": "flag"}, 1]},
                action=RuleAction.REVIEW,
                dataset_artifact_id="art-chunk",
                rule_code="R_CHUNK",
            )
        parsed = json.loads(json.dumps(asdict(bt), allow_nan=False))
        self.assertEqual(parsed["total_hits"], 2)
        self.assertEqual(parsed["tp"], 1)
        self.assertEqual(parsed["fp"], 1)
        self.assertEqual(parsed["tn"], 1)
        self.assertEqual(parsed["sample_hits"][0]["features"]["timestamp"], "2026-10-01T08:00:00+00:00")
        self.assertIsNone(parsed["sample_hits"][1]["features"]["amount"])


if __name__ == "__main__":
    unittest.main()
