"""SSRF guard for outbound data source connections (ISS-070).

USFDS is deployed inside an organisation's network, so private (RFC1918) targets are allowed by default while
cloud metadata endpoints (link-local, `metadata.google.internal`) and loopback are blocked.

DNS rebinding defense: `assert_host_allowed` returns the validated IP address(es), which `SqlDatabaseConnector`
pins via libpq `hostaddr` and `ExternalS3Connector` pins on its per-client `urllib3` PoolManager (preserving `self.host`
for HTTP `Host` header, TLS SNI, and certificate verification).
"""
import ipaddress
import socket
from typing import Any, Iterable, List, Tuple, Union
from urllib.parse import urlparse

import urllib3.connection

DEFAULT_BLOCKED_CIDRS: Tuple[str, ...] = (
	"169.254.0.0/16",
	"fe80::/10",
	"127.0.0.0/8",
	"::1/128",
	"0.0.0.0/8",
	"100.64.0.0/10",
	"fd00:ec2::254/128",
)
BLOCKED_HOSTNAMES = {"metadata.google.internal"}

_IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def parse_blocked_cidrs(csv: str) -> Tuple[str, ...]:
	"""Parse a comma-separated CIDR list; blank -> `DEFAULT_BLOCKED_CIDRS`."""
	items = tuple(part.strip() for part in str(csv or "").split(",") if part.strip())
	if not items:
		return DEFAULT_BLOCKED_CIDRS
	for item in items:
		try:
			ipaddress.ip_network(item, strict=False)
		except ValueError:
			raise ValueError(f"CIDR không hợp lệ trong danh sách chặn: '{item}'.") from None
	return items


def _networks(blocked_cidrs: Iterable[str]) -> List[ipaddress._BaseNetwork]:
	return [ipaddress.ip_network(c, strict=False) for c in blocked_cidrs]


def _unwrap_ip(addr: _IPAddress) -> _IPAddress:
	if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
		return addr.ipv4_mapped
	return addr


def _is_blocked(addr: _IPAddress, networks: List[ipaddress._BaseNetwork], allow_private_networks: bool) -> bool:
	addr = _unwrap_ip(addr)
	if addr.is_unspecified:
		return True
	for net in networks:
		if addr.version == net.version and addr in net:
			return True
	if not allow_private_networks:
		return addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved
	return False


def _resolve(host: str) -> List[_IPAddress]:
	try:
		infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
	except socket.gaierror:
		raise ValueError(f"Không phân giải được tên miền '{host}'.") from None
	return [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]


def assert_host_allowed(
	host: str,
	*,
	blocked_cidrs: Iterable[str] = DEFAULT_BLOCKED_CIDRS,
	allow_private_networks: bool = True,
) -> List[str]:
	"""Raise `ValueError` unless every address `host` resolves to is outside the blocked ranges; return validated IPs."""
	name = str(host or "").strip().strip("[]").rstrip(".").lower()
	if not name:
		raise ValueError("Thiếu host của nguồn dữ liệu.")
	if name in BLOCKED_HOSTNAMES:
		raise ValueError(f"Host '{name}' bị chặn (địa chỉ metadata của cloud).")
	networks = _networks(blocked_cidrs)
	try:
		addresses = [ipaddress.ip_address(name.split("%")[0])]
	except ValueError:
		addresses = _resolve(name)
	validated: List[str] = []
	seen: set[str] = set()
	for addr in addresses:
		if _is_blocked(addr, networks, allow_private_networks):
			raise ValueError(f"Host '{name}' trỏ tới địa chỉ {addr} nằm trong dải mạng bị chặn.")
		ip_str = str(_unwrap_ip(addr))
		if ip_str not in seen:
			seen.add(ip_str)
			validated.append(ip_str)
	if not validated:
		raise ValueError(f"Không phân giải được địa chỉ hợp lệ cho '{host}'.")
	return validated


def assert_url_allowed(
	url: str,
	*,
	blocked_cidrs: Iterable[str] = DEFAULT_BLOCKED_CIDRS,
	allow_private_networks: bool = True,
) -> Tuple[str, List[str]]:
	"""Same as `assert_host_allowed` for the host of an http(s) URL; returns `(normalized_host, validated_ips)`."""
	parsed = urlparse(str(url or "").strip())
	if parsed.scheme not in ("http", "https") or not parsed.hostname:
		raise ValueError("endpoint_url phải là URL http(s) hợp lệ.")
	norm_host = parsed.hostname.strip("[]").rstrip(".").lower()
	ips = assert_host_allowed(
		norm_host,
		blocked_cidrs=blocked_cidrs,
		allow_private_networks=allow_private_networks,
	)
	return norm_host, ips


def pin_urllib3_pool_manager_dns(pool_manager: Any, target_host: str, pinned_ip: str) -> None:
	"""Pin socket dials on a `urllib3.PoolManager` for `target_host` to `pinned_ip` without altering `self.host`."""
	if pool_manager is None or not hasattr(pool_manager, "pool_classes_by_scheme"):
		return
	norm_target = str(target_host or "").strip().strip("[]").rstrip(".").lower()
	if not norm_target or not pinned_ip:
		return

	def _wrap_conn_cls(base_cls: type) -> type:
		class _PinnedConnection(base_cls):  # type: ignore[valid-type, misc]
			def _new_conn(self):  # type: ignore[no-untyped-def]
				conn_host = str(getattr(self, "host", "") or "").strip("[]").rstrip(".").lower()
				prev_dns_host = getattr(self, "_dns_host", None)
				if conn_host == norm_target:
					self._dns_host = pinned_ip
				try:
					return super()._new_conn()
				finally:
					if conn_host == norm_target and prev_dns_host is not None:
						self._dns_host = prev_dns_host

		return _PinnedConnection

	new_classes = {}
	for scheme, pool_cls in dict(pool_manager.pool_classes_by_scheme).items():
		base_conn = getattr(pool_cls, "ConnectionCls", None)
		if base_conn is None:
			new_classes[scheme] = pool_cls
			continue
		pinned_conn = _wrap_conn_cls(base_conn)
		pinned_pool = type(f"Pinned{pool_cls.__name__}", (pool_cls,), {"ConnectionCls": pinned_conn})
		new_classes[scheme] = pinned_pool
	pool_manager.pool_classes_by_scheme = new_classes
	if hasattr(pool_manager, "clear"):
		pool_manager.clear()
