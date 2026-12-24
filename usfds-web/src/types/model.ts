/**
 * Model Training, Registry, and Evaluation Types
 */
import type { ResourceOwner } from './api';

export type ExecutionType = 'BUILTIN' | 'SCRIPT' | 'DOCKER_IMAGE';

export type ModelStatus = 'ACTIVE' | 'ARCHIVED';

export type ModelVersionStatus = 'DRAFT' | 'CANDIDATE' | 'APPROVED' | 'DEPRECATED' | 'ARCHIVED';

export type TrainingRunStatus = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELLED';

export type ModelFramework = 'scikit-learn' | 'xgboost' | 'lightgbm' | 'pytorch' | 'pyg' | 'onnx' | string;

export type DataModality = 'tabular' | 'sequence' | 'matrix_2d' | 'graph';

export type DataFormat = 'parquet' | 'csv';

export interface HyperparameterPropertySchema {
	type?: 'integer' | 'number' | 'string' | 'boolean' | 'int' | 'float';
	default?: any;
	minimum?: number;
	maximum?: number;
	min?: number;
	max?: number;
	enum?: any[];
	description?: string;
	ui_group?: 'basic' | 'advanced';
}

export interface TrainingImputationConfig {
	numeric_strategy: 'median' | 'mean' | 'constant';
	numeric_fill_value?: number;
	categorical_strategy: 'most_frequent' | 'constant';
	categorical_fill_value?: string;
}

export interface TrainingOutlierClippingConfig {
	enabled: boolean;
	lower_percentile: number;
	upper_percentile: number;
}

export interface TrainingDimReductionConfig {
	method: 'none' | 'pca' | 'select_k_best_mi' | 'select_k_best_f2' | 'rfe' | string;
	n_components: number;
	k_features: number;
}

export interface TrainingResamplingConfig {
	method:
		| 'none'
		| 'smote'
		| 'adasyn'
		| 'random_undersampling'
		| 'tomek_links'
		| 'smote_tomek'
		| 'smote_enn'
		| string;
	sampling_strategy: number | string;
	random_state?: number;
}

export interface TrainingValidationConfig {
	val_ratio: number;
	early_stopping_patience?: number | null;
}

export interface TrainingPreprocessingConfig {
	imputation: TrainingImputationConfig;
	outlier_clipping: TrainingOutlierClippingConfig;
	scaler: 'none' | 'standard' | 'minmax' | 'robust' | 'log1p' | string;
	categorical_encoder: 'one_hot' | 'ordinal' | 'binary' | string;
	max_categories: number;
	dim_reduction: TrainingDimReductionConfig;
	resampling: TrainingResamplingConfig;
	validation: TrainingValidationConfig;
}

export interface TrainingCapabilities {
	supports_builtin_preprocessing: boolean;
	supports_resampling: boolean;
	supports_early_stopping: boolean;
	resampling_disabled_reason?: string | null;
}

export interface ArtifactColumnInfo {
	name: string;
	duckdb_type: string;
	logical_type: string;
	is_non_ml: boolean;
	is_selectable: boolean;
}

export interface ArtifactColumnsResponse {
	artifact_id: string;
	dataset_id: string;
	pipeline_stage: string;
	columns: ArtifactColumnInfo[];
	non_ml_columns: string[];
}

export interface ModelPluginManifest {
	model_name: string;
	display_name?: string | null;
	description?: string | null;
	framework?: ModelFramework;
	data_modality?: DataModality;
	data_format?: DataFormat;
	entrypoint?: string;
	required_columns?: string[];
	default_hyperparameters?: Record<string, any>;
	dry_run_hyperparameters?: Record<string, any>;
	hyperparameter_schema?: Record<string, any>;
}

export interface ModelResponse {
	model_id: string;
	project_id?: string | null;
	user_id?: string | null;
	owner?: ResourceOwner | null;
	model_name: string;
	display_name?: string | null;
	description?: string | null;
	execution_type: ExecutionType | string;
	entrypoint_uri?: string | null;
	hyperparameter_schema?: Record<string, any> | null;
	default_hyperparameters?: Record<string, any> | null;
	training_capabilities?: TrainingCapabilities | null;
	default_preprocessing_config?: TrainingPreprocessingConfig | null;
	risk_level?: string | null;
	github_repo?: string | null;
	status?: ModelStatus;
	archived_at?: string | null;
	created_at: string;
	updated_at?: string | null;
}

export interface ModelVersionResponse {
	version_id: string;
	model_id: string;
	project_id?: string | null;
	user_id?: string | null;
	owner?: ResourceOwner | null;
	run_id?: string | null;
	semver: string;
	artifact_uri: string;
	description?: string | null;
	artifact_size_mb?: number | null;
	checksum_sha256?: string | null;
	framework?: string | null;
	decision_threshold: number;
	status: ModelVersionStatus | string;
	archived_at?: string | null;
	archived_from_status?: ModelVersionStatus | string | null;
	registered_by?: string | null;
	registered_at: string;
}

import type { CardMetricsMeta, PrecisionAtKEntry, RecommendedThresholds } from './metrics';

export interface ConfusionMatrixData {
	tn: number;
	fp: number;
	fn: number;
	tp: number;
}

export interface ThresholdGridPoint {
	threshold: number;
	precision: number;
	recall: number;
	f1_score: number;
	f2_score: number;
	accuracy: number;
	mcc?: number;
	tp: number;
	fp: number;
	fn: number;
	tn: number;
}

export interface RocCurveData {
	fpr: number[];
	tpr: number[];
	thresholds?: number[];
}

export interface PrCurveData {
	precision: number[];
	recall: number[];
}

export interface TrainingCustomMetrics {
	accuracy?: number;
	precision?: number;
	recall?: number;
	f1_score?: number;
	f2_score?: number;
	mcc?: number;
	best_mcc?: number;
	roc_auc?: number | null;
	pr_auc?: number | null;
	precision_at_100?: number | null;
	precision_at_0_2_recall?: number | null;
	precision_at_k?: Record<string, PrecisionAtKEntry> | null;
	auc_pr_card?: number | null;
	cp_at_100?: number | null;
	card_precision_at_k?: Record<string, PrecisionAtKEntry> | null;
	card_metrics_meta?: CardMetricsMeta | null;
	pr_curve_card?: PrCurveData | null;
	confusion_matrix?: ConfusionMatrixData;
	threshold_tuning_grid?: ThresholdGridPoint[];
	recommended_thresholds?: RecommendedThresholds;
	roc_curve?: RocCurveData | null;
	pr_curve?: PrCurveData | null;
	[key: string]: any;
}

export interface TrainingRunComputeMetadata {
	requested_target?: string | null;
	resolved_target?: string | null;
	resource_tier?: 'cpu' | 'gpu' | string | null;
	selection_reason?: string | null;
	provider?: string | null;
}

export interface ComputeTargetOption {
	target_id: string;
	display_name: string;
	provider_type: 'auto' | 'local' | 'remote' | string;
	available: boolean;
	reason?: string | null;
	resource_tiers: string[];
}

export interface ComputeRecommendation {
	requested_target: string;
	resolved_target: string;
	resource_tier: 'cpu' | 'gpu' | string;
	provider?: string | null;
	selection_reason: string;
}

export interface ComputeTargetsResponse {
	targets: ComputeTargetOption[];
	recommendation: ComputeRecommendation;
}

export interface TrainingRunResponse {
	run_id: string;
	project_id?: string | null;
	user_id?: string | null;
	owner?: ResourceOwner | null;
	model_id?: string | null;
	version_id?: string | null;
	dataset_artifact_id?: string | null;
	run_name: string;
	status: TrainingRunStatus | string;
	accuracy?: number | null;
	precision_score?: number | null;
	recall_score?: number | null;
	f1_score?: number | null;
	loss?: number | null;
	default_threshold: number;
	recommended_threshold?: number | null;
	hyperparameters?: Record<string, any> | null;
	preprocessing_config?: TrainingPreprocessingConfig | null;
	selected_features?: string[] | null;
	custom_metrics?: TrainingCustomMetrics | null;
	compute_target?: string | null;
	external_job_id?: string | null;
	compute_metadata?: TrainingRunComputeMetadata | null;
	error_message?: string | null;
	created_by?: string | null;
	started_at?: string | null;
	completed_at?: string | null;
	duration_seconds?: number | null;
	logs_path?: string | null;
	metrics_path?: string | null;
	eval_predictions_path?: string | null;
	created_at: string;
}

export interface RegisterPluggedModelRequest {
	model_artifact_path?: string;
	zip_base64?: string;
	user_id?: string;
	project_id?: string;
	manifest_override?: ModelPluginManifest;
}

export interface StartTrainingRunRequest {
	model_id: string;
	dataset_artifact_id: string;
	project_id?: string;
	hyperparameters?: Record<string, any>;
	preprocessing_config?: TrainingPreprocessingConfig | null;
	selected_features?: string[] | null;
	compute_target?: string;
	run_name?: string;
	created_by?: string;
}

export interface ActivateModelVersionRequest {
	decision_threshold?: number;
	description?: string;
}

// Legacy compatibility exports
export type JobStatus = TrainingRunStatus;
export interface ModelMetrics {
	roc_auc: number;
	pr_auc: number;
	f1_score: number;
	precision: number;
	recall: number;
	mcc?: number;
	best_mcc?: number;
	precision_at_100?: number | null;
	cp_at_100?: number | null;
}
export interface ModelTrainingJob {
	id: string;
	projectId: string;
	modelName: string;
	version: string;
	framework: ModelFramework;
	datasetArtifactId: string;
	hyperparameters: Record<string, any>;
	status: JobStatus;
	metrics?: ModelMetrics;
	createdAt: string;
	completedAt?: string;
}

export interface ModelLineageNode {
	id: string;
	node_type: 'DATASET_ARTIFACT' | 'TRAINING_RUN' | 'MODEL_VERSION' | string;
	stage: string;
	label: string;
	created_at: string;
	parent_id: string | null;
	dataset_id?: string | null;
	metadata: Record<string, unknown>;
}

export interface ModelLineageEdge {
	source: string;
	target: string;
}

export interface ModelLineageGraph {
	root_version_id?: string | null;
	root_run_id?: string | null;
	nodes: ModelLineageNode[];
	edges: ModelLineageEdge[];
}

export interface CompareTrainingRunsRequest {
	project_id: string;
	run_ids: string[];
}

export interface ComparableArtifactSummary {
	artifact_id: string;
	dataset_id?: string | null;
	dataset_name?: string | null;
	pipeline_stage?: string | null;
	row_count?: number | null;
	column_count?: number | null;
}

export interface ComparableTrainingRunItem {
	run_id: string;
	run_name: string;
	model_id?: string | null;
	model_name?: string | null;
	display_name?: string | null;
	framework?: string | null;
	version_semver?: string | null;
	dataset_artifact_id?: string | null;
	dataset_name?: string | null;
	duration_seconds?: number | null;
	created_at: string;
	default_threshold: number;
	recommended_threshold?: number | null;
	hyperparameters?: Record<string, unknown> | null;
	preprocessing_config?: TrainingPreprocessingConfig | null;
	selected_features?: string[] | null;
	custom_metrics?: TrainingCustomMetrics | null;
}

export interface CompareTrainingRunsResponse {
	same_dataset_artifact: boolean;
	dataset_artifacts_summary: Record<string, ComparableArtifactSummary>;
	runs: ComparableTrainingRunItem[];
}
