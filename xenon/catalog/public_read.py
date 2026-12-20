"""One explicit public HTTPS read. No discovery, credentials or redirect hops."""

from __future__ import annotations

import ipaddress
import json
import re
import ssl
import time
from urllib.request import getproxies_environment, proxy_bypass

import httpx

from xenon.kernel.contracts import (
    Abort,
    Capability,
    EffectKind,
    Finish,
    ModelView,
    PlanProposal,
    Risk,
    StepContract,
    StepKind,
    ToolIntent,
    ToolSpec,
)
from xenon.nodes.network_security import is_internal_ip, resolve_host_ips
from xenon.nodes.tool_executor import ToolExecuteResult
from xenon.nodes.tool_families.web_tools import WebToolsMixin

NAME = "public_https_read"
WEATHER = "public_city_weather"
_LIMIT = 512 * 1024
_LINK = re.compile(r"https://[a-zA-Z0-9._~:/?=&%+,-]+")
_REQUEST = re.compile(
    r"(?:请|帮我|给我|一下|这个|这篇|该|的|内容|网页|页面|链接|文档|文章|接口|数据|"
    r"读取|查看|打开|获取|抓取|总结|概括|摘要|简要|并|"
    r"\b(?:please|read|fetch|show|open|summari[sz]e|this|the|page|article|api|json|document)\b|[\s：，。！？!])+",
    re.I,
)
_SUMMARY = re.compile(r"总结|概括|摘要|summari[sz]e", re.I)


def plan(name: str, url: str, description: str) -> tuple[ToolSpec, PlanProposal]:
    spec = ToolSpec(
        name=name,
        pack="core",
        capabilities=frozenset({Capability.REMOTE}),
        effects=frozenset({EffectKind.NETWORK}),
        risk=Risk.SENSITIVE,
        params_schema={"url": url},
        description=description,
    )
    intent = ToolIntent(Capability.REMOTE, {"tool_name": name, "url": url})
    return spec, PlanProposal(
        steps=(StepContract(1, StepKind.INSPECT, intent, targets=(url,)),)
    )


def _endpoint(url: str) -> httpx.URL | None:
    if len(url) > 2048 or not _LINK.fullmatch(url) or url.count("://") != 1:
        return None
    try:
        endpoint = httpx.URL(url)
    except httpx.InvalidURL:
        return None
    host = endpoint.host
    if (
        not re.fullmatch(r"(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}", host)
        or endpoint.port is not None
        or str(endpoint) != url
    ):
        return None
    if host.endswith((".local", ".internal", ".localhost", ".home.arpa")):
        return None
    if any(
        re.search(
            "token|secret|key|password|signature|credential|auth|^sig$", key, re.I
        )
        for key in endpoint.params
    ):
        return None
    return endpoint


def request(text: str) -> tuple[ToolSpec, PlanProposal] | None:
    if "天气" in text:
        from xenon.utils.weather import current_weather_url

        weather_url = current_weather_url(text)
        if weather_url:
            return plan(
                WEATHER, weather_url, "Read current weather for the specified city."
            )
    match = _LINK.search(text)
    if not match or (
        match.end() < len(text) and text[match.end()] not in " ，。！？\t\n\r"
    ):
        return None
    words = text[: match.start()] + " " + text[match.end() :]
    if not _REQUEST.fullmatch(words) or not re.search(
        r"读取|查看|打开|获取|抓取|总结|概括|摘要|read|fetch|show|open|summari[sz]e",
        words,
        re.I,
    ):
        return None
    url = match.group()
    endpoint = _endpoint(url)
    if not endpoint or endpoint.host in {"github.com", "www.github.com"}:
        return None
    return plan(
        NAME, url, "Read this single public HTTPS document without credentials."
    )


def needs_summary(text: str) -> bool:
    return bool(_SUMMARY.search(_LINK.sub("", text)))


def _read(endpoint: httpx.URL, address: str, name: str) -> ToolExecuteResult:
    host = endpoint.host
    # Pin direct connections to the validated IP, retaining the TLS name.
    # An explicitly configured HTTPS proxy owns DNS and egress policy for its hop.
    proxies = getproxies_environment()
    proxy = None if proxy_bypass(host) else proxies.get("https")
    target = endpoint if proxy else endpoint.copy_with(host=address)
    headers = {"Host": host, "Accept-Encoding": "identity"}
    with (
        httpx.Client(
            proxy=proxy,
            trust_env=False,
            verify=ssl.create_default_context(),
            timeout=12,
            follow_redirects=False,
        ) as client,
        client.stream(
            "GET", target, headers=headers, extensions={"sni_hostname": host}
        ) as response,
    ):
        code = response.status_code
        if code != 200:
            return ToolExecuteResult(
                name, False, "", error=f"HTTP {code}", raw={"status_code": code}
            )
        mime = (
            response.headers.get("content-type", "").partition(";")[0].strip().lower()
        )
        is_json = mime == "application/json" or mime.endswith("+json")
        if not is_json and mime not in {
            "text/plain",
            "text/html",
            "text/markdown",
            "text/csv",
        }:
            return ToolExecuteResult(name, False, "", error="Unsupported document type")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            return ToolExecuteResult(
                name, False, "", error="Unsupported content encoding"
            )
        data = bytearray()
        start = time.monotonic()
        for chunk in response.iter_raw():
            if len(data) + len(chunk) > _LIMIT or time.monotonic() - start > 15:
                return ToolExecuteResult(
                    name, False, "", error="Document exceeds 512 KiB or time limit"
                )
            data.extend(chunk)
        text = data.decode("utf-8-sig")
        if name == WEATHER:
            from xenon.utils.weather import current_weather_text

            try:
                text = current_weather_text(str(endpoint), text)
            except ValueError as exc:
                return ToolExecuteResult(name, False, "", error=str(exc))
        elif mime == "text/html":
            text = WebToolsMixin._html_to_text(
                re.sub(r"</title>", "</title>\n", text, flags=re.I)
            )
        elif is_json:
            text = json.dumps(json.loads(text), ensure_ascii=False, allow_nan=False)
            text.encode("utf-8")  # Reject lone surrogates before ledger serialization.
        text = text.strip()
        if not text or "\x00" in text:
            return ToolExecuteResult(name, False, "", error="Empty or binary document")
        if len(text) > 3800:
            text = text[:3800] + "\n… [truncated / 已截断]"
        return ToolExecuteResult(
            name,
            True,
            text,
            raw={"url": str(endpoint), "content": text, "status_code": 200},
        )


def fetch(url: str, *, name: str = NAME) -> ToolExecuteResult:
    endpoint = _endpoint(url)
    if not endpoint:
        return ToolExecuteResult(name, False, "", error="Invalid public HTTPS endpoint")
    try:
        addresses = [ipaddress.ip_address(ip) for ip in resolve_host_ips(endpoint.host)]
        if not addresses or any(
            not ip.is_global or is_internal_ip(ip) or getattr(ip, "ipv4_mapped", None)
            for ip in addresses
        ):
            return ToolExecuteResult(name, False, "", error="No safe public address")
        return _read(endpoint, str(min(addresses, key=lambda ip: ip.version)), name)
    except httpx.TimeoutException:
        return ToolExecuteResult(name, False, "", error="HTTPS request timed out")
    except (OSError, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
        return ToolExecuteResult(
            name, False, "", error="Unable to read UTF-8 text or JSON over HTTPS"
        )


def excerpt(view: ModelView) -> Finish | Abort:
    row = next(
        (
            r
            for r in reversed(view.working_set)
            if r.get("kind") == "tool_receipt" and r.get("tool") in {NAME, WEATHER}
        ),
        None,
    )
    if not row or row.get("status") != "ok" or not row.get("observation"):
        return Abort(str((row or {}).get("error") or "Missing public read receipt"))
    text = str(row["observation"])
    text = "".join(c for c in text if c.isprintable() or c == "\n")
    return Finish(text) if text.strip() else Abort("No readable content")
