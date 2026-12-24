/**
 * Detection Jobs, Hybrid Inference Results, and Investigation Case types
 */

import type { ResourceOwner } from './api';

export type DetectionJobStatusType = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED';
export type DetectionDecisionAction = 'REJECT' | 'REVIEW' | 'ALLOW';
export type DetectionActionFilter = 'ALL' | 'FLAGGED' | 'REJECT' | 'REVIEW' | 'ALLOW';
export type ModelAggregationMode =
	| 'WEIGHTED_AVERAGE'
	| 'THRESHOLD_CALIBRATED'
	| 'MAX_RISK'
	| 'MAJORITY_VOTING'
	| 'CHAMPION_CHALLENGER';
export type HybridDecisionMode =
	| 'PRIORITY_WATERFALL'
	| 'UNIFIED_RISK_SCORE'
	| 'MATRIX_2D'
	| 'RULE_AST_ONLY';
export type ModelRole = 'ACTIVE' | 'CHAMPION' | 'CHALLENGER';
export type RiskTier = 'LOW' | 'MEDIUM' | 'HIGH';

export interface DecisionModelEntry {
	model_version_id: string;
	model_name?: string | null;
	alias?: string | null;
	weight: number;
	threshold?: number | null;
	role: ModelRole;
}

export interface MajorityVotingConfig {
	min_votes?: number | null;
	quorum_ratio: number;
}

export interface UnifiedRiskScoreConfig {
	formula: 'weighted_blend' | 'additive_boost';
	alpha: number;
	beta: number;
	review_threshold: number;
	reject_threshold: number;
}

export interface Matrix2DConfig {
	ml_low_max: number;
	ml_high_min: number;
	rule_low_max: number;
	rule_high_min: number;
	matrix: Record<RiskTier, Record<RiskTier, DetectionDecisionAction>>;
}

export interface RuleAstOnlyConfig {
	fallback_on_no_rule: 'ALLOW' | 'ML_THRESHOLD';
	ml_fallback_threshold: number;
}

export interface AllowRulePolicyConfig {
	allow_ml_extreme_override: boolean;
	ml_override_threshold: number;
}

export interface DecisionPolicyConfig {
	models: DecisionModelEntry[];
	model_aggregation: ModelAggregationMode;
	hybrid_mode: HybridDecisionMode;
	use_rules: boolean;
	use_blacklist: boolean;
	ml_decision_threshold?: number | null;
	majority_voting?: MajorityVotingConfig;
	unified_risk?: UnifiedRiskScoreConfig;
	matrix_2d?: Matrix2DConfig;
	rule_ast_only?: RuleAstOnlyConfig;
	allow_rule_policy?: AllowRulePolicyConfig;
}

export interface ModelScoreBreakdownItem {
	model_version_id: string;
	model_name?: string | null;
	var_key?: string;
	role?: ModelRole | string;
	weight?: number;
	normalized_weight?: number;
	threshold?: number;
	raw_score: number;
	calibrated_score: number;
	triggered?: boolean;
}

export interface WatchlistHit {
	entity_type: string;
	entity_value: string;
	reason: string;
}

export interface DecisionEvidence {
	model_scores_breakdown: ModelScoreBreakdownItem[];
	rule_risk_score?: number | null;
	unified_risk_score?: number | null;
	watchlist_hit?: WatchlistHit | null;
	decision_trace?: Record<string, unknown> | null;
}
export type AlertSeverity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
export type InvestigationStatus =
	| 'PENDING'
	| 'IN_PROGRESS'
	| 'CONFIRMED_FRAUD'
	| 'FALSE_POSITIVE'
	| 'RESOLVED'
	| 'NEW'
	| 'UNDER_REVIEW'
	| 'DISMISSED';

export interface RuleTriggerBreakdownItem {
	rule_id: string;
	rule_code: string;
	rule_name: string;
	version_number: number;
	action: DetectionDecisionAction;
	hit_count: number;
	hit_rate: number;
}

export interface ScoreDistributionBin {
	bin?: string;
	lower?: number;
	upper?: number;
	count: number;
	flagged_count?: number;
}

export interface DetectionSummaryMetrics {
	input_source_type?: 'ARTIFACT' | 'FILE';
	target_artifact_id?: string;
	dataset_id?: string;
	dataset_name?: string;
	input_file_name?: string;
	original_file_path?: string;
	input_label?: string;
	model_id?: string;
	model_version_id?: string;
	model_name?: string;
	model_display_name?: string;
	semver?: string;
	artifact_uri?: string;
	default_threshold?: number;
	score_threshold?: number;
	use_rules?: boolean;
	active_rules_count?: number;
	has_model?: boolean;
	reject_count?: number;
	review_count?: number;
	allow_count?: number;
	flagged_count?: number;
	flagged_rate?: number;
	amount_at_risk?: number;
	rule_trigger_breakdown?: RuleTriggerBreakdownItem[];
	score_distribution?: ScoreDistributionBin[];
}

export interface StartDetectionJobRequest {
	project_id: string;
	target_artifact_id?: string | null;
	input_file_path?: string | null;
	model_version_id?: string | null;
	use_rules?: boolean;
	score_threshold?: number | null;
	decision_policy?: DecisionPolicyConfig | null;
	save_as_project_default?: boolean;
	job_name?: string | null;
	created_by?: string | null;
}

export interface DetectionJobResponse {
	job_id: string;
	project_id: string;
	user_id?: string | null;
	owner?: ResourceOwner | null;
	deployment_id?: string | null;
	target_artifact_id?: string | null;
	model_version_id?: string | null;
	job_name?: string | null;
	input_path: string;
	output_path?: string | null;
	score_threshold: number;
	use_rules: boolean;
	decision_policy?: DecisionPolicyConfig | null;
	status: DetectionJobStatusType;
	total_records?: number | null;
	fraud_records?: number | null;
	fraud_rate?: number | null;
	summary_metrics?: DetectionSummaryMetrics | null;
	execution_time_seconds?: number | null;
	error_message?: string | null;
	created_by?: string | null;
	created_at: string;
	started_at?: string | null;
	completed_at?: string | null;
}

export interface TriggeredRuleDetail {
	rule_id: string;
	rule_version_id: string;
	version_number: number;
	rule_code: string;
	rule_name: string;
	action: DetectionDecisionAction;
	risk_weight?: number | null;
	matched_clauses: string[];
}

export interface DetectionTransactionRecord {
	row_index: number;
	event_id: string;
	user_id: string;
	timestamp: string;
	amount: number;
	model_score: number;
	model_scores_breakdown?: ModelScoreBreakdownItem[];
	rule_risk_score?: number | null;
	unified_risk_score?: number | null;
	watchlist_hit?: WatchlistHit | null;
	decision_trace?: Record<string, unknown> | null;
	triggered_rules: string[];
	triggered_rule_details: TriggeredRuleDetail[];
	rule_action: DetectionDecisionAction;
	final_action: DetectionDecisionAction;
	is_flagged: boolean;
	case_id?: string | null;
	features: Record<string, unknown>;
}

export interface DetectionJobResultsResponse {
	job: DetectionJobResponse;
	total_filtered: number;
	transactions: DetectionTransactionRecord[];
	summary_metrics: DetectionSummaryMetrics;
}

export interface SendToInvestigationRequest {
	event_ids: string[];
	analyst_notes?: string | null;
}

export interface CaseDispatchResult {
	created_case_ids: string[];
	accepted_count: number;
	skipped_event_ids: string[];
}

export interface DetectionJob {
	id: string;
	projectId: string;
	name: string;
	type: 'BATCH' | 'STREAM';
	status: 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED';
	totalTransactions: number;
	flaggedCount: number;
	runtimeSeconds?: number;
	createdAt: string;
}

export interface FraudAlert {
	id: string;
	transactionId: string;
	timestamp: string;
	amount: number;
	currency: string;
	cardBin?: string;
	merchantCategory?: string;
	riskScore: number;
	severity: AlertSeverity;
	triggeredRules: string[];
	mlModelScore: number;
	status: InvestigationStatus;
	assignee?: string;
}
