/**
 * Pluggable data source ingestion contracts (ISS-070).
 * Mirror of usfds-server/src/usfds_server/schemas/ingestion_api_schemas.py.
 */

export type ConnectorType = 'sql_database' | 'external_s3';

export type WatermarkType = 'TIMESTAMP' | 'NUMERIC' | 'S3_LAST_MODIFIED';

export type IngestionRunStatus = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'NO_NEW_DATA' | 'FAILED';

export type ResourceSpec = Record<string, unknown>;

// --- Policy (system_settings["ingestion.policy"]) ---------------------------------------------------------
export interface IngestionPolicy {
	max_file_size_mb: number;
	pull_batch_size: number;
	max_pull_rows: number;
	connect_timeout_seconds: number;
	query_timeout_seconds: number;
	scheduler_enabled: boolean;
	default_watermark_lag_seconds: number;
	min_interval_minutes: number;
	default_interval_minutes: number;
	stale_run_timeout_minutes: number;
}

export type UpdateIngestionPolicyPayload = Partial<IngestionPolicy>;

// --- Connections ------------------------------------------------------------------------------------------
export interface DataSourceConnection {
	connection_id: string;
	project_id?: string | null;
	name: string;
	connector_type: string;
	non_secret_config: Record<string, unknown>;
	has_secret: boolean;
	is_active: boolean;
	created_at: string;
	updated_at: string;
}

export interface CreateDataSourcePayload {
	name: string;
	connector_type: ConnectorType;
	project_id?: string | null;
	non_secret_config: Record<string, unknown>;
	/** Write-only: never returned by any endpoint. */
	secret?: Record<string, unknown> | null;
}

export interface UpdateDataSourcePayload {
	name?: string;
	non_secret_config?: Record<string, unknown>;
	/** Omit to keep the stored secret. */
	secret?: Record<string, unknown> | null;
	is_active?: boolean;
}

export interface ConnectionTestResult {
	ok: boolean;
	message: string;
	latency_ms?: number | null;
}

// --- Resources / preview / pull ---------------------------------------------------------------------------
export interface SourceResource {
	name: string;
	kind: string;
	detail: Record<string, unknown>;
}

export interface SourcePreview {
	columns: string[];
	rows: Array<Record<string, unknown>>;
	truncated: boolean;
}

export interface PullPayload {
	project_id: string;
	connection_id: string;
	resource_spec: ResourceSpec;
	dataset_name?: string | null;
	display_name?: string | null;
	description?: string | null;
	contains_pii?: boolean;
	data_classification?: string | null;
	watermark_column?: string | null;
	watermark_type?: WatermarkType | null;
	watermark_from?: string | null;
	watermark_to?: string | null;
	auto_detect?: boolean;
	model_version_id?: string | null;
	use_rules?: boolean;
	score_threshold?: number | null;
}

// --- Runs -------------------------------------------------------------------------------------------------
export interface IngestionRun {
	run_id: string;
	project_id: string;
	user_id: string;
	source_type: string;
	status: IngestionRunStatus;
	connection_id?: string | null;
	schedule_id?: string | null;
	idempotency_key?: string | null;
	watermark_from?: string | null;
	watermark_to?: string | null;
	dataset_id?: string | null;
	artifact_id?: string | null;
	rows_ingested: number;
	bytes_ingested: number;
	result_meta: Record<string, unknown>;
	error_message?: string | null;
	created_at: string;
	started_at?: string | null;
	finished_at?: string | null;
}

// --- Schedules --------------------------------------------------------------------------------------------
export interface IngestionSchedule {
	schedule_id: string;
	project_id: string;
	connection_id: string;
	name: string;
	resource_spec: ResourceSpec;
	watermark_column?: string | null;
	watermark_type?: WatermarkType | null;
	last_watermark?: string | null;
	interval_minutes: number;
	is_enabled: boolean;
	next_run_at: string;
	options: Record<string, unknown>;
}

export interface CreateSchedulePayload {
	project_id: string;
	connection_id: string;
	name: string;
	resource_spec: ResourceSpec;
	watermark_type: WatermarkType;
	watermark_column?: string | null;
	interval_minutes?: number | null;
	is_enabled?: boolean;
	dataset_name?: string | null;
	contains_pii?: boolean;
	data_classification?: string | null;
	auto_detect?: boolean;
}

export interface UpdateSchedulePayload {
	name?: string;
	resource_spec?: ResourceSpec;
	watermark_column?: string | null;
	interval_minutes?: number | null;
	is_enabled?: boolean;
	auto_detect?: boolean;
}

// --- Push API keys ----------------------------------------------------------------------------------------
export type IngestionApiKeyScope = 'ingest:push' | 'detection:trigger';

export interface IngestionApiKey {
	key_id: string;
	project_id: string;
	user_id: string;
	name: string;
	key_prefix: string;
	scopes: string[];
	is_active: boolean;
	expires_at?: string | null;
	last_used_at?: string | null;
	created_at: string;
}

export interface CreateApiKeyPayload {
	project_id: string;
	name: string;
	scopes?: IngestionApiKeyScope[];
	expires_at?: string | null;
}

/** POST response only: `api_key` is the plaintext key and is returned exactly once. */
export interface CreatedIngestionApiKey extends IngestionApiKey {
	api_key: string;
}
