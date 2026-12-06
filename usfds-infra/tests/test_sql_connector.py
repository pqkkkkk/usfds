import ipaddress
import os
import socket
from datetime import datetime, timedelta, timezone

import pyarrow.parquet as pq
import pytest
from sqlalchemy import Column, DateTime, Integer, MetaData, Numeric, String, Table, create_engine, insert

from usfds_core.domain.entities.enums import WatermarkType
from usfds_core.services.data_management.ingestion_ports import WatermarkWindow
from usfds_infra.ingestion import SqlDatabaseConnector, assert_host_allowed, assert_url_allowed, build_data_source_registry

BASE = datetime(2026, 12, 1, 0, 0, 0)


@pytest.fixture
def source_db(tmp_path):
	path = tmp_path / "bank.db"
	engine = create_engine(f"sqlite:///{path}")
	meta = MetaData()
	transactions = Table(
		"transactions",
		meta,
		Column("id", Integer, primary_key=True),
		Column("amount", Numeric(12, 2)),
		Column("note", String),
		Column("updated_at", DateTime),
	)
	users_secret = Table("users_secret", meta, Column("id", Integer, primary_key=True), Column("pw", String))
	# All NULL `note` in the first 20 rows, text afterwards.
	nulls = Table(
		"sparse",
		meta,
		Column("id", Integer, primary_key=True),
		Column("note", String),
		Column("score", Numeric(10, 3)),
	)
	meta.create_all(engine)
	with engine.begin() as conn:
		conn.execute(
			insert(transactions),
			[
				{"id": i, "amount": 10.5 + i, "note": f"n{i}", "updated_at": BASE + timedelta(hours=i)}
				for i in range(1, 51)
			],
		)
		conn.execute(insert(users_secret), [{"id": 1, "pw": "hunter2"}])
		conn.execute(
			insert(nulls),
			[{"id": i, "note": None if i <= 20 else f"v{i}", "score": None if i <= 20 else i / 7} for i in range(1, 31)],
		)
	engine.dispose()
	return str(path)


def _config(db_path, **overrides):
	config = {
		"dialect": "sqlite",
		"database": db_path,
		"allowed_tables": ["transactions", "sparse"],
		"connect_timeout_seconds": 5,
		"query_timeout_seconds": 30,
	}
	config.update(overrides)
	return config


def _extract(connector, config, spec, dest, watermark=None, max_bytes=10**8, max_rows=10**6, batch_size=10):
	return connector.extract_to_parquet(config, {}, spec, watermark, str(dest), max_bytes, max_rows, batch_size)


def test_sql_connector_enforces_whitelist_read_only_and_streams_parquet(source_db, tmp_path):
	connector = SqlDatabaseConnector(allow_sqlite=True)
	config = _config(source_db)

	assert connector.test_connection(config, {}).ok

	resources = connector.list_resources(config, {})
	assert sorted(r.name for r in resources) == ["sparse", "transactions"]
	assert all(r.kind == "table" for r in resources)
	assert "users_secret" not in [r.name for r in connector.list_resources(config, {}, name_filter="user")]
	assert [r.name for r in connector.list_resources(config, {}, name_filter="trans")] == ["transactions"]

	preview = connector.preview(config, {}, {"table": "transactions"}, limit=5)
	assert len(preview.rows) == 5 and preview.truncated
	assert preview.columns == ["id", "amount", "note", "updated_at"]
	assert isinstance(preview.rows[0]["updated_at"], str)
	assert isinstance(preview.rows[0]["amount"], float)

	# Full pull streamed in batches of 10.
	dest = tmp_path / "full.parquet"
	full = _extract(connector, config, {"table": "transactions"}, dest)
	assert full.row_count == 50
	assert pq.read_table(dest).num_rows == 50
	assert full.bytes_written == os.path.getsize(dest)

	# Incremental window (from, to] on a TIMESTAMP column.
	window = WatermarkWindow(
		column="updated_at",
		type=WatermarkType.TIMESTAMP,
		from_value=(BASE + timedelta(hours=10)).isoformat(),
		to_value=(BASE + timedelta(hours=30)).isoformat() + "Z",
	)
	dest2 = tmp_path / "window.parquet"
	res = _extract(connector, config, {"table": "transactions"}, dest2, watermark=window)
	assert res.row_count == 20
	assert pq.read_table(dest2).num_rows == 20
	assert res.max_watermark == (BASE + timedelta(hours=30)).isoformat()

	# NUMERIC watermark.
	numeric = WatermarkWindow(column="id", type=WatermarkType.NUMERIC, from_value="40")
	dest3 = tmp_path / "num.parquet"
	res = _extract(connector, config, {"table": "transactions"}, dest3, watermark=numeric)
	assert res.row_count == 10 and res.max_watermark == "50"

	# Whitelist / injection / bad watermark column.
	for bad in ("users_secret", "transactions; DROP TABLE x", "sqlite_master", "../transactions"):
		with pytest.raises(ValueError):
			_extract(connector, config, {"table": bad}, tmp_path / "bad.parquet")
		with pytest.raises(ValueError):
			connector.preview(config, {}, {"table": bad})
	with pytest.raises(ValueError):
		_extract(
			connector,
			config,
			{"table": "transactions"},
			tmp_path / "bad.parquet",
			watermark=WatermarkWindow("updated_at; DROP TABLE x", WatermarkType.TIMESTAMP, "2026-01-01"),
		)
	with pytest.raises(ValueError):
		_extract(
			connector,
			config,
			{"table": "transactions"},
			tmp_path / "bad.parquet",
			watermark=WatermarkWindow("missing_col", WatermarkType.TIMESTAMP, "2026-01-01"),
		)
	with pytest.raises(ValueError):
		_extract(
			connector,
			config,
			{"table": "transactions"},
			tmp_path / "bad.parquet",
			watermark=WatermarkWindow("updated_at", WatermarkType.S3_LAST_MODIFIED, "2026-01-01"),
		)
	assert not (tmp_path / "bad.parquet").exists()
	with pytest.raises(ValueError):
		connector.list_resources({**config, "allowed_tables": []}, {})

	# The connection is read-only: a write through the same URL is impossible.
	ro_engine, _ = connector._build_engine(config, {})
	try:
		with ro_engine.begin() as conn:
			with pytest.raises(Exception):
				conn.exec_driver_sql("INSERT INTO users_secret (id, pw) VALUES (2, 'x')")
	finally:
		ro_engine.dispose()
	check = create_engine(f"sqlite:///{source_db}")
	with check.connect() as conn:
		assert conn.exec_driver_sql("SELECT COUNT(*) FROM users_secret").scalar() == 1
	check.dispose()


def test_sql_connector_all_null_first_batch_and_decimal_columns(source_db, tmp_path):
	connector = SqlDatabaseConnector(allow_sqlite=True)
	dest = tmp_path / "sparse.parquet"
	res = _extract(connector, _config(source_db), {"table": "sparse"}, dest, batch_size=10)
	assert res.row_count == 30
	table = pq.read_table(dest)
	assert table.num_rows == 30
	assert str(table.schema.field("note").type) == "string"
	assert str(table.schema.field("score").type) == "double"
	assert table.column("note").null_count == 20


def test_sql_connector_enforces_limits_and_leaves_no_file_for_empty(source_db, tmp_path):
	connector = SqlDatabaseConnector(allow_sqlite=True)
	config = _config(source_db)

	dest = tmp_path / "limited.parquet"
	with pytest.raises(ValueError, match="max_pull_rows"):
		_extract(connector, config, {"table": "transactions"}, dest, max_rows=25)
	assert not dest.exists()

	with pytest.raises(ValueError, match="giới hạn"):
		_extract(connector, config, {"table": "transactions"}, dest, max_bytes=100, batch_size=50)
	assert not dest.exists()

	empty = tmp_path / "empty.parquet"
	res = _extract(
		connector,
		config,
		{"table": "transactions"},
		empty,
		watermark=WatermarkWindow("updated_at", WatermarkType.TIMESTAMP, from_value="2030-01-01T00:00:00"),
	)
	assert res.row_count == 0 and res.max_watermark is None
	assert not empty.exists()


def test_sql_connector_refuses_sqlite_unless_enabled_and_forbidden_targets(source_db, tmp_path):
	config = _config(source_db)
	result = SqlDatabaseConnector().test_connection(config, {})
	assert not result.ok and "sqlite" in result.message.lower()
	with pytest.raises(ValueError):
		SqlDatabaseConnector().list_resources(config, {})

	own = SqlDatabaseConnector(allow_sqlite=True, forbidden_database_urls=(f"sqlite:///{source_db}",))
	result = own.test_connection(config, {})
	assert not result.ok and "USFDS" in result.message
	with pytest.raises(ValueError, match="USFDS"):
		own.preview(config, {}, {"table": "transactions"})

	pg_own = SqlDatabaseConnector(forbidden_database_urls=("postgresql+psycopg://u:p@10.0.0.5:5432/usfds",))
	pg_config = {"dialect": "postgresql", "host": "10.0.0.5", "port": 5432, "database": "usfds", "allowed_tables": ["t"]}
	with pytest.raises(ValueError, match="USFDS"):
		pg_own.preview(pg_config, {}, {"table": "t"})

	with pytest.raises(ValueError, match="ssl_ca_path"):
		SqlDatabaseConnector().preview(
			{**pg_config, "host": "10.0.0.6", "ssl_ca_path": str(tmp_path / "missing.pem")}, {}, {"table": "t"}
		)
	with pytest.raises(ValueError, match="Dialect"):
		SqlDatabaseConnector().preview({**pg_config, "dialect": "mysql"}, {}, {"table": "t"})
	with pytest.raises(ValueError):
		SqlDatabaseConnector().preview({**pg_config, "host": "169.254.169.254"}, {}, {"table": "t"})


def test_ssrf_network_guard_blocks_metadata_allows_vpc_private(monkeypatch):
	with pytest.raises(ValueError):
		assert_host_allowed("169.254.169.254")
	with pytest.raises(ValueError):
		assert_host_allowed("127.0.0.1")
	with pytest.raises(ValueError):
		assert_host_allowed("fe80::1")
	with pytest.raises(ValueError):
		assert_host_allowed("metadata.google.internal")
	assert_host_allowed("10.20.1.15")
	with pytest.raises(ValueError):
		assert_host_allowed("10.20.1.15", allow_private_networks=False)
	with pytest.raises(ValueError):
		assert_url_allowed("http://169.254.169.254/latest/meta-data/")
	assert_url_allowed("https://10.20.1.15:9000")
	with pytest.raises(ValueError):
		assert_url_allowed("file:///etc/passwd")

	# Every resolved address must be allowed (one blocked answer is enough to refuse).
	def fake_getaddrinfo(host, *_args, **_kwargs):
		return [
			(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0)),
			(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0)),
		]

	monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
	with pytest.raises(ValueError):
		assert_host_allowed("rebind.example.test")


@pytest.mark.parametrize(
	"host", ["::1", "[::1]", "0.0.0.0", "::", "::ffff:127.0.0.1", "100.100.100.200", "fd00:ec2::254"]
)
def test_ssrf_network_guard_blocks_ipv6_loopback_unspecified_and_cloud_metadata_aliases(host):
	"""Review follow-up: the default blocklist also covers IPv6 loopback, 0.0.0.0/::, CGNAT metadata and EC2 IPv6 IMDS."""
	with pytest.raises(ValueError):
		assert_host_allowed(host)


def test_build_data_source_registry_registers_both_connectors():
	registry = build_data_source_registry()
	assert registry.types() == ["external_s3", "sql_database"]
	assert registry.resolve("sql_database").connector_type == "sql_database"


def test_sql_connector_chunks_watermarked_backlog_at_boundary_and_pins_pg_hostaddr(source_db, tmp_path, monkeypatch):
	"""Watermarked SQL pulls chunk at max_pull_rows without losing or duplicating rows; PG pins hostaddr against DNS rebinding."""
	connector = SqlDatabaseConnector(allow_sqlite=True)
	config = _config(source_db)
	# transactions has 50 rows with 10 distinct per-hour watermark steps at id=1..50 (updated_at = BASE + i hours)
	# Update rows so timestamps come in pairs (2 rows per timestamp) to verify boundary alignment!
	w_engine = create_engine(f"sqlite:///{source_db}")
	with w_engine.begin() as conn:
		for i in range(50):
			conn.exec_driver_sql(
				"UPDATE transactions SET updated_at = ? WHERE id = ?",
				((BASE + timedelta(hours=(i // 2))).strftime("%Y-%m-%d %H:%M:%S"), i + 1),
			)
	w_engine.dispose()

	part1 = tmp_path / "chunk1.parquet"
	res1 = _extract(
		connector,
		config,
		{"table": "transactions"},
		part1,
		watermark=WatermarkWindow("updated_at", WatermarkType.TIMESTAMP, from_value=None, to_value=None),
		max_rows=25,
		batch_size=7,
	)
	assert res1.row_count == 24  # 12 pairs fit inside max_rows=25 (26 would split pair #13)
	assert res1.meta.get("truncated_backlog") is True

	part2 = tmp_path / "chunk2.parquet"
	res2 = _extract(
		connector,
		config,
		{"table": "transactions"},
		part2,
		watermark=WatermarkWindow("updated_at", WatermarkType.TIMESTAMP, from_value=res1.max_watermark, to_value=None),
		max_rows=26,
		batch_size=7,
	)
	assert res2.row_count == 26
	ids1 = set(pq.read_table(part1).column("id").to_pylist())
	ids2 = set(pq.read_table(part2).column("id").to_pylist())
	assert len(ids1 | ids2) == 50 and ids1.isdisjoint(ids2)

	monkeypatch.setattr(
		"usfds_infra.ingestion.network_guard._resolve",
		lambda _host: [ipaddress.ip_address("10.20.30.40")],
	)
	captured = {}

	def _fake_create_engine(_url, **kwargs):
		captured.update(kwargs.get("connect_args", {}))
		class _Dummy:
			pass
		return _Dummy()

	monkeypatch.setattr("usfds_infra.ingestion.sql_connector.create_engine", _fake_create_engine)
	SqlDatabaseConnector()._build_engine(
		{"dialect": "postgresql", "host": "db.internal.test", "port": 5432, "database": "core_bank", "allowed_tables": ["t"]},
		{},
	)
	assert captured.get("hostaddr") == "10.20.30.40"

	import pyarrow as pa
	from sqlalchemy import Float
	from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION
	from usfds_infra.ingestion.sql_connector import _arrow_mapping

	assert _arrow_mapping(Float())[0] == pa.float64()
	assert _arrow_mapping(DOUBLE_PRECISION())[0] == pa.float64()
