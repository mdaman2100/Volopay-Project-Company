"""Token, API request, and web search budget tracking for discovery runs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from app.schemas import RunConfig


class BudgetExhaustedError(RuntimeError):
    """Raised when a configured per-run request or web search budget is exhausted."""


@dataclass
class UsageTracker:
    """Tracks provider-reported usage and enforces per-run limits."""

    max_web_searches: int
    max_api_requests: int
    max_output_tokens: int
    max_candidates: int
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    web_search_requests: int = 0
    web_fetch_requests: int = 0
    api_requests: int = 0
    retries: int = 0
    unknown_usage_failures: int = 0
    candidates_accepted: int = 0

    @classmethod
    def from_run_config(cls, config: RunConfig) -> UsageTracker:
        """Initialize a UsageTracker from a validated RunConfig."""
        return cls(
            max_web_searches=config.max_web_searches,
            max_api_requests=config.max_api_requests,
            max_output_tokens=config.max_output_tokens,
            max_candidates=config.max_candidates,
        )

    def remaining_web_searches(self) -> int:
        """Return remaining web searches allowed in this run."""
        return max(0, self.max_web_searches - self.web_search_requests)

    def remaining_api_requests(self) -> int:
        """Return remaining Anthropic API requests allowed in this run."""
        return max(0, self.max_api_requests - self.api_requests)

    def remaining_candidates(self) -> int:
        """Return remaining candidate slots allowed in this run."""
        return max(0, self.max_candidates - self.candidates_accepted)

    def can_make_request(self, *, require_search_budget: bool = False) -> bool:
        """Return True if another API request (and optionally search) fits in budget."""
        if self.remaining_api_requests() <= 0:
            return False
        if require_search_budget and self.remaining_web_searches() <= 0:
            return False
        return True

    def ensure_request_budget(self, *, require_search_budget: bool = False) -> None:
        """Raise BudgetExhaustedError if request or search budget is exhausted."""
        if self.remaining_api_requests() <= 0:
            raise BudgetExhaustedError(
                f"API request budget exhausted ({self.api_requests}/{self.max_api_requests})"
            )
        if require_search_budget and self.remaining_web_searches() <= 0:
            raise BudgetExhaustedError(
                f"Web search budget exhausted ({self.web_search_requests}/{self.max_web_searches})"
            )

    def record_request_attempt(self, *, is_retry: bool = False) -> None:
        """Record an outgoing API request attempt (and retry if applicable)."""
        self.ensure_request_budget()
        self.api_requests += 1
        if is_retry:
            self.retries += 1

    def record_usage(self, usage_obj: Any, *, fallback_searches_used: int = 0) -> None:
        """Accumulate actual provider-reported token and server tool usage."""
        if usage_obj is None:
            if fallback_searches_used > 0:
                self.web_search_requests += fallback_searches_used
            return

        input_tokens = _get_int(usage_obj, "input_tokens")
        output_tokens = _get_int(usage_obj, "output_tokens")
        cache_create = _get_int(usage_obj, "cache_creation_input_tokens")
        cache_read = _get_int(usage_obj, "cache_read_input_tokens")

        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_creation_input_tokens += cache_create
        self.cache_read_input_tokens += cache_read

        server_tool_use = _get_attr(usage_obj, "server_tool_use")
        reported_searches = _get_int(server_tool_use, "web_search_requests")
        reported_fetches = _get_int(server_tool_use, "web_fetch_requests")

        # Fall back to observed search tool blocks if provider usage omitted server_tool_use.
        self.web_search_requests += max(reported_searches, fallback_searches_used)
        self.web_fetch_requests += reported_fetches

    def record_failed_request(self, *, estimated_searches: int = 0) -> None:
        """Apply conservative accounting when a failed request has unknown provider usage."""
        self.unknown_usage_failures += 1
        if estimated_searches > 0:
            self.web_search_requests = min(
                self.max_web_searches, self.web_search_requests + estimated_searches
            )

    def record_accepted_candidate(self) -> None:
        """Increment accepted candidate count."""
        self.candidates_accepted += 1

    def estimate_cost_usd(
        self,
        model: str,
        verified_pricing: Mapping[str, Mapping[str, float]] | None = None,
    ) -> float | None:
        """Return estimated USD cost only when verified model pricing is explicitly supplied."""
        if not verified_pricing or model not in verified_pricing:
            return None
        rates = verified_pricing[model]
        in_rate = rates.get("input_per_1m")
        out_rate = rates.get("output_per_1m")
        if in_rate is None or out_rate is None:
            return None
        cost = (self.input_tokens / 1_000_000.0) * float(in_rate) + (
            self.output_tokens / 1_000_000.0
        ) * float(out_rate)
        return round(cost, 6)

    def to_dict(self) -> dict[str, int]:
        """Return a JSON-serializable summary of tracked usage."""
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "web_search_requests": self.web_search_requests,
            "web_fetch_requests": self.web_fetch_requests,
            "api_requests": self.api_requests,
            "retries": self.retries,
            "unknown_usage_failures": self.unknown_usage_failures,
            "candidates_accepted": self.candidates_accepted,
        }


def _get_attr(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _get_int(obj: Any, key: str) -> int:
    val = _get_attr(obj, key)
    if isinstance(val, bool) or val is None:
        return 0
    if isinstance(val, int) and val >= 0:
        return val
    return 0
