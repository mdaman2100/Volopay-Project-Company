"""Deterministic, evidence-grounded Why-Now intelligence generator."""

from __future__ import annotations

from dataclasses import dataclass, field

PAIN_CATEGORIES: dict[str, str] = {
    "vendor_onboarding": "vendor onboarding and payments",
    "expense_management": "employee expense management",
    "corporate_cards": "corporate card controls",
    "approvals": "approval workflows",
    "spend_visibility": "spend visibility",
    "multi_entity": "multi-entity reporting",
    "finance_ops_setup": "finance operations setup",
}


@dataclass
class WhyNowResult:
    """Structured why-now rationale strictly separating facts from business hypotheses."""

    sentence: str
    pain_categories: list[str] = field(default_factory=list)
    trigger_id: int | None = None
    trigger_source_url: str | None = None
    verified_facts_used: list[str] = field(default_factory=list)


def generate_why_now(
    *,
    company_name: str,
    india_city: str | None,
    hq_country: str | None,
    trigger_id: int | None,
    trigger_type: str,
    trigger_summary: str,
    event_date: str | None,
    trigger_source_url: str,
    has_size_or_investment_signal: bool = False,
) -> WhyNowResult:
    """Generate one concise sentence grounded in verified trigger evidence and framed as hypothesis."""
    ttype = trigger_type.strip().lower()
    summary_low = trigger_summary.lower()

    selected_keys: list[str] = []
    if ttype in {"new_gcc", "inauguration"} or any(
        k in summary_low for k in ("launch", "open", "inaugurat", "establish", "new gcc")
    ):
        selected_keys.extend(["finance_ops_setup", "vendor_onboarding", "spend_visibility"])
    elif ttype == "gcc_expansion" or "expan" in summary_low or "second" in summary_low:
        selected_keys.extend(["approvals", "expense_management", "corporate_cards"])
    elif ttype == "investment_hiring" or has_size_or_investment_signal:
        selected_keys.extend(["approvals", "expense_management", "spend_visibility"])
    else:
        selected_keys.extend(["vendor_onboarding", "corporate_cards", "approvals"])

    if hq_country and hq_country.strip().lower() != "india":
        if "multi_entity" not in selected_keys:
            selected_keys.insert(1, "multi_entity")

    pains = [PAIN_CATEGORIES[k] for k in selected_keys[:3]]
    pain_phrase = ", ".join(pains[:-1]) + f", and {pains[-1]}" if len(pains) > 1 else pains[0]

    event_desc = trigger_summary.strip().rstrip(".")
    # Keep event phrase compact and strictly anchored to verified summary/city/date.
    words = event_desc.split()
    if len(words) > 14:
        event_desc = " ".join(words[:14])

    city_part = f" in {india_city}" if india_city and india_city.lower() not in event_desc.lower() else ""
    date_part = f" ({event_date})" if event_date else ""

    sentence = (
        f"The announced {company_name} GCC trigger{city_part}{date_part} "
        f'("{event_desc}") may create a need for {pain_phrase} as the India operation scales.'
    )

    facts_used = [f"trigger:{trigger_summary.strip()}", f"source:{trigger_source_url}"]
    if india_city:
        facts_used.append(f"city:{india_city}")
    if event_date:
        facts_used.append(f"event_date:{event_date}")

    return WhyNowResult(
        sentence=sentence,
        pain_categories=pains,
        trigger_id=trigger_id,
        trigger_source_url=trigger_source_url,
        verified_facts_used=facts_used,
    )
