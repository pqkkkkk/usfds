import time

import boto3
import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from usfds_core.domain.entities.enums import WatermarkType
from usfds_core.services.data_management.ingestion_ports import WatermarkWindow
from usfds_infra.ingestion import ExternalS3Connector

BUCKET = "bank-landing"


@pytest.fixture
def s3_bucket(monkeypatch):
	for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
		monkeypatch.setenv(var, "testing")
	with mock_aws():
		client = boto3.client("s3", region_name="us-east-1")
		client.create_bucket(Bucket=BUCKET)
		client.put_object(Bucket=BUCKET, Key="bank/2026-12-01/part1.csv", Body=b"id,amount\n1,10\n2,20\n")
		time.sleep(1.1)  # S3 LastModified has one-second resolution in the listing
		client.put_object(Bucket=BUCKET, Key="bank/2026-12-02/part2.csv", Body=b"id,amount,extra\n3,30,x\n")
		client.put_object(Bucket=BUCKET, Key="other/secret.csv", Body=b"id\n99\n")
		client.put_object(Bucket=BUCKET, Key="bank/readme.txt", Body=b"ignore me")
		yield client


def _config(**overrides):
	config = {"region": "us-east-1", "bucket": BUCKET, "allowed_prefix": "bank/"}
	config.update(overrides)
	return config


def _modified(client):
	listing = client.list_objects_v2(Bucket=BUCKET, Prefix="bank/")["Contents"]
	return {o["Key"]: o["LastModified"] for o in listing}


def _extract(connector, spec, dest, watermark=None, max_bytes=10**8, max_rows=10**6, config=None):
	return connector.extract_to_parquet(config or _config(), {}, spec, watermark, str(dest), max_bytes, max_rows, 1000)


def test_external_s3_connector_merges_prefix_with_watermark_and_blocks_traversal(s3_bucket, tmp_path):
	connector = ExternalS3Connector()
	stamps = _modified(s3_bucket)
	older, newer = stamps["bank/2026-12-01/part1.csv"], stamps["bank/2026-12-02/part2.csv"]
	assert older < newer

	whole = tmp_path / "whole.parquet"
	res = _extract(connector, {"prefix": "bank/"}, whole)
	assert res.row_count == 3
	table = pq.read_table(whole)
	assert table.num_rows == 3
	assert set(table.column_names) == {"id", "amount", "extra"}  # union_by_name
	assert res.max_watermark == max(older, newer).isoformat()

	window = WatermarkWindow(
		column="_",
		type=WatermarkType.S3_LAST_MODIFIED,
		from_value=min(older, newer).isoformat(),
	)
	newer_only = tmp_path / "newer.parquet"
	res = _extract(connector, {"prefix": "bank/"}, newer_only, watermark=window)
	assert res.row_count == 1
	assert pq.read_table(newer_only).num_rows == 1

	# Nothing newer than the newest object: no file.
	none_window = WatermarkWindow("_", WatermarkType.S3_LAST_MODIFIED, from_value=res.max_watermark)
	nothing = tmp_path / "nothing.parquet"
	res = _extract(connector, {"prefix": "bank/"}, nothing, watermark=none_window)
	assert res.row_count == 0 and not nothing.exists()

	# Single key.
	single = tmp_path / "single.parquet"
	assert _extract(connector, {"key": "bank/2026-12-01/part1.csv"}, single).row_count == 2

	# Traversal and out-of-prefix specs.
	for bad in (
		{"prefix": "bank/../other/"},
		{"prefix": "../other/"},
		{"prefix": "other/"},
		{"prefix": "/bank/"},
		{"prefix": "bank\\x"},
		{"key": "other/secret.csv"},
		{"key": "bank/../other/secret.csv"},
		{},
		{"prefix": "bank/", "key": "bank/x.csv"},
	):
		with pytest.raises(ValueError):
			_extract(connector, bad, tmp_path / "bad.parquet")
		assert not (tmp_path / "bad.parquet").exists()
	with pytest.raises(ValueError):
		_extract(connector, {"prefix": "bank/"}, tmp_path / "bad.parquet", config=_config(allowed_prefix=""))
	with pytest.raises(ValueError):
		_extract(
			connector,
			{"prefix": "bank/"},
			tmp_path / "bad.parquet",
			watermark=WatermarkWindow("c", WatermarkType.TIMESTAMP, "2026-01-01"),
		)


def test_external_s3_connector_limits_mixed_formats_and_listing(s3_bucket, tmp_path):
	connector = ExternalS3Connector()
	dest = tmp_path / "limit.parquet"
	with pytest.raises(ValueError, match="giới hạn"):
		_extract(connector, {"prefix": "bank/"}, dest, max_bytes=5)
	with pytest.raises(ValueError, match="max_pull_rows"):
		_extract(connector, {"prefix": "bank/"}, dest, max_rows=2)
	assert not dest.exists()

	s3_bucket.put_object(Bucket=BUCKET, Key="bank/2026-12-03/part3.json", Body=b'[{"id": 4}]')
	with pytest.raises(ValueError, match="trộn"):
		_extract(connector, {"prefix": "bank/"}, dest)
	assert not dest.exists()
	assert _extract(connector, {"prefix": "bank/2026-12-03/"}, dest).row_count == 1

	assert connector.test_connection(_config(), {}).ok
	names = {r.name: r.kind for r in connector.list_resources(_config(), {})}
	assert names == {"bank/2026-12-01/": "prefix", "bank/2026-12-02/": "prefix", "bank/2026-12-03/": "prefix"}
	inner = connector.list_resources(_config(), {}, name_filter="bank/2026-12-01/")
	assert [(r.name, r.kind) for r in inner] == [("bank/2026-12-01/part1.csv", "object")]
	with pytest.raises(ValueError):
		connector.list_resources(_config(), {}, name_filter="bank/../other/")

	preview = connector.preview(_config(), {}, {"prefix": "bank/2026-12-01/"}, limit=1)
	assert preview.columns == ["id", "amount"] and len(preview.rows) == 1 and preview.truncated
	with pytest.raises(ValueError):
		connector.preview(_config(), {}, {"key": "other/secret.csv"})


def test_external_s3_connector_blocks_metadata_endpoint(s3_bucket, tmp_path):
	connector = ExternalS3Connector()
	config = _config(endpoint_url="http://169.254.169.254")
	with pytest.raises(ValueError):
		_extract(connector, {"prefix": "bank/"}, tmp_path / "x.parquet", config=config)
	result = connector.test_connection(config, {})
	assert not result.ok
	with pytest.raises(ValueError, match="access_key"):
		_extract(connector, {"prefix": "bank/"}, tmp_path / "x.parquet", config=_config(access_key="AKIA"))


def test_external_s3_connector_chunks_watermarked_backlog_normalizes_utc_and_pins_dns(s3_bucket, tmp_path, monkeypatch):
	"""Watermarked S3 pulls chunk cleanly by LastModified boundary <= max_bytes and pin PoolManager DNS."""
	connector = ExternalS3Connector()
	cfg = _config()
	part1 = tmp_path / "s3_chunk1.parquet"
	# part1.csv is ~27 bytes, part2.csv is ~31 bytes; max_bytes=35 allows only the older object
	res1 = _extract(
		connector,
		{"prefix": "bank/"},
		part1,
		config=cfg,
		watermark=WatermarkWindow("_", WatermarkType.S3_LAST_MODIFIED),
		max_bytes=35,
	)
	assert res1.row_count == 2 and res1.meta.get("truncated_backlog") is True

	part2 = tmp_path / "s3_chunk2.parquet"
	res2 = _extract(
		connector,
		{"prefix": "bank/"},
		part2,
		config=cfg,
		watermark=WatermarkWindow("_", WatermarkType.S3_LAST_MODIFIED, from_value=res1.max_watermark),
		max_bytes=1000,
	)
	assert res2.row_count == 1
	assert pq.read_table(part1).column("id").to_pylist() == [1, 2]
	assert pq.read_table(part2).column("id").to_pylist() == [3]

	import ipaddress

	monkeypatch.setattr(
		"usfds_infra.ingestion.network_guard._resolve",
		lambda _host: [ipaddress.ip_address("10.50.60.70")],
	)
	client, _ = connector._client(_config(endpoint_url="https://s3.internal.test:9000"), {})
	pool_mgr = client._endpoint.http_session._manager
	https_conn_cls = pool_mgr.pool_classes_by_scheme["https"].ConnectionCls
	conn_inst = https_conn_cls("s3.internal.test", 9000)
	dialed = []

	def _fake_create_conn(address, *_args, **_kwargs):
		dialed.append(address)
		return object()

	monkeypatch.setattr("urllib3.connection.connection.create_connection", _fake_create_conn)
	conn_inst._new_conn()
	assert dialed == [("10.50.60.70", 9000)]
	assert conn_inst.host == "s3.internal.test"
