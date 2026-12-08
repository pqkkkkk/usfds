"""External S3 / landing-zone connector: merge files under an allowed prefix into one Parquet file (ISS-070).

Every requested prefix/key must stay under `allowed_prefix` (no `..`, no leading `/`, no backslashes). Incremental
pulls use `S3_LAST_MODIFIED` (`from < LastModified <= to`). Objects are sized from the listing so `max_bytes` is
enforced before any download; merging is done by bounded DuckDB, never pandas (INV-016).
"""
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import boto3
from botocore.config import Config as BotoConfig

from usfds_core.domain.entities.enums import WatermarkType
from usfds_core.services.data_management.duckdb_io import (
	_CSV_AUTO_TYPE_CANDIDATES,
	create_utc_bounded_duckdb_connection,
	quote_literal,
)
from usfds_core.services.data_management.ingestion_ports import (
	ConnectorHealthResult,
	ExtractResult,
	IDataSourceConnector,
	SourcePreviewResult,
	SourceResourceInfo,
	WatermarkWindow,
	parse_watermark_datetime,
)
from usfds_infra.ingestion.network_guard import (
	DEFAULT_BLOCKED_CIDRS,
	assert_url_allowed,
	pin_urllib3_pool_manager_dns,
)
from usfds_infra.ingestion.sql_connector import _json_safe, _scrub

_EXT_KIND = {".csv": "csv", ".parquet": "parquet", ".pq": "parquet", ".json": "json"}
_LIST_LIMIT = 200
_PREVIEW_MAX_BYTES = 64 * 1024 * 1024
_DEFAULT_CONNECT_TIMEOUT = 10
_DEFAULT_QUERY_TIMEOUT = 300


def _kind_of(key: str) -> Optional[str]:
	return _EXT_KIND.get(os.path.splitext(key)[1].lower())


def _to_utc(value: datetime) -> datetime:
	return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _reader_sql(kind: str, paths: List[str]) -> str:
	files = "[" + ", ".join(quote_literal(p) for p in paths) + "]"
	if kind == "parquet":
		return f"read_parquet({files}, union_by_name=true)"
	if kind == "csv":
		return f"read_csv_auto({files}, union_by_name=true, sample_size=20480, auto_type_candidates={_CSV_AUTO_TYPE_CANDIDATES})"
	return f"read_json_auto({files}, union_by_name=true)"


class ExternalS3Connector(IDataSourceConnector):
	"""Pull connector for an external S3-compatible landing bucket."""

	def __init__(
		self,
		blocked_cidrs: Iterable[str] = DEFAULT_BLOCKED_CIDRS,
		allow_private_networks: bool = True,
	) -> None:
		self._blocked_cidrs = tuple(blocked_cidrs)
		self._allow_private_networks = allow_private_networks

	@property
	def connector_type(self) -> str:
		return "external_s3"

	# ------------------------------------------------------------------ helpers
	@staticmethod
	def _validate_key(value: Any, allowed_prefix: str, label: str) -> str:
		key = str(value or "")
		if not key or key.startswith("/") or "\\" in key or ".." in key.split("/"):
			raise ValueError(f"{label} '{key}' không hợp lệ (không được rỗng, bắt đầu bằng '/', chứa '\\' hoặc '..').")
		if not key.startswith(allowed_prefix):
			raise ValueError(f"{label} '{key}' nằm ngoài allowed_prefix '{allowed_prefix}'.")
		return key

	def _allowed_prefix(self, config: Dict[str, Any]) -> str:
		raw = str(config.get("allowed_prefix") or "").strip()
		if not raw:
			raise ValueError("allowed_prefix là bắt buộc.")
		if raw.startswith("/") or "\\" in raw or ".." in raw.split("/"):
			raise ValueError("allowed_prefix không hợp lệ.")
		return raw if raw.endswith("/") else raw + "/"

	def _client(self, config: Dict[str, Any], secret: Dict[str, Any]) -> Tuple[Any, str]:
		bucket = str(config.get("bucket") or "").strip()
		if not bucket:
			raise ValueError("Thiếu bucket.")
		endpoint = str(config.get("endpoint_url") or "").strip() or None
		pinned_host: Optional[str] = None
		validated_ips: List[str] = []
		if endpoint:
			pinned_host, validated_ips = assert_url_allowed(
				endpoint,
				blocked_cidrs=self._blocked_cidrs,
				allow_private_networks=self._allow_private_networks,
			)
		kwargs: Dict[str, Any] = {}
		access_key = str(config.get("access_key") or "").strip()
		secret_key = str((secret or {}).get("secret_key") or "").strip()
		if access_key and secret_key:
			kwargs["aws_access_key_id"] = access_key
			kwargs["aws_secret_access_key"] = secret_key
		elif access_key or secret_key:
			raise ValueError("Cần cung cấp đủ cả access_key và secret_key (hoặc để trống cả hai để dùng IAM role).")
		client = boto3.client(
			"s3",
			endpoint_url=endpoint,
			region_name=str(config.get("region") or "") or None,
			use_ssl=bool(config.get("use_ssl", True)),
			verify=bool(config.get("verify_ssl", True)),
			config=BotoConfig(
				connect_timeout=int(config.get("connect_timeout_seconds") or _DEFAULT_CONNECT_TIMEOUT),
				read_timeout=int(config.get("query_timeout_seconds") or _DEFAULT_QUERY_TIMEOUT),
				retries={"max_attempts": 2},
				s3={"addressing_style": "path" if config.get("path_style") else "auto"},
			),
			**kwargs,
		)
		if pinned_host and validated_ips:
			http_session = getattr(getattr(client, "_endpoint", None), "http_session", None)
			pool_mgr = getattr(http_session, "_manager", None)
			pin_urllib3_pool_manager_dns(pool_mgr, pinned_host, validated_ips[0])
		return client, bucket

	@staticmethod
	def _list_objects(client: Any, bucket: str, prefix: str, limit: Optional[int] = None) -> List[Dict[str, Any]]:
		objects: List[Dict[str, Any]] = []
		for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
			for obj in page.get("Contents", []):
				objects.append(obj)
				if limit is not None and len(objects) >= limit:
					return objects
		return objects

	def _candidates(
		self,
		client: Any,
		bucket: str,
		allowed_prefix: str,
		spec: Dict[str, Any],
		watermark: Optional[WatermarkWindow],
	) -> Tuple[List[Dict[str, Any]], Optional[str]]:
		"""Objects selected by `spec` and the watermark window, sorted by key, plus their common file kind."""
		spec = spec or {}
		key, prefix = spec.get("key"), spec.get("prefix")
		if bool(key) == bool(prefix):
			raise ValueError("spec phải chứa đúng một trong 'prefix' hoặc 'key'.")
		if key:
			target = self._validate_key(key, allowed_prefix, "Object key")
			objects = [o for o in self._list_objects(client, bucket, target) if o["Key"] == target]
		else:
			target = self._validate_key(prefix, allowed_prefix, "Prefix")
			objects = self._list_objects(client, bucket, target)
		objects = [o for o in objects if not o["Key"].endswith("/") and _kind_of(o["Key"])]
		if watermark is not None:
			if WatermarkType(watermark.type) != WatermarkType.S3_LAST_MODIFIED:
				raise ValueError("Nguồn External S3 chỉ hỗ trợ watermark S3_LAST_MODIFIED.")
			lower = _to_utc(parse_watermark_datetime(watermark.from_value)) if watermark.from_value else None
			upper = _to_utc(parse_watermark_datetime(watermark.to_value)) if watermark.to_value else None
			objects = [
				o for o in objects
				if (lower is None or _to_utc(o["LastModified"]) > lower)
				and (upper is None or _to_utc(o["LastModified"]) <= upper)
			]
		objects.sort(key=lambda o: o["Key"])
		kinds = {_kind_of(o["Key"]) for o in objects}
		if len(kinds) > 1:
			raise ValueError("Không được trộn nhiều định dạng tệp (csv/parquet/json) trong cùng một lần nạp.")
		return objects, (next(iter(kinds)) if kinds else None)

	# ------------------------------------------------------------------ port
	def test_connection(self, config: Dict[str, Any], secret: Dict[str, Any]) -> ConnectorHealthResult:
		started = time.monotonic()
		try:
			allowed_prefix = self._allowed_prefix(config)
			client, bucket = self._client(config, secret)
			client.list_objects_v2(Bucket=bucket, Prefix=allowed_prefix, MaxKeys=1)
		except Exception as exc:
			scrub_source = {**(secret or {}), "access_key": config.get("access_key")}
			return ConnectorHealthResult(ok=False, message=_scrub(f"{type(exc).__name__}: {exc}", scrub_source)[:500])
		return ConnectorHealthResult(ok=True, message="Kết nối thành công.", latency_ms=int((time.monotonic() - started) * 1000))

	def list_resources(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		name_filter: Optional[str] = None,
	) -> List[SourceResourceInfo]:
		allowed_prefix = self._allowed_prefix(config)
		client, bucket = self._client(config, secret)
		needle = (name_filter or "").strip()
		base = allowed_prefix
		if needle.startswith(allowed_prefix):
			base = self._validate_key(needle, allowed_prefix, "Prefix")
			needle = ""
		result: List[SourceResourceInfo] = []
		for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=base, Delimiter="/"):
			for cp in page.get("CommonPrefixes", []):
				if not needle or needle.lower() in cp["Prefix"].lower():
					result.append(SourceResourceInfo(name=cp["Prefix"], kind="prefix"))
			for obj in page.get("Contents", []):
				if obj["Key"].endswith("/") or not _kind_of(obj["Key"]):
					continue
				if needle and needle.lower() not in obj["Key"].lower():
					continue
				result.append(
					SourceResourceInfo(
						name=obj["Key"],
						kind="object",
						detail={"size": obj["Size"], "last_modified": _to_utc(obj["LastModified"]).isoformat()},
					)
				)
			if len(result) >= _LIST_LIMIT:
				break
		return result[:_LIST_LIMIT]

	def preview(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		spec: Dict[str, Any],
		limit: int = 20,
	) -> SourcePreviewResult:
		allowed_prefix = self._allowed_prefix(config)
		client, bucket = self._client(config, secret)
		objects, kind = self._candidates(client, bucket, allowed_prefix, spec, None)
		if not objects:
			return SourcePreviewResult()
		first = objects[0]
		if first["Size"] > _PREVIEW_MAX_BYTES:
			raise ValueError("Tệp quá lớn để xem trước.")
		limit = max(1, int(limit))
		tmp = tempfile.mkdtemp(prefix="usfds-s3-prev-")
		try:
			local = os.path.join(tmp, "obj" + os.path.splitext(first["Key"])[1].lower())
			client.download_file(bucket, first["Key"], local)
			conn = create_utc_bounded_duckdb_connection(temp_directory=tmp)
			try:
				try:
					cursor = conn.execute(f"SELECT * FROM {_reader_sql(kind, [local])} LIMIT {limit + 1}")
					columns = [d[0] for d in cursor.description]
					rows = cursor.fetchall()
				except Exception as exc:
					raise ValueError(f"Không đọc được dữ liệu từ '{first['Key']}': {exc}") from None
			finally:
				conn.close()
		finally:
			shutil.rmtree(tmp, ignore_errors=True)
		return SourcePreviewResult(
			columns=columns,
			rows=[{col: _json_safe(row[i]) for i, col in enumerate(columns)} for row in rows[:limit]],
			truncated=len(rows) > limit,
		)

	def extract_to_parquet(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		spec: Dict[str, Any],
		watermark: Optional[WatermarkWindow],
		dest_path: str,
		max_bytes: int,
		max_rows: int,
		batch_size: int,
	) -> ExtractResult:
		allowed_prefix = self._allowed_prefix(config)
		client, bucket = self._client(config, secret)
		objects, kind = self._candidates(client, bucket, allowed_prefix, spec, watermark)
		if not objects:
			return ExtractResult(row_count=0)
		truncated_backlog = False
		total_size = sum(int(o["Size"]) for o in objects)
		if total_size > max_bytes:
			if watermark is None:
				raise ValueError(f"Tổng dung lượng {total_size} byte của các object vượt giới hạn {max_bytes} byte.")
			# Chunk at the last complete LastModified boundary within max_bytes so subsequent incremental pulls catch up.
			ordered = sorted(objects, key=lambda o: (_to_utc(o["LastModified"]), o["Key"]))
			selected: List[Dict[str, Any]] = []
			running_bytes = 0
			idx = 0
			while idx < len(ordered):
				ts = _to_utc(ordered[idx]["LastModified"])
				group: List[Dict[str, Any]] = []
				group_bytes = 0
				while idx < len(ordered) and _to_utc(ordered[idx]["LastModified"]) == ts:
					group.append(ordered[idx])
					group_bytes += int(ordered[idx]["Size"])
					idx += 1
				if running_bytes + group_bytes > max_bytes:
					break
				selected.extend(group)
				running_bytes += group_bytes
			if not selected:
				raise ValueError(f"Tổng dung lượng {total_size} byte của các object vượt giới hạn {max_bytes} byte.")
			objects = selected
			total_size = running_bytes
			truncated_backlog = True
		tmp = tempfile.mkdtemp(prefix="usfds-s3-pull-")
		try:
			locals_: List[str] = []
			for idx, obj in enumerate(objects):
				local = os.path.join(tmp, f"{idx:06d}" + os.path.splitext(obj["Key"])[1].lower())
				client.download_file(bucket, obj["Key"], local)
				locals_.append(local)
			os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
			conn = create_utc_bounded_duckdb_connection(temp_directory=tmp)
			try:
				reader = _reader_sql(kind, locals_)
				try:
					source_rows = int(conn.execute(f"SELECT COUNT(*) FROM {reader}").fetchone()[0])
				except Exception as exc:
					raise ValueError(f"Không đọc được dữ liệu từ S3: {exc}") from None
				if source_rows > max_rows:
					raise ValueError(f"Số dòng nguồn vượt max_pull_rows ({max_rows}).")
				if source_rows == 0:
					return ExtractResult(row_count=0)
				conn.execute(
					f"COPY (SELECT * FROM {reader}) TO {quote_literal(os.path.abspath(dest_path))} (FORMAT PARQUET)"
				)
				row_count = int(
					conn.execute(f"SELECT COUNT(*) FROM read_parquet({quote_literal(os.path.abspath(dest_path))})").fetchone()[0]
				)
			finally:
				conn.close()
		except BaseException:
			if os.path.exists(dest_path):
				os.remove(dest_path)
			raise
		finally:
			shutil.rmtree(tmp, ignore_errors=True)
		newest = max(_to_utc(o["LastModified"]) for o in objects)
		meta: Dict[str, Any] = {"objects": len(objects), "source_bytes": total_size}
		if truncated_backlog:
			meta["truncated_backlog"] = True
		return ExtractResult(
			row_count=row_count,
			bytes_written=os.path.getsize(dest_path),
			max_watermark=newest.isoformat(),
			meta=meta,
		)
