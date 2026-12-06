"""SSRF guard for outbound data source connections (ISS-070).

USFDS is deployed inside an organisation's network, so private (RFC1918) targets are allowed by default while
cloud metadata endpoints (link-local, `metadata.google.internal`) and loopback are blocked.

Known limitation: the host is resolved here and again by the driver when it connects, so a malicious DNS
server could answer differently between the check and the connect (DNS rebinding / TOCTOU). Mitigate at the
network layer (egress firewall) for hostile environments.
"""
import ipaddress
import socket
from typing import Iterable, List, Tuple, Union
from urllib.parse import urlparse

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


def _is_blocked(addr: _IPAddress, networks: List[ipaddress._BaseNetwork], allow_private_networks: bool) -> bool:
	if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
		addr = addr.ipv4_mapped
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
) -> None:
	"""Raise `ValueError` unless every address `host` resolves to is outside the blocked ranges."""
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
	for addr in addresses:
		if _is_blocked(addr, networks, allow_private_networks):
			raise ValueError(f"Host '{name}' trỏ tới địa chỉ {addr} nằm trong dải mạng bị chặn.")


def assert_url_allowed(
	url: str,
	*,
	blocked_cidrs: Iterable[str] = DEFAULT_BLOCKED_CIDRS,
	allow_private_networks: bool = True,
) -> None:
	"""Same as `assert_host_allowed` for the host of an http(s) URL."""
	parsed = urlparse(str(url or "").strip())
	if parsed.scheme not in ("http", "https") or not parsed.hostname:
		raise ValueError("endpoint_url phải là URL http(s) hợp lệ.")
	assert_host_allowed(
		parsed.hostname,
		blocked_cidrs=blocked_cidrs,
		allow_private_networks=allow_private_networks,
	)
