"""Offline tests for SSRF-safe HTTPX source fetcher and DNS rebinding defenses."""

from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.services.source_fetcher import (
    PinningSyncBackend,
    SSRFBlockedError,
    SourceFetcher,
    resolve_and_validate_host,
    validate_url_syntax_and_host,
)


def _public_dns(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


def _fetch_settings(*, max_bytes: int = 200_000, max_retries: int = 1) -> Settings:
    return Settings(
        app_env="test",
        fetch_max_bytes=max_bytes,
        fetch_max_redirects=3,
        max_retries=max_retries,
        request_timeout=5.0,
        log_level="WARNING",
    )


@pytest.mark.parametrize(
    "unsafe_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/file.html",
        "https://user:pass@example.com/news",
        "https://example.com:8080/admin",
        "http://localhost/admin",
        "http://sub.localhost/test",
        "http://127.0.0.1/status",
        "http://127.1/status",
        "http://2130706433/status",
        "http://0x7f000001/status",
        "http://0177.0.0.1/status",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://172.16.0.1/internal",
        "http://192.168.1.1/router",
        "http://100.64.0.1/cgnat",
        "http://[::1]/loopback",
        "http://[::ffff:127.0.0.1]/mapped",
        "http://[fe80::1]/link-local",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_ssrf_blocks_malicious_urls_and_encoded_ips(unsafe_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        validate_url_syntax_and_host(unsafe_url)

    fetcher = SourceFetcher(_fetch_settings(), dns_resolver=_public_dns)
    res = fetcher.fetch(unsafe_url)
    assert res.ok is False
    assert res.attempts == 0


def test_dns_private_resolution_and_rebinding_blocked() -> None:
    def evil_dns(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.1"]

    with pytest.raises(SSRFBlockedError):
        resolve_and_validate_host("rebind.example", 443, dns_resolver=evil_dns)

    # Simulate DNS changing between pre-flight validation and connect_tcp
    calls = 0

    def rebinding_dns(_host: str, _port: int) -> list[str]:
        nonlocal calls
        calls += 1
        return ["93.184.216.34"] if calls == 1 else ["127.0.0.1"]

    pinned = {("rebind.example", 443): ("93.184.216.34",)}
    # First call succeeds
    assert resolve_and_validate_host("rebind.example", 443, dns_resolver=rebinding_dns) == (
        "93.184.216.34",
    )
    # Second call at connect_tcp detects rebinding to 127.0.0.1
    backend = PinningSyncBackend(dns_resolver=rebinding_dns, pinned_ips_by_host=pinned)
    with pytest.raises(SSRFBlockedError):
        backend.connect_tcp("rebind.example", 443)


def test_unsafe_redirect_target_blocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )

    fetcher = SourceFetcher(
        _fetch_settings(),
        transport=httpx.MockTransport(handler),
        dns_resolver=_public_dns,
    )
    res = fetcher.fetch("https://news.example/redirect-to-metadata")
    assert res.ok is False
    assert res.reason_code == "ssrf_blocked"


def test_404_403_paywall_and_soft_404_detected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/missing":
            return httpx.Response(404, headers={"Content-Type": "text/html"}, text="Not found")
        if path == "/forbidden":
            return httpx.Response(403, headers={"Content-Type": "text/html"}, text="Forbidden")
        if path == "/paywall":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text="<html><title>News</title><body><p>Subscribe to read the full story. For subscribers only.</p></body></html>",
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><title>404 Page Not Found</title><body><p>Sorry, we couldn't find that article.</p></body></html>",
        )

    fetcher = SourceFetcher(
        _fetch_settings(),
        transport=httpx.MockTransport(handler),
        dns_resolver=_public_dns,
    )
    assert fetcher.fetch("https://news.example/missing").reason_code == "http_404"
    assert fetcher.fetch("https://news.example/forbidden").reason_code == "http_403"
    assert fetcher.fetch("https://news.example/paywall").reason_code == "paywall_detected"
    assert fetcher.fetch("https://news.example/soft404").reason_code == "soft_404"


def test_retries_429_and_5xx_with_retry_after_and_exhaustion() -> None:
    calls = 0
    slept: list[float] = []

    def handler_429_then_ok(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "1.2"})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body><article>Acme launched a Bengaluru GCC on 2026-11-20.</article></body></html>",
        )

    fetcher = SourceFetcher(
        _fetch_settings(max_retries=1),
        transport=httpx.MockTransport(handler_429_then_ok),
        dns_resolver=_public_dns,
        sleep_fn=slept.append,
    )
    res = fetcher.fetch("https://news.example/retry-ok")
    assert res.ok is True
    assert slept == [1.2]
    assert res.attempts == 2

    # Second fetch hits per-run cache
    cached = fetcher.fetch("https://news.example/retry-ok?utm_source=test")
    assert cached.ok is True
    assert cached.from_cache is True
    assert cached.attempts == 0

    # Timeout exhaustion
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_fetcher = SourceFetcher(
        _fetch_settings(max_retries=1),
        transport=httpx.MockTransport(timeout_handler),
        dns_resolver=_public_dns,
        sleep_fn=lambda _: None,
    )
    t_res = timeout_fetcher.fetch("https://news.example/timeout")
    assert t_res.ok is False
    assert t_res.reason_code == "fetch_timeout"
    assert t_res.attempts == 2


def test_oversized_and_unsupported_content_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pdf":
            return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF-1.4")
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="A" * 5000,
        )

    fetcher = SourceFetcher(
        _fetch_settings(max_bytes=512),
        transport=httpx.MockTransport(handler),
        dns_resolver=_public_dns,
    )
    pdf_res = fetcher.fetch("https://news.example/pdf")
    assert pdf_res.ok is False
    assert pdf_res.reason_code == "unsupported_content_type"

    big_res = fetcher.fetch("https://news.example/huge")
    assert big_res.ok is False
    assert big_res.reason_code == "oversized_response"
