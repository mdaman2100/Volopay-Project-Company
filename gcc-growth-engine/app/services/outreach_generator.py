"""Phase 5 Claude outreach generation with bounded regeneration and fact-checking."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import BASE_DIR, Settings
from app.db import connection_context, init_db
from app.logging_config import get_logger
from app.schemas import (
    Channel,
    DraftKind,
    FactCheckStatus,
    GeneratedOutreachPayload,
    LinkedInSubtype,
    RunConfig,
)
from app.services.claude_client import AnthropicDiscoveryClient, ClaudeClientError
from app.services.draft_manager import save_new_draft_version
from app.services.fact_checker import FactCheckResult, fact_check_draft
from app.services.outreach_context import (
    OutreachContext,
    SelectedLead,
    build_outreach_context,
    select_qualified_leads,
)
from app.services.product_knowledge import ProductKnowledgeRegistry
from app.services.usage_tracker import BudgetExhaustedError, UsageTracker

logger = get_logger(__name__)

OUTREACH_PROMPT_PATH = BASE_DIR / "prompts" / "outreach.md"
OUTREACH_PROMPT_VERSION = "v1.0"
RAW_OUTREACH_DIR = BASE_DIR / "data" / "raw" / "outreach"
DEFAULT_OBJECTION_TEXT = "We already use bank cards and Tally. We are fine."

OUTREACH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "company_id": {"type": "integer"},
        "contact_id": {"type": ["integer", "null"]},
        "trigger_id": {"type": "integer"},
        "channel": {"type": "string", "enum": ["email", "linkedin"]},
        "draft_type": {"type": "string", "enum": ["first", "followup", "objection"]},
        "linkedin_subtype": {
            "type": ["string", "null"],
            "enum": ["direct_message", "connection_request", None],
        },
        "subject": {"type": ["string", "null"]},
        "body": {"type": "string"},
        "factual_claims": {"type": "array", "items": {"type": "string"}},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "cta": {"type": "string"},
        "personalization_reason": {"type": "string"},
        "parent_draft_id": {"type": ["integer", "null"]},
    },
    "required": [
        "company_id",
        "contact_id",
        "trigger_id",
        "channel",
        "draft_type",
        "linkedin_subtype",
        "subject",
        "body",
        "factual_claims",
        "evidence_ids",
        "cta",
        "personalization_reason",
        "parent_draft_id",
    ],
    "additionalProperties": False,
}


@dataclass
class OutreachGenerationCounts:
    """Explicit generation and fact-check counts."""

    eligible_companies: int = 0
    shortfall: int = 0
    generated: int = 0
    reused_existing: int = 0
    passed: int = 0
    needs_review: int = 0
    failed: int = 0
    regenerated: int = 0
    errors: int = 0


@dataclass
class GeneratedDraftSummary:
    """Summary of one generated or reused draft."""

    draft_id: int | None
    company_id: int
    company_name: str
    channel: str
    draft_type: str
    subject: str | None
    body: str
    fact_check_status: str
    lifecycle_status: str
    contact_name: str | None
    contact_title: str
    trigger_source_url: str
    reused_existing: bool = False
    issues: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class OutreachRunSummary:
    """Complete result returned by Phase 5 outreach generation."""

    status: str
    counts: OutreachGenerationCounts
    usage: UsageTracker
    elapsed_seconds: float
    drafts: list[GeneratedDraftSummary] = field(default_factory=list)
    error_message: str | None = None


def parse_outreach_payload(raw_text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Safely parse AI JSON response into a single outreach draft dict."""
    text = raw_text.strip()
    if not text:
        return None, "Empty model response"

    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError as exc:
                return None, f"Malformed JSON output: {exc.msg}"
        else:
            return None, "Malformed JSON output: no JSON object found"

    if not isinstance(parsed, dict):
        return None, "JSON payload must be an object"
    return parsed, None


def render_outreach_prompt(
    context: OutreachContext,
    *,
    correction_feedback: str | None = None,
    objection_text: str | None = None,
    prompt_path: Path | None = None,
) -> tuple[str, str]:
    """Render prompts/outreach.md for a single OutreachContext."""
    template = (prompt_path or OUTREACH_PROMPT_PATH).read_text(encoding="utf-8")
    ev_lines = [
        f"- [{item.evidence_id}] ({item.kind}): {item.summary}"
        + (f" [source: {item.source_url}]" if item.source_url else "")
        for item in context.evidence_items
    ]
    parent_block = ""
    if context.parent_draft_id is not None:
        parent_block = (
            f"\n## Parent First-Touch Draft (#{context.parent_draft_id})\n"
            f"- Subject: {context.parent_subject or 'null'}\n"
            f"- Body: {context.parent_body or ''}\n"
        )
        if objection_text:
            parent_block += f'- Prospect Objection: "{objection_text}"\n'

    corr_block = (
        f"\n## Fact-Check Corrections Required\n{correction_feedback}\n"
        if correction_feedback
        else ""
    )

    rendered = (
        template.replace("{{DRAFT_TYPE}}", context.draft_type.value)
        .replace("{{CHANNEL}}", context.channel.value)
        .replace("{{COMPANY_ID}}", str(context.company_id))
        .replace("{{CONTACT_ID}}", str(context.contact_id) if context.contact_id else "null")
        .replace("{{TRIGGER_ID}}", str(context.trigger_id))
        .replace(
            "{{PARENT_DRAFT_ID}}",
            str(context.parent_draft_id) if context.parent_draft_id else "null",
        )
        .replace("{{RECIPIENT_MODE}}", context.recipient_mode)
        .replace("{{SALUTATION_TARGET}}", context.salutation_target)
        .replace("{{EVIDENCE_BLOCK}}", "\n".join(ev_lines))
        .replace("{{PARENT_DRAFT_BLOCK}}", parent_block)
        .replace("{{CORRECTION_BLOCK}}", corr_block)
    )
    system_prompt = (
        "You are an evidence-grounded B2B copywriter for Volopay. Never fabricate facts, "
        "dates, cities, numbers, recipient names, or Tally integration claims. Return strict JSON."
    )
    return system_prompt, rendered


def generate_first_touch_outreach(
    settings: Settings,
    *,
    company_id: int | None = None,
    channel: Channel | None = None,
    limit: int = 5,
    dry_run: bool = False,
    force: bool = False,
    as_of_date: date | None = None,
    client: AnthropicDiscoveryClient | None = None,
    registry: ProductKnowledgeRegistry | None = None,
    raw_dir: Path | None = None,
) -> OutreachRunSummary:
    """Generate evidence-grounded first-touch drafts for up to 5 distinct qualified companies."""
    started = time.monotonic()
    counts = OutreachGenerationCounts()
    drafts_out: list[GeneratedDraftSummary] = []

    run_cfg = RunConfig(
        window_days=settings.window_days,
        max_companies=settings.max_companies,
        max_candidates=settings.max_candidates,
        max_web_searches=settings.max_web_searches,
        max_api_requests=max(settings.max_api_requests, limit * 2),
        max_output_tokens=settings.max_output_tokens,
        target_cities=list(settings.target_cities),
    )
    tracker = UsageTracker.from_run_config(run_cfg)
    reg = registry or ProductKnowledgeRegistry.load()

    if not settings.database_path.is_file():
        return OutreachRunSummary(
            status="dry_run" if dry_run else "empty",
            counts=counts,
            usage=tracker,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )

    if not dry_run:
        init_db(settings.database_path)

    with connection_context(settings.database_path) as conn:
        selection = select_qualified_leads(
            conn,
            settings,
            company_id=company_id,
            limit=limit,
            as_of_date=as_of_date,
            explicit_channel=channel,
        )
        counts.eligible_companies = len(selection.leads)
        counts.shortfall = selection.shortfall

        if dry_run or not selection.leads:
            for lead in selection.leads:
                drafts_out.append(
                    GeneratedDraftSummary(
                        draft_id=None,
                        company_id=lead.company_id,
                        company_name=lead.company_name,
                        channel=lead.assigned_channel.value,
                        draft_type=DraftKind.FIRST.value,
                        subject=None,
                        body="(dry-run preview; no API call made)",
                        fact_check_status="pending",
                        lifecycle_status="dry_run",
                        contact_name=lead.contact_name,
                        contact_title=lead.contact_title,
                        trigger_source_url=lead.trigger_source_url,
                    )
                )
            return OutreachRunSummary(
                status="dry_run" if dry_run else "empty",
                counts=counts,
                usage=tracker,
                elapsed_seconds=round(time.monotonic() - started, 3),
                drafts=drafts_out,
            )

        contexts = [
            build_outreach_context(
                lead,
                registry=reg,
                channel=lead.assigned_channel,
                draft_type=DraftKind.FIRST,
            )
            for lead in selection.leads
        ]

        # Check which contexts need live AI generation
        needs_ai = any(
            force or _find_reusable_draft(conn, ctx) is None for ctx in contexts
        )
        ai_client: AnthropicDiscoveryClient | None = None
        if needs_ai:
            settings.require_ai_credentials()
            ai_client = client or AnthropicDiscoveryClient(settings)

        archive_dir = raw_dir or RAW_OUTREACH_DIR
        archive_dir.mkdir(parents=True, exist_ok=True)
        halted_error: str | None = None

        for lead, ctx in zip(selection.leads, contexts):
            if not force:
                existing = _find_reusable_draft(conn, ctx)
                if existing is not None:
                    counts.reused_existing += 1
                    _increment_fc_count(counts, str(existing["fact_check_status"]))
                    drafts_out.append(
                        GeneratedDraftSummary(
                            draft_id=int(existing["id"]),
                            company_id=ctx.company_id,
                            company_name=ctx.company_name,
                            channel=str(existing["channel"]),
                            draft_type=str(existing["kind"]),
                            subject=existing["subject"],
                            body=str(existing["body"]),
                            fact_check_status=str(existing["fact_check_status"]),
                            lifecycle_status=str(existing["lifecycle_status"]),
                            contact_name=ctx.contact_name,
                            contact_title=ctx.contact_title,
                            trigger_source_url=ctx.trigger_source_url,
                            reused_existing=True,
                        )
                    )
                    continue

            # Never silently overwrite an approved draft even on --force; create a new version only if not approved, or preserve approved
            approved_row = _find_approved_for_context(conn, ctx)
            if approved_row is not None:
                counts.reused_existing += 1
                counts.passed += 1
                drafts_out.append(
                    GeneratedDraftSummary(
                        draft_id=int(approved_row["id"]),
                        company_id=ctx.company_id,
                        company_name=ctx.company_name,
                        channel=str(approved_row["channel"]),
                        draft_type=str(approved_row["kind"]),
                        subject=approved_row["subject"],
                        body=str(approved_row["body"]),
                        fact_check_status=str(approved_row["fact_check_status"]),
                        lifecycle_status="approved",
                        contact_name=ctx.contact_name,
                        contact_title=ctx.contact_title,
                        trigger_source_url=ctx.trigger_source_url,
                        reused_existing=True,
                    )
                )
                continue

            try:
                assert ai_client is not None
                summary_item = _generate_validate_and_persist_one(
                    conn=conn,
                    ai_client=ai_client,
                    tracker=tracker,
                    ctx=ctx,
                    registry=reg,
                    counts=counts,
                    archive_dir=archive_dir,
                )
                drafts_out.append(summary_item)
            except (ClaudeClientError, BudgetExhaustedError) as exc:
                halted_error = str(exc)
                counts.errors += 1
                break
            except Exception as exc:
                halted_error = f"{type(exc).__name__}: {exc}"
                counts.errors += 1

    final_status = "completed"
    if counts.errors > 0 or halted_error:
        final_status = "partial" if (counts.generated + counts.reused_existing) > 0 else "failed"

    return OutreachRunSummary(
        status=final_status,
        counts=counts,
        usage=tracker,
        elapsed_seconds=round(time.monotonic() - started, 3),
        drafts=drafts_out,
        error_message=halted_error,
    )


def generate_followup_draft(
    settings: Settings,
    *,
    parent_draft_id: int,
    dry_run: bool = False,
    force: bool = False,
    client: AnthropicDiscoveryClient | None = None,
    registry: ProductKnowledgeRegistry | None = None,
    raw_dir: Path | None = None,
) -> OutreachRunSummary:
    """Generate one day-5 follow-up linked to an existing first-touch draft."""
    return _generate_linked_draft(
        settings=settings,
        parent_draft_id=parent_draft_id,
        draft_type=DraftKind.FOLLOWUP,
        relative_timing_days=5,
        objection_text=None,
        dry_run=dry_run,
        force=force,
        client=client,
        registry=registry,
        raw_dir=raw_dir,
    )


def generate_objection_draft(
    settings: Settings,
    *,
    parent_draft_id: int,
    objection_text: str = DEFAULT_OBJECTION_TEXT,
    dry_run: bool = False,
    force: bool = False,
    client: AnthropicDiscoveryClient | None = None,
    registry: ProductKnowledgeRegistry | None = None,
    raw_dir: Path | None = None,
) -> OutreachRunSummary:
    """Generate one objection reply to 'We already use bank cards and Tally. We are fine.'"""
    return _generate_linked_draft(
        settings=settings,
        parent_draft_id=parent_draft_id,
        draft_type=DraftKind.OBJECTION,
        relative_timing_days=None,
        objection_text=objection_text,
        dry_run=dry_run,
        force=force,
        client=client,
        registry=registry,
        raw_dir=raw_dir,
    )


def _generate_linked_draft(
    *,
    settings: Settings,
    parent_draft_id: int,
    draft_type: DraftKind,
    relative_timing_days: int | None,
    objection_text: str | None,
    dry_run: bool,
    force: bool,
    client: AnthropicDiscoveryClient | None,
    registry: ProductKnowledgeRegistry | None,
    raw_dir: Path | None,
) -> OutreachRunSummary:
    started = time.monotonic()
    counts = OutreachGenerationCounts()
    reg = registry or ProductKnowledgeRegistry.load()
    run_cfg = RunConfig(
        window_days=settings.window_days,
        max_companies=settings.max_companies,
        max_candidates=settings.max_candidates,
        max_web_searches=settings.max_web_searches,
        max_api_requests=max(settings.max_api_requests, 4),
        max_output_tokens=settings.max_output_tokens,
        target_cities=list(settings.target_cities),
    )
    tracker = UsageTracker.from_run_config(run_cfg)

    if not settings.database_path.is_file():
        return OutreachRunSummary(
            status="dry_run" if dry_run else "empty",
            counts=counts,
            usage=tracker,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )

    if not dry_run:
        init_db(settings.database_path)

    with connection_context(settings.database_path) as conn:
        parent = conn.execute(
            "SELECT * FROM drafts WHERE id = ?;", (parent_draft_id,)
        ).fetchone()
        if parent is None:
            raise ValueError(f"Parent draft #{parent_draft_id} not found")

        sel = select_qualified_leads(
            conn,
            settings,
            company_id=int(parent["company_id"]),
            limit=1,
            explicit_channel=Channel(str(parent["channel"])),
        )
        if not sel.leads:
            raise ValueError(
                f"Company #{parent['company_id']} no longer has an eligible verified trigger"
            )
        lead = sel.leads[0]
        counts.eligible_companies = 1

        ctx = build_outreach_context(
            lead,
            registry=reg,
            channel=Channel(str(parent["channel"])),
            draft_type=draft_type,
            parent_draft_id=parent_draft_id,
            parent_subject=parent["subject"],
            parent_body=str(parent["body"]),
        )

        if dry_run:
            return OutreachRunSummary(
                status="dry_run",
                counts=counts,
                usage=tracker,
                elapsed_seconds=round(time.monotonic() - started, 3),
                drafts=[
                    GeneratedDraftSummary(
                        draft_id=None,
                        company_id=ctx.company_id,
                        company_name=ctx.company_name,
                        channel=ctx.channel.value,
                        draft_type=draft_type.value,
                        subject=None,
                        body=f"(dry-run {draft_type.value} linked to draft #{parent_draft_id})",
                        fact_check_status="pending",
                        lifecycle_status="dry_run",
                        contact_name=ctx.contact_name,
                        contact_title=ctx.contact_title,
                        trigger_source_url=ctx.trigger_source_url,
                    )
                ],
            )

        if not force:
            existing = _find_reusable_draft(conn, ctx)
            if existing is not None:
                counts.reused_existing = 1
                _increment_fc_count(counts, str(existing["fact_check_status"]))
                return OutreachRunSummary(
                    status="completed",
                    counts=counts,
                    usage=tracker,
                    elapsed_seconds=round(time.monotonic() - started, 3),
                    drafts=[
                        GeneratedDraftSummary(
                            draft_id=int(existing["id"]),
                            company_id=ctx.company_id,
                            company_name=ctx.company_name,
                            channel=str(existing["channel"]),
                            draft_type=str(existing["kind"]),
                            subject=existing["subject"],
                            body=str(existing["body"]),
                            fact_check_status=str(existing["fact_check_status"]),
                            lifecycle_status=str(existing["lifecycle_status"]),
                            contact_name=ctx.contact_name,
                            contact_title=ctx.contact_title,
                            trigger_source_url=ctx.trigger_source_url,
                            reused_existing=True,
                        )
                    ],
                )

        settings.require_ai_credentials()
        ai_client = client or AnthropicDiscoveryClient(settings)
        archive_dir = raw_dir or RAW_OUTREACH_DIR
        archive_dir.mkdir(parents=True, exist_ok=True)

        item = _generate_validate_and_persist_one(
            conn=conn,
            ai_client=ai_client,
            tracker=tracker,
            ctx=ctx,
            registry=reg,
            counts=counts,
            archive_dir=archive_dir,
            relative_timing_days=relative_timing_days,
            objection_text=objection_text,
        )
        return OutreachRunSummary(
            status="completed",
            counts=counts,
            usage=tracker,
            elapsed_seconds=round(time.monotonic() - started, 3),
            drafts=[item],
        )


def _generate_validate_and_persist_one(
    *,
    conn: Any,
    ai_client: AnthropicDiscoveryClient,
    tracker: UsageTracker,
    ctx: OutreachContext,
    registry: ProductKnowledgeRegistry,
    counts: OutreachGenerationCounts,
    archive_dir: Path,
    relative_timing_days: int | None = None,
    objection_text: str | None = None,
) -> GeneratedDraftSummary:
    correction_feedback: str | None = None
    regeneration_used = False
    payload: GeneratedOutreachPayload | None = None
    fc_result: FactCheckResult | None = None
    model_used = "unknown"

    for attempt in range(2):
        sys_prompt, usr_prompt = render_outreach_prompt(
            ctx,
            correction_feedback=correction_feedback,
            objection_text=objection_text,
        )
        resp = ai_client.run_structured_generation(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            tracker=tracker,
            output_schema=OUTREACH_OUTPUT_SCHEMA,
        )
        model_used = resp.model

        raw_obj, parse_err = parse_outreach_payload(resp.text)
        if parse_err is not None and attempt == 0 and tracker.can_make_request():
            tracker.retries += 1
            correction_feedback = f"Previous response was malformed JSON ({parse_err}). Return valid JSON only."
            continue
        if parse_err is not None or raw_obj is None:
            raise ValueError(f"Outreach JSON parse failed: {parse_err}")

        # Enforce authoritative IDs/channel/type in case model echoed slightly wrong IDs
        raw_obj = dict(raw_obj)
        raw_obj["company_id"] = ctx.company_id
        raw_obj["contact_id"] = ctx.contact_id
        raw_obj["trigger_id"] = ctx.trigger_id
        raw_obj["channel"] = ctx.channel.value
        raw_obj["draft_type"] = ctx.draft_type.value
        raw_obj["parent_draft_id"] = ctx.parent_draft_id
        if ctx.channel == Channel.LINKEDIN and raw_obj.get("linkedin_subtype") is None:
            raw_obj["linkedin_subtype"] = LinkedInSubtype.DIRECT_MESSAGE.value

        try:
            payload = GeneratedOutreachPayload(**raw_obj)
        except ValidationError as exc:
            if attempt == 0 and tracker.can_make_request():
                tracker.retries += 1
                correction_feedback = f"Schema validation error: {exc.errors()[0]['msg']}"
                continue
            raise ValueError(f"Outreach schema validation failed: {exc.errors()[0]['msg']}") from exc

        fc_result = fact_check_draft(
            subject=payload.subject,
            body=payload.body,
            channel=payload.channel,
            draft_type=payload.draft_type,
            linkedin_subtype=payload.linkedin_subtype,
            evidence_ids=payload.evidence_ids,
            context=ctx,
            registry=registry,
        )

        if fc_result.status == FactCheckStatus.FAILED and not regeneration_used and tracker.can_make_request():
            regeneration_used = True
            counts.regenerated += 1
            correction_feedback = "\n".join(
                f"- [{iss.reason_code}] {iss.claim} -> {iss.correction_suggestion}"
                for iss in fc_result.issues
            )
            continue
        break

    assert payload is not None and fc_result is not None
    draft_id = save_new_draft_version(
        conn,
        context=ctx,
        channel=payload.channel,
        draft_type=payload.draft_type,
        linkedin_subtype=payload.linkedin_subtype,
        subject=payload.subject,
        body=payload.body,
        cta=payload.cta,
        personalization_reason=payload.personalization_reason,
        fact_check=fc_result,
        prompt_version=OUTREACH_PROMPT_VERSION,
        model_id=model_used,
        parent_draft_id=ctx.parent_draft_id,
        relative_timing_days=relative_timing_days,
    )
    (archive_dir / f"draft_{draft_id}.json").write_text(
        json.dumps(
            {
                "draft_id": draft_id,
                "context": ctx.to_snapshot(),
                "payload": payload.model_dump(mode="json"),
                "fact_check": fc_result.to_dict(),
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    counts.generated += 1
    _increment_fc_count(counts, fc_result.status.value)
    lifecycle = "needs_review" if fc_result.status != FactCheckStatus.PASSED else "generated"

    return GeneratedDraftSummary(
        draft_id=draft_id,
        company_id=ctx.company_id,
        company_name=ctx.company_name,
        channel=payload.channel.value,
        draft_type=payload.draft_type.value,
        subject=payload.subject,
        body=payload.body,
        fact_check_status=fc_result.status.value,
        lifecycle_status=lifecycle,
        contact_name=ctx.contact_name,
        contact_title=ctx.contact_title,
        trigger_source_url=ctx.trigger_source_url,
        issues=[i.to_dict() for i in fc_result.issues],
    )


def _find_reusable_draft(conn: Any, ctx: OutreachContext) -> Any | None:
    return conn.execute(
        """
        SELECT d.id, d.channel, d.kind, d.subject, d.body, d.fact_check_status,
               d.status, dm.lifecycle_status
        FROM drafts d
        JOIN draft_metadata dm ON dm.draft_id = d.id
        WHERE dm.is_latest = 1
          AND dm.context_hash = ?
          AND dm.lifecycle_status != 'rejected'
        ORDER BY d.id DESC
        LIMIT 1;
        """,
        (ctx.context_hash,),
    ).fetchone()


def _find_approved_for_context(conn: Any, ctx: OutreachContext) -> Any | None:
    return conn.execute(
        """
        SELECT d.id, d.channel, d.kind, d.subject, d.body, d.fact_check_status,
               d.status, dm.lifecycle_status
        FROM drafts d
        JOIN draft_metadata dm ON dm.draft_id = d.id
        WHERE dm.is_latest = 1
          AND dm.context_hash = ?
          AND dm.lifecycle_status = 'approved'
        ORDER BY d.id DESC
        LIMIT 1;
        """,
        (ctx.context_hash,),
    ).fetchone()


def _increment_fc_count(counts: OutreachGenerationCounts, status_val: str) -> None:
    if status_val == FactCheckStatus.PASSED.value:
        counts.passed += 1
    elif status_val == FactCheckStatus.NEEDS_REVIEW.value:
        counts.needs_review += 1
    elif status_val == FactCheckStatus.FAILED.value:
        counts.failed += 1
