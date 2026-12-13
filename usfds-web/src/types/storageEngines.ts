export type MaintenanceStatus = 'IDLE' | 'DRAINING' | 'MIGRATING' | 'FAILED';

export type StorageEngineDomain = 'olap' | 'graph';

export type StorageSyncMode = 'incremental' | 'full_rebuild';

export interface ActiveWorkloadSummaryData {
	training_runs: number;
	detection_jobs: number;
	ingestion_runs: number;
	label_feedback_jobs: number;
	olap_sync_jobs?: number;
	graph_sync_jobs?: number;
	total: number;
}

export interface MigrationProgressData {
	total_projects: number;
	total_jobs: number;
	synced_jobs: number;
	pending_jobs: number;
	syncing_jobs: number;
	failed_jobs: number;
}

export interface MaintenanceStatusData {
	status: MaintenanceStatus;
	is_maintenance_active: boolean;
	migration_id: string | null;
	domain: string | null;
	source_engine_id: string | null;
	target_engine_id: string | null;
	sync_mode: string;
	include_archived: boolean;
	reason: string | null;
	error_message: string | null;
	started_by: string | null;
	started_at: string | null;
	drain_completed_at: string | null;
	completed_at: string | null;
	updated_at: string | null;
	active_workloads: ActiveWorkloadSummaryData;
	progress: MigrationProgressData;
	active_olap_engine_id: string;
	active_graph_engine_id: string;
}

export interface StorageEngineOptionData {
	engine_id: string;
	display_name: string;
	requires_sync: boolean;
	available: boolean;
	unavailable_reason: string | null;
}

export interface SyncOverviewCounts {
	synced: number;
	pending: number;
	syncing: number;
	failed: number;
}

export interface ProjectSyncOverview {
	project_id: string;
	project_name: string;
	status: string;
	total_completed_jobs: number;
	by_engine: Record<string, SyncOverviewCounts>;
}

export interface SyncOverviewData {
	total_projects: number;
	total_completed_jobs: number;
	by_engine: Record<string, SyncOverviewCounts>;
	projects: ProjectSyncOverview[];
}

export interface ClickHouseConfigView {
	host: string;
	port: number;
	username: string;
	database: string;
	secure: boolean;
	has_secret: boolean;
}

export interface OlapEngineDomainConfig {
	active_engine_id: string;
	sync_auto: boolean;
	sync_batch_size: number;
	stale_sync_timeout_minutes: number;
	clickhouse: ClickHouseConfigView;
	engines: StorageEngineOptionData[];
	sync_overview: SyncOverviewData;
}

export interface ApacheAgeConfigView {
	graph_name: string;
	use_primary_db: boolean;
	masked_db_url: string | null;
	has_secret: boolean;
}

export interface GraphEngineDomainConfig {
	active_engine_id: string;
	sync_auto: boolean;
	sync_batch_size: number;
	stale_sync_timeout_minutes: number;
	cache_max_entries: number;
	cache_ttl_seconds: number;
	buffer_pool_mb: number;
	super_node_degree: number;
	apache_age: ApacheAgeConfigView;
	engines: StorageEngineOptionData[];
	sync_overview: SyncOverviewData;
}

export interface DeploymentInfoData {
	dispatch_backend: string;
	auth_mode: string;
	has_encryption_key: boolean;
	client_server_recommended: boolean;
}

export interface StorageEnginesConfigData {
	olap: OlapEngineDomainConfig;
	graph: GraphEngineDomainConfig;
	maintenance: MaintenanceStatusData;
	deployment: DeploymentInfoData;
}

export interface StorageEngineTestResult {
	ok: boolean;
	engine_id: string;
	domain: string;
	message: string;
	latency_ms: number | null;
}

export interface UpdateStorageEngineConfigPayload {
	domain: StorageEngineDomain;
	config: Record<string, unknown>;
	secret?: Record<string, unknown>;
}

export interface TestStorageEngineConnectionPayload {
	domain: StorageEngineDomain;
	engine_id: string;
	config?: Record<string, unknown>;
	secret?: Record<string, unknown>;
}

export interface StartStorageMigrationPayload {
	domain: StorageEngineDomain;
	target_engine_id: string;
	config?: Record<string, unknown>;
	secret?: Record<string, unknown>;
	sync_mode: StorageSyncMode;
	include_archived: boolean;
	reason?: string;
}
