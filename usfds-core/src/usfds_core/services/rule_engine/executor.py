import base64
from datetime import date, datetime, timedelta
from decimal import Decimal
import io
import math
import time
import re
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID
import numpy as np
import pandas as pd
from usfds_core.domain.entities.enums import RuleAction
from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.domain.schemas.compute_payloads import RuleBacktestPayload
from usfds_core.domain.schemas.label_normalization import (
    apply_label_mapping,
    validate_label_value_mapping,
)
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.domain.schemas.rule_schemas import (
    RuleBacktestResult,
    RuleBacktestSampleHit,
    RuleExecutionContext,
    RuleExecutionResult,
)
from usfds_core.storage.base_storage import IFileStorage


def _to_json_primitive(v: Any) -> Any:
    """Convert pandas/numpy/Python values to strict JSON-serializable primitives (allow_nan=False)."""
    if v is None:
        return None
    # Containers first (pd.isna on arrays/lists returns an array)
    if isinstance(v, dict):
        return {str(k): _to_json_primitive(val) for k, val in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_to_json_primitive(item) for item in v]
    if isinstance(v, np.ndarray):
        return [_to_json_primitive(item) for item in v.tolist()]
    # Check NA/NaT/NaN before datetime/date because pd.NaT is a datetime subclass
    try:
        na_flag = pd.isna(v)
        if isinstance(na_flag, (bool, np.bool_)) and bool(na_flag):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return v.isoformat()
    if isinstance(v, np.datetime64):
        try:
            return pd.Timestamp(v).isoformat()
        except Exception:
            return str(np.datetime_as_string(v))
    if isinstance(v, (pd.Timedelta, timedelta)):
        return str(v)
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, Decimal):
        if not v.is_finite():
            return None
        f_val = float(v)
        return f_val if math.isfinite(f_val) else None
    if isinstance(v, float):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, int):
        return int(v)
    if isinstance(v, str):
        return str(v)
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        raw = bytes(v)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return base64.b64encode(raw).decode("ascii")
    if hasattr(v, "item") and callable(v.item):
        try:
            unwrapped = v.item()
            if unwrapped is not v:
                return _to_json_primitive(unwrapped)
        except Exception:
            pass
    return str(v)


class JsonLogicEvaluator:
    """
    Core engine to evaluate JsonLogic expressions against runtime data payloads.
    Pure-Python, zero external dependency implementation matching official JsonLogic spec.
    """

    @classmethod
    def evaluate(cls, logic: Any, data: Dict[str, Any]) -> Any:
        # Primitives return as-is
        if not isinstance(logic, dict):
            return logic

        # Empty dict or non-operator
        if not logic:
            return logic

        operator, args = next(iter(logic.items()))

        # 1. Variable extraction: {"var": "mapped.amount"} or {"var": ["path", default_value]}
        if operator == "var":
            return cls._get_var(args, data)

        # Ensure args is list for operator execution
        if not isinstance(args, list):
            args = [args]

        # 2. Short-circuit logic operators (AND, OR)
        if operator == "and":
            last_result: Any = True
            for arg in args:
                val = cls.evaluate(arg, data)
                if not cls._truthy(val):
                    return val
                last_result = val
            return last_result

        if operator == "or":
            last_result: Any = False
            for arg in args:
                val = cls.evaluate(arg, data)
                if cls._truthy(val):
                    return val
                last_result = val
            return last_result

        if operator == "!":
            return not cls._truthy(cls.evaluate(args[0], data))

        if operator == "!!":
            return cls._truthy(cls.evaluate(args[0], data))

        # Evaluate arguments for comparisons & operations
        evaluated_args = [cls.evaluate(arg, data) for arg in args]
        a = evaluated_args[0] if len(evaluated_args) > 0 else None
        b = evaluated_args[1] if len(evaluated_args) > 1 else None

        match operator:
            case "==":
                return str(a) == str(b) if isinstance(a, (int, float, str)) and isinstance(b, (int, float, str)) else a == b
            case "===":
                return a == b
            case "!=":
                return str(a) != str(b) if isinstance(a, (int, float, str)) and isinstance(b, (int, float, str)) else a != b
            case "!==":
                return a != b
            case ">":
                return cls._safe_compare(a, b, ">")
            case ">=":
                return cls._safe_compare(a, b, ">=")
            case "<":
                # JsonLogic supports between: {"<": [0, {"var": "x"}, 10]} => 0 < x < 10
                if len(evaluated_args) == 3:
                    c = evaluated_args[2]
                    return cls._safe_compare(a, b, "<") and cls._safe_compare(b, c, "<")
                return cls._safe_compare(a, b, "<")
            case "<=":
                if len(evaluated_args) == 3:
                    c = evaluated_args[2]
                    return cls._safe_compare(a, b, "<=") and cls._safe_compare(b, c, "<=")
                return cls._safe_compare(a, b, "<=")
            case "in":
                # Check item in list or substring in string: {"in": [val, list_or_str]}
                if b is None or a is None:
                    return False
                try:
                    return a in b
                except TypeError:
                    return False
            case "regex":
                # Extended operator: {"regex": [pattern, {"var": "field"}]}
                if a is None or b is None:
                    return False
                return bool(re.search(str(a), str(b)))
            case _:
                raise NotImplementedError(f"Unsupported JsonLogic operator: '{operator}'")

    @classmethod
    def _safe_compare(cls, a: Any, b: Any, op: str) -> bool:
        if a is None or b is None:
            return False
        if isinstance(a, float) and math.isnan(a):
            return False
        if isinstance(b, float) and math.isnan(b):
            return False
        try:
            if isinstance(a, (int, float)) and isinstance(b, str):
                b = float(b)
            elif isinstance(a, str) and isinstance(b, (int, float)):
                a = float(a)
            match op:
                case ">":
                    return bool(a > b)
                case ">=":
                    return bool(a >= b)
                case "<":
                    return bool(a < b)
                case "<=":
                    return bool(a <= b)
                case _:
                    return False
        except (TypeError, ValueError):
            return False

    @classmethod
    def _truthy(cls, val: Any) -> bool:
        if val is None or val is False or val == 0 or val == "" or val == []:
            return False
        return True

    @classmethod
    def _get_var(cls, path_spec: Any, data: Dict[str, Any]) -> Any:
        path = path_spec
        default = None
        if isinstance(path_spec, list):
            path = path_spec[0]
            if len(path_spec) > 1:
                default = path_spec[1]

        if not path or not isinstance(path, str):
            return default if path is None else data

        current: Any = data
        for part in path.split("."):
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return default
        return current


class RuleExecutor:
    """
    Executes business rules against transaction context using JsonLogic.
    Supports single rule evaluation and batch rules evaluation with execution timing.
    """

    def __init__(self):
        pass

    def evaluate_rule(
        self,
        rule: Rule,
        rule_version: RuleVersion,
        context: RuleExecutionContext,
    ) -> RuleExecutionResult:
        """
        Evaluate a single rule version against a transaction context.
        """
        start_time = time.perf_counter()

        payload = self._build_payload(context)
        is_triggered = bool(JsonLogicEvaluator.evaluate(rule_version.condition, payload))

        execution_time_ms = (time.perf_counter() - start_time) * 1000.0

        trigger_reason = (
            f"Rule '{rule.rule_code}' triggered"
            if is_triggered
            else f"Rule '{rule.rule_code}' condition not satisfied"
        )

        return RuleExecutionResult(
            rule_id=str(rule.rule_id),
            rule_version_id=str(rule_version.rule_version_id),
            version_number=rule_version.version_number,
            rule_code=rule.rule_code,
            rule_name=rule.name,
            is_triggered=is_triggered,
            action=rule_version.action,
            trigger_reason=trigger_reason,
            execution_time_ms=execution_time_ms,
        )

    def evaluate_rules(
        self,
        rules_and_versions: List[Tuple[Rule, RuleVersion]],
        context: RuleExecutionContext,
    ) -> List[RuleExecutionResult]:
        """
        Evaluate multiple rules against a single transaction context.
        """
        results: List[RuleExecutionResult] = []
        for rule, version in rules_and_versions:
            result = self.evaluate_rule(rule, version, context)
            results.append(result)
        return results

    def _build_payload(self, context: RuleExecutionContext) -> Dict[str, Any]:
        """
        Builds a structured dictionary payload from RuleExecutionContext.
        Allows access via flat RAW column keys or nested paths, e.g.:
          - {"var": "tx_amount"} (flat RAW schema column)
          - {"var": "raw.tx_amount"} / {"var": "raw_features.tx_amount"}
          - {"var": "enriched.tx_freq_last_1h"} / {"var": "enriched_features.tx_freq_last_1h"}
          - {"var": "mapped.amount"} / {"var": "mapped_features.amount"} (backward-compatible alias)
        """
        raw_feats = context.raw_features or context.mapped_features or {}
        mapped_feats = context.mapped_features or context.raw_features or {}
        enriched_feats = context.enriched_features or {}

        payload: Dict[str, Any] = {
            "transaction_id": context.transaction_id,
            "raw_features": raw_feats,
            "raw": raw_feats,
            "mapped_features": mapped_feats,
            "mapped": mapped_feats,
            "enriched_features": enriched_feats,
            "enriched": enriched_feats,
        }
        if context.model_score is not None:
            payload["model_score"] = context.model_score
            payload["model"] = {
                "score": context.model_score,
                "fraud_probability": context.model_score,
                "ensemble_score": context.model_score,
            }

        # Flat fallback keys so rules can write {"var": "tx_amount"} directly
        for k, v in raw_feats.items():
            if k not in payload:
                payload[k] = v
        for k, v in mapped_feats.items():
            if k not in payload:
                payload[k] = v
        for k, v in enriched_feats.items():
            if k not in payload:
                payload[k] = v

        return payload

    @classmethod
    def _extract_matched_clauses(cls, condition: Any, payload: Dict[str, Any]) -> List[str]:
        """Walks a JsonLogic AST and returns human-readable strings for leaf comparison clauses that evaluate to True."""
        matched: List[str] = []

        def _walk(node: Any) -> None:
            if not isinstance(node, dict) or not node:
                return
            op, args = next(iter(node.items()))
            if op in ("and", "or"):
                arg_list = args if isinstance(args, list) else [args]
                for sub in arg_list:
                    _walk(sub)
                return
            if op == "!" and isinstance(args, dict) and "in" in args:
                # Special handling for not_in: {"!": {"in": [{"var": "field"}, [...]]}}
                try:
                    if bool(JsonLogicEvaluator.evaluate(node, payload)):
                        in_args = args["in"]
                        if isinstance(in_args, list) and len(in_args) >= 2:
                            var_name = in_args[0].get("var") if isinstance(in_args[0], dict) else str(in_args[0])
                            matched.append(f"{var_name} not_in {in_args[1]}")
                except Exception:
                    pass
                return
            if op == "!":
                arg_list = args if isinstance(args, list) else [args]
                for sub in arg_list:
                    _walk(sub)
                return

            # Leaf comparison clause
            try:
                if bool(JsonLogicEvaluator.evaluate(node, payload)):
                    arg_list = args if isinstance(args, list) else [args]
                    if len(arg_list) >= 2:
                        left, right = arg_list[0], arg_list[1]
                        if op == "regex":
                            field_name = right.get("var") if isinstance(right, dict) else str(right)
                            matched.append(f"{field_name} regex /{left}/")
                        else:
                            field_name = left.get("var") if isinstance(left, dict) else str(left)
                            matched.append(f"{field_name} {op} {right}")
            except Exception:
                pass

        _walk(condition)
        return matched

    def backtest_dataframe(
        self,
        df: pd.DataFrame,
        condition: Dict[str, Any],
        action: RuleAction = RuleAction.REVIEW,
        dataset_artifact_id: str = "",
        rule_id: Optional[str] = None,
        rule_version_id: Optional[str] = None,
        version_number: int = 1,
        rule_code: str = "AD_HOC",
        rule_name: str = "Ad-hoc Rule",
        target_column: Optional[str] = None,
        amount_column: Optional[str] = None,
        id_column: Optional[str] = None,
        timestamp_column: Optional[str] = None,
        user_column: Optional[str] = None,
        max_samples: int = 50,
        feature_definitions: Optional[List[Dict[str, Any]]] = None,
        label_value_mapping: Optional[Dict[str, int]] = None,
    ) -> RuleBacktestResult:
        """Evaluates a JsonLogic condition across a historical DataFrame (SUC-12 Dry-Run / Backtest)."""
        validated_label_mapping = validate_label_value_mapping(label_value_mapping)
        start_time = time.perf_counter()
        feature_warnings: List[str] = []
        work_df = df

        if feature_definitions:
            from usfds_core.services.features.compiler import materialize_rule_enriched_features
            from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator

            enriched_keys = ProjectSchemaValidator.extract_enriched_feature_keys(condition)
            if enriched_keys:
                work_df, feature_warnings = materialize_rule_enriched_features(
                    df,
                    enriched_keys,
                    feature_definitions,
                )

        cols = [str(c) for c in work_df.columns]
        col_set = set(cols)

        # Auto-resolve canonical column names from unified alias registry
        resolved_target = resolve_canonical_column(work_df, SystemColumn.LABEL, requested_col=target_column)
        resolved_amount = resolve_canonical_column(work_df, SystemColumn.AMOUNT, requested_col=amount_column)
        resolved_id = resolve_canonical_column(work_df, SystemColumn.EVENT_ID, requested_col=id_column)
        resolved_ts = resolve_canonical_column(work_df, SystemColumn.TIMESTAMP, requested_col=timestamp_column)
        resolved_user = resolve_canonical_column(work_df, SystemColumn.USER_ID, requested_col=user_column)

        has_ground_truth = resolved_target is not None
        total_transactions = len(work_df)
        total_hits = 0
        tp = 0
        fp = 0
        tn = 0
        fn = 0
        fraud_amount_caught = 0.0
        sample_hits: List[RuleBacktestSampleHit] = []

        records = work_df.to_dict(orient="records")
        for idx, row in enumerate(records):
            # Sanitize all values to strict JSON primitives (ISS-062)
            clean_row: Dict[str, Any] = {str(k): _to_json_primitive(v) for k, v in row.items()}

            tx_id = str(clean_row.get(resolved_id) if resolved_id and clean_row.get(resolved_id) is not None else f"TX-{idx + 1:06d}")
            payload: Dict[str, Any] = {
                **clean_row,
                "transaction_id": tx_id,
                "raw": clean_row,
                "raw_features": clean_row,
                "mapped": clean_row,
                "mapped_features": clean_row,
                "enriched": clean_row,
                "enriched_features": clean_row,
            }

            try:
                is_triggered = bool(JsonLogicEvaluator.evaluate(condition, payload))
            except Exception:
                is_triggered = False

            gt_val: Optional[int] = None
            if has_ground_truth and resolved_target:
                gt_val = apply_label_mapping(
                    clean_row.get(resolved_target),
                    validated_label_mapping,
                )

            amt_val = 0.0
            if resolved_amount and clean_row.get(resolved_amount) is not None:
                try:
                    parsed_amt = float(clean_row[resolved_amount])
                    if math.isfinite(parsed_amt):
                        amt_val = parsed_amt
                except (ValueError, TypeError):
                    amt_val = 0.0

            if is_triggered:
                total_hits += 1
                if gt_val == 1:
                    tp += 1
                    if math.isfinite(fraud_amount_caught + amt_val):
                        fraud_amount_caught += amt_val
                elif gt_val == 0:
                    fp += 1
                else:
                    if math.isfinite(fraud_amount_caught + amt_val):
                        fraud_amount_caught += amt_val

                if len(sample_hits) < max_samples:
                    matched_clauses = self._extract_matched_clauses(condition, payload)
                    if not matched_clauses:
                        matched_clauses = [f"{rule_code} triggered"]
                    ts_str = str(clean_row.get(resolved_ts) or "—") if resolved_ts else "—"
                    user_str = str(clean_row.get(resolved_user) or "—") if resolved_user else "—"
                    sample_hits.append(
                        RuleBacktestSampleHit(
                            event_id=tx_id,
                            timestamp=ts_str,
                            amount=round(amt_val, 2),
                            user_id=user_str,
                            ground_truth=gt_val,
                            matched_clauses=matched_clauses,
                            features=clean_row,
                        )
                    )
            else:
                if gt_val == 1:
                    fn += 1
                elif gt_val == 0:
                    tn += 1

        execution_time_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
        avg_execution_time_ms = round(execution_time_ms / max(1, total_transactions), 4)
        hit_rate = round(total_hits / total_transactions, 6) if total_transactions > 0 else 0.0
        precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
        recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
        fpr = round(fp / (fp + tn), 6) if (fp + tn) > 0 else 0.0

        return RuleBacktestResult(
            rule_id=rule_id,
            rule_version_id=rule_version_id,
            version_number=version_number,
            rule_code=rule_code,
            rule_name=rule_name,
            action=action,
            dataset_artifact_id=dataset_artifact_id,
            total_transactions=total_transactions,
            total_hits=total_hits,
            hit_rate=hit_rate,
            has_ground_truth=has_ground_truth,
            target_column=resolved_target,
            tp=tp,
            fp=fp,
            tn=tn,
            fn=fn,
            precision=precision,
            recall=recall,
            fpr=fpr,
            fraud_amount_caught=round(fraud_amount_caught, 2) if math.isfinite(fraud_amount_caught) else 0.0,
            execution_time_ms=execution_time_ms,
            avg_execution_time_ms=avg_execution_time_ms,
            sample_hits=sample_hits,
            feature_warnings=feature_warnings,
        )

    def backtest_from_storage(
        self,
        payload: RuleBacktestPayload,
        file_storage: IFileStorage,
    ) -> RuleBacktestResult:
        """Load dataset artifact files from IFileStorage and evaluate a rule condition (0 DB)."""
        if not payload.artifact_paths:
            raise ValueError("RuleBacktestPayload.artifact_paths cannot be empty.")

        dfs: List[pd.DataFrame] = []
        for path in payload.artifact_paths:
            if not file_storage.exists(path):
                raise FileNotFoundError(f"Dataset artifact file not found at '{path}'")
            raw_bytes = file_storage.read_bytes(path)
            lower = path.lower()
            if lower.endswith(".csv"):
                dfs.append(pd.read_csv(io.BytesIO(raw_bytes)))
            elif lower.endswith(".json"):
                dfs.append(pd.read_json(io.BytesIO(raw_bytes)))
            else:
                dfs.append(pd.read_parquet(io.BytesIO(raw_bytes)))

        df = pd.concat(dfs, ignore_index=True) if len(dfs) > 1 else dfs[0]
        raw_action = payload.action or RuleAction.REVIEW.value
        action = RuleAction(raw_action) if not isinstance(raw_action, RuleAction) else raw_action

        return self.backtest_dataframe(
            df=df,
            condition=payload.condition,
            action=action,
            dataset_artifact_id=payload.dataset_artifact_id,
            rule_id=payload.rule_id,
            rule_version_id=payload.rule_version_id,
            version_number=payload.version_number,
            rule_code=payload.rule_code,
            rule_name=payload.rule_name,
            target_column=payload.target_column,
            amount_column=payload.amount_column,
            max_samples=payload.max_samples,
            feature_definitions=payload.feature_definitions,
            label_value_mapping=payload.label_value_mapping,
        )

