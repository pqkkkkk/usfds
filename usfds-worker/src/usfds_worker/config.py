import os
from dataclasses import dataclass
from typing import Optional

ALL_QUEUES = ("training", "batch_inference", "data_pipeline", "analytics")


def _require(name: str) -> str:
	value = os.getenv(name)
	if not value:
		raise RuntimeError(f"Environment variable {name} is required by usfds-worker")
	return value


@dataclass(frozen=True)
class WorkerSettings:
	db_url: str
	s3_endpoint_url: str
	s3_bucket: str
	s3_access_key: str
	s3_secret_key: str
	s3_region: str = "us-east-1"
	bullmq_schema: str = "bullmq"
	concurrency: int = 1
	batch_inference_concurrency: int = 1
	lock_duration_ms: int = 60_000
	enabled_queues: tuple[str, ...] = ALL_QUEUES
	graph_engine: str = "ladybug"
	age_db_url: Optional[str] = None
	age_graph_name: str = "usfds_graph"
	graph_sync_batch_size: int = 500
	graph_sync_auto: bool = True
	# Pluggable OLAP Analytic Engine (ISS-067)
	olap_engine: str = "duckdb"
	clickhouse_host: str = ""
	clickhouse_port: int = 8123
	clickhouse_user: str = "default"
	clickhouse_password: str = ""
	clickhouse_database: str = "usfds"
	clickhouse_secure: bool = False
	olap_sync_batch_size: int = 20_000
	olap_sync_auto: bool = True
	# Data source ingestion (ISS-070): same values as usfds-server so connection secrets decrypt identically
	credentials_encryption_key: Optional[str] = None
	jwt_secret: str = "dev-insecure-usfds-jwt-secret-change-in-prod"
	auth_mode: str = "local_auto"
	ingestion_allow_private_networks: bool = True
	ingestion_blocked_cidrs: str = "169.254.0.0/16,fe80::/10,127.0.0.0/8"
	ingestion_allow_sqlite: bool = False
	storage_engine_allow_loopback: bool = False

	@classmethod
	def from_env(cls) -> "WorkerSettings":
		queues = tuple(q.strip() for q in os.getenv("USFDS_WORKER_QUEUES", ",".join(ALL_QUEUES)).split(",") if q.strip())
		unknown = [q for q in queues if q not in ALL_QUEUES]
		if unknown or not queues:
			raise RuntimeError(f"USFDS_WORKER_QUEUES has unknown queue(s) {unknown}; allowed: {', '.join(ALL_QUEUES)}")
		return cls(
			db_url=_require("USFDS_DB_URL"),
			s3_endpoint_url=_require("USFDS_S3_ENDPOINT_URL"),
			s3_bucket=os.getenv("USFDS_S3_BUCKET", "usfds"),
			s3_access_key=_require("USFDS_S3_ACCESS_KEY"),
			s3_secret_key=_require("USFDS_S3_SECRET_KEY"),
			s3_region=os.getenv("USFDS_S3_REGION", "us-east-1"),
			bullmq_schema=os.getenv("USFDS_BULLMQ_SCHEMA", "bullmq"),
			concurrency=max(1, int(os.getenv("USFDS_WORKER_CONCURRENCY", "1"))),
			batch_inference_concurrency=max(1, int(os.getenv("USFDS_WORKER_BATCH_INFERENCE_CONCURRENCY", "1"))),
			lock_duration_ms=int(os.getenv("USFDS_WORKER_LOCK_MS", "60000")),
			enabled_queues=queues,
			graph_engine=os.getenv("USFDS_GRAPH_ENGINE", "ladybug").strip().lower(),
			age_db_url=os.getenv("USFDS_AGE_DB_URL") or None,
			age_graph_name=os.getenv("USFDS_AGE_GRAPH_NAME", "usfds_graph"),
			graph_sync_batch_size=int(os.getenv("USFDS_GRAPH_SYNC_BATCH_SIZE", "500")),
			graph_sync_auto=os.getenv("USFDS_GRAPH_SYNC_AUTO", "true").lower() == "true",
			olap_engine=os.getenv("USFDS_OLAP_ENGINE", "duckdb").strip().lower(),
			clickhouse_host=os.getenv("USFDS_CLICKHOUSE_HOST", "").strip(),
			clickhouse_port=int(os.getenv("USFDS_CLICKHOUSE_PORT", "8123")),
			clickhouse_user=os.getenv("USFDS_CLICKHOUSE_USER", "default"),
			clickhouse_password=os.getenv("USFDS_CLICKHOUSE_PASSWORD", ""),
			clickhouse_database=os.getenv("USFDS_CLICKHOUSE_DATABASE", "usfds"),
			clickhouse_secure=os.getenv("USFDS_CLICKHOUSE_SECURE", "false").lower() == "true",
			olap_sync_batch_size=int(os.getenv("USFDS_OLAP_SYNC_BATCH_SIZE", "20000")),
			olap_sync_auto=os.getenv("USFDS_OLAP_SYNC_AUTO", "true").lower() == "true",
			credentials_encryption_key=os.getenv("USFDS_CREDENTIALS_ENCRYPTION_KEY") or None,
			jwt_secret=os.getenv("USFDS_JWT_SECRET", "dev-insecure-usfds-jwt-secret-change-in-prod"),
			auth_mode=os.getenv("USFDS_AUTH_MODE", "local_auto").lower(),
			ingestion_allow_private_networks=os.getenv("USFDS_INGESTION_ALLOW_PRIVATE_NETWORKS", "true").lower() == "true",
			ingestion_blocked_cidrs=os.getenv("USFDS_INGESTION_BLOCKED_CIDRS", "169.254.0.0/16,fe80::/10,127.0.0.0/8"),
			ingestion_allow_sqlite=os.getenv("USFDS_INGESTION_ALLOW_SQLITE", "false").lower() == "true",
			storage_engine_allow_loopback=os.getenv("USFDS_STORAGE_ENGINE_ALLOW_LOOPBACK", "false").lower() == "true",
		)
