"""Read-only SQL database connector (PostgreSQL, optional SQLite) streaming a whitelisted table to Parquet (ISS-070).

Security model: no raw SQL is ever accepted. The table must be in `allowed_tables`, identifiers must match
`^[A-Za-z_][A-Za-z0-9_]*$`, the statement is built with SQLAlchemy Core from a reflected `Table`, and the
session is read-only (`SET TRANSACTION READ ONLY` + `statement_timeout` on PostgreSQL, `mode=ro` URI on SQLite).
The Arrow schema is derived from the reflected column types so that all-NULL batches or `Decimal` values never
break `ParquetWriter`.
"""
import datetime as dt
import decimal
import json
import os
import re
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import MetaData, Table, create_engine, event, inspect, select, text
from sqlalchemy import types as sqltypes
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.pool import NullPool

from usfds_core.domain.entities.enums import WatermarkType
from usfds_core.services.data_management.ingestion_ports import (
	ConnectorHealthResult,
	ExtractResult,
	IDataSourceConnector,
	SourcePreviewResult,
	SourceResourceInfo,
	WatermarkWindow,
	parse_watermark_datetime,
)
from usfds_infra.ingestion.network_guard import DEFAULT_BLOCKED_CIDRS, assert_host_allowed

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SSL_MODES = ("disable", "require", "verify-full")
_DEFAULT_PG_PORT = 5432
_DEFAULT_CONNECT_TIMEOUT = 10
_DEFAULT_QUERY_TIMEOUT = 300


def _check_ident(value: Any, label: str) -> str:
	text_value = str(value or "")
	if not _IDENT_RE.match(text_value):
		raise ValueError(f"{label} '{text_value}' không hợp lệ (chỉ chấp nhận chữ, số, dấu gạch dưới).")
	return text_value


def _json_safe(value: Any) -> Any:
	if value is None or isinstance(value, (bool, int, float, str)):
		return value
	if isinstance(value, (dt.datetime, dt.date, dt.time)):
		return value.isoformat()
	if isinstance(value, decimal.Decimal):
		return float(value) if value.is_finite() else str(value)
	if isinstance(value, (bytes, bytearray, memoryview)):
		return bytes(value).hex()
	if isinstance(value, (dict, list, tuple)):
		return json.loads(json.dumps(value, default=str))
	return str(value)


def _to_string(value: Any) -> Optional[str]:
	if value is None:
		return None
	if isinstance(value, str):
		return value
	if isinstance(value, (bytes, bytearray, memoryview)):
		return bytes(value).hex()
	if isinstance(value, (dict, list, tuple)):
		return json.dumps(value, default=str)
	if isinstance(value, (dt.datetime, dt.date, dt.time)):
		return value.isoformat()
	return str(value)


def _to_float(value: Any) -> Optional[float]:
	return None if value is None else float(value)


def _arrow_mapping(sa_type: Any) -> Tuple[pa.DataType, Optional[Callable[[Any], Any]]]:
	"""Map a reflected SQLAlchemy type to (arrow type, per-value converter or None)."""
	if isinstance(sa_type, sqltypes.Boolean):
		return pa.bool_(), None
	if isinstance(sa_type, sqltypes.Integer):
		return pa.int64(), None
	if isinstance(sa_type, (sqltypes.Numeric, sqltypes.Float)):  # Float/Double/DOUBLE_PRECISION don't subclass Numeric in SA 2.0
		return pa.float64(), _to_float
	if isinstance(sa_type, sqltypes.DateTime):
		return pa.timestamp("us", tz="UTC" if getattr(sa_type, "timezone", False) else None), None
	if isinstance(sa_type, sqltypes.Date):
		return pa.date32(), None
	return pa.string(), _to_string


def _build_arrow_schema(table: Table) -> Tuple[pa.Schema, List[Optional[Callable[[Any], Any]]]]:
	fields = []
	converters = []
	for column in table.columns:
		arrow_type, converter = _arrow_mapping(column.type)
		fields.append(pa.field(column.name, arrow_type))
		converters.append(converter)
	return pa.schema(fields), converters


def _rows_to_arrow(rows: Sequence[Any], schema: pa.Schema, converters: List[Optional[Callable[[Any], Any]]]) -> pa.Table:
	arrays = []
	for idx, field in enumerate(schema):
		convert = converters[idx]
		values = [row[idx] for row in rows]
		if convert is not None:
			values = [convert(v) for v in values]
		try:
			arrays.append(pa.array(values, type=field.type))
		except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError) as exc:
			raise ValueError(f"Dữ liệu cột '{field.name}' không khớp kiểu {field.type}: {exc}") from None
	return pa.Table.from_arrays(arrays, schema=schema)


def _scrub(message: str, secret: Dict[str, Any]) -> str:
	for value in (secret or {}).values():
		if value:
			message = message.replace(str(value), "***")
	return message


class SqlDatabaseConnector(IDataSourceConnector):
	"""Pull connector for relational banking databases (read replica / DWH)."""

	def __init__(
		self,
		allow_sqlite: bool = False,
		blocked_cidrs: Iterable[str] = DEFAULT_BLOCKED_CIDRS,
		allow_private_networks: bool = True,
		forbidden_database_urls: Iterable[str] = (),
	) -> None:
		self._allow_sqlite = allow_sqlite
		self._blocked_cidrs = tuple(blocked_cidrs)
		self._allow_private_networks = allow_private_networks
		self._forbidden = tuple(u for u in forbidden_database_urls if u)

	@property
	def connector_type(self) -> str:
		return "sql_database"

	# ------------------------------------------------------------------ config / engine
	def _forbidden_match(self, dialect: str, host: str, port: int, database: str, resolved_ips: Sequence[str] = ()) -> bool:
		for raw in self._forbidden:
			try:
				url = make_url(raw)
			except Exception:
				continue
			backend = url.get_backend_name()
			if dialect == "sqlite" and backend == "sqlite":
				if url.database and os.path.realpath(url.database) == os.path.realpath(database):
					return True
			elif dialect == backend and dialect != "sqlite":
				if int(url.port or _DEFAULT_PG_PORT) != port or (url.database or "") != database:
					continue
				forb_host = str(url.host or "").lower()
				if forb_host == host.lower() or forb_host in resolved_ips:
					return True
		return False

	def _build_engine(self, config: Dict[str, Any], secret: Dict[str, Any]) -> Tuple[Engine, str]:
		dialect = str(config.get("dialect") or "").lower()
		database = str(config.get("database") or "").strip()
		if not database:
			raise ValueError("Thiếu tên database (database).")
		connect_timeout = int(config.get("connect_timeout_seconds") or _DEFAULT_CONNECT_TIMEOUT)
		query_timeout = int(config.get("query_timeout_seconds") or _DEFAULT_QUERY_TIMEOUT)
		schema = config.get("schema_name") or None
		if schema:
			_check_ident(schema, "schema_name")

		if dialect == "sqlite":
			if not self._allow_sqlite:
				raise ValueError("Dialect sqlite bị tắt (đặt USFDS_INGESTION_ALLOW_SQLITE=true để bật cho môi trường dev).")
			path = os.path.realpath(database)
			if not os.path.isfile(path):
				raise ValueError("Tệp SQLite không tồn tại.")
			if self._forbidden_match("sqlite", "", 0, path):
				raise ValueError("Không được kết nối tới database nội bộ của USFDS.")
			engine = create_engine(
				f"sqlite:///file:{quote(path)}?mode=ro&uri=true",
				poolclass=NullPool,
				connect_args={"timeout": connect_timeout},
			)

			@event.listens_for(engine, "connect")
			def _query_only(dbapi_conn, _record):  # noqa: ANN001
				dbapi_conn.execute("PRAGMA query_only = ON")

			return engine, "sqlite"

		if dialect != "postgresql":
			raise ValueError("Dialect không được hỗ trợ (chỉ postgresql" + (", sqlite" if self._allow_sqlite else "") + ").")
		host = str(config.get("host") or "").strip()
		if not host:
			raise ValueError("Thiếu host của database.")
		port = int(config.get("port") or _DEFAULT_PG_PORT)
		if self._forbidden_match("postgresql", host, port, database):
			raise ValueError("Không được kết nối tới database nội bộ của USFDS.")
		ssl_mode = str(config.get("ssl_mode") or "require").lower()
		if ssl_mode not in _SSL_MODES:
			raise ValueError(f"ssl_mode phải thuộc {list(_SSL_MODES)}.")
		connect_args: Dict[str, Any] = {
			"connect_timeout": connect_timeout,
			"sslmode": ssl_mode,
			"options": f"-c default_transaction_read_only=on -c statement_timeout={query_timeout * 1000}",
		}
		ca_path = config.get("ssl_ca_path")
		if ca_path:
			if not os.path.isfile(str(ca_path)):
				raise ValueError("ssl_ca_path phải là tệp tồn tại.")
			connect_args["sslrootcert"] = str(ca_path)
		validated_ips = assert_host_allowed(
			host,
			blocked_cidrs=self._blocked_cidrs,
			allow_private_networks=self._allow_private_networks,
		)
		if self._forbidden_match("postgresql", host, port, database, resolved_ips=validated_ips):
			raise ValueError("Không được kết nối tới database nội bộ của USFDS.")
		connect_args["hostaddr"] = validated_ips[0]
		url = URL.create(
			"postgresql+psycopg",
			username=str(config.get("username") or "") or None,
			password=str(secret.get("password") or "") or None,
			host=host,
			port=port,
			database=database,
		)
		return create_engine(url, poolclass=NullPool, connect_args=connect_args), "postgresql"

	@contextmanager
	def _engine(self, config: Dict[str, Any], secret: Dict[str, Any]) -> Iterator[Tuple[Engine, str]]:
		engine, dialect = self._build_engine(config, secret or {})
		try:
			yield engine, dialect
		finally:
			engine.dispose()

	@staticmethod
	def _allowed_tables(config: Dict[str, Any]) -> List[str]:
		allowed = config.get("allowed_tables")
		if not isinstance(allowed, (list, tuple)) or not allowed:
			raise ValueError("allowed_tables là bắt buộc và phải là danh sách bảng không rỗng.")
		return [_check_ident(t, "Tên bảng trong allowed_tables") for t in allowed]

	def _check_table(self, config: Dict[str, Any], spec: Dict[str, Any]) -> str:
		table = _check_ident((spec or {}).get("table"), "Tên bảng")
		if table not in self._allowed_tables(config):
			raise ValueError(f"Bảng '{table}' không nằm trong allowed_tables của kết nối.")
		return table

	def _reflect(self, conn: Any, config: Dict[str, Any], table_name: str) -> Table:
		schema = config.get("schema_name") or None
		try:
			return Table(table_name, MetaData(), autoload_with=conn, schema=schema)
		except NoSuchTableError:
			raise ValueError(f"Bảng '{table_name}' không tồn tại trong database nguồn.") from None

	@staticmethod
	def _begin_read_only(conn: Any, dialect: str, config: Dict[str, Any]) -> None:
		if dialect == "postgresql":
			conn.execute(text("SET TRANSACTION READ ONLY"))
			timeout_ms = int(config.get("query_timeout_seconds") or _DEFAULT_QUERY_TIMEOUT) * 1000
			conn.execute(text(f"SET statement_timeout = {timeout_ms}"))

	# ------------------------------------------------------------------ port
	def test_connection(self, config: Dict[str, Any], secret: Dict[str, Any]) -> ConnectorHealthResult:
		started = time.monotonic()
		try:
			self._allowed_tables(config)
			with self._engine(config, secret) as (engine, _dialect):
				with engine.connect() as conn:
					conn.execute(text("SELECT 1"))
		except Exception as exc:
			return ConnectorHealthResult(ok=False, message=_scrub(f"{type(exc).__name__}: {exc}", secret or {})[:500])
		return ConnectorHealthResult(ok=True, message="Kết nối thành công.", latency_ms=int((time.monotonic() - started) * 1000))

	def list_resources(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		name_filter: Optional[str] = None,
	) -> List[SourceResourceInfo]:
		allowed = self._allowed_tables(config)
		schema = config.get("schema_name") or None
		needle = (name_filter or "").strip().lower()
		result: List[SourceResourceInfo] = []
		with self._engine(config, secret) as (engine, _dialect):
			insp = inspect(engine)
			existing = {name: "table" for name in insp.get_table_names(schema=schema)}
			existing.update({name: "view" for name in insp.get_view_names(schema=schema)})
			for name in allowed:
				if name not in existing or (needle and needle not in name.lower()):
					continue
				columns = [
					{"name": col["name"], "type": str(col["type"])}
					for col in insp.get_columns(name, schema=schema)
				]
				result.append(SourceResourceInfo(name=name, kind=existing[name], detail={"columns": columns}))
		return result

	def preview(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		spec: Dict[str, Any],
		limit: int = 20,
	) -> SourcePreviewResult:
		table_name = self._check_table(config, spec)
		limit = max(1, int(limit))
		with self._engine(config, secret) as (engine, dialect):
			with engine.connect() as conn:
				self._begin_read_only(conn, dialect, config)
				table = self._reflect(conn, config, table_name)
				columns = [c.name for c in table.columns]
				rows = conn.execute(select(table).limit(limit + 1)).fetchall()
		return SourcePreviewResult(
			columns=columns,
			rows=[{col: _json_safe(row[i]) for i, col in enumerate(columns)} for row in rows[:limit]],
			truncated=len(rows) > limit,
		)

	def _watermark_clause(self, table: Table, window: Optional[WatermarkWindow]) -> Tuple[List[Any], Optional[WatermarkType]]:
		if window is None:
			return [], None
		wtype = WatermarkType(window.type)
		if wtype == WatermarkType.S3_LAST_MODIFIED:
			raise ValueError("SQL không hỗ trợ watermark S3_LAST_MODIFIED.")
		column_name = _check_ident(window.column, "Cột watermark")
		if column_name not in table.columns:
			raise ValueError(f"Cột watermark '{column_name}' không tồn tại trong bảng '{table.name}'.")
		column = table.columns[column_name]
		if wtype == WatermarkType.TIMESTAMP and not isinstance(column.type, (sqltypes.DateTime, sqltypes.Date)):
			raise ValueError(f"Cột watermark '{column_name}' không phải kiểu thời gian.")
		if wtype == WatermarkType.NUMERIC and not isinstance(column.type, (sqltypes.Integer, sqltypes.Numeric, sqltypes.Float)):
			raise ValueError(f"Cột watermark '{column_name}' không phải kiểu số.")
		clauses = []
		if window.from_value not in (None, ""):
			clauses.append(column > self._bind_value(column, wtype, window.from_value))
		if window.to_value not in (None, ""):
			clauses.append(column <= self._bind_value(column, wtype, window.to_value))
		return clauses, wtype

	@staticmethod
	def _bind_value(column: Any, wtype: WatermarkType, raw: str) -> Any:
		try:
			if wtype == WatermarkType.NUMERIC:
				try:
					return int(str(raw).strip())
				except ValueError:
					return float(str(raw).strip())
			parsed = parse_watermark_datetime(raw)
		except ValueError:
			raise ValueError(f"Giá trị watermark '{raw}' không hợp lệ.") from None
		if isinstance(column.type, sqltypes.Date) and not isinstance(column.type, sqltypes.DateTime):
			return parsed.date()
		if getattr(column.type, "timezone", False):
			return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
		if parsed.tzinfo:
			return parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
		return parsed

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
		table_name = self._check_table(config, spec)
		batch_size = max(1, int(batch_size))
		try:
			return self._extract(config, secret, table_name, watermark, dest_path, max_bytes, max_rows, batch_size)
		except BaseException:
			if os.path.exists(dest_path):
				os.remove(dest_path)
			raise

	def _extract(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		table_name: str,
		watermark: Optional[WatermarkWindow],
		dest_path: str,
		max_bytes: int,
		max_rows: int,
		batch_size: int,
	) -> ExtractResult:
		total_rows = 0
		max_value: Any = None
		truncated_backlog = False
		writer: Optional[pq.ParquetWriter] = None
		sink = None
		with self._engine(config, secret) as (engine, dialect):
			with engine.connect() as conn:
				self._begin_read_only(conn, dialect, config)
				table = self._reflect(conn, config, table_name)
				clauses, wtype = self._watermark_clause(table, watermark)
				stmt = select(table)
				if clauses:
					stmt = stmt.where(*clauses)
				wm_index = list(table.columns.keys()).index(watermark.column) if wtype else None
				if wm_index is not None:
					stmt = stmt.order_by(table.columns[watermark.column].asc())
				schema, converters = _build_arrow_schema(table)
				result = conn.execution_options(stream_results=True).execute(stmt)

				def _flush_chunk(chunk_rows: Sequence[Any]) -> None:
					nonlocal writer, sink
					if not chunk_rows:
						return
					if writer is None:
						os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
						sink = open(dest_path, "wb")
						writer = pq.ParquetWriter(sink, schema)
					writer.write_table(_rows_to_arrow(chunk_rows, schema, converters))
					if sink.tell() > max_bytes:
						raise ValueError(f"Dung lượng dữ liệu nguồn vượt giới hạn {max_bytes} byte.")

				try:
					if wm_index is None:
						while True:
							rows = result.fetchmany(batch_size)
							if not rows:
								break
							total_rows += len(rows)
							if total_rows > max_rows:
								raise ValueError(
									f"Số dòng nguồn vượt max_pull_rows ({max_rows}). Hãy tăng ingestion.policy.max_pull_rows hoặc thu hẹp khoảng watermark."
								)
							_flush_chunk(rows)
					else:
						# Watermarked pull: buffer rows of the current watermark value so truncation at max_rows
						# always aligns on a complete watermark boundary (zero skipped or duplicated rows).
						_UNSET = object()
						tail_wm: Any = _UNSET
						tail_rows: List[Any] = []
						stop = False
						while not stop:
							rows = result.fetchmany(batch_size)
							if not rows:
								break
							for row in rows:
								wm_val = row[wm_index]
								if tail_wm is not _UNSET and wm_val != tail_wm:
									_flush_chunk(tail_rows)
									total_rows += len(tail_rows)
									if tail_wm is not None:
										max_value = tail_wm if max_value is None else max(max_value, tail_wm)
									tail_rows = []
								if total_rows + len(tail_rows) + 1 > max_rows:
									if total_rows == 0:
										raise ValueError(
											f"Số dòng nguồn vượt max_pull_rows ({max_rows}). Hãy tăng ingestion.policy.max_pull_rows hoặc thu hẹp khoảng watermark."
										)
									truncated_backlog = True
									stop = True
									break
								tail_wm = wm_val
								tail_rows.append(row)
						if not stop and tail_rows:
							_flush_chunk(tail_rows)
							total_rows += len(tail_rows)
							if tail_wm is not None:
								max_value = tail_wm if max_value is None else max(max_value, tail_wm)
				finally:
					result.close()
					if writer is not None:
						writer.close()
					if sink is not None:
						sink.close()
		if total_rows == 0:
			return ExtractResult(row_count=0)
		size = os.path.getsize(dest_path)
		if size > max_bytes:
			raise ValueError(f"Dung lượng dữ liệu nguồn vượt giới hạn {max_bytes} byte.")
		max_watermark = None
		if max_value is not None:
			max_watermark = max_value.isoformat() if wtype == WatermarkType.TIMESTAMP else str(max_value)
		meta: Dict[str, Any] = {"table": table_name}
		if truncated_backlog:
			meta["truncated_backlog"] = True
		return ExtractResult(
			row_count=total_rows,
			bytes_written=size,
			max_watermark=max_watermark,
			meta=meta,
		)
