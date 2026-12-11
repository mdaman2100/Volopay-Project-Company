"""Reusable Anthropic SDK client with web search, structured output, and bounded retries."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import anthropic
import httpx

from app.config import Settings
from app.logging_config import get_logger
from app.services.usage_tracker import BudgetExhaustedError, UsageTracker

logger = get_logger(__name__)

_TRACKING_PARAM_PREFIXES = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid")


class ClaudeClientError(RuntimeError):
    """Base error raised by the Anthropic client wrapper."""


class ClaudeAuthError(ClaudeClientError):
    """Non-retryable authentication or authorization error."""


class ClaudePermanentError(ClaudeClientError):
    """Non-retryable API request error (e.g. invalid model or schema)."""


class ClaudeTransientError(ClaudeClientError):
    """Transient API failure after exhausting retry budget."""


@dataclass
class ClaudeSearchResponse:
    """Normalized, sanitized result from a Claude web-search Messages call."""

    text: str
    model: str
    stop_reason: str | None
    truncated: bool = False
    search_queries_executed: list[str] = field(default_factory=list)
    search_results: list[dict[str, str | None]] = field(default_factory=list)
    citations: list[dict[str, str | None]] = field(default_factory=list)
    tool_errors: list[dict[str, str]] = field(default_factory=list)
    grounded_urls: set[str] = field(default_factory=set)
    raw_summary: dict[str, Any] = field(default_factory=dict)


def normalize_url_for_matching(url: str) -> str:
    """Normalize an HTTP(S) URL for safe provenance matching (strips tracking params/fragments)."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
    ]
    path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urlencode(filtered_query),
            "",
        )
    )


def parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
    """Parse Retry-After header (seconds or HTTP-date) into bounded delay seconds."""
    if not headers:
        return None
    raw: str | None = None
    for key, val in headers.items():
        if key.lower() == "retry-after":
            raw = str(val).strip()
            break
    if not raw:
        return None
    try:
        seconds = float(raw)
        if seconds >= 0:
            return min(seconds, 60.0)
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        delta = (target - datetime.now(timezone.utc)).total_seconds()
        return min(max(delta, 0.0), 60.0)
    except (TypeError, ValueError):
        return None


def _compute_backoff(attempt: int, retry_after: float | None = None) -> float:
    if retry_after is not None:
        return retry_after
    base = min(2.0 ** attempt, 30.0)
    jitter = random.uniform(0.1, 0.6)
    return min(base + jitter, 30.0)


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_response_artifacts(
    message: Any,
) -> tuple[
    str,
    list[str],
    list[dict[str, str | None]],
    list[dict[str, str | None]],
    list[dict[str, str]],
    int,
]:
    """Extract text, executed search queries, results, citations, and tool errors."""
    text_parts: list[str] = []
    search_queries: list[str] = []
    search_results: list[dict[str, str | None]] = []
    citations: list[dict[str, str | None]] = []
    tool_errors: list[dict[str, str]] = []
    search_blocks_seen = 0

    content = _get_field(message, "content", []) or []
    for block in content:
        block_type = _get_field(block, "type")
        if block_type == "text":
            text = _get_field(block, "text", "")
            if isinstance(text, str) and text:
                text_parts.append(text)
            block_citations = _get_field(block, "citations", None) or []
            for cit in block_citations:
                cit_type = _get_field(cit, "type")
                if cit_type == "web_search_result_location":
                    url = _get_field(cit, "url")
                    if isinstance(url, str) and url.strip():
                        citations.append(
                            {
                                "url": url.strip(),
                                "title": _get_field(cit, "title"),
                                "cited_text": _get_field(cit, "cited_text"),
                            }
                        )
        elif block_type == "server_tool_use":
            name = _get_field(block, "name")
            if name == "web_search":
                search_blocks_seen += 1
                tool_input = _get_field(block, "input", {}) or {}
                query = _get_field(tool_input, "query")
                if isinstance(query, str) and query.strip():
                    search_queries.append(query.strip())
        elif block_type == "web_search_tool_result":
            tool_use_id = str(_get_field(block, "tool_use_id", ""))
            result_content = _get_field(block, "content")
            if isinstance(result_content, list):
                for item in result_content:
                    if _get_field(item, "type") == "web_search_result":
                        url = _get_field(item, "url")
                        if isinstance(url, str) and url.strip():
                            search_results.append(
                                {
                                    "url": url.strip(),
                                    "title": _get_field(item, "title"),
                                    "page_age": _get_field(item, "page_age"),
                                }
                            )
            elif result_content is not None:
                if _get_field(result_content, "type") == "web_search_tool_result_error":
                    tool_errors.append(
                        {
                            "tool_use_id": tool_use_id,
                            "error_code": str(_get_field(result_content, "error_code", "unknown")),
                        }
                    )

    return (
        "\n".join(text_parts).strip(),
        search_queries,
        search_results,
        citations,
        tool_errors,
        search_blocks_seen,
    )


class AnthropicDiscoveryClient:
    """Bounded, retry-aware wrapper around the Anthropic Messages API."""

    def __init__(
        self,
        settings: Settings,
        *,
        client_factory: Callable[..., Any] | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory or anthropic.Anthropic
        self._http_client = http_client
        self._sleep_fn = sleep_fn
        self._client: Any | None = None

    def _active_provider(self) -> str:
        if self._client_factory is not anthropic.Anthropic:
            return "anthropic"
        return self._settings.active_ai_provider() or "anthropic"

    def _get_client(self) -> tuple[Any, str]:
        api_key, model = self._settings.require_ai_credentials()
        if self._client is None:
            # Disable SDK-internal retries so UsageTracker accounts every attempt/retry.
            self._client = self._client_factory(
                api_key=api_key,
                timeout=self._settings.request_timeout,
                max_retries=0,
            )
        return self._client, model

    def run_web_search(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tracker: UsageTracker,
        output_schema: dict[str, Any] | None = None,
    ) -> ClaudeSearchResponse:
        """Execute a bounded AI request with live web search and optional JSON schema."""
        if self._active_provider() == "gemini":
            return self._run_gemini_web_search(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tracker=tracker,
            )
        client, model = self._get_client()
        tracker.ensure_request_budget(require_search_budget=True)

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        all_texts: list[str] = []
        all_queries: list[str] = []
        all_results: list[dict[str, str | None]] = []
        all_citations: list[dict[str, str | None]] = []
        all_tool_errors: list[dict[str, str]] = []
        raw_turns: list[dict[str, Any]] = []
        use_output_config = output_schema is not None
        final_stop_reason: str | None = None
        truncated = False

        while True:
            remaining_searches = tracker.remaining_web_searches()
            if remaining_searches <= 0:
                break

            tools: list[dict[str, Any]] = [
                {
                    "type": self._settings.web_search_tool_type,
                    "name": "web_search",
                    "max_uses": remaining_searches,
                    "user_location": {"type": "approximate", "country": "IN"},
                }
            ]

            request_kwargs: dict[str, Any] = {
                "model": model,
                "max_tokens": min(self._settings.max_output_tokens, tracker.max_output_tokens),
                "system": system_prompt,
                "messages": messages,
                "tools": tools,
            }
            if use_output_config and output_schema is not None:
                request_kwargs["output_config"] = {
                    "format": {"type": "json_schema", "schema": output_schema}
                }

            try:
                message = self._send_with_retries(client, request_kwargs, tracker)
            except ClaudePermanentError as exc:
                if (
                    use_output_config
                    and "output_config" in str(exc).lower()
                    and tracker.can_make_request()
                ):
                    logger.warning(
                        "Model rejected output_config; retrying without json_schema enforcement",
                        extra={"stage": "claude_client"},
                    )
                    use_output_config = False
                    request_kwargs.pop("output_config", None)
                    message = self._send_with_retries(client, request_kwargs, tracker)
                else:
                    raise

            text, queries, results, citations, tool_errors, search_blocks = (
                _extract_response_artifacts(message)
            )
            tracker.record_usage(
                _get_field(message, "usage"), fallback_searches_used=search_blocks
            )

            stop_reason = _get_field(message, "stop_reason")
            final_stop_reason = str(stop_reason) if stop_reason is not None else None
            if final_stop_reason == "max_tokens":
                truncated = True

            if text:
                all_texts.append(text)
            all_queries.extend(queries)
            all_results.extend(results)
            all_citations.extend(citations)
            all_tool_errors.extend(tool_errors)

            raw_turns.append(
                {
                    "stop_reason": final_stop_reason,
                    "queries": queries,
                    "search_results_count": len(results),
                    "citations_count": len(citations),
                    "tool_errors": tool_errors,
                    "text_preview": text[:1500],
                }
            )

            if final_stop_reason == "pause_turn" and tracker.can_make_request(
                require_search_budget=True
            ):
                messages.append(
                    {"role": "assistant", "content": _get_field(message, "content", [])}
                )
                continue

            if final_stop_reason == "refusal":
                raise ClaudePermanentError("Model refused discovery request")
            break

        grounded_urls = {
            normalize_url_for_matching(item["url"])
            for item in (all_results + all_citations)
            if item.get("url")
        }

        return ClaudeSearchResponse(
            text="\n".join(all_texts).strip(),
            model=model,
            stop_reason=final_stop_reason,
            truncated=truncated,
            search_queries_executed=all_queries,
            search_results=all_results,
            citations=all_citations,
            tool_errors=all_tool_errors,
            grounded_urls=grounded_urls,
            raw_summary={
                "model": model,
                "stop_reason": final_stop_reason,
                "truncated": truncated,
                "turns": raw_turns,
                "search_results": all_results,
                "citations": all_citations,
                "tool_errors": all_tool_errors,
                "usage": tracker.to_dict(),
            },
        )

    def run_structured_generation(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tracker: UsageTracker,
        output_schema: dict[str, Any] | None = None,
    ) -> ClaudeSearchResponse:
        """Execute a bounded AI call WITHOUT web search tools (for Phase 5 drafting)."""
        if self._active_provider() == "gemini":
            return self._run_gemini_structured_generation(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tracker=tracker,
                use_json_mime=(output_schema is not None),
            )
        client, model = self._get_client()
        tracker.ensure_request_budget(require_search_budget=False)

        request_kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": min(self._settings.max_output_tokens, tracker.max_output_tokens),
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        use_output_config = output_schema is not None
        if use_output_config and output_schema is not None:
            request_kwargs["output_config"] = {
                "format": {"type": "json_schema", "schema": output_schema}
            }

        try:
            message = self._send_with_retries(client, request_kwargs, tracker)
        except ClaudePermanentError as exc:
            if (
                use_output_config
                and "output_config" in str(exc).lower()
                and tracker.can_make_request()
            ):
                request_kwargs.pop("output_config", None)
                message = self._send_with_retries(client, request_kwargs, tracker)
            else:
                raise

        text, _q, _r, _c, _e, _sb = _extract_response_artifacts(message)
        tracker.record_usage(_get_field(message, "usage"), fallback_searches_used=0)
        stop_reason = _get_field(message, "stop_reason")
        final_stop = str(stop_reason) if stop_reason is not None else None
        if final_stop == "refusal":
            raise ClaudePermanentError("Model refused outreach generation request")

        return ClaudeSearchResponse(
            text=text,
            model=model,
            stop_reason=final_stop,
            truncated=(final_stop == "max_tokens"),
            raw_summary={
                "model": model,
                "stop_reason": final_stop,
                "truncated": (final_stop == "max_tokens"),
                "text_preview": text[:1500],
                "usage": tracker.to_dict(),
            },
        )

    def _send_with_retries(
        self,
        client: Any,
        request_kwargs: dict[str, Any],
        tracker: UsageTracker,
    ) -> Any:
        """Invoke messages.create with bounded retries, backoff + jitter, and Retry-After."""
        attempt = 0
        while True:
            tracker.record_request_attempt(is_retry=(attempt > 0))
            try:
                return client.messages.create(**request_kwargs)
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
                logger.error(
                    "Anthropic authentication/permission failure (%s)",
                    type(exc).__name__,
                    extra={"stage": "claude_client"},
                )
                raise ClaudeAuthError("Anthropic authentication or permission failed") from exc
            except (
                anthropic.BadRequestError,
                anthropic.NotFoundError,
                anthropic.UnprocessableEntityError,
            ) as exc:
                detail = _sanitize_error_message(exc)
                logger.error(
                    "Permanent Anthropic request error: %s",
                    detail,
                    extra={"stage": "claude_client"},
                )
                raise ClaudePermanentError(f"Permanent Anthropic API error: {detail}") from exc
            except (
                anthropic.RateLimitError,
                anthropic.APITimeoutError,
                anthropic.APIConnectionError,
                anthropic.InternalServerError,
            ) as exc:
                tracker.record_failed_request(estimated_searches=1)
                can_retry = (
                    attempt < self._settings.max_retries and tracker.can_make_request()
                )
                if not can_retry:
                    detail = _sanitize_error_message(exc)
                    raise ClaudeTransientError(
                        f"Anthropic request failed after {attempt + 1} attempt(s): {detail}"
                    ) from exc

                headers = getattr(getattr(exc, "response", None), "headers", None)
                retry_after = parse_retry_after(headers)
                delay = _compute_backoff(attempt, retry_after=retry_after)
                logger.warning(
                    "Transient Anthropic error (%s); retrying in %.2fs",
                    type(exc).__name__,
                    delay,
                    extra={"stage": "claude_client"},
                )
                self._sleep_fn(delay)
                attempt += 1
            except BudgetExhaustedError:
                raise
            except anthropic.APIStatusError as exc:
                status_code = getattr(exc, "status_code", 0)
                if 400 <= status_code < 500 and status_code != 429:
                    detail = _sanitize_error_message(exc)
                    raise ClaudePermanentError(f"Permanent API error ({status_code}): {detail}") from exc
                tracker.record_failed_request(estimated_searches=1)
                if attempt < self._settings.max_retries and tracker.can_make_request():
                    delay = _compute_backoff(attempt)
                    self._sleep_fn(delay)
                    attempt += 1
                    continue
                raise ClaudeTransientError(
                    f"Anthropic status error ({status_code}) after {attempt + 1} attempt(s)"
                ) from exc

    def _run_gemini_web_search(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tracker: UsageTracker,
    ) -> ClaudeSearchResponse:
        """Execute a bounded Gemini generateContent request with google_search grounding."""
        api_key, model = self._settings.require_ai_credentials()
        tracker.ensure_request_budget(require_search_budget=True)

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {
                "maxOutputTokens": min(self._settings.max_output_tokens, tracker.max_output_tokens),
                "temperature": 0.2,
            },
        }
        data = self._send_gemini_with_retries(api_key, model, payload, tracker, is_search=True)
        return self._build_gemini_response(data, model=model, tracker=tracker, is_search=True)

    def _run_gemini_structured_generation(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tracker: UsageTracker,
        use_json_mime: bool = True,
    ) -> ClaudeSearchResponse:
        """Execute a bounded Gemini generateContent request WITHOUT search (for Phase 5 drafting)."""
        api_key, model = self._settings.require_ai_credentials()
        tracker.ensure_request_budget(require_search_budget=False)

        gen_cfg: dict[str, Any] = {
            "maxOutputTokens": min(self._settings.max_output_tokens, tracker.max_output_tokens),
            "temperature": 0.2,
        }
        if use_json_mime:
            gen_cfg["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }
        try:
            data = self._send_gemini_with_retries(api_key, model, payload, tracker, is_search=False)
        except ClaudePermanentError:
            if use_json_mime and tracker.can_make_request():
                gen_cfg.pop("responseMimeType", None)
                data = self._send_gemini_with_retries(api_key, model, payload, tracker, is_search=False)
            else:
                raise
        return self._build_gemini_response(data, model=model, tracker=tracker, is_search=False)

    def _send_gemini_with_retries(
        self,
        api_key: str,
        model: str,
        payload: dict[str, Any],
        tracker: UsageTracker,
        *,
        is_search: bool,
    ) -> dict[str, Any]:
        """Call Gemini REST generateContent with header auth and bounded retries."""
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        est_searches = 1 if is_search else 0

        def _post(client: httpx.Client) -> httpx.Response:
            return client.post(url, headers=headers, json=payload)

        attempt = 0
        while True:
            tracker.record_request_attempt(is_retry=(attempt > 0))
            try:
                if self._http_client is not None:
                    resp = _post(self._http_client)
                else:
                    with httpx.Client(timeout=self._settings.request_timeout) as client:
                        resp = _post(client)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                tracker.record_failed_request(estimated_searches=est_searches)
                if attempt < self._settings.max_retries and tracker.can_make_request(
                    require_search_budget=is_search
                ):
                    delay = _compute_backoff(attempt)
                    self._sleep_fn(delay)
                    attempt += 1
                    continue
                raise ClaudeTransientError(
                    f"Gemini request failed after {attempt + 1} attempt(s): {_sanitize_error_message(exc)}"
                ) from exc

            code = resp.status_code
            if code in {401, 403}:
                raise ClaudeAuthError("Gemini authentication or permission failed")
            if code in {400, 404, 422} or (400 <= code < 500 and code != 429):
                raise ClaudePermanentError(f"Permanent Gemini API error ({code}): {resp.text[:250]}")
            if code == 429 or code >= 500:
                tracker.record_failed_request(estimated_searches=est_searches)
                if attempt < self._settings.max_retries and tracker.can_make_request(
                    require_search_budget=is_search
                ):
                    retry_after = parse_retry_after(resp.headers)
                    delay = _compute_backoff(attempt, retry_after=retry_after)
                    self._sleep_fn(delay)
                    attempt += 1
                    continue
                raise ClaudeTransientError(
                    f"Gemini API error ({code}) after {attempt + 1} attempt(s)"
                )
            return dict(resp.json())

    def _resolve_grounding_redirect(self, uri: str) -> str:
        """Resolve Google grounding redirect URLs to final article URLs when safe."""
        if not uri.startswith("https://vertexaisearch.cloud.google.com/grounding-api-redirect/"):
            return uri
        if self._http_client is not None:
            return uri
        try:
            with httpx.Client(follow_redirects=False, timeout=3.0) as client:
                r = client.get(uri)
                loc = r.headers.get("location")
                if loc and loc.startswith(("http://", "https://")):
                    return loc
        except httpx.HTTPError:
            pass
        return uri

    def _build_gemini_response(
        self,
        data: dict[str, Any],
        *,
        model: str,
        tracker: UsageTracker,
        is_search: bool,
    ) -> ClaudeSearchResponse:
        candidates = data.get("candidates") or []
        cand = candidates[0] if candidates else {}
        parts = ((cand.get("content") or {}).get("parts")) or []
        text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")).strip()

        finish_reason = cand.get("finishReason")
        stop_reason = str(finish_reason) if finish_reason is not None else None
        if stop_reason in {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST"}:
            raise ClaudePermanentError(f"Gemini blocked request ({stop_reason})")
        truncated = stop_reason == "MAX_TOKENS"

        gm = cand.get("groundingMetadata") or {}
        queries = [str(q).strip() for q in (gm.get("webSearchQueries") or []) if str(q).strip()]
        search_results: list[dict[str, str | None]] = []
        citations: list[dict[str, str | None]] = []
        grounded_urls: set[str] = set()

        for chunk in (gm.get("groundingChunks") or [])[:20]:
            web = (chunk or {}).get("web") or {}
            raw_uri = str(web.get("uri") or "").strip()
            title = str(web.get("title") or "").strip() or None
            if not raw_uri:
                continue
            final_uri = self._resolve_grounding_redirect(raw_uri)
            search_results.append({"url": final_uri, "title": title, "page_age": None})
            citations.append({"url": final_uri, "title": title, "cited_text": None})
            for candidate_u in (raw_uri, final_uri):
                try:
                    grounded_urls.add(normalize_url_for_matching(candidate_u))
                except ValueError:
                    pass

        usage_meta = data.get("usageMetadata") or {}
        fallback_searches = max(1, len(queries)) if (is_search and (queries or search_results)) else 0
        tracker.record_usage(
            {
                "input_tokens": int(usage_meta.get("promptTokenCount") or 0),
                "output_tokens": int(usage_meta.get("candidatesTokenCount") or 0),
            },
            fallback_searches_used=fallback_searches,
        )

        return ClaudeSearchResponse(
            text=text,
            model=model,
            stop_reason=stop_reason,
            truncated=truncated,
            search_queries_executed=queries,
            search_results=search_results,
            citations=citations,
            tool_errors=[],
            grounded_urls=grounded_urls,
            raw_summary={
                "provider": "gemini",
                "model": model,
                "stop_reason": stop_reason,
                "truncated": truncated,
                "queries": queries,
                "search_results": search_results,
                "citations": citations,
                "usage": tracker.to_dict(),
            },
        )


def _sanitize_error_message(exc: Exception) -> str:
    """Return a concise error summary without leaking credentials."""
    msg = str(exc)
    if "sk-ant-" in msg or "AIza" in msg:
        return f"{type(exc).__name__} (redacted)"
    return msg[:300]
