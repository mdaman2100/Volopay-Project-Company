"""Secure, SSRF-safe, bounded HTTPX source fetcher for Phase 3 verification."""

from __future__ import annotations

import ipaddress
import random
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpcore
import httpx
from bs4 import BeautifulSoup

from app.config import Settings
from app.logging_config import get_logger
from app.services.deduplication import canonicalize_url

logger = get_logger(__name__)

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({None, 80, 443})
SUPPORTED_MEDIA_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

_CAPTCHA_MARKERS = (
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "attention required! | cloudflare",
    "checking your browser before accessing",
)
_LOGIN_WALL_MARKERS = (
    "sign in to continue reading",
    "log in to continue reading",
    "please sign in to view",
    "create a free account to continue",
    "member login required",
)
_PAYWALL_MARKERS = (
    "subscribe to read the full",
    "for subscribers only",
    "exclusive to subscribers",
    "unlock this article",
    "already a subscriber",
    "you have reached your free article limit",
    "become a subscriber to continue",
)
_SOFT_404_MARKERS = (
    "404 not found",
    "page not found",
    "article not found",
    "sorry, we couldn't find",
    "we cannot find the page",
    "this page is no longer available",
    "error 404",
)


class SSRFBlockedError(ValueError):
    """Raised when a URL, IP, redirect, or DNS resolution fails SSRF safety checks."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass
class FetchResult:
    """Normalized outcome of fetching a single public source URL."""

    requested_url: str
    final_url: str
    ok: bool
    status_code: int | None = None
    reason_code: str = "ok"
    error_message: str | None = None
    content_type: str | None = None
    html_or_text: str = ""
    redirect_chain: list[str] = field(default_factory=list)
    from_cache: bool = False
    attempts: int = 0


def is_ip_address_safe(ip_str: str) -> bool:
    """Return True only if ip_str is a publicly routable global IP address."""
    cleaned = ip_str.strip().strip("[]")
    if "%" in cleaned:
        # Reject IPv6 zone IDs (e.g. fe80::1%eth0)
        return False
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError:
        return False

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _check_ip_obj_safe(ip_obj.ipv4_mapped)
    return _check_ip_obj_safe(ip_obj)


def _check_ip_obj_safe(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        return False
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NETWORK:
        return False
    return True


def _try_parse_encoded_ipv4(hostname: str) -> ipaddress.IPv4Address | None:
    """Detect decimal, hex, octal, or shorthand IPv4 literals (e.g. 2130706433, 0x7f000001, 127.1)."""
    host = hostname.strip().rstrip(".")
    if not host:
        return None
    parts = host.split(".")
    if len(parts) > 4:
        return None
    # Single integer or hex token without dots
    if len(parts) == 1:
        val = _parse_int_token(parts[0])
        if val is not None and 0 <= val <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(val)
        return None

    parsed_parts: list[int] = []
    for idx, part in enumerate(parts):
        val = _parse_int_token(part)
        if val is None or val < 0:
            return None
        if idx < len(parts) - 1:
            if val > 0xFF:
                return None
            parsed_parts.append(val)
        else:
            max_tail = (1 << (8 * (5 - len(parts)))) - 1
            if val > max_tail:
                return None
            parsed_parts.append(val)

    # Reconstruct 32-bit IPv4 integer per inet_aton rules
    ip_int = 0
    for idx, val in enumerate(parsed_parts[:-1]):
        ip_int |= val << (8 * (3 - idx))
    ip_int |= parsed_parts[-1]
    return ipaddress.IPv4Address(ip_int)


def _parse_int_token(token: str) -> int | None:
    if not token:
        return None
    low = token.lower()
    try:
        if low.startswith("0x"):
            return int(low, 16)
        if low.startswith("0") and len(low) > 1 and all(c in "01234567" for c in low):
            return int(low, 8)
        if low.isdigit():
            return int(low, 10)
    except ValueError:
        return None
    return None


def validate_url_syntax_and_host(url: str) -> tuple[str, int]:
    """Validate HTTP(S) URL syntax, port, embedded creds, and static hostname/IP rules."""
    if not isinstance(url, str) or not url.strip():
        raise SSRFBlockedError("invalid_url", "Empty URL")
    cleaned = url.strip()
    if len(cleaned) > 2048 or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise SSRFBlockedError("invalid_url", "Malformed URL characters or length")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFBlockedError("unsupported_scheme", f"Blocked URL scheme: {scheme or 'none'}")
    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError("embedded_credentials", "URLs with embedded credentials are forbidden")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError("invalid_port", "Invalid URL port") from exc
    if port not in ALLOWED_PORTS:
        raise SSRFBlockedError("unsafe_port", f"Blocked non-standard port: {port}")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("invalid_url", "URL missing hostname")
    if (
        hostname in BLOCKED_HOSTNAMES
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise SSRFBlockedError("ssrf_blocked", f"Blocked local/internal hostname: {hostname}")

    # Direct IPv6 / IPv4 check
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if not is_ip_address_safe(str(ip_literal)):
            raise SSRFBlockedError("ssrf_blocked", f"Blocked unsafe IP literal: {hostname}")
        return hostname, port or (443 if scheme == "https" else 80)

    # Encoded / shorthand IPv4 check (decimal, hex, octal, 127.1)
    encoded_ipv4 = _try_parse_encoded_ipv4(hostname)
    if encoded_ipv4 is not None:
        if not is_ip_address_safe(str(encoded_ipv4)):
            raise SSRFBlockedError("ssrf_blocked", f"Blocked encoded IP literal: {hostname}")
        return str(encoded_ipv4), port or (443 if scheme == "https" else 80)

    return hostname, port or (443 if scheme == "https" else 80)


def default_dns_resolver(hostname: str, port: int) -> list[str]:
    """Resolve hostname to a list of IP strings using socket.getaddrinfo."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ips.append(str(sockaddr[0]))
    return ips


def resolve_and_validate_host(
    hostname: str,
    port: int,
    *,
    dns_resolver: Callable[[str, int], list[str]] = default_dns_resolver,
) -> tuple[str, ...]:
    """Resolve DNS and fail closed if any resolved IP is private, loopback, or non-global."""
    # If already a validated IP literal, return directly after safety check.
    try:
        ipaddress.ip_address(hostname)
        if not is_ip_address_safe(hostname):
            raise SSRFBlockedError("ssrf_blocked", f"Blocked IP literal: {hostname}")
        return (hostname,)
    except ValueError:
        pass

    try:
        resolved = dns_resolver(hostname, port)
    except OSError as exc:
        raise SSRFBlockedError("dns_resolution_failed", f"DNS resolution failed for {hostname}") from exc

    unique_ips: list[str] = []
    seen: set[str] = set()
    for ip_str in resolved:
        clean_ip = ip_str.split("%")[0].strip()
        if not is_ip_address_safe(clean_ip):
            raise SSRFBlockedError(
                "ssrf_blocked",
                f"DNS resolved {hostname} to blocked address",
            )
        if clean_ip not in seen:
            seen.add(clean_ip)
            unique_ips.append(clean_ip)

    if not unique_ips:
        raise SSRFBlockedError("dns_resolution_failed", f"No usable IPs for {hostname}")
    return tuple(unique_ips)


class PinningSyncBackend(httpcore.SyncBackend):
    """Network backend that validates DNS right at connect time and pins the validated IP."""

    def __init__(
        self,
        *,
        dns_resolver: Callable[[str, int], list[str]] = default_dns_resolver,
        pinned_ips_by_host: Mapping[tuple[str, int], tuple[str, ...]] | None = None,
    ) -> None:
        super().__init__()
        self._dns_resolver = dns_resolver
        self._pinned = pinned_ips_by_host if pinned_ips_by_host is not None else {}

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        current_ips = resolve_and_validate_host(
            host, port, dns_resolver=self._dns_resolver
        )
        expected_ips = self._pinned.get((host.lower(), port))
        if expected_ips is not None:
            overlap = [ip for ip in current_ips if ip in expected_ips]
            if not overlap:
                raise SSRFBlockedError(
                    "dns_rebinding_detected",
                    f"DNS rebinding detected for {host}",
                )
            target_ip = overlap[0]
        else:
            target_ip = current_ips[0]

        return super().connect_tcp(
            target_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


def _parse_retry_after(headers: Mapping[str, str]) -> float | None:
    raw = None
    for key, val in headers.items():
        if key.lower() == "retry-after":
            raw = str(val).strip()
            break
    if not raw:
        return None
    try:
        secs = float(raw)
        if secs >= 0:
            return min(secs, 30.0)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return min(max(delta, 0.0), 30.0)
    except (TypeError, ValueError):
        return None


def _classify_page_access(status_code: int, body_text: str) -> str | None:
    """Detect access walls, paywalls, CAPTCHAs, and soft-404s without bypassing anything."""
    soup = BeautifulSoup(body_text[:250_000], "html.parser")
    title_text = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    visible_text = " ".join(soup.get_text(" ", strip=True).split())
    lower_visible = visible_text.lower()
    combined = f"{title_text} {lower_visible[:4000]}"

    if any(marker in combined for marker in _CAPTCHA_MARKERS):
        return "captcha_detected"
    if status_code in (401, 403):
        if any(marker in combined for marker in _PAYWALL_MARKERS):
            return "paywall_detected"
        if any(marker in combined for marker in _LOGIN_WALL_MARKERS):
            return "login_wall_detected"
        return f"http_{status_code}"

    if any(marker in combined for marker in _PAYWALL_MARKERS) and len(visible_text) < 1200:
        return "paywall_detected"
    if any(marker in combined for marker in _LOGIN_WALL_MARKERS) and len(visible_text) < 1200:
        return "login_wall_detected"
    if any(marker in title_text for marker in _SOFT_404_MARKERS) or (
        any(marker in lower_visible[:1000] for marker in _SOFT_404_MARKERS)
        and len(visible_text) < 900
    ):
        return "soft_404"
    return None


class SourceFetcher:
    """SSRF-safe, bounded, cached HTTPX source fetcher."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        dns_resolver: Callable[[str, int], list[str]] = default_dns_resolver,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._external_transport = transport
        self._dns_resolver = dns_resolver
        self._sleep_fn = sleep_fn
        self._cache: dict[str, FetchResult] = {}
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(settings.fetch_concurrency)

    def fetch(self, url: str) -> FetchResult:
        """Fetch a public HTML/text URL safely with caching, redirect checks, and size caps."""
        try:
            canonical_key = canonicalize_url(url)
        except ValueError:
            return FetchResult(
                requested_url=url,
                final_url=url,
                ok=False,
                reason_code="invalid_url",
                error_message="Malformed URL",
            )

        with self._lock:
            cached = self._cache.get(canonical_key)
        if cached is not None:
            return FetchResult(
                requested_url=url,
                final_url=cached.final_url,
                ok=cached.ok,
                status_code=cached.status_code,
                reason_code=cached.reason_code,
                error_message=cached.error_message,
                content_type=cached.content_type,
                html_or_text=cached.html_or_text,
                redirect_chain=list(cached.redirect_chain),
                from_cache=True,
                attempts=0,
            )

        with self._semaphore:
            result = self._fetch_uncached(url)

        with self._lock:
            self._cache[canonical_key] = result
            if result.final_url:
                try:
                    self._cache[canonicalize_url(result.final_url)] = result
                except ValueError:
                    pass
        return result

    def _fetch_uncached(self, url: str) -> FetchResult:
        current_url = url.strip()
        redirect_chain: list[str] = []
        pinned_ips: dict[tuple[str, int], tuple[str, ...]] = {}
        total_attempts = 0

        for _hop in range(self._settings.fetch_max_redirects + 1):
            try:
                host, port = validate_url_syntax_and_host(current_url)
                ips = resolve_and_validate_host(
                    host, port, dns_resolver=self._dns_resolver
                )
                pinned_ips[(host.lower(), port)] = ips
            except SSRFBlockedError as exc:
                logger.warning(
                    "Blocked unsafe source URL (%s)",
                    exc.reason_code,
                    extra={"stage": "verification_fetch"},
                )
                return FetchResult(
                    requested_url=url,
                    final_url=current_url,
                    ok=False,
                    reason_code=exc.reason_code,
                    error_message=str(exc),
                    redirect_chain=redirect_chain,
                    attempts=total_attempts,
                )

            hop_result, attempts_used = self._request_single_hop_with_retries(
                requested_url=url,
                hop_url=current_url,
                pinned_ips=pinned_ips,
                redirect_chain=redirect_chain,
            )
            total_attempts += attempts_used

            if hop_result.status_code in {301, 302, 303, 307, 308}:
                location = hop_result.error_message  # carries raw Location header safely
                if not location:
                    return FetchResult(
                        requested_url=url,
                        final_url=current_url,
                        ok=False,
                        status_code=hop_result.status_code,
                        reason_code="invalid_redirect",
                        error_message="Redirect response missing Location header",
                        redirect_chain=redirect_chain,
                        attempts=total_attempts,
                    )
                next_url = urljoin(current_url, location)
                redirect_chain.append(current_url)
                current_url = next_url
                continue

            hop_result.attempts = total_attempts
            return hop_result

        return FetchResult(
            requested_url=url,
            final_url=current_url,
            ok=False,
            reason_code="too_many_redirects",
            error_message=f"Exceeded max redirects ({self._settings.fetch_max_redirects})",
            redirect_chain=redirect_chain,
            attempts=total_attempts,
        )

    def _build_client(
        self, pinned_ips: Mapping[tuple[str, int], tuple[str, ...]]
    ) -> httpx.Client:
        if self._external_transport is not None:
            transport = self._external_transport
        else:
            ssl_ctx = ssl.create_default_context()
            transport = httpx.HTTPTransport(verify=ssl_ctx, trust_env=False, retries=0)
            pool = getattr(transport, "_pool", None)
            if pool is not None and hasattr(pool, "_network_backend"):
                pool._network_backend = PinningSyncBackend(
                    dns_resolver=self._dns_resolver,
                    pinned_ips_by_host=pinned_ips,
                )
        return httpx.Client(
            transport=transport,
            timeout=self._settings.request_timeout,
            follow_redirects=False,
            trust_env=False,
            headers={
                "User-Agent": "GCCGrowthEngine-Verifier/0.3 (+local-research)",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            },
        )

    def _request_single_hop_with_retries(
        self,
        *,
        requested_url: str,
        hop_url: str,
        pinned_ips: Mapping[tuple[str, int], tuple[str, ...]],
        redirect_chain: list[str],
    ) -> tuple[FetchResult, int]:
        attempts = 0
        max_attempts = 1 + self._settings.max_retries

        while attempts < max_attempts:
            attempts += 1
            try:
                with self._build_client(pinned_ips) as client:
                    with client.stream("GET", hop_url) as resp:
                        status_code = resp.status_code

                        if status_code in {301, 302, 303, 307, 308}:
                            location = resp.headers.get("location", "").strip()
                            return (
                                FetchResult(
                                    requested_url=requested_url,
                                    final_url=hop_url,
                                    ok=False,
                                    status_code=status_code,
                                    reason_code="redirect",
                                    error_message=location,
                                    redirect_chain=list(redirect_chain),
                                ),
                                attempts,
                            )

                        if status_code in TRANSIENT_STATUS_CODES:
                            if attempts < max_attempts:
                                delay = _parse_retry_after(resp.headers)
                                if delay is None:
                                    delay = min(1.5 ** attempts + random.uniform(0.05, 0.3), 15.0)
                                self._sleep_fn(delay)
                                continue
                            reason = "rate_limited" if status_code == 429 else "http_5xx"
                            return (
                                FetchResult(
                                    requested_url=requested_url,
                                    final_url=hop_url,
                                    ok=False,
                                    status_code=status_code,
                                    reason_code=reason,
                                    error_message=f"Transient HTTP status {status_code}",
                                    redirect_chain=list(redirect_chain),
                                ),
                                attempts,
                            )

                        if status_code in {404, 410}:
                            return (
                                FetchResult(
                                    requested_url=requested_url,
                                    final_url=hop_url,
                                    ok=False,
                                    status_code=status_code,
                                    reason_code="http_404",
                                    error_message=f"Source returned HTTP {status_code}",
                                    redirect_chain=list(redirect_chain),
                                ),
                                attempts,
                            )

                        content_type_raw = resp.headers.get("content-type", "")
                        media_type = content_type_raw.split(";")[0].strip().lower()
                        if media_type and media_type not in SUPPORTED_MEDIA_TYPES:
                            return (
                                FetchResult(
                                    requested_url=requested_url,
                                    final_url=hop_url,
                                    ok=False,
                                    status_code=status_code,
                                    reason_code="unsupported_content_type",
                                    error_message=f"Unsupported content type: {media_type}",
                                    content_type=media_type,
                                    redirect_chain=list(redirect_chain),
                                ),
                                attempts,
                            )

                        content_len = resp.headers.get("content-length")
                        if content_len and content_len.isdigit():
                            if int(content_len) > self._settings.fetch_max_bytes:
                                return (
                                    FetchResult(
                                        requested_url=requested_url,
                                        final_url=hop_url,
                                        ok=False,
                                        status_code=status_code,
                                        reason_code="oversized_response",
                                        error_message="Response exceeded max byte limit",
                                        content_type=media_type or None,
                                        redirect_chain=list(redirect_chain),
                                    ),
                                    attempts,
                                )

                        buf = bytearray()
                        for chunk in resp.iter_bytes():
                            buf.extend(chunk)
                            if len(buf) > self._settings.fetch_max_bytes:
                                return (
                                    FetchResult(
                                        requested_url=requested_url,
                                        final_url=hop_url,
                                        ok=False,
                                        status_code=status_code,
                                        reason_code="oversized_response",
                                        error_message="Streamed response exceeded max byte limit",
                                        content_type=media_type or None,
                                        redirect_chain=list(redirect_chain),
                                    ),
                                    attempts,
                                )

                        encoding = resp.encoding or "utf-8"
                        text = buf.decode(encoding, errors="replace")

                        access_issue = _classify_page_access(status_code, text)
                        if access_issue is not None:
                            return (
                                FetchResult(
                                    requested_url=requested_url,
                                    final_url=hop_url,
                                    ok=False,
                                    status_code=status_code,
                                    reason_code=access_issue,
                                    error_message=f"Access/content issue: {access_issue}",
                                    content_type=media_type or None,
                                    redirect_chain=list(redirect_chain),
                                ),
                                attempts,
                            )

                        if status_code >= 400:
                            return (
                                FetchResult(
                                    requested_url=requested_url,
                                    final_url=hop_url,
                                    ok=False,
                                    status_code=status_code,
                                    reason_code=f"http_{status_code}",
                                    error_message=f"Source returned HTTP {status_code}",
                                    content_type=media_type or None,
                                    redirect_chain=list(redirect_chain),
                                ),
                                attempts,
                            )

                        return (
                            FetchResult(
                                requested_url=requested_url,
                                final_url=hop_url,
                                ok=True,
                                status_code=status_code,
                                reason_code="ok",
                                content_type=media_type or "text/html",
                                html_or_text=text,
                                redirect_chain=list(redirect_chain),
                            ),
                            attempts,
                        )
            except SSRFBlockedError as exc:
                return (
                    FetchResult(
                        requested_url=requested_url,
                        final_url=hop_url,
                        ok=False,
                        reason_code=exc.reason_code,
                        error_message=str(exc),
                        redirect_chain=list(redirect_chain),
                    ),
                    attempts,
                )
            except httpx.TimeoutException:
                if attempts < max_attempts:
                    self._sleep_fn(min(1.5 ** attempts, 10.0))
                    continue
                return (
                    FetchResult(
                        requested_url=requested_url,
                        final_url=hop_url,
                        ok=False,
                        reason_code="fetch_timeout",
                        error_message="Request timed out",
                        redirect_chain=list(redirect_chain),
                    ),
                    attempts,
                )
            except httpx.TransportError as exc:
                if attempts < max_attempts:
                    self._sleep_fn(min(1.5 ** attempts, 10.0))
                    continue
                return (
                    FetchResult(
                        requested_url=requested_url,
                        final_url=hop_url,
                        ok=False,
                        reason_code="network_error",
                        error_message=f"Transport failure: {type(exc).__name__}",
                        redirect_chain=list(redirect_chain),
                    ),
                    attempts,
                )

        return (
            FetchResult(
                requested_url=requested_url,
                final_url=hop_url,
                ok=False,
                reason_code="network_error",
                error_message="Exhausted fetch attempts",
                redirect_chain=list(redirect_chain),
            ),
            attempts,
        )
