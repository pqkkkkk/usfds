import base64
from datetime import date, datetime, timedelta
from decimal import Decimal
import io
import logging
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

logger = logging.getLogger(__name__)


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


def _to_eval_scalar(v: Any) -> Any:
    """Fast scalar normalization (NaN/NaT/NA -> None, numpy scalars -> Python) for JsonLogic evaluation."""
    if v is None:
        return None
    if isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return None if math.isnan(v) else v
    tname = type(v).__name__
    if tname in ("NAType", "NaTType"):
        return None
    if isinstance(v, (np.bool_, np.integer)):
        return v.item()
    if isinstance(v, np.floating):
        val = float(v)
        return None if math.isnan(val) else val
    return v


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

        # ISS-083: Iterate in bounded chunks without materializing the whole DataFrame via to_dict(orient="records").
        chunk_size = 10_000
        global_idx = 0
        for start in range(0, total_transactions, chunk_size):
            end = min(start + chunk_size, total_transactions)
            chunk_df = work_df.iloc[start:end]
            col_lists = {col: chunk_df[col].tolist() for col in cols}
            chunk_len = end - start
            for local_idx in range(chunk_len):
                idx = global_idx
                global_idx += 1
                raw_row: Dict[str, Any] = {col: col_lists[col][local_idx] for col in cols}
                # Normalize scalar NaN/NaT only for evaluation fields; sanitize full row strictly for sample hits.
                clean_row_cache: Optional[Dict[str, Any]] = None
                eval_row: Dict[str, Any] = {k: _to_eval_scalar(v) for k, v in raw_row.items()}

                raw_id_val = eval_row.get(resolved_id) if resolved_id else None
                tx_id = str(raw_id_val) if raw_id_val is not None else f"TX-{idx + 1:06d}"
                payload: Dict[str, Any] = {
                    **eval_row,
                    "transaction_id": tx_id,
                    "raw": eval_row,
                    "raw_features": eval_row,
                    "mapped": eval_row,
                    "mapped_features": eval_row,
                    "enriched": eval_row,
                    "enriched_features": eval_row,
                }

                try:
                    is_triggered = bool(JsonLogicEvaluator.evaluate(condition, payload))
                except Exception:
                    is_triggered = False

                gt_val: Optional[int] = None
                if has_ground_truth and resolved_target:
                    gt_val = apply_label_mapping(
                        eval_row.get(resolved_target),
                        validated_label_mapping,
                    )

                amt_val = 0.0
                if resolved_amount and eval_row.get(resolved_amount) is not None:
                    try:
                        parsed_amt = float(eval_row[resolved_amount])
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
                        # ISS-062: strict JSON primitives for BullMQ serialization
                        clean_row_cache = {str(k): _to_json_primitive(v) for k, v in raw_row.items()}
                        hit_payload: Dict[str, Any] = {
                            **clean_row_cache,
                            "transaction_id": tx_id,
                            "raw": clean_row_cache,
                            "raw_features": clean_row_cache,
                            "mapped": clean_row_cache,
                            "mapped_features": clean_row_cache,
                            "enriched": clean_row_cache,
                            "enriched_features": clean_row_cache,
                        }
                        matched_clauses = self._extract_matched_clauses(condition, hit_payload)
                        if not matched_clauses:
                            matched_clauses = [f"{rule_code} triggered"]
                        ts_str = str(clean_row_cache.get(resolved_ts) or "—") if resolved_ts else "—"
                        user_str = str(clean_row_cache.get(resolved_user) or "—") if resolved_user else "—"
                        sample_hits.append(
                            RuleBacktestSampleHit(
                                event_id=tx_id,
                                timestamp=ts_str,
                                amount=round(amt_val, 2),
                                user_id=user_str,
                                ground_truth=gt_val,
                                matched_clauses=matched_clauses,
                                features=clean_row_cache,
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

    def _build_backtest_result(
        self,
        *,
        action: RuleAction,
        dataset_artifact_id: str,
        rule_id: Optional[str],
        rule_version_id: Optional[str],
        version_number: int,
        rule_code: str,
        rule_name: str,
        total_transactions: int,
        total_hits: int,
        has_ground_truth: bool,
        target_column: Optional[str],
        tp: int,
        fp: int,
        tn: int,
        fn: int,
        fraud_amount_caught: float,
        start_time: float,
        sample_hits: List[RuleBacktestSampleHit],
        feature_warnings: List[str],
    ) -> RuleBacktestResult:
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
            target_column=target_column,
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

    def _backtest_via_duckdb(
        self,
        *,
        conn: Any,
        view_name: str,
        cols: List[str],
        types: Dict[str, str],
        payload: RuleBacktestPayload,
        action: RuleAction,
        validated_label_mapping: Optional[Dict[str, int]],
        start_time: float,
    ) -> Optional[RuleBacktestResult]:
        from usfds_core.domain.schemas.label_normalization import build_label_parse_sql
        from usfds_core.services.data_management.duckdb_io import quote_ident
        from usfds_core.services.rule_engine.sql_compiler import compile_jsonlogic_to_duckdb_sql

        resolved_target = resolve_canonical_column(cols, SystemColumn.LABEL, requested_col=payload.target_column)
        resolved_amount = resolve_canonical_column(cols, SystemColumn.AMOUNT, requested_col=payload.amount_column)
        resolved_id = resolve_canonical_column(cols, SystemColumn.EVENT_ID)
        resolved_ts = resolve_canonical_column(cols, SystemColumn.TIMESTAMP)
        resolved_user = resolve_canonical_column(cols, SystemColumn.USER_ID)

        compiled = compile_jsonlogic_to_duckdb_sql(
            payload.condition,
            types,
            resolved_id_col=resolved_id,
        )
        if compiled is None:
            return None

        where_sql, params = compiled
        v_ident = quote_ident(view_name)
        has_ground_truth = resolved_target is not None
        if has_ground_truth and resolved_target:
            label_sql = build_label_parse_sql(
                quote_ident(resolved_target),
                types[resolved_target],
                validated_label_mapping,
            )
        else:
            label_sql = "CAST(NULL AS BIGINT)"

        if resolved_amount:
            amt_cast = f"TRY_CAST({quote_ident(resolved_amount)} AS DOUBLE)"
            amt_sql = f"CASE WHEN {amt_cast} IS NOT NULL AND isfinite({amt_cast}) THEN {amt_cast} ELSE 0.0 END"
        else:
            amt_sql = "0.0"

        agg_sql = (
            f"SELECT "
            f"COUNT(*), "
            f"COALESCE(SUM(CASE WHEN _hit THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN _hit AND _lbl = 1 THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN _hit AND _lbl = 0 THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN NOT _hit AND _lbl = 0 THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN NOT _hit AND _lbl = 1 THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN _hit AND (_lbl IS NULL OR _lbl = 1) THEN _amt ELSE 0.0 END), 0.0) "
            f"FROM (SELECT ({where_sql}) AS _hit, ({label_sql}) AS _lbl, ({amt_sql}) AS _amt FROM {v_ident}) AS _bt"
        )
        row = conn.execute(agg_sql, params).fetchone()
        total_transactions = int(row[0] or 0) if row else 0
        total_hits = int(row[1] or 0) if row else 0
        tp = int(row[2] or 0) if row else 0
        fp = int(row[3] or 0) if row else 0
        tn = int(row[4] or 0) if row else 0
        fn = int(row[5] or 0) if row else 0
        fraud_amount_caught = float(row[6] or 0.0) if row else 0.0

        sample_hits: List[RuleBacktestSampleHit] = []
        if total_hits > 0 and payload.max_samples > 0:
            sample_cur = conn.execute(
                f"SELECT * FROM {v_ident} WHERE ({where_sql}) LIMIT {int(payload.max_samples)}",
                params,
            )
            sample_cols = [desc[0] for desc in sample_cur.description]
            for s_idx, s_row in enumerate(sample_cur.fetchall()):
                clean_row = {str(sample_cols[i]): _to_json_primitive(s_row[i]) for i in range(len(sample_cols))}
                tx_id = str(
                    clean_row.get(resolved_id)
                    if resolved_id and clean_row.get(resolved_id) is not None
                    else f"TX-{s_idx + 1:06d}"
                )
                hit_payload: Dict[str, Any] = {
                    **clean_row,
                    "transaction_id": tx_id,
                    "raw": clean_row,
                    "raw_features": clean_row,
                    "mapped": clean_row,
                    "mapped_features": clean_row,
                    "enriched": clean_row,
                    "enriched_features": clean_row,
                }
                matched_clauses = self._extract_matched_clauses(payload.condition, hit_payload)
                if not matched_clauses:
                    matched_clauses = [f"{payload.rule_code} triggered"]
                gt_val = (
                    apply_label_mapping(clean_row.get(resolved_target), validated_label_mapping)
                    if has_ground_truth and resolved_target
                    else None
                )
                amt_val = 0.0
                if resolved_amount and clean_row.get(resolved_amount) is not None:
                    try:
                        parsed = float(clean_row[resolved_amount])
                        if math.isfinite(parsed):
                            amt_val = parsed
                    except (ValueError, TypeError):
                        amt_val = 0.0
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

        return self._build_backtest_result(
            action=action,
            dataset_artifact_id=payload.dataset_artifact_id,
            rule_id=payload.rule_id,
            rule_version_id=payload.rule_version_id,
            version_number=payload.version_number,
            rule_code=payload.rule_code,
            rule_name=payload.rule_name,
            total_transactions=total_transactions,
            total_hits=total_hits,
            has_ground_truth=has_ground_truth,
            target_column=resolved_target,
            tp=tp,
            fp=fp,
            tn=tn,
            fn=fn,
            fraud_amount_caught=fraud_amount_caught,
            start_time=start_time,
            sample_hits=sample_hits,
            feature_warnings=[],
        )

    def _backtest_via_record_batches(
        self,
        *,
        batches: Any,
        cols: List[str],
        payload: RuleBacktestPayload,
        action: RuleAction,
        validated_label_mapping: Optional[Dict[str, int]],
        start_time: float,
    ) -> RuleBacktestResult:
        resolved_target = resolve_canonical_column(cols, SystemColumn.LABEL, requested_col=payload.target_column)
        resolved_amount = resolve_canonical_column(cols, SystemColumn.AMOUNT, requested_col=payload.amount_column)
        resolved_id = resolve_canonical_column(cols, SystemColumn.EVENT_ID)
        resolved_ts = resolve_canonical_column(cols, SystemColumn.TIMESTAMP)
        resolved_user = resolve_canonical_column(cols, SystemColumn.USER_ID)
        has_ground_truth = resolved_target is not None

        total_transactions = 0
        total_hits = 0
        tp = 0
        fp = 0
        tn = 0
        fn = 0
        fraud_amount_caught = 0.0
        sample_hits: List[RuleBacktestSampleHit] = []
        idx = 0

        for batch in batches:
            for raw_row in batch.to_pylist():
                idx += 1
                total_transactions += 1
                raw_id_val = raw_row.get(resolved_id) if resolved_id else None
                tx_id = str(raw_id_val) if raw_id_val is not None else f"TX-{idx:06d}"
                eval_row = {str(k): _to_eval_scalar(v) for k, v in raw_row.items()}
                eval_payload: Dict[str, Any] = {
                    **eval_row,
                    "transaction_id": tx_id,
                    "raw": eval_row,
                    "raw_features": eval_row,
                    "mapped": eval_row,
                    "mapped_features": eval_row,
                    "enriched": eval_row,
                    "enriched_features": eval_row,
                }
                try:
                    is_triggered = bool(JsonLogicEvaluator.evaluate(payload.condition, eval_payload))
                except Exception:
                    is_triggered = False

                gt_val: Optional[int] = None
                if has_ground_truth and resolved_target:
                    gt_val = apply_label_mapping(eval_row.get(resolved_target), validated_label_mapping)

                amt_val = 0.0
                if resolved_amount and eval_row.get(resolved_amount) is not None:
                    try:
                        parsed_amt = float(eval_row[resolved_amount])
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

                    if len(sample_hits) < payload.max_samples:
                        clean_row = {str(k): _to_json_primitive(v) for k, v in raw_row.items()}
                        hit_payload: Dict[str, Any] = {
                            **clean_row,
                            "transaction_id": tx_id,
                            "raw": clean_row,
                            "raw_features": clean_row,
                            "mapped": clean_row,
                            "mapped_features": clean_row,
                            "enriched": clean_row,
                            "enriched_features": clean_row,
                        }
                        matched_clauses = self._extract_matched_clauses(payload.condition, hit_payload)
                        if not matched_clauses:
                            matched_clauses = [f"{payload.rule_code} triggered"]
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

        return self._build_backtest_result(
            action=action,
            dataset_artifact_id=payload.dataset_artifact_id,
            rule_id=payload.rule_id,
            rule_version_id=payload.rule_version_id,
            version_number=payload.version_number,
            rule_code=payload.rule_code,
            rule_name=payload.rule_name,
            total_transactions=total_transactions,
            total_hits=total_hits,
            has_ground_truth=has_ground_truth,
            target_column=resolved_target,
            tp=tp,
            fp=fp,
            tn=tn,
            fn=fn,
            fraud_amount_caught=fraud_amount_caught,
            start_time=start_time,
            sample_hits=sample_hits,
            feature_warnings=[],
        )

    def backtest_from_storage(
        self,
        payload: RuleBacktestPayload,
        file_storage: IFileStorage,
    ) -> RuleBacktestResult:
        """Stream dataset artifacts from IFileStorage using DuckDB SQL pushdown with PyArrow batch fallback (0 DB)."""
        from contextlib import ExitStack
        import pyarrow.parquet as pq
        from usfds_core.services.data_management.duckdb_io import (
            create_utc_bounded_duckdb_connection,
            quote_ident,
            register_file_view,
        )
        from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator

        if not payload.artifact_paths:
            raise ValueError("RuleBacktestPayload.artifact_paths cannot be empty.")

        validated_label_mapping = validate_label_value_mapping(payload.label_value_mapping)
        start_time = time.perf_counter()
        raw_action = payload.action or RuleAction.REVIEW.value
        action = RuleAction(raw_action) if not isinstance(raw_action, RuleAction) else raw_action

        for path in payload.artifact_paths:
            if not file_storage.exists(path):
                raise FileNotFoundError(f"Dataset artifact file not found at '{path}'")

        with ExitStack() as stack:
            local_paths = [
                (path, stack.enter_context(file_storage.open_local_path(path)))
                for path in payload.artifact_paths
            ]
            conn = create_utc_bounded_duckdb_connection(preserve_insertion_order=False)
            try:
                if len(local_paths) == 1:
                    src_path, local_path = local_paths[0]
                    cols, types = register_file_view(conn, local_path, view_name="bt_src", source_hint=src_path)
                else:
                    sub_views: List[str] = []
                    for i, (src_path, local_path) in enumerate(local_paths):
                        vname = f"bt_src_{i}"
                        register_file_view(conn, local_path, view_name=vname, source_hint=src_path)
                        sub_views.append(f"SELECT * FROM {quote_ident(vname)}")
                    conn.execute(f'CREATE OR REPLACE VIEW "bt_src" AS {" UNION ALL BY NAME ".join(sub_views)}')
                    described = conn.execute('DESCRIBE SELECT * FROM "bt_src"').fetchall()
                    cols = [str(r[0]) for r in described]
                    types = {str(r[0]): str(r[1]) for r in described}

                col_set = set(cols)
                enriched_keys = ProjectSchemaValidator.extract_enriched_feature_keys(payload.condition)
                needs_materialization = bool(
                    payload.feature_definitions and any(k not in col_set for k in enriched_keys)
                )

                # 1. Fast path: DuckDB SQL pushdown (bounded RAM, 1 aggregation scan + LIMIT max_samples)
                if not needs_materialization:
                    try:
                        duck_result = self._backtest_via_duckdb(
                            conn=conn,
                            view_name="bt_src",
                            cols=cols,
                            types=types,
                            payload=payload,
                            action=action,
                            validated_label_mapping=validated_label_mapping,
                            start_time=start_time,
                        )
                        if duck_result is not None:
                            return duck_result
                    except MemoryError:
                        raise
                    except Exception as exc:
                        # Fall back cleanly if e.g. a regex pattern is rejected by RE2 at runtime
                        logger.warning(
                            "DuckDB backtest pushdown failed (%s: %s); falling back to batched evaluation",
                            type(exc).__name__,
                            exc,
                        )

                # 2. Complex-op fallback without materialization: stream PyArrow RecordBatches (bounded RAM)
                if not needs_materialization:
                    all_parquet = all(p.lower().endswith((".parquet", ".pq")) for p, _ in local_paths)
                    if all_parquet:
                        def _iter_parquet_batches():
                            for _, lp in local_paths:
                                pf = pq.ParquetFile(lp)
                                for batch in pf.iter_batches(batch_size=20_000):
                                    yield batch

                        return self._backtest_via_record_batches(
                            batches=_iter_parquet_batches(),
                            cols=cols,
                            payload=payload,
                            action=action,
                            validated_label_mapping=validated_label_mapping,
                            start_time=start_time,
                        )

                    reader = conn.execute('SELECT * FROM "bt_src"').fetch_record_batch(rows_per_batch=20_000)
                    return self._backtest_via_record_batches(
                        batches=iter(reader),
                        cols=cols,
                        payload=payload,
                        action=action,
                        validated_label_mapping=validated_label_mapping,
                        start_time=start_time,
                    )
            finally:
                conn.close()

            # 3. On-the-fly enriched feature materialization (uses chunked backtest_dataframe)
            dfs: List[pd.DataFrame] = []
            for src_path, local_path in local_paths:
                lower = src_path.lower()
                if lower.endswith(".csv"):
                    dfs.append(pd.read_csv(local_path))
                elif lower.endswith(".json"):
                    dfs.append(pd.read_json(local_path))
                else:
                    dfs.append(pd.read_parquet(local_path))
            df = pd.concat(dfs, ignore_index=True) if len(dfs) > 1 else dfs[0]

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


