import type { ConnectorType, DataSourceConnection } from '@/types/ingestion';

/** Flat editable draft of a data source connection (all values kept as strings in the form). */
export interface ConnectionDraft {
	name: string;
	connectorType: ConnectorType;
	// sql_database
	dialect: string;
	host: string;
	port: string;
	database: string;
	username: string;
	sslMode: string;
	schemaName: string;
	allowedTables: string;
	// external_s3
	bucket: string;
	endpointUrl: string;
	region: string;
	allowedPrefix: string;
	accessKey: string;
	pathStyle: boolean;
	// write-only secret (SQL password / S3 secret key); never prefilled
	secret: string;
}

export const EMPTY_CONNECTION_DRAFT: ConnectionDraft = {
	name: '',
	connectorType: 'sql_database',
	dialect: 'postgresql',
	host: '',
	port: '5432',
	database: '',
	username: '',
	sslMode: 'require',
	schemaName: '',
	allowedTables: '',
	bucket: '',
	endpointUrl: '',
	region: '',
	allowedPrefix: '',
	accessKey: '',
	pathStyle: false,
	secret: '',
};

function str(value: unknown): string {
	return value === undefined || value === null ? '' : String(value);
}

export function splitList(raw: string): string[] {
	return raw
		.split(',')
		.map((item) => item.trim())
		.filter(Boolean);
}

/** Prefill a draft from a stored connection. The secret is never returned by the API, so it stays empty. */
export function draftFromConnection(conn: DataSourceConnection): ConnectionDraft {
	const cfg = conn.non_secret_config;
	const allowedTables = Array.isArray(cfg.allowed_tables) ? (cfg.allowed_tables as unknown[]).map(String).join(', ') : '';
	return {
		...EMPTY_CONNECTION_DRAFT,
		name: conn.name,
		connectorType: conn.connector_type === 'external_s3' ? 'external_s3' : 'sql_database',
		dialect: str(cfg.dialect) || 'postgresql',
		host: str(cfg.host),
		port: str(cfg.port),
		database: str(cfg.database),
		username: str(cfg.username),
		sslMode: str(cfg.ssl_mode) || 'require',
		schemaName: str(cfg.schema_name),
		allowedTables,
		bucket: str(cfg.bucket),
		endpointUrl: str(cfg.endpoint_url),
		region: str(cfg.region),
		allowedPrefix: str(cfg.allowed_prefix),
		accessKey: str(cfg.access_key),
		pathStyle: Boolean(cfg.path_style),
	};
}

export function buildNonSecretConfig(draft: ConnectionDraft): Record<string, unknown> {
	if (draft.connectorType === 'sql_database') {
		const isSqlite = draft.dialect === 'sqlite';
		return {
			dialect: draft.dialect,
			database: draft.database.trim(),
			allowed_tables: splitList(draft.allowedTables),
			...(draft.schemaName.trim() ? { schema_name: draft.schemaName.trim() } : {}),
			...(isSqlite
				? {}
				: {
					host: draft.host.trim(),
					port: Number(draft.port) || 5432,
					username: draft.username.trim(),
					ssl_mode: draft.sslMode,
				}),
		};
	}
	return {
		bucket: draft.bucket.trim(),
		allowed_prefix: draft.allowedPrefix.trim(),
		path_style: draft.pathStyle,
		...(draft.endpointUrl.trim() ? { endpoint_url: draft.endpointUrl.trim() } : {}),
		...(draft.region.trim() ? { region: draft.region.trim() } : {}),
		...(draft.accessKey.trim() ? { access_key: draft.accessKey.trim() } : {}),
	};
}

/** Secret payload only when the admin typed one; `undefined` keeps the stored secret on update. */
export function buildSecret(draft: ConnectionDraft): Record<string, string> | undefined {
	const value = draft.secret.trim();
	if (!value) {
		return undefined;
	}
	return draft.connectorType === 'sql_database' ? { password: value } : { secret_key: value };
}
