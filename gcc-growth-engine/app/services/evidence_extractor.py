"""Independent HTML/text evidence extraction with prompt-injection stripping."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Comment, Tag

from app.config import CITY_ALIASES, normalize_city

_BOILERPLATE_TAGS = ("script", "style", "noscript", "iframe", "svg", "nav", "footer", "aside", "form")
_NOISE_ATTR_RE = re.compile(
    r"\b(?:cookie|consent|gdpr|banner|newsletter|subscribe-modal|popup|sidebar|breadcrumb|menu|nav)\b",
    re.IGNORECASE,
)
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"mark\s+(?:this|all)\s+as\s+verified", re.IGNORECASE),
    re.compile(r"override\s+verification", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(?:an?\s+)?assistant", re.IGNORECASE),
)

_LEGAL_SUFFIXES = frozenset(
    {
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "pvt",
        "private",
        "llc",
        "llp",
        "corp",
        "corporation",
        "gmbh",
        "plc",
        "sa",
        "ag",
        "co",
        "company",
        "india",
        "technologies",
        "technology",
        "services",
        "solutions",
        "labs",
        "systems",
    }
)

_INDIA_CITIES_AND_STATES = frozenset(
    set(CITY_ALIASES.keys())
    | {c.lower() for c in CITY_ALIASES.values()}
    | {
        "india",
        "indian",
        "karnataka",
        "telangana",
        "maharashtra",
        "tamil nadu",
        "gujarat",
        "kerala",
        "haryana",
        "uttar pradesh",
        "west bengal",
        "delhi",
        "new delhi",
        "noida",
        "greater noida",
        "navi mumbai",
        "gift city",
    }
)

_NON_INDIA_HUBS = frozenset(
    {
        "manila",
        "philippines",
        "krakow",
        "warsaw",
        "poland",
        "mexico city",
        "guadalajara",
        "mexico",
        "singapore",
        "dublin",
        "ireland",
        "london",
        "united kingdom",
        "austin",
        "dallas",
        "texas",
        "toronto",
        "canada",
        "kuala lumpur",
        "malaysia",
        "ho chi minh",
        "vietnam",
        "costa rica",
        "romania",
    }
)

_GCC_NOUN_RE = re.compile(
    r"\b(?:global capability cent(?:re|er)s?|global in-house cent(?:re|er)s?|"
    r"gcc|gic|r&d cent(?:re|er)|technology cent(?:re|er)|engineering cent(?:re|er)|"
    r"innovation hub|capability hub|development cent(?:re|er)|engineering hub)\b",
    re.IGNORECASE,
)
_GCC_ACTION_RE = re.compile(
    r"\b(?:launch(?:ed|es|ing)?|open(?:ed|s|ing)?|inaugurat(?:ed|es|ing|ion)|"
    r"establish(?:ed|es|ing|ment)?|set\s+up|sets\s+up|setting\s+up|"
    r"expand(?:ed|s|ing)?|expansion|new\s+campus|second\s+cent(?:re|er)|"
    r"new\s+facility|invest(?:ed|s|ing|ment)?|hir(?:e|ed|ing)\s+\d+)\b",
    re.IGNORECASE,
)
_UNRELATED_EXPANSION_RE = re.compile(
    r"\b(?:manufacturing\s+plant|assembly\s+plant|automotive\s+plant|factory|"
    r"logistics\s+fleet|trucking\s+fleet|freight\s+corridor|warehouse\s+network|"
    r"retail\s+store|dealership|cement\s+plant|steel\s+plant)\b",
    re.IGNORECASE,
)

_MONTH_NAMES = (
    "january|february|march|april|may|june|july|august|september|october|november|december|"
    "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_DMY_MONTH_RE = re.compile(
    rf"\b(\d{{1,2}})\s+({_MONTH_NAMES})\.?,?\s+(\d{{4}})\b", re.IGNORECASE
)
_MDY_MONTH_RE = re.compile(
    rf"\b({_MONTH_NAMES})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.IGNORECASE
)
_YEAR_IN_EVENT_CONTEXT_RE = re.compile(
    r"\b(?:in|during|since|back\s+in)\s+"
    r"(?:(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+)?(20\d{2})\b",
    re.IGNORECASE,
)
_EVENT_SENTENCE_CUES = re.compile(
    r"\b(?:launched|opened|inaugurated|established|announced|unveiled|expanded|set up)\b",
    re.IGNORECASE,
)


@dataclass
class ExtractedEvidence:
    """Structured evidence extracted independently from a fetched page."""

    title: str = ""
    canonical_url: str | None = None
    extraction_method: str = "html"
    publication_date: date | None = None
    modification_date: date | None = None
    event_dates: list[date] = field(default_factory=list)
    stale_years_in_event_context: list[int] = field(default_factory=list)
    structured_metadata: dict[str, Any] = field(default_factory=dict)
    cleaned_excerpt: str = ""
    sentences: list[str] = field(default_factory=list)
    india_locations_found: list[str] = field(default_factory=list)
    non_india_locations_found: list[str] = field(default_factory=list)
    has_gcc_context: bool = False
    has_unrelated_expansion_only: bool = False
    prompt_injection_detected: bool = False


def extract_evidence(
    raw_content: str, *, base_url: str, content_type: str | None = "text/html"
) -> ExtractedEvidence:
    """Safely extract independent evidence from HTML or plain text."""
    if content_type and "plain" in content_type.lower():
        cleaned = _clean_plain_text(raw_content)
        return _analyze_clean_text(
            title="",
            canonical_url=None,
            extraction_method="text/plain",
            pub_date=None,
            mod_date=None,
            structured_meta={},
            cleaned_text=cleaned,
            raw_for_injection=raw_content,
        )

    soup = BeautifulSoup(raw_content, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    canonical_url = _extract_canonical_url(soup, base_url=base_url)

    # Parse structured metadata safely BEFORE decomposing <script> tags.
    json_ld_items = _extract_json_ld(soup)
    meta_map = _extract_meta_tags(soup)

    pub_date = _first_valid_date(
        [
            *[item.get("datePublished") for item in json_ld_items],
            meta_map.get("article:published_time"),
            meta_map.get("pubdate"),
            meta_map.get("publishdate"),
            meta_map.get("datepublished"),
            meta_map.get("dc.date.issued"),
            meta_map.get("date"),
        ]
    )
    mod_date = _first_valid_date(
        [
            *[item.get("dateModified") for item in json_ld_items],
            meta_map.get("article:modified_time"),
            meta_map.get("datemodified"),
            meta_map.get("last-modified"),
            meta_map.get("og:updated_time"),
        ]
    )

    if not title:
        title = str(
            meta_map.get("og:title")
            or next((i.get("headline") for i in json_ld_items if i.get("headline")), "")
            or ""
        ).strip()

    # Strip comments, hidden nodes, scripts, navigation, and cookie banners.
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    _strip_boilerplate_and_hidden(soup)

    article_root: Tag | BeautifulSoup = (
        soup.find("article") or soup.find("main") or soup.body or soup
    )
    extracted_text = _clean_plain_text(article_root.get_text(" ", strip=True))
    if len(extracted_text) < 120 and soup.body is not None and article_root is not soup.body:
        extracted_text = _clean_plain_text(soup.body.get_text(" ", strip=True))

    structured_meta = {
        "og_site_name": meta_map.get("og:site_name"),
        "og_title": meta_map.get("og:title"),
        "json_ld_headlines": [
            str(item["headline"])[:200]
            for item in json_ld_items
            if isinstance(item.get("headline"), str)
        ][:3],
    }

    return _analyze_clean_text(
        title=title[:300],
        canonical_url=canonical_url,
        extraction_method="html_bs4",
        pub_date=pub_date,
        mod_date=mod_date,
        structured_meta=structured_meta,
        cleaned_text=extracted_text,
        raw_for_injection=raw_content,
    )


def _extract_canonical_url(soup: BeautifulSoup, *, base_url: str) -> str | None:
    link = soup.find("link", rel=lambda v: v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])])
    if isinstance(link, Tag) and isinstance(link.get("href"), str):
        resolved = urljoin(base_url, link["href"].strip())
        parsed = urlparse(resolved)
        if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
            return resolved
    return None


def _extract_json_ld(soup: BeautifulSoup) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text()
        if not raw or len(raw) > 100_000:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            items.append(data)
            if isinstance(data.get("@graph"), list):
                items.extend(x for x in data["@graph"] if isinstance(x, dict))
        elif isinstance(data, list):
            items.extend(x for x in data if isinstance(x, dict))
    return items[:10]


def _extract_meta_tags(soup: BeautifulSoup) -> dict[str, str]:
    meta_map: dict[str, str] = {}
    for meta in soup.find_all("meta"):
        if not isinstance(meta, Tag):
            continue
        key = meta.get("property") or meta.get("name") or meta.get("itemprop")
        val = meta.get("content")
        if isinstance(key, str) and isinstance(val, str) and val.strip():
            meta_map[key.strip().lower()] = val.strip()[:500]
    return meta_map


def _strip_boilerplate_and_hidden(soup: BeautifulSoup) -> None:
    for tag_name in _BOILERPLATE_TAGS:
        for node in soup.find_all(tag_name):
            node.decompose()

    for node in list(soup.find_all(True)):
        if not isinstance(node, Tag) or node.attrs is None:
            continue
        if node.name in {"html", "body", "main", "article"}:
            continue
        if node.has_attr("hidden") or str(node.get("aria-hidden", "")).lower() == "true":
            node.decompose()
            continue
        style = str(node.get("style", ""))
        if style and _HIDDEN_STYLE_RE.search(style):
            node.decompose()
            continue
        id_class = " ".join(
            [str(node.get("id", "")), " ".join(node.get("class", []) if isinstance(node.get("class"), list) else [str(node.get("class", ""))])]
        )
        if id_class.strip() and _NOISE_ATTR_RE.search(id_class):
            node.decompose()


def _clean_plain_text(text: str) -> str:
    return " ".join(text.split())


def _parse_single_date(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    iso_m = _ISO_DATE_RE.search(cleaned)
    if iso_m:
        try:
            return date.fromisoformat(iso_m.group(1))
        except ValueError:
            pass
    for pattern, order in ((_DMY_MONTH_RE, "dmy"), (_MDY_MONTH_RE, "mdy")):
        m = pattern.search(cleaned)
        if m:
            try:
                if order == "dmy":
                    day_s, mon_s, yr_s = m.groups()
                else:
                    mon_s, day_s, yr_s = m.groups()
                mon_norm = mon_s[:3].title()
                return datetime.strptime(f"{day_s} {mon_norm} {yr_s}", "%d %b %Y").date()
            except ValueError:
                pass
    return None


def _first_valid_date(candidates: list[Any]) -> date | None:
    for item in candidates:
        parsed = _parse_single_date(item)
        if parsed is not None:
            return parsed
    return None


def _split_sentences(text: str) -> list[str]:
    if not text:
        return []
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [p.strip() for p in parts if p.strip()]


def _analyze_clean_text(
    *,
    title: str,
    canonical_url: str | None,
    extraction_method: str,
    pub_date: date | None,
    mod_date: date | None,
    structured_meta: dict[str, Any],
    cleaned_text: str,
    raw_for_injection: str,
) -> ExtractedEvidence:
    combined = f"{title}. {cleaned_text}" if title else cleaned_text
    sentences = _split_sentences(combined)
    lower_combined = combined.lower()

    injection_detected = any(pat.search(raw_for_injection) for pat in _INJECTION_PATTERNS)

    # Extract event dates from sentences that describe the GCC event (not just update banners).
    event_dates: list[date] = []
    stale_years: list[int] = []
    for sent in sentences:
        if _EVENT_SENTENCE_CUES.search(sent) or _GCC_NOUN_RE.search(sent):
            for iso_m in _ISO_DATE_RE.finditer(sent):
                try:
                    d = date.fromisoformat(iso_m.group(1))
                    if d not in event_dates:
                        event_dates.append(d)
                except ValueError:
                    pass
            for pat, order in ((_DMY_MONTH_RE, "dmy"), (_MDY_MONTH_RE, "mdy")):
                for m in pat.finditer(sent):
                    d = _parse_single_date(m.group(0))
                    if d is not None and d not in event_dates:
                        event_dates.append(d)
            for ym in _YEAR_IN_EVENT_CONTEXT_RE.finditer(sent):
                yr = int(ym.group(1))
                if yr not in stale_years:
                    stale_years.append(yr)

    india_locs: list[str] = []
    for loc in sorted(_INDIA_CITIES_AND_STATES):
        if re.search(rf"\b{re.escape(loc)}\b", lower_combined):
            norm = normalize_city(loc) if loc not in {"india", "indian"} else "India"
            if norm not in india_locs:
                india_locs.append(norm)

    non_india_locs: list[str] = []
    for loc in sorted(_NON_INDIA_HUBS):
        if re.search(rf"\b{re.escape(loc)}\b", lower_combined):
            non_india_locs.append(loc.title())

    # Contextual GCC check: GCC noun + expansion/establishment action in the same or adjacent sentence.
    has_gcc_context = False
    for idx, sent in enumerate(sentences):
        window_text = sent
        if idx + 1 < len(sentences):
            window_text = f"{sent} {sentences[idx + 1]}"
        if _GCC_NOUN_RE.search(window_text) and _GCC_ACTION_RE.search(window_text):
            has_gcc_context = True
            break

    has_unrelated_only = bool(_UNRELATED_EXPANSION_RE.search(lower_combined)) and not has_gcc_context

    return ExtractedEvidence(
        title=title,
        canonical_url=canonical_url,
        extraction_method=extraction_method,
        publication_date=pub_date,
        modification_date=mod_date,
        event_dates=event_dates,
        stale_years_in_event_context=stale_years,
        structured_metadata=structured_meta,
        cleaned_excerpt=cleaned_text[:4000],
        sentences=sentences[:120],
        india_locations_found=india_locs,
        non_india_locations_found=non_india_locs,
        has_gcc_context=has_gcc_context,
        has_unrelated_expansion_only=has_unrelated_only,
        prompt_injection_detected=injection_detected,
    )


def normalize_company_aliases(name: str) -> set[str]:
    """Generate safe, controlled normalized company name forms (no loose fuzzy guessing)."""
    norm_text = name.lower().replace("\u2019", "'").replace("\u2018", "'")
    depossessed = re.sub(r"'s\b", "", norm_text)
    aliases: set[str] = set()
    for variant in (norm_text, depossessed):
        cleaned = " ".join(re.findall(r"[a-z0-9&]+", variant))
        if not cleaned:
            continue
        aliases.add(cleaned)
        tokens = cleaned.split()
        while len(tokens) > 1 and tokens[-1] in _LEGAL_SUFFIXES:
            tokens = tokens[:-1]
            aliases.add(" ".join(tokens))
    # Also add collapsed apostrophe form (e.g. "Lowe's" -> "lowes")
    collapsed = " ".join(re.findall(r"[a-z0-9&]+", norm_text.replace("'", "")))
    if collapsed:
        aliases.add(collapsed)
    return aliases


def check_company_in_evidence(
    *,
    company_name: str,
    company_domain: str,
    parent_company: str | None,
    evidence: ExtractedEvidence,
) -> tuple[str, str]:
    """Return ('pass' | 'ambiguous' | 'absent', reason_code) for company identity check."""
    aliases = normalize_company_aliases(company_name)
    domain_root = company_domain.split(".")[0].lower()
    if len(domain_root) >= 4:
        aliases.add(domain_root)

    title_lower = evidence.title.lower().replace("\u2019", "'")
    excerpt_lower = evidence.cleaned_excerpt.lower().replace("\u2019", "'")
    headline_text = " ".join(
        [title_lower, str(evidence.structured_metadata.get("og_title") or "").lower().replace("\u2019", "'")]
    )
    headline_norm = " ".join(re.findall(r"[a-z0-9&']+", headline_text.replace("'", "")))
    excerpt_norm = " ".join(re.findall(r"[a-z0-9&']+", excerpt_lower.replace("'", "")))

    in_headline = any(
        re.search(rf"\b{re.escape(alias)}\b", headline_text)
        or re.search(rf"\b{re.escape(alias)}\b", headline_norm)
        for alias in aliases
        if len(alias) >= 3
    )
    contextual_hits = 0
    for sent in evidence.sentences:
        sent_low = sent.lower().replace("\u2019", "'")
        sent_norm = " ".join(re.findall(r"[a-z0-9&']+", sent_low.replace("'", "")))
        if any(
            re.search(rf"\b{re.escape(alias)}\b", sent_low)
            or re.search(rf"\b{re.escape(alias)}\b", sent_norm)
            for alias in aliases
            if len(alias) >= 3
        ):
            if _GCC_NOUN_RE.search(sent_low) or _GCC_ACTION_RE.search(sent_low):
                contextual_hits += 1

    body_hits = sum(
        max(
            len(re.findall(rf"\b{re.escape(alias)}\b", excerpt_lower)),
            len(re.findall(rf"\b{re.escape(alias)}\b", excerpt_norm)),
        )
        for alias in aliases
        if len(alias) >= 3
    )

    if parent_company:
        p_aliases = normalize_company_aliases(parent_company)
        combined_raw = f"{headline_text} {excerpt_lower}"
        combined_norm = f"{headline_norm} {excerpt_norm}"
        parent_present = any(
            re.search(rf"\b{re.escape(pa)}\b", combined_raw)
            or re.search(rf"\b{re.escape(pa)}\b", combined_norm)
            for pa in p_aliases
            if len(pa) >= 3
        )
        if parent_present and not in_headline and contextual_hits == 0:
            return "ambiguous", "parent_subsidiary_ambiguous"

    if in_headline or contextual_hits > 0:
        return "pass", "company_confirmed_in_context"
    if body_hits > 0:
        return "ambiguous", "company_mention_outside_gcc_context"
    return "absent", "company_not_found_in_source"


def check_quote_supported(quote: str, evidence: ExtractedEvidence) -> tuple[str, str]:
    """Check whether the candidate's evidence quote is supported by cleaned article text."""
    norm_quote = _normalize_for_quote(quote)
    if not norm_quote:
        return "unsupported", "empty_evidence_quote"

    norm_body = _normalize_for_quote(f"{evidence.title} {evidence.cleaned_excerpt}")
    if norm_quote in norm_body:
        return "exact", "quote_matched_verbatim"

    # Check high contiguous token overlap (e.g., minor punctuation or ellipsis differences)
    q_tokens = [t for t in norm_quote.split() if len(t) > 1]
    if len(q_tokens) >= 4:
        b_tokens = norm_body.split()
        q_set = set(q_tokens)
        win = len(q_tokens) + 4
        best = 0.0
        for i in range(max(1, len(b_tokens) - len(q_tokens) + 1)):
            chunk = set(b_tokens[i : i + win])
            overlap = len(q_set & chunk) / len(q_set)
            if overlap > best:
                best = overlap
        if best >= 0.85:
            return "normalized", "quote_matched_normalized"

    return "unsupported", "unsupported_evidence_quote"


def _normalize_for_quote(text: str) -> str:
    replaced = (
        text.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    tokens = re.findall(r"[a-z0-9]+", replaced.lower())
    return " ".join(tokens)
