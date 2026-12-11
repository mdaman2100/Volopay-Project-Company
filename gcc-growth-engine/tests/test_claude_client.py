"""Offline tests for Anthropic client wrapper, retries, budgets, and usage tracking."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from app.config import Settings
from app.schemas import RunConfig
from app.services.claude_client import (
    AnthropicDiscoveryClient,
    ClaudeAuthError,
    ClaudePermanentError,
    ClaudeTransientError,
    parse_retry_after,
)
from app.services.usage_tracker import BudgetExhaustedError, UsageTracker


def _make_httpx_response(status_code: int, headers: dict[str, str] | None = None) -> httpx.Response:
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return httpx.Response(status_code=status_code, headers=headers or {}, request=req)


def _fake_message(
    *,
    text: str = '{"candidates": []}',
    stop_reason: str = "end_turn",
    input_tokens: int = 120,
    output_tokens: int = 80,
    cache_create: int = 10,
    cache_read: int = 20,
    web_searches: int = 2,
    search_urls: list[str] | None = None,
    tool_error_code: str | None = None,
) -> SimpleNamespace:
    blocks: list[Any] = [
        SimpleNamespace(
            type="server_tool_use",
            id="srv_1",
            name="web_search",
            input={"query": "GCC India Bengaluru 2026"},
        )
    ]
    if tool_error_code is not None:
        blocks.append(
            SimpleNamespace(
                type="web_search_tool_result",
                tool_use_id="srv_1",
                content=SimpleNamespace(
                    type="web_search_tool_result_error", error_code=tool_error_code
                ),
            )
        )
    elif search_urls:
        blocks.append(
            SimpleNamespace(
                type="web_search_tool_result",
                tool_use_id="srv_1",
                content=[
                    SimpleNamespace(
                        type="web_search_result",
                        url=url,
                        title="News article",
                        page_age="2026-12-01",
                        encrypted_content="enc",
                    )
                    for url in search_urls
                ],
            )
        )

    citations = [
        SimpleNamespace(
            type="web_search_result_location",
            url=url,
            title="News article",
            cited_text="Company opened GCC.",
            encrypted_index="0",
        )
        for url in (search_urls or [])
    ]
    blocks.append(SimpleNamespace(type="text", text=text, citations=citations))

    usage = SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_create,
        cache_read_input_tokens=cache_read,
        server_tool_use=SimpleNamespace(
            web_search_requests=web_searches,
            web_fetch_requests=0,
        ),
    )
    return SimpleNamespace(
        content=blocks,
        stop_reason=stop_reason,
        usage=usage,
    )


def _live_settings(max_retries: int = 2, max_api_requests: int = 4) -> Settings:
    return Settings(
        app_env="test",
        anthropic_api_key="test-key-not-real",
        anthropic_model="claude-test-model",
        max_retries=max_retries,
        max_api_requests=max_api_requests,
        max_web_searches=5,
        max_output_tokens=2048,
    )


def test_parse_retry_after_and_token_accounting() -> None:
    assert parse_retry_after({"Retry-After": "3.5"}) == 3.5
    assert parse_retry_after({"retry-after": "120"}) == 60.0
    assert parse_retry_after(None) is None

    cfg = RunConfig(max_web_searches=5, max_api_requests=4, max_output_tokens=2048)
    tracker = UsageTracker.from_run_config(cfg)
    assert tracker.estimate_cost_usd("claude-test-model") is None


def test_auth_error_never_retried() -> None:
    calls = 0

    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise anthropic.AuthenticationError(
                message="invalid api key sk-ant-secret",
                response=_make_httpx_response(401),
                body=None,
            )

    settings = _live_settings(max_retries=2)
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=4))
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ClaudeAuthError):
        client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)
    assert calls == 1
    assert tracker.retries == 0


def test_rate_limit_retries_with_retry_after_and_succeeds() -> None:
    calls = 0
    slept: list[float] = []

    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise anthropic.RateLimitError(
                    message="rate limited",
                    response=_make_httpx_response(429, {"Retry-After": "1.5"}),
                    body=None,
                )
            return _fake_message(search_urls=["https://news.example/gcc"])

    settings = _live_settings(max_retries=2, max_api_requests=4)
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=4))
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
        sleep_fn=slept.append,
    )
    resp = client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)
    assert calls == 2
    assert slept == [1.5]
    assert tracker.api_requests == 2
    assert tracker.retries == 1
    assert tracker.unknown_usage_failures == 1
    assert tracker.input_tokens == 120
    assert tracker.output_tokens == 80
    assert tracker.cache_creation_input_tokens == 10
    assert tracker.cache_read_input_tokens == 20
    assert "https://news.example/gcc" in resp.grounded_urls


def test_timeout_exhausts_retries_and_tracks_conservative_failure() -> None:
    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            raise anthropic.APITimeoutError(
                request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            )

    settings = _live_settings(max_retries=1, max_api_requests=4)
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=4))
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ClaudeTransientError):
        client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)
    assert tracker.api_requests == 2
    assert tracker.retries == 1
    assert tracker.unknown_usage_failures == 2


def test_truncated_output_and_search_tool_error_captured() -> None:
    msg = _fake_message(
        text='{"candidates": []}',
        stop_reason="max_tokens",
        tool_error_code="too_many_requests",
    )
    settings = _live_settings()
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=4))
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(
            messages=SimpleNamespace(create=lambda **_: msg)
        ),
        sleep_fn=lambda _: None,
    )
    resp = client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)
    assert resp.truncated is True
    assert resp.stop_reason == "max_tokens"
    assert resp.tool_errors == [{"tool_use_id": "srv_1", "error_code": "too_many_requests"}]


def test_budget_exhausted_blocks_additional_calls() -> None:
    settings = _live_settings(max_api_requests=1)
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=2, max_api_requests=1))
    tracker.record_request_attempt()
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=SimpleNamespace()),
    )
    with pytest.raises(BudgetExhaustedError):
        client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)


def test_output_config_unsupported_falls_back_cleanly() -> None:
    calls = 0

    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if "output_config" in kwargs:
                raise anthropic.BadRequestError(
                    message="output_config is not supported on this model",
                    response=_make_httpx_response(400),
                    body=None,
                )
            return _fake_message(search_urls=["https://news.example/ok"])

    settings = _live_settings(max_api_requests=3)
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=3))
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
    )
    resp = client.run_web_search(
        system_prompt="sys",
        user_prompt="usr",
        tracker=tracker,
        output_schema={"type": "object"},
    )
    assert calls == 2
    assert resp.stop_reason == "end_turn"


def test_permanent_bad_request_not_retried() -> None:
    class FakeMessages:
        def create(self, **kwargs: Any) -> Any:
            raise anthropic.BadRequestError(
                message="invalid model id",
                response=_make_httpx_response(400),
                body=None,
            )

    settings = _live_settings()
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=3))
    client = AnthropicDiscoveryClient(
        settings,
        client_factory=lambda **_: SimpleNamespace(messages=FakeMessages()),
    )
    with pytest.raises(ClaudePermanentError):
        client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)


def test_gemini_web_search_grounding_structured_and_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers.get("x-goog-api-key") == "AIza-fake-gemini-key"
        assert "AIza-fake" not in str(request.url)
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.5"}, json={"error": "rate_limit"})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"candidates": []}'}]},
                        "finishReason": "STOP",
                        "groundingMetadata": {
                            "webSearchQueries": ["India GCC Bengaluru Dec 2026"],
                            "groundingChunks": [
                                {"web": {"uri": "https://news.example/gcc-gem", "title": "GCC News"}}
                            ],
                        },
                    }
                ],
                "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 40},
            },
        )

    settings = Settings(
        app_env="test",
        gemini_api_key="AIza-fake-gemini-key",
        gemini_model="gemini-2.5-flash",
        max_retries=2,
        max_api_requests=4,
    )
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=5, max_api_requests=4))
    slept: list[float] = []
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = AnthropicDiscoveryClient(settings, http_client=http_client, sleep_fn=slept.append)

    resp = client.run_web_search(system_prompt="sys", user_prompt="usr", tracker=tracker)
    assert calls == 2
    assert slept == [0.5]
    assert resp.model == "gemini-2.5-flash"
    assert resp.search_queries_executed == ["India GCC Bengaluru Dec 2026"]
    assert "https://news.example/gcc-gem" in resp.grounded_urls
    assert tracker.input_tokens == 90
    assert tracker.output_tokens == 40
    assert tracker.unknown_usage_failures == 1
    assert tracker.web_search_requests == 2


def test_gemini_auth_error_never_retried_and_structured_json() -> None:
    calls = 0

    def auth_handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, json={"error": "forbidden"})

    settings = Settings(
        app_env="test",
        gemini_api_key="AIza-bad-key",
        gemini_model="gemini-2.5-flash",
        max_retries=2,
    )
    tracker = UsageTracker.from_run_config(RunConfig(max_web_searches=2, max_api_requests=4))
    client = AnthropicDiscoveryClient(
        settings,
        http_client=httpx.Client(transport=httpx.MockTransport(auth_handler)),
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ClaudeAuthError):
        client.run_structured_generation(
            system_prompt="sys",
            user_prompt="usr",
            tracker=tracker,
            output_schema={"type": "object"},
        )
    assert calls == 1
