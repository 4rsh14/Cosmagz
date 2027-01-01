"""Hardened Network Security & SSRF Defense.

Provides comprehensive IP validation (IPv4, IPv6, IPv4-mapped IPv6, CGNAT,
link-local, cloud metadata, multicast, private networks), DNS resolution with
fail-closed validation, and safe HTTP fetching with per-hop redirect verification.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

# Blocked IPv4 CIDR ranges
_BLOCKED_NETWORKS_IPV4 = [
    ipaddress.ip_network("0.0.0.0/8"),          # Current network (local identification)
    ipaddress.ip_network("10.0.0.0/8"),          # RFC 1918 private
    ipaddress.ip_network("100.64.0.0/10"),       # RFC 6598 Shared Address Space (CGNAT)
    ipaddress.ip_network("127.0.0.0/8"),         # Loopback
    ipaddress.ip_network("169.254.0.0/16"),      # Link-local & Cloud Metadata (169.254.169.254)
    ipaddress.ip_network("172.16.0.0/12"),       # RFC 1918 private
    ipaddress.ip_network("192.0.0.0/24"),        # IETF Protocol Assignments
    ipaddress.ip_network("192.0.2.0/24"),        # RFC 5737 TEST-NET-1
    ipaddress.ip_network("192.88.99.0/24"),      # 6to4 Relay Anycast
    ipaddress.ip_network("192.168.0.0/16"),      # RFC 1918 private
    ipaddress.ip_network("198.18.0.0/15"),       # RFC 2544 Benchmarking
    ipaddress.ip_network("198.51.100.0/24"),     # RFC 5737 TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),      # RFC 5737 TEST-NET-3
    ipaddress.ip_network("224.0.0.0/4"),         # Multicast
    ipaddress.ip_network("240.0.0.0/4"),         # Reserved for future use
    ipaddress.ip_network("255.255.255.255/32"),  # Limited broadcast
]

# Blocked IPv6 CIDR ranges
_BLOCKED_NETWORKS_IPV6 = [
    ipaddress.ip_network("::/128"),              # Unspecified
    ipaddress.ip_network("::1/128"),             # Loopback
    ipaddress.ip_network("::ffff:0:0/96"),       # IPv4-mapped IPv6
    ipaddress.ip_network("64:ff9b::/96"),        # IPv4-IPv6 Translation (NAT64)
    ipaddress.ip_network("100::/64"),            # Discard prefix
    ipaddress.ip_network("2001:db8::/32"),       # Documentation
    ipaddress.ip_network("2002::/16"),           # 6to4 tunneling
    ipaddress.ip_network("fc00::/7"),            # Unique Local Address (ULA)
    ipaddress.ip_network("fe80::/10"),           # Link-local unicast
    ipaddress.ip_network("ff00::/8"),            # Multicast
]

# Known cloud metadata hostnames & IP strings
_BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "metadata.google.internal",
    "metadata.internal",
    "instance-data",
    "169.254.169.254",
    "169.254.169.253",
    "100.100.100.200",  # Alibaba Cloud metadata
})

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})


class SSRFSecurityError(ValueError):
    """Raised when an address or URL violates SSRF security rules."""


def validate_ip_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    """Validate a parsed IP address against all blocked ranges.

    Unpacks IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1 -> 127.0.0.1)
    and checks against all private, loopback, link-local, and reserved networks.
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped

    if isinstance(ip, ipaddress.IPv4Address):
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise SSRFSecurityError(f"IP {ip} is in a restricted range.")
        for net in _BLOCKED_NETWORKS_IPV4:
            if ip in net:
                raise SSRFSecurityError(f"IP {ip} is in blocked subnet {net}.")
    elif isinstance(ip, ipaddress.IPv6Address):
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise SSRFSecurityError(f"IPv6 {ip} is in a restricted range.")
        for net in _BLOCKED_NETWORKS_IPV6:
            if ip in net:
                raise SSRFSecurityError(f"IPv6 {ip} is in blocked subnet {net}.")


def resolve_and_validate_hostname(hostname: str) -> list[str]:
    """Resolve a hostname to IP addresses and validate EVERY returned address.

    Fails closed: Any resolution failure or presence of ANY restricted address
    raises SSRFSecurityError.
    """
    cleaned_host = hostname.strip().lower().rstrip(".")
    if not cleaned_host:
        raise SSRFSecurityError("Hostname is empty.")

    if cleaned_host in _BLOCKED_HOSTNAMES:
        raise SSRFSecurityError(f"Host '{cleaned_host}' is explicitly blocked.")

    # Check if host is an IP literal
    try:
        literal_ip = ipaddress.ip_address(cleaned_host)
        validate_ip_address(literal_ip)
        return [str(literal_ip)]
    except ValueError:
        pass

    try:
        addr_infos = socket.getaddrinfo(
            cleaned_host,
            None,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise SSRFSecurityError(f"DNS resolution failed for '{cleaned_host}': {exc}") from exc

    if not addr_infos:
        raise SSRFSecurityError(f"No DNS records returned for '{cleaned_host}'.")

    resolved_ips: list[str] = []
    for _, _, _, _, sockaddr in addr_infos:
        ip_str = str(sockaddr[0])
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            validate_ip_address(ip_obj)
            resolved_ips.append(ip_str)
        except ValueError as exc:
            raise SSRFSecurityError(f"Invalid resolved IP '{ip_str}': {exc}") from exc

    return resolved_ips


def is_safe_url(url: str) -> bool:
    """Quick boolean check whether a URL is safe to fetch."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
            return False
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        if port not in _ALLOWED_PORTS:
            return False
        if not parsed.hostname:
            return False
        resolve_and_validate_hostname(parsed.hostname)
        return True
    except Exception:
        return False


async def safe_http_fetch(
    url: str,
    *,
    max_redirects: int = 5,
    timeout_seconds: float = 15.0,
    max_bytes: int = 1_000_000,
    headers: dict[str, str] | None = None,
    proxy_url: str | None = None,
    limits: httpx.Limits | None = None,
) -> httpx.Response:
    """Execute a secure HTTP GET request with per-hop redirect validation.

    Validates scheme, port, hostname, and resolved IP addresses on every
    redirect hop prior to establishing connection.
    """
    current_url = url
    visited_urls: set[str] = set()
    clean_proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
    connection_limits = limits or httpx.Limits(max_keepalive_connections=20, max_connections=50)
    connect_timeout = min(5.0, timeout_seconds)
    req_timeout = httpx.Timeout(timeout_seconds, connect=connect_timeout)

    for _hop in range(max_redirects + 1):
        if current_url in visited_urls:
            raise SSRFSecurityError("Redirect loop detected.")
        visited_urls.add(current_url)

        parsed = urlsplit(current_url)
        if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
            raise SSRFSecurityError(f"Forbidden scheme: {parsed.scheme}")

        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        if port not in _ALLOWED_PORTS:
            raise SSRFSecurityError(f"Forbidden port: {port}")

        hostname = parsed.hostname
        if not hostname:
            raise SSRFSecurityError("Invalid URL: missing hostname.")

        # Validate IP addresses before socket connection
        resolve_and_validate_hostname(hostname)

        # Connect with follow_redirects=False to inspect each redirect
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=req_timeout,
            proxy=clean_proxy,
            limits=connection_limits,
            headers=headers,
        ) as client:
            response = await client.get(current_url)

            if response.is_redirect:
                location = response.headers.get("Location")
                if not location:
                    raise SSRFSecurityError("Redirect response missing Location header.")
                current_url = urljoin(current_url, location)
                continue

            content = await response.aread()
            if len(content) > max_bytes:
                response._content = content[:max_bytes]
            return response

    raise SSRFSecurityError(f"Exceeded maximum redirects ({max_redirects}).")
