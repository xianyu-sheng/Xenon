"""Network safety primitives shared by read-only network tools.

The network tools deliberately keep URL validation separate from HTTP client
code.  This gives future tool families one small, auditable boundary for SSRF
policy and redirect handling while preserving the old ``tool_node`` exports.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

MAX_REDIRECTS = 5

_SENSITIVE_REDIRECT_HEADERS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie"}
)


def _url_origin(url) -> tuple[str, str, int | None]:
    """Return normalized (scheme, host, effective_port) for origin checks."""
    scheme = (url.scheme or "").lower()
    host = (url.host or "").lower()
    port = url.port
    if port is None:
        if scheme == "http":
            port = 80
        elif scheme == "https":
            port = 443
    return (scheme, host, port)


class SSRFRedirectError(Exception):
    """Raised when a redirect target fails SSRF validation."""


class SecurityError(Exception):
    """Security policy violation raised by tool validation."""


RFC1918_NETWORKS: list[ipaddress._BaseNetwork] = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fc00::/7"),
]


def is_rfc1918_private(ip: ipaddress._BaseAddress) -> bool:
    """Check RFC 1918/RFC 6598 private ranges without overblocking 198.18/15."""
    return any(ip in network for network in RFC1918_NETWORKS)


def is_internal_ip(ip: ipaddress._BaseAddress) -> bool:
    """Return whether an address is not an externally routable destination."""
    mapped_ipv4 = getattr(ip, "ipv4_mapped", None)
    if mapped_ipv4 is not None and is_internal_ip(mapped_ipv4):
        return True
    if ip.version == 4 and ip in ipaddress.ip_network("0.0.0.0/8"):
        return True
    return bool(
        ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or is_rfc1918_private(ip)
    )


def resolve_host_ips(host: str) -> list[str]:
    """Resolve a host to all unique IPv4/IPv6 addresses in stable order."""
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return []
    resolved: list[str] = []
    for info in infos:
        ip = info[4][0].split("%", 1)[0]
        if ip not in resolved:
            resolved.append(ip)
    return resolved


# Kept as a compatibility export for existing callers. An allowlisted hostname
# still has to resolve to safe addresses before a request can be sent.
SSRF_DOMAIN_ALLOWLIST: frozenset[str] = frozenset(
    {
        "wttr.in",
        "weather.com.cn",
        "api.github.com",
        "raw.githubusercontent.com",
        "httpbin.org",
        "postman-echo.com",
    }
)


def ssrf_check_url(url: str) -> tuple[bool, str]:
    """Validate a URL before opening a network connection."""
    try:
        parsed = urlparse(url)
    except Exception as exc:  # pragma: no cover - urllib rarely raises
        return False, f"URL 解析失败: {exc}"
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"仅允许 http/https 协议，拒绝: {scheme or '(空)'}"
    host = parsed.hostname
    if not host:
        return False, "URL 缺少 host"

    address, reason = _validated_connection_address(host)
    return address is not None, reason


def _validated_connection_address(
    host: str, *, allow_loopback: bool = False
) -> tuple[str | None, str]:
    """Resolve a host once and return an address safe to use for this hop."""
    ips = resolve_host_ips(host)
    if not ips:
        return None, f"无法解析 host: {host}"
    parsed_ips: list[ipaddress._BaseAddress] = []
    for ip_string in ips:
        try:
            ip = ipaddress.ip_address(ip_string)
        except ValueError:
            continue
        public_ip = getattr(ip, "ipv4_mapped", None) or ip
        if allow_loopback and ip.is_loopback:
            parsed_ips.append(ip)
            continue
        if is_internal_ip(ip) or not public_ip.is_global:
            return None, f"禁止访问内网/保留地址: {host} -> {ip_string}"
        parsed_ips.append(ip)
    if not parsed_ips:
        return None, f"无法解析 host: {host}"
    if allow_loopback and any(not ip.is_loopback for ip in parsed_ips):
        return None, f"本地 MCP 地址解析到了非 loopback 地址: {host}"
    # Resolve and validate the full answer set, then use one exact validated
    # address. HTTPX must never resolve the original hostname a second time.
    return str(parsed_ips[0]), ""


def _host_header(url) -> str:
    host = url.host or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = url.port
    default_port = 80 if url.scheme == "http" else 443
    if port is not None and port != default_port:
        return f"{host}:{port}"
    return host


def _is_explicit_loopback_host(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def build_pinned_request(
    client,
    method: str,
    url: str,
    headers: dict | None = None,
    *,
    allow_loopback: bool = False,
    **request_kwargs,
):
    """Build a request whose socket target is the address validated for its URL.

    Callers that explicitly configured a local loopback MCP server may opt in
    to loopback addresses. A hostname that happens to resolve to loopback does
    not receive that exception unless its configured URL is itself localhost.
    """
    import httpx

    original_url = httpx.URL(url)
    host = original_url.host or ""
    address, reason = _validated_connection_address(
        host,
        allow_loopback=allow_loopback and _is_explicit_loopback_host(host),
    )
    if address is None:
        raise SSRFRedirectError(f"{url}: {reason}")
    target_url = original_url.copy_with(host=address)
    pinned_headers = dict(headers) if headers else {}
    pinned_headers["Host"] = _host_header(original_url)
    extensions = dict(request_kwargs.pop("extensions", {}) or {})
    if original_url.scheme == "https":
        extensions["sni_hostname"] = host
    return client.build_request(
        method,
        target_url,
        headers=pinned_headers,
        extensions=extensions,
        **request_kwargs,
    )


def fetch_with_redirect_check(
    client,
    url: str,
    headers: dict | None = None,
    *,
    check_url=None,
    max_body_bytes: int | None = None,
    max_elapsed_seconds: float | None = None,
    max_redirects: int = MAX_REDIRECTS,
):
    """Follow redirects one hop at a time, validating every Location target.

    ``check_url`` is injectable so compatibility wrappers can preserve their
    historical monkeypatch seam without duplicating redirect policy.
    """
    import httpx

    current = url
    current_url = httpx.URL(current)
    request_headers = dict(headers) if headers else {"User-Agent": "Xenon/0.2"}
    if max_body_bytes is not None:
        request_headers.setdefault("Accept-Encoding", "identity")
    checker = check_url or ssrf_check_url
    httpx_client = hasattr(client, "build_request") and hasattr(client, "send")
    if not httpx_client:
        raise TypeError("SSRF-safe fetches require an HTTPX Client")
    for redirect_count in range(max_redirects + 1):
        if checker is not ssrf_check_url:
            ok, reason = checker(current)
            if not ok:
                raise SSRFRedirectError(f"{current}: {reason}")
        request = build_pinned_request(client, "GET", current, request_headers)
        response = client.send(request, stream=max_body_bytes is not None)
        # Keep public response metadata in the requested URL coordinate system
        # even though the socket target is the validated IP.
        response.request.url = current_url
        if not response.is_redirect:
            if max_body_bytes is not None:
                chunks: list[bytes] = []
                total = 0
                truncated = False
                import time

                started = time.monotonic()
                try:
                    encoding = response.headers.get("content-encoding", "identity")
                    if encoding.casefold() not in {"", "identity"}:
                        raise ValueError(
                            "HTTP response ignored the identity encoding request"
                        )
                    for chunk in response.iter_raw(
                        chunk_size=min(64 * 1024, max_body_bytes + 1)
                    ):
                        if (
                            max_elapsed_seconds is not None
                            and time.monotonic() - started > max_elapsed_seconds
                        ):
                            raise httpx.TimeoutException(
                                "HTTP response exceeded its time budget",
                                request=response.request,
                            )
                        remaining = max_body_bytes - total
                        if len(chunk) > remaining:
                            if remaining > 0:
                                chunks.append(chunk[:remaining])
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                finally:
                    status_code = response.status_code
                    response_headers = dict(response.headers)
                    request = response.request
                    response.close()
                content = b"".join(chunks)
                response_headers.pop("content-encoding", None)
                response_headers.pop("transfer-encoding", None)
                response_headers["content-length"] = str(len(content))
                response = httpx.Response(
                    status_code,
                    headers=response_headers,
                    content=content,
                    request=request,
                    extensions={"xenon_truncated": truncated},
                )
            return response
        location = response.headers.get("location", "")
        if not location:
            if hasattr(response, "close"):
                response.close()
            return response
        if redirect_count >= max_redirects:
            if max_redirects == 0:
                return response
            if hasattr(response, "close"):
                response.close()
            raise SSRFRedirectError(f"重定向次数超过上限 ({max_redirects})")
        next_parsed = current_url.join(location)
        next_url = str(next_parsed)
        if _url_origin(next_parsed) != _url_origin(current_url):
            request_headers = {
                k: v
                for k, v in request_headers.items()
                if k.lower() not in _SENSITIVE_REDIRECT_HEADERS
            }
        current = next_url
        current_url = next_parsed
        if hasattr(response, "close"):
            response.close()
    raise SSRFRedirectError(f"重定向次数超过上限 ({max_redirects})")
