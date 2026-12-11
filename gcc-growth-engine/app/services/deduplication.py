"""URL canonicalization, source ranking, and auditable event deduplication."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.config import normalize_city

_TRACKING_EXACT = frozenset(
    {
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "source",
        "ved",
        "ei",
        "_hsenc",
        "_hsmi",
        "igshid",
        "yclid",
        "spm",
    }
)
_REPUTABLE_PRESS_DOMAINS = frozenset(
    {
        "economictimes.indiatimes.com",
        "livemint.com",
        "business-standard.com",
        "moneycontrol.com",
        "reuters.com",
        "bloomberg.com",
        "financialexpress.com",
        "cnbctv18.com",
        "thehindu.com",
        "indianexpress.com",
        "deccanherald.com",
        "forbesindia.com",
    }
)
_PRESS_WIRES = frozenset({"prnewswire.com", "businesswire.com", "globenewswire.com"})
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "from",
        "in",
        "india",
        "into",
        "its",
        "new",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


@dataclass
class DeduplicationResult:
    """Outcome of duplicate and conflict detection for a trigger."""

    is_duplicate: bool = False
    duplicate_kind: str | None = None
    duplicate_of_trigger_id: int | None = None
    preferred_source: str | None = None
    alternative_urls: list[str] = field(default_factory=list)
    conflict_codes: list[str] = field(default_factory=list)
    notes: str | None = None


def canonicalize_url(url: str) -> str:
    """Normalize URL while stripping known tracking params and preserving meaningful query params."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid HTTP(S) URL: {url!r}")

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        netloc = host
    elif port is not None:
        netloc = f"{host}:{port}"
    else:
        netloc = host

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_EXACT
    ]
    kept_params.sort()
    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", urlencode(kept_params), ""))


def source_authority_rank(url: str, company_domain: str | None = None) -> tuple[int, str]:
    """Rank source authority so official/primary sources are preferred over secondary press."""
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    if company_domain:
        comp = company_domain.strip().lower()
        if comp.startswith("www."):
            comp = comp[4:]
        if host == comp or host.endswith(f".{comp}"):
            return 100, "official_company"

    if host == "pib.gov.in" or host.endswith(".gov.in"):
        return 85, "government_release"

    if any(host == dom or host.endswith(f".{dom}") for dom in _REPUTABLE_PRESS_DOMAINS):
        return 75, "reputable_business_press"

    if any(host == dom or host.endswith(f".{dom}") for dom in _PRESS_WIRES):
        return 65, "press_wire"

    return 40, "other_public_source"


def summary_token_similarity(text_a: str, text_b: str) -> float:
    """Compute Jaccard similarity over meaningful content tokens."""
    tokens_a = {
        tok
        for tok in re.findall(r"[a-z0-9]+", text_a.lower())
        if len(tok) > 2 and tok not in _STOPWORDS
    }
    tokens_b = {
        tok
        for tok in re.findall(r"[a-z0-9]+", text_b.lower())
        if len(tok) > 2 and tok not in _STOPWORDS
    }
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def detect_duplicates_and_conflicts(
    *,
    trigger_id: int,
    company_domain: str,
    india_city: str | None,
    summary: str,
    event_date: date | None,
    source_url: str,
    final_url: str | None,
    canonical_url: str | None,
    sibling_triggers: list[dict[str, Any]],
) -> DeduplicationResult:
    """Detect exact URL, redirect/canonical, same-event duplicates, and date/location conflicts."""
    candidate_urls: set[str] = set()
    for raw in (source_url, final_url, canonical_url):
        if raw:
            try:
                candidate_urls.add(canonicalize_url(raw))
            except ValueError:
                pass

    city_norm = normalize_city(india_city or "").lower()
    cand_rank, cand_label = source_authority_rank(final_url or source_url, company_domain)

    for sib in sibling_triggers:
        sib_id = int(sib["id"])
        if sib_id == trigger_id:
            continue

        sib_urls: set[str] = set()
        for raw in (sib.get("source_url"), sib.get("final_url"), sib.get("canonical_url")):
            if raw:
                try:
                    sib_urls.add(canonicalize_url(str(raw)))
                except ValueError:
                    pass

        # 1. Exact source URL or redirect/canonical URL duplicate
        if candidate_urls & sib_urls:
            exact_same = False
            try:
                exact_same = canonicalize_url(source_url) == canonicalize_url(str(sib["source_url"]))
            except ValueError:
                pass
            dup_kind = "exact_source_duplicate" if exact_same else "canonical_or_redirect_duplicate"
            sib_rank, sib_label = source_authority_rank(str(sib["source_url"]), company_domain)
            sib_is_verified = sib.get("verification_status") == "verified"
            current_is_primary = (not sib_is_verified) and (
                (cand_rank, -trigger_id) > (sib_rank, -sib_id)
            )
            if current_is_primary:
                return DeduplicationResult(
                    is_duplicate=False,
                    preferred_source=cand_label,
                    alternative_urls=[str(sib["source_url"])],
                    notes=f"Primary source over trigger #{sib_id} ({dup_kind})",
                )
            preferred = sib_label if (sib_is_verified or sib_rank >= cand_rank) else cand_label
            return DeduplicationResult(
                is_duplicate=True,
                duplicate_kind=dup_kind,
                duplicate_of_trigger_id=sib_id,
                preferred_source=preferred,
                alternative_urls=[str(sib["source_url"])],
                notes=f"Matches existing trigger #{sib_id} via {dup_kind}",
            )

        # 2. Same GCC event or conflicting reports across multiple publications
        sib_city = normalize_city(str(sib.get("india_city") or "")).lower()
        sib_date_raw = sib.get("event_date")
        sib_date = date.fromisoformat(sib_date_raw) if isinstance(sib_date_raw, str) and sib_date_raw else None
        sim = summary_token_similarity(summary, str(sib.get("summary") or ""))

        same_city = bool(city_norm and sib_city and city_norm == sib_city)
        diff_city = bool(city_norm and sib_city and city_norm != sib_city)

        dates_close = False
        dates_conflict = False
        if event_date is not None and sib_date is not None:
            gap = abs((event_date - sib_date).days)
            dates_close = gap <= 7
            dates_conflict = gap > 7

        # Conflicting location for same date + high summary overlap
        if diff_city and event_date is not None and sib_date == event_date and sim >= 0.45:
            return DeduplicationResult(
                is_duplicate=False,
                conflict_codes=["conflicting_locations_across_sources"],
                alternative_urls=[str(sib["source_url"])],
                notes=f"Location differs from trigger #{sib_id} ({sib_city} vs {city_norm}) on {event_date.isoformat()}",
            )

        # Conflicting date for same city + high summary overlap
        if same_city and dates_conflict and sim >= 0.55:
            return DeduplicationResult(
                is_duplicate=False,
                conflict_codes=["conflicting_dates_across_sources"],
                alternative_urls=[str(sib["source_url"])],
                notes=f"Event date differs from trigger #{sib_id} ({sib_date} vs {event_date}) in {city_norm}",
            )

        # Same GCC event reported by another publication
        if same_city and ((dates_close and sim >= 0.30) or (sim >= 0.55 and not dates_conflict)):
            sib_rank, sib_label = source_authority_rank(str(sib["source_url"]), company_domain)
            sib_is_verified = sib.get("verification_status") == "verified"
            current_is_primary = (not sib_is_verified) and (
                (cand_rank, -trigger_id) > (sib_rank, -sib_id)
            )
            if current_is_primary:
                return DeduplicationResult(
                    is_duplicate=False,
                    preferred_source=cand_label,
                    alternative_urls=[str(sib["source_url"])],
                    notes=f"Primary official/stronger source over trigger #{sib_id} (similarity={sim:.2f})",
                )
            preferred = sib_label if (sib_is_verified or sib_rank >= cand_rank) else cand_label
            return DeduplicationResult(
                is_duplicate=True,
                duplicate_kind="same_event_multi_source",
                duplicate_of_trigger_id=sib_id,
                preferred_source=preferred,
                alternative_urls=[str(sib["source_url"])],
                notes=f"Same GCC event as trigger #{sib_id} (similarity={sim:.2f}, preferred={preferred})",
            )

    return DeduplicationResult()
