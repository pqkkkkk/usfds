export type ColumnCategory = 'CORE' | 'DOMAIN';

export type ColumnMlRole = 'FEATURE' | 'IDENTIFIER' | 'TIMESTAMP' | 'LABEL';

export type LogicalDataType = 'NUMERIC' | 'STRING' | 'BOOLEAN' | 'DATETIME';

export interface SystemColumnMetadata {
	metadata_id: string;
	column_key: string;
	display_name: string;
	category: ColumnCategory;
	logical_type: LogicalDataType;
	is_required: boolean;
	ml_role: ColumnMlRole;
	aliases: string[];
	description?: string | null;
	is_active: boolean;
	display_order: number;
	created_at?: string | null;
	updated_at?: string | null;
}

export interface CreateSystemColumnPayload {
	column_key: string;
	display_name: string;
	logical_type: LogicalDataType;
	is_required: boolean;
	ml_role: ColumnMlRole;
	aliases: string[];
	description?: string | null;
	is_active?: boolean;
	display_order?: number;
}

export interface UpdateSystemColumnPayload {
	column_key?: string;
	display_name?: string;
	logical_type?: LogicalDataType;
	is_required?: boolean;
	ml_role?: ColumnMlRole;
	aliases?: string[];
	description?: string | null;
	is_active?: boolean;
	display_order?: number;
}


export interface PolicyParamOption {
	value: string;
	label: string;
}

export interface FeedbackPolicyParamSpec {
	name: string;
	label: string;
	param_type: 'integer' | 'number' | 'int' | 'float' | 'boolean' | 'string' | 'select' | string;
	default?: string | number | boolean | null;
	min_value?: number | null;
	max_value?: number | null;
	options?: PolicyParamOption[];
	description?: string;
}

export interface FeedbackPolicyDescriptor {
	policy_key: string;
	display_name: string;
	description: string;
	params_schema: FeedbackPolicyParamSpec[];
}

export interface LabelFeedbackPolicyConfig {
	unflagged_policy: string;
	unflagged_params: Record<string, string | number | boolean | null>;
	readiness_policy: string;
	readiness_params: Record<string, string | number | boolean | null>;
	min_labeled_rows: number;
	min_positive_samples: number;
	min_negative_samples: number;
	debounce_seconds: number;
	allow_manual_promote: boolean;
}

export type UpdateLabelFeedbackPolicyPayload = LabelFeedbackPolicyConfig;

export interface LabelFeedbackPolicyResponse {
	config: LabelFeedbackPolicyConfig;
	available_unflagged_policies: FeedbackPolicyDescriptor[];
	available_readiness_policies: FeedbackPolicyDescriptor[];
	updated_at?: string | null;
	updated_by?: string | null;
}
