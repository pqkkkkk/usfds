"""Pluggable policy registries for the Label Feedback Loop (P-02, ISS-070)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from usfds_core.domain.entities.enums import ValidationStatus
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig


@dataclass(frozen=True)
class PolicyParamSpec:
	"""Metadata schema describing one UI-configurable parameter of a feedback policy."""
	name: str
	label: str
	param_type: str  # "integer" | "number" | "select" | "boolean"
	default: Any
	min_value: Optional[float] = None
	max_value: Optional[float] = None
	options: Tuple[Dict[str, str], ...] = ()
	description: str = ""

	def to_dict(self) -> Dict[str, Any]:
		return {
			"name": self.name,
			"label": self.label,
			"param_type": self.param_type,
			"default": self.default,
			"min_value": self.min_value,
			"max_value": self.max_value,
			"options": [dict(o) for o in self.options],
			"description": self.description,
		}


@dataclass(frozen=True)
class PolicyDescriptor:
	"""Public catalog descriptor exposed via System Metadata API and rendered dynamically on Admin UI."""
	policy_key: str
	display_name: str
	description: str
	params_schema: Tuple[PolicyParamSpec, ...] = ()

	def to_dict(self) -> Dict[str, Any]:
		return {
			"policy_key": self.policy_key,
			"display_name": self.display_name,
			"description": self.description,
			"params_schema": [p.to_dict() for p in self.params_schema],
		}


@dataclass(frozen=True)
class FeedbackStats:
	"""Materialized 4-group statistics used to evaluate Hard ML Gates and Readiness Gate Policies."""
	has_completed_detection_job: bool
	validation_status: ValidationStatus | str
	total_raw_rows: int
	verified_fraud_count: int
	verified_legit_count: int
	open_case_count: int
	flagged_unsent_count: int
	allow_matured_count: int
	allow_unmatured_count: int
	fallback_labeled_count: int
	total_labeled_rows: int
	positive_count: int
	negative_count: int

	@property
	def verified_total(self) -> int:
		return int(self.verified_fraud_count) + int(self.verified_legit_count)

	@property
	def flagged_total(self) -> int:
		return self.verified_total + int(self.open_case_count) + int(self.flagged_unsent_count)

	@property
	def resolution_ratio(self) -> Optional[float]:
		total_flagged = self.flagged_total
		if total_flagged <= 0:
			return 1.0
		return self.verified_total / total_flagged

	def to_dict(self) -> Dict[str, Any]:
		val_status = (
			self.validation_status.value
			if hasattr(self.validation_status, "value")
			else str(self.validation_status)
		)
		return {
			"has_completed_detection_job": self.has_completed_detection_job,
			"validation_status": val_status,
			"total_raw_rows": self.total_raw_rows,
			"verified_fraud_count": self.verified_fraud_count,
			"verified_legit_count": self.verified_legit_count,
			"open_case_count": self.open_case_count,
			"flagged_unsent_count": self.flagged_unsent_count,
			"allow_matured_count": self.allow_matured_count,
			"allow_unmatured_count": self.allow_unmatured_count,
			"fallback_labeled_count": self.fallback_labeled_count,
			"total_labeled_rows": self.total_labeled_rows,
			"positive_count": self.positive_count,
			"negative_count": self.negative_count,
			"verified_total": self.verified_total,
			"flagged_total": self.flagged_total,
			"resolution_ratio": round(self.resolution_ratio, 4) if self.resolution_ratio is not None else None,
		}


@dataclass(frozen=True)
class ReadinessDecision:
	"""Combined outcome of Hard ML Gates and active IReadinessGatePolicy."""
	is_ready: bool
	hard_gate_passed: bool
	policy_passed: bool
	failed_reasons: List[str] = field(default_factory=list)


class IUnflaggedLabelPolicy(ABC):
	"""Strategy port defining how non-flagged ALLOW rows are labeled during feedback sync (BR-IV-04)."""
	policy_key: str
	display_name: str
	description: str
	params_schema: Tuple[PolicyParamSpec, ...] = ()

	@abstractmethod
	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		pass

	def descriptor(self) -> PolicyDescriptor:
		return PolicyDescriptor(
			policy_key=self.policy_key,
			display_name=self.display_name,
			description=self.description,
			params_schema=self.params_schema,
		)


class AssumeLegitAfterMaturityPolicy(IUnflaggedLabelPolicy):
	policy_key = "assume_legit_after_maturity"
	display_name = "Mặc định hợp lệ sau thời gian trưởng thành (ALLOW → 0)"
	description = (
		"Giao dịch ALLOW (không bị cảnh báo) sau đủ số ngày trưởng thành được gán nhãn 0 (hợp lệ); "
		"giao dịch chưa đủ trưởng thành được tạm loại."
	)
	params_schema = (
		PolicyParamSpec(
			name="maturity_days",
			label="Số ngày trưởng thành (maturity_days)",
			param_type="integer",
			default=0,
			min_value=0,
			max_value=365,
			description="Đặt 0 để gán nhãn ALLOW = 0 ngay sau khi phát hiện.",
		),
		PolicyParamSpec(
			name="maturity_reference",
			label="Mốc thời gian tính trưởng thành",
			param_type="select",
			default="tx_timestamp",
			options=(
				{"value": "tx_timestamp", "label": "Thời điểm giao dịch (tx_timestamp)"},
				{"value": "job_completed_at", "label": "Thời điểm hoàn tất phát hiện (job_completed_at)"},
			),
		),
	)

	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		raw_days = params.get("maturity_days", 0)
		if isinstance(raw_days, bool):
			raise ValueError("maturity_days phải là số nguyên >= 0.")
		try:
			maturity_days = int(raw_days)
		except (TypeError, ValueError) as exc:
			raise ValueError("maturity_days phải là số nguyên >= 0.") from exc
		if maturity_days < 0 or maturity_days > 365:
			raise ValueError("maturity_days phải nằm trong khoảng 0..365.")
		ref = str(params.get("maturity_reference", "tx_timestamp")).strip()
		if ref not in ("tx_timestamp", "job_completed_at"):
			raise ValueError("maturity_reference phải là 'tx_timestamp' hoặc 'job_completed_at'.")
		return {"maturity_days": maturity_days, "maturity_reference": ref}


class VerifiedOnlyPolicy(IUnflaggedLabelPolicy):
	policy_key = "verified_only"
	display_name = "Chỉ sử dụng nhãn đã điều tra xác minh (bỏ ALLOW)"
	description = (
		"Chỉ giữ các giao dịch đã đóng hồ sơ điều tra (RESOLVED_FRAUD / RESOLVED_LEGITIMATE); "
		"toàn bộ giao dịch ALLOW được loại bỏ."
	)
	params_schema = ()

	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		return {}


class DatasetFallbackOnlyPolicy(IUnflaggedLabelPolicy):
	policy_key = "dataset_fallback_only"
	display_name = "Ưu tiên nhãn điều tra + giữ nhãn gốc nếu tệp có sẵn"
	description = (
		"Ghi đè theo nhãn điều tra với các ca đã chốt, đồng thời giữ nhãn 0/1 gốc từ tệp "
		"cho nhóm ALLOW nếu tệp đầu vào có cột nhãn hợp lệ."
	)
	params_schema = ()

	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		return {}


class IReadinessGatePolicy(ABC):
	"""Strategy port deciding whether a synchronized Dataset(INFERENCE) transitions to READY (P-02)."""
	policy_key: str
	display_name: str
	description: str
	params_schema: Tuple[PolicyParamSpec, ...] = ()

	@abstractmethod
	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		pass

	@abstractmethod
	def evaluate(self, stats: FeedbackStats, params: Dict[str, Any]) -> ReadinessDecision:
		pass

	def descriptor(self) -> PolicyDescriptor:
		return PolicyDescriptor(
			policy_key=self.policy_key,
			display_name=self.display_name,
			description=self.description,
			params_schema=self.params_schema,
		)


class ThresholdRatioReadinessPolicy(IReadinessGatePolicy):
	policy_key = "threshold_ratio"
	display_name = "Ngưỡng số ca xác minh tối thiểu & tỷ lệ giải quyết cảnh báo"
	description = (
		"Cho phép huấn luyện khi đạt số ca đã xác minh tối thiểu và tỷ lệ cảnh báo đã giải quyết "
		"trên tổng số cảnh báo đạt ngưỡng quy định."
	)
	params_schema = (
		PolicyParamSpec(
			name="min_verified_cases",
			label="Số ca đã xác minh tối thiểu",
			param_type="integer",
			default=1,
			min_value=0,
			max_value=100000,
		),
		PolicyParamSpec(
			name="min_resolution_ratio",
			label="Tỷ lệ cảnh báo đã giải quyết tối thiểu (0.0 – 1.0)",
			param_type="number",
			default=0.8,
			min_value=0.0,
			max_value=1.0,
		),
	)

	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		raw_min = params.get("min_verified_cases", 1)
		if isinstance(raw_min, bool):
			raise ValueError("min_verified_cases phải là số nguyên >= 0.")
		try:
			min_verified = int(raw_min)
		except (TypeError, ValueError) as exc:
			raise ValueError("min_verified_cases phải là số nguyên >= 0.") from exc
		if min_verified < 0:
			raise ValueError("min_verified_cases phải >= 0.")

		raw_ratio = params.get("min_resolution_ratio", 0.8)
		if isinstance(raw_ratio, bool):
			raise ValueError("min_resolution_ratio phải nằm trong [0.0, 1.0].")
		try:
			min_ratio = float(raw_ratio)
		except (TypeError, ValueError) as exc:
			raise ValueError("min_resolution_ratio phải nằm trong [0.0, 1.0].") from exc
		if not (0.0 <= min_ratio <= 1.0):
			raise ValueError("min_resolution_ratio phải nằm trong khoảng 0.0 đến 1.0.")

		return {"min_verified_cases": min_verified, "min_resolution_ratio": min_ratio}

	def evaluate(self, stats: FeedbackStats, params: Dict[str, Any]) -> ReadinessDecision:
		norm = self.validate_params(params)
		min_verified = norm["min_verified_cases"]
		min_ratio = norm["min_resolution_ratio"]
		reasons: List[str] = []

		if stats.verified_total < min_verified:
			reasons.append(
				f"Chưa đủ số ca điều tra xác minh ({stats.verified_total}/{min_verified} ca)."
			)

		flagged_total = stats.flagged_total
		if flagged_total > 0:
			ratio = stats.verified_total / flagged_total
			if ratio + 1e-9 < min_ratio:
				reasons.append(
					f"Tỷ lệ cảnh báo đã giải quyết ({ratio * 100:.0f}%, "
					f"{stats.verified_total}/{flagged_total}) chưa đạt ngưỡng {min_ratio * 100:.0f}%."
				)

		passed = len(reasons) == 0
		return ReadinessDecision(is_ready=passed, hard_gate_passed=True, policy_passed=passed, failed_reasons=reasons)


class StrictAllResolvedReadinessPolicy(IReadinessGatePolicy):
	policy_key = "strict_all_resolved"
	display_name = "Bắt buộc đóng toàn bộ cảnh báo (0 Open Case, 0 Unsent)"
	description = (
		"Chỉ chuyển sang Sẵn sàng khi toàn bộ giao dịch bị gắn cờ đã được gửi điều tra và đóng "
		"(không còn hồ sơ mở hay cảnh báo chưa xử lý)."
	)
	params_schema = ()

	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		return {}

	def evaluate(self, stats: FeedbackStats, params: Dict[str, Any]) -> ReadinessDecision:
		reasons: List[str] = []
		if stats.open_case_count > 0:
			reasons.append(f"Còn {stats.open_case_count} hồ sơ điều tra đang mở chưa chốt phán quyết.")
		if stats.flagged_unsent_count > 0:
			reasons.append(f"Còn {stats.flagged_unsent_count} cảnh báo bị gắn cờ chưa gửi sang điều tra.")
		if stats.verified_total == 0:
			reasons.append("Cần tối thiểu 1 hồ sơ điều tra đã đóng phán quyết.")
		passed = len(reasons) == 0
		return ReadinessDecision(is_ready=passed, hard_gate_passed=True, policy_passed=passed, failed_reasons=reasons)


class VerifiedCountOnlyReadinessPolicy(IReadinessGatePolicy):
	policy_key = "verified_count_only"
	display_name = "Chỉ yêu cầu đạt số lượng ca xác minh tối thiểu"
	description = "Chỉ kiểm tra tổng số hồ sơ đã đóng phán quyết đạt ngưỡng tối thiểu, bỏ qua tỷ lệ mở."
	params_schema = (
		PolicyParamSpec(
			name="min_verified_cases",
			label="Số ca đã xác minh tối thiểu",
			param_type="integer",
			default=1,
			min_value=1,
			max_value=100000,
		),
	)

	def validate_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
		raw_min = params.get("min_verified_cases", 1)
		if isinstance(raw_min, bool):
			raise ValueError("min_verified_cases phải là số nguyên >= 1.")
		try:
			min_verified = int(raw_min)
		except (TypeError, ValueError) as exc:
			raise ValueError("min_verified_cases phải là số nguyên >= 1.") from exc
		if min_verified < 1:
			raise ValueError("min_verified_cases phải >= 1.")
		return {"min_verified_cases": min_verified}

	def evaluate(self, stats: FeedbackStats, params: Dict[str, Any]) -> ReadinessDecision:
		norm = self.validate_params(params)
		min_verified = norm["min_verified_cases"]
		reasons: List[str] = []
		if stats.verified_total < min_verified:
			reasons.append(f"Chưa đạt tối thiểu {stats.verified_total}/{min_verified} ca đã xác minh.")
		passed = len(reasons) == 0
		return ReadinessDecision(is_ready=passed, hard_gate_passed=True, policy_passed=passed, failed_reasons=reasons)


class UnflaggedLabelPolicyRegistry:
	"""Registry of pluggable IUnflaggedLabelPolicy implementations (P-02)."""

	def __init__(self) -> None:
		self._policies: Dict[str, IUnflaggedLabelPolicy] = {}

	def register(self, policy: IUnflaggedLabelPolicy) -> None:
		self._policies[policy.policy_key] = policy

	def unregister(self, policy_key: str) -> None:
		self._policies.pop(policy_key, None)

	def get(self, policy_key: str) -> IUnflaggedLabelPolicy:
		policy = self._policies.get(policy_key)
		if policy is None:
			allowed = ", ".join(sorted(self._policies))
			raise ValueError(f"Unflagged label policy '{policy_key}' không hợp lệ. Cho phép: {allowed}.")
		return policy

	def list_descriptors(self) -> List[PolicyDescriptor]:
		return [p.descriptor() for p in self._policies.values()]


class ReadinessGatePolicyRegistry:
	"""Registry of pluggable IReadinessGatePolicy implementations (P-02)."""

	def __init__(self) -> None:
		self._policies: Dict[str, IReadinessGatePolicy] = {}

	def register(self, policy: IReadinessGatePolicy) -> None:
		self._policies[policy.policy_key] = policy

	def unregister(self, policy_key: str) -> None:
		self._policies.pop(policy_key, None)

	def get(self, policy_key: str) -> IReadinessGatePolicy:
		policy = self._policies.get(policy_key)
		if policy is None:
			allowed = ", ".join(sorted(self._policies))
			raise ValueError(f"Readiness policy '{policy_key}' không hợp lệ. Cho phép: {allowed}.")
		return policy

	def list_descriptors(self) -> List[PolicyDescriptor]:
		return [p.descriptor() for p in self._policies.values()]


UNFLAGGED_POLICY_REGISTRY = UnflaggedLabelPolicyRegistry()
UNFLAGGED_POLICY_REGISTRY.register(AssumeLegitAfterMaturityPolicy())
UNFLAGGED_POLICY_REGISTRY.register(VerifiedOnlyPolicy())
UNFLAGGED_POLICY_REGISTRY.register(DatasetFallbackOnlyPolicy())

READINESS_POLICY_REGISTRY = ReadinessGatePolicyRegistry()
READINESS_POLICY_REGISTRY.register(ThresholdRatioReadinessPolicy())
READINESS_POLICY_REGISTRY.register(StrictAllResolvedReadinessPolicy())
READINESS_POLICY_REGISTRY.register(VerifiedCountOnlyReadinessPolicy())


def evaluate_hard_ml_gates(
	stats: FeedbackStats,
	policy_config: FeedbackPolicyConfig,
) -> List[str]:
	"""Mandatory ML viability gates that ALWAYS apply regardless of readiness policy."""
	reasons: List[str] = []
	if not stats.has_completed_detection_job:
		reasons.append("Tập dữ liệu Inference chưa có tác vụ phát hiện (DetectionJob COMPLETED).")

	val_str = (
		stats.validation_status.value
		if hasattr(stats.validation_status, "value")
		else str(stats.validation_status)
	).upper()
	if val_str == ValidationStatus.FAILED.value:
		reasons.append("Kiểm định chất lượng dữ liệu (SUC-04) thất bại (FAILED).")

	if stats.total_labeled_rows < policy_config.min_labeled_rows:
		reasons.append(
			f"Số dòng có nhãn ({stats.total_labeled_rows}) nhỏ hơn ngưỡng tối thiểu ({policy_config.min_labeled_rows})."
		)
	if stats.positive_count < policy_config.min_positive_samples:
		reasons.append(
			f"Số mẫu gian lận (nhãn 1 = {stats.positive_count}) nhỏ hơn ngưỡng tối thiểu ({policy_config.min_positive_samples})."
		)
	if stats.negative_count < policy_config.min_negative_samples:
		reasons.append(
			f"Số mẫu hợp lệ (nhãn 0 = {stats.negative_count}) nhỏ hơn ngưỡng tối thiểu ({policy_config.min_negative_samples})."
		)
	return reasons


def evaluate_readiness(
	stats: FeedbackStats,
	policy_config: FeedbackPolicyConfig,
) -> ReadinessDecision:
	"""Evaluate Hard ML Gates followed by the configured IReadinessGatePolicy."""
	hard_reasons = evaluate_hard_ml_gates(stats, policy_config)
	policy = READINESS_POLICY_REGISTRY.get(policy_config.readiness_policy)
	policy_decision = policy.evaluate(stats, policy_config.readiness_params)

	hard_passed = len(hard_reasons) == 0
	policy_passed = policy_decision.policy_passed
	all_reasons = [*hard_reasons, *policy_decision.failed_reasons]
	return ReadinessDecision(
		is_ready=bool(hard_passed and policy_passed),
		hard_gate_passed=hard_passed,
		policy_passed=policy_passed,
		failed_reasons=all_reasons,
	)


__all__ = [
	"AssumeLegitAfterMaturityPolicy",
	"DatasetFallbackOnlyPolicy",
	"FeedbackStats",
	"IReadinessGatePolicy",
	"IUnflaggedLabelPolicy",
	"PolicyDescriptor",
	"PolicyParamSpec",
	"READINESS_POLICY_REGISTRY",
	"ReadinessDecision",
	"ReadinessGatePolicyRegistry",
	"StrictAllResolvedReadinessPolicy",
	"ThresholdRatioReadinessPolicy",
	"UNFLAGGED_POLICY_REGISTRY",
	"UnflaggedLabelPolicyRegistry",
	"VerifiedCountOnlyReadinessPolicy",
	"VerifiedOnlyPolicy",
	"evaluate_hard_ml_gates",
	"evaluate_readiness",
]
