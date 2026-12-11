"""Strict Pydantic v2 data contracts for GCC Growth Engine."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from enum import Enum
from typing import Annotated
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from app.config import DEFAULT_TARGET_CITIES, normalize_city, parse_target_cities

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)


class VerificationStatus(str, Enum):
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    NEEDS_REVIEW = "needs_review"


class ContactConfidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NOT_FOUND = "not_found"


class ReviewStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class Channel(str, Enum):
    EMAIL = "email"
    LINKEDIN = "linkedin"


class DraftKind(str, Enum):
    FIRST = "first"
    FOLLOWUP = "followup"
    OBJECTION = "objection"


class FactCheckStatus(str, Enum):
    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


class DraftStatus(str, Enum):
    DRAFT = "draft"
    APPROVED = "approved"
    SENT_MANUALLY = "sent_manually"


class RunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


def validate_http_url(value: object) -> str:
    """Validate an HTTP(S) URL strictly without silent coercion."""
    if not isinstance(value, str):
        raise ValueError("URL must be a string")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 2048 or any(ch.isspace() for ch in cleaned):
        raise ValueError("URL must be a non-empty string without whitespace")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("URL scheme must be http or https")
    if not parsed.netloc or "." not in parsed.netloc and parsed.hostname != "localhost":
        raise ValueError("URL must include a valid host")
    if parsed.hostname is None:
        raise ValueError("URL must include a valid hostname")
    return cleaned


def normalize_domain(value: object) -> str:
    """Validate and normalize a company domain (e.g. 'www.Example.com' -> 'example.com')."""
    if not isinstance(value, str):
        raise ValueError("Domain must be a string")
    cleaned = value.strip().lower()
    if not cleaned or "://" in cleaned or "/" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("Domain must be a bare hostname without scheme, path, or whitespace")
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    if not _DOMAIN_RE.match(cleaned):
        raise ValueError(f"Invalid domain format: {value!r}")
    return cleaned


def validate_iso_date(value: object) -> date | None:
    """Strictly validate an ISO-8601 date (YYYY-MM-DD) or date object."""
    if value is None:
        return None
    if isinstance(value, datetime):
        raise ValueError("Expected ISO date (YYYY-MM-DD), got datetime")
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError("event_date must be an ISO YYYY-MM-DD string or null")
    cleaned = value.strip()
    if not _ISO_DATE_RE.match(cleaned):
        raise ValueError("event_date must match YYYY-MM-DD")
    return date.fromisoformat(cleaned)


def validate_utc_datetime(value: object) -> datetime | None:
    """Strictly validate a timezone-aware UTC datetime or ISO-8601 string."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Timestamp must not be empty")
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
    else:
        raise ValueError("Timestamp must be an ISO-8601 string or datetime")
    if dt.tzinfo is None:
        raise ValueError("Timestamp must be timezone-aware (UTC)")
    return dt.astimezone(timezone.utc)


def validate_max_words(value: str, max_words: int, field_name: str) -> str:
    """Ensure text is non-empty and does not exceed max_words."""
    words = value.split()
    if not words:
        raise ValueError(f"{field_name} must not be empty")
    if len(words) > max_words:
        raise ValueError(f"{field_name} must be at most {max_words} words (got {len(words)})")
    return " ".join(words)


def validate_non_bool_float(value: object) -> float:
    """Accept int or float while rejecting booleans and unparsed strings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Score must be a numeric int or float")
    return float(value)


class StrictBaseModel(BaseModel):
    """Base model forbidding unexpected fields and trimming strings."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        use_enum_values=False,
    )


PositiveId = Annotated[StrictInt, Field(ge=1)]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]


class DiscoveryCandidate(StrictBaseModel):
    """AI-extracted candidate trigger before independent verification."""

    company: StrictStr = Field(min_length=1, max_length=200)
    domain: StrictStr = Field(min_length=3, max_length=253)
    india_city: StrictStr = Field(min_length=1, max_length=100)
    what_happened: StrictStr = Field(min_length=1, max_length=300)
    event_date: date | None = None
    source_url: StrictStr = Field(min_length=10, max_length=2048)
    evidence_quote: StrictStr = Field(min_length=1, max_length=240)
    trigger_type: StrictStr = Field(default="gcc_announcement", min_length=1, max_length=80)
    hq_country: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    industry: StrictStr | None = Field(default=None, min_length=1, max_length=120)
    publication_date: date | None = None
    source_type: StrictStr | None = Field(default=None, min_length=1, max_length=60)
    search_query: StrictStr | None = Field(default=None, min_length=1, max_length=300)
    parent_company: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    parent_subsidiary_ambiguous: StrictBool = False

    @field_validator("domain")
    @classmethod
    def _validate_domain(cls, value: str) -> str:
        return normalize_domain(value)

    @field_validator("india_city")
    @classmethod
    def _validate_city(cls, value: str) -> str:
        normalized = normalize_city(value)
        if not normalized:
            raise ValueError("india_city must not be empty")
        return normalized

    @field_validator("what_happened")
    @classmethod
    def _validate_summary_words(cls, value: str) -> str:
        return validate_max_words(value, 25, "what_happened")

    @field_validator("evidence_quote")
    @classmethod
    def _validate_quote_words(cls, value: str) -> str:
        return validate_max_words(value, 15, "evidence_quote")

    @field_validator("event_date", "publication_date", mode="before")
    @classmethod
    def _validate_event_date(cls, value: object) -> date | None:
        return validate_iso_date(value)

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: str) -> str:
        return validate_http_url(value)


class VerifiedTrigger(StrictBaseModel):
    """Trigger record separating AI discovery fields from independent verification state."""

    id: PositiveId | None = None
    company_id: PositiveId | None = None
    run_id: PositiveId | None = None
    trigger_type: StrictStr = Field(min_length=1, max_length=80)
    summary: StrictStr = Field(min_length=1, max_length=300)
    event_date: date | None = None
    source_url: StrictStr = Field(min_length=10, max_length=2048)
    evidence_quote: StrictStr = Field(min_length=1, max_length=240)
    verification_status: VerificationStatus = VerificationStatus.PENDING
    verify_notes: StrictStr | None = Field(default=None, max_length=1000)
    rejection_reason: StrictStr | None = Field(default=None, max_length=500)
    checked_at: datetime | None = None
    created_at: datetime | None = None

    @field_validator("summary")
    @classmethod
    def _validate_summary_words(cls, value: str) -> str:
        return validate_max_words(value, 25, "summary")

    @field_validator("evidence_quote")
    @classmethod
    def _validate_quote_words(cls, value: str) -> str:
        return validate_max_words(value, 15, "evidence_quote")

    @field_validator("event_date", mode="before")
    @classmethod
    def _validate_event_date(cls, value: object) -> date | None:
        return validate_iso_date(value)

    @field_validator("source_url")
    @classmethod
    def _validate_source_url(cls, value: str) -> str:
        return validate_http_url(value)

    @field_validator("checked_at", "created_at", mode="before")
    @classmethod
    def _validate_timestamps(cls, value: object) -> datetime | None:
        return validate_utc_datetime(value)

    @model_validator(mode="after")
    def _validate_verification_consistency(self) -> VerifiedTrigger:
        if self.verification_status == VerificationStatus.VERIFIED:
            if self.checked_at is None:
                raise ValueError("Verified trigger must include checked_at timestamp")
            if not self.verify_notes or not self.verify_notes.strip():
                raise ValueError("Verified trigger must include independent verify_notes")
            if self.rejection_reason is not None:
                raise ValueError("Verified trigger cannot include a rejection_reason")
        if self.verification_status == VerificationStatus.REJECTED:
            if not self.rejection_reason or not self.rejection_reason.strip():
                raise ValueError("Rejected trigger must include rejection_reason")
        return self

    @classmethod
    def from_candidate(
        cls,
        candidate: DiscoveryCandidate,
        *,
        company_id: int | None = None,
        run_id: int | None = None,
    ) -> VerifiedTrigger:
        """Create an unverified trigger from an AI candidate (always starts pending)."""
        return cls(
            company_id=company_id,
            run_id=run_id,
            trigger_type=candidate.trigger_type,
            summary=candidate.what_happened,
            event_date=candidate.event_date,
            source_url=candidate.source_url,
            evidence_quote=candidate.evidence_quote,
            verification_status=VerificationStatus.PENDING,
        )


class FinanceContact(StrictBaseModel):
    """Finance decision-maker contact record with strict evidence rules."""

    id: PositiveId | None = None
    company_id: PositiveId | None = None
    full_name: StrictStr | None = Field(default=None, min_length=1, max_length=160)
    title: StrictStr = Field(min_length=1, max_length=160)
    profile_url: StrictStr | None = Field(default=None, min_length=10, max_length=2048)
    source_url: StrictStr | None = Field(default=None, min_length=10, max_length=2048)
    confidence: ContactConfidence
    review_status: ReviewStatus = ReviewStatus.PENDING
    checked_at: datetime | None = None
    created_at: datetime | None = None

    @field_validator("profile_url", "source_url")
    @classmethod
    def _validate_optional_urls(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_http_url(value)

    @field_validator("checked_at", "created_at", mode="before")
    @classmethod
    def _validate_timestamps(cls, value: object) -> datetime | None:
        return validate_utc_datetime(value)

    @model_validator(mode="after")
    def _validate_contact_evidence(self) -> FinanceContact:
        if self.confidence == ContactConfidence.NOT_FOUND:
            if self.full_name is not None or self.profile_url is not None:
                raise ValueError("not_found contacts cannot include full_name or profile_url")
        else:
            if self.full_name is not None and not self.source_url:
                raise ValueError("Named contacts require a source_url")
        return self


class CompanyRecord(StrictBaseModel):
    """Canonical company record stored in the database."""

    id: PositiveId | None = None
    name: StrictStr = Field(min_length=1, max_length=200)
    domain: StrictStr = Field(min_length=3, max_length=253)
    hq_country: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    india_city: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    industry: StrictStr | None = Field(default=None, min_length=1, max_length=120)
    score: float = Field(default=0.0, ge=0.0, le=100.0)
    why_now: StrictStr | None = Field(default=None, max_length=1000)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @field_validator("domain")
    @classmethod
    def _validate_domain(cls, value: str) -> str:
        return normalize_domain(value)

    @field_validator("india_city")
    @classmethod
    def _validate_city(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_city(value)
        return normalized or None

    @field_validator("score", mode="before")
    @classmethod
    def _validate_score(cls, value: object) -> float:
        return validate_non_bool_float(value)

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _validate_timestamps(cls, value: object) -> datetime | None:
        return validate_utc_datetime(value)


class OutreachDraft(StrictBaseModel):
    """Human-reviewed outreach draft (never auto-sent)."""

    id: PositiveId | None = None
    company_id: PositiveId | None = None
    trigger_id: PositiveId | None = None
    contact_id: PositiveId | None = None
    channel: Channel
    kind: DraftKind
    subject: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    body: StrictStr = Field(min_length=1, max_length=4000)
    fact_check_status: FactCheckStatus = FactCheckStatus.PENDING
    status: DraftStatus = DraftStatus.DRAFT
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _validate_timestamps(cls, value: object) -> datetime | None:
        return validate_utc_datetime(value)

    @model_validator(mode="after")
    def _validate_channel_fields(self) -> OutreachDraft:
        if self.channel == Channel.LINKEDIN and self.subject is not None:
            raise ValueError("LinkedIn drafts must not include an email subject")
        if self.channel == Channel.EMAIL and self.kind == DraftKind.FIRST and not self.subject:
            raise ValueError("First-touch email drafts require a subject")
        return self


class RunConfig(StrictBaseModel):
    """Runtime execution parameters for a pipeline run."""

    window_days: StrictInt = Field(default=60, ge=1, le=365)
    max_companies: StrictInt = Field(default=15, ge=1, le=100)
    max_candidates: StrictInt = Field(default=25, ge=1, le=200)
    max_web_searches: StrictInt = Field(default=10, ge=1, le=100)
    max_api_requests: StrictInt = Field(default=4, ge=1, le=50)
    max_output_tokens: StrictInt = Field(default=4096, ge=256, le=32768)
    target_cities: list[StrictStr] = Field(default_factory=lambda: list(DEFAULT_TARGET_CITIES))

    @field_validator("target_cities", mode="before")
    @classmethod
    def _validate_cities(cls, value: object) -> list[str]:
        if not isinstance(value, (str, list, tuple)):
            raise ValueError("target_cities must be a list of city names or comma-separated string")
        return parse_target_cities(value)


class RunResult(StrictBaseModel):
    """Summary metrics and status of a pipeline run."""

    run_id: PositiveId | None = None
    started_at: datetime
    finished_at: datetime | None = None
    status: RunStatus
    found: NonNegativeInt = 0
    verified: NonNegativeInt = 0
    rejected: NonNegativeInt = 0
    contacts_found: NonNegativeInt = 0
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    error_message: StrictStr | None = Field(default=None, max_length=2000)

    @field_validator("started_at", "finished_at", mode="before")
    @classmethod
    def _validate_timestamps(cls, value: object) -> datetime | None:
        return validate_utc_datetime(value)


class DateWindow(StrictBaseModel):
    """Inclusive UTC date window for trigger discovery."""

    start_date: date
    end_date: date
    window_days: StrictInt = Field(ge=1, le=365)


class SearchQuerySpec(StrictBaseModel):
    """Single targeted search query generated by query_builder."""

    query: StrictStr = Field(min_length=5, max_length=300)
    signal_category: StrictStr = Field(min_length=1, max_length=80)
    target_city: StrictStr | None = Field(default=None, min_length=1, max_length=100)


class DiscoveryQueryPlan(StrictBaseModel):
    """Complete query plan for a discovery run."""

    date_window: DateWindow
    target_cities: list[StrictStr] = Field(min_length=1)
    queries: list[SearchQuerySpec] = Field(min_length=8, max_length=10)
    exclusions: list[StrictStr] = Field(min_length=1)


class ContactCandidateInput(StrictBaseModel):
    """AI-proposed finance contact before independent verification."""

    company_id: PositiveId | None = None
    full_name: StrictStr | None = Field(default=None, min_length=1, max_length=160)
    title: StrictStr = Field(min_length=1, max_length=160)
    employer: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    role_scope: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    profile_url: StrictStr | None = Field(default=None, min_length=10, max_length=2048)
    source_url: StrictStr | None = Field(default=None, min_length=10, max_length=2048)
    evidence_quote: StrictStr = Field(default="", max_length=300)
    evidence_date: date | None = None
    confidence: ContactConfidence
    confidence_reason: StrictStr = Field(default="", max_length=400)

    @field_validator("profile_url", "source_url")
    @classmethod
    def _validate_urls(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_http_url(value)

    @field_validator("evidence_date", mode="before")
    @classmethod
    def _validate_evidence_date(cls, value: object) -> date | None:
        return validate_iso_date(value)

    @model_validator(mode="after")
    def _validate_contact_shape(self) -> ContactCandidateInput:
        if self.confidence == ContactConfidence.NOT_FOUND:
            if self.full_name is not None or self.profile_url is not None:
                raise ValueError("not_found contacts cannot include full_name or profile_url")
        else:
            if self.full_name is not None and not self.source_url:
                raise ValueError("Named contacts require a source_url")
        return self


class DraftLifecycleStatus(str, Enum):
    GENERATED = "generated"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class LinkedInSubtype(str, Enum):
    DIRECT_MESSAGE = "direct_message"
    CONNECTION_REQUEST = "connection_request"


class GeneratedOutreachPayload(StrictBaseModel):
    """Structured AI output contract for a single outreach draft."""

    company_id: PositiveId
    contact_id: PositiveId | None = None
    trigger_id: PositiveId
    channel: Channel
    draft_type: DraftKind
    linkedin_subtype: LinkedInSubtype | None = None
    subject: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    body: StrictStr = Field(min_length=1, max_length=4000)
    factual_claims: list[StrictStr] = Field(default_factory=list)
    evidence_ids: list[StrictStr] = Field(min_length=1)
    cta: StrictStr = Field(min_length=1, max_length=300)
    personalization_reason: StrictStr = Field(min_length=1, max_length=500)
    parent_draft_id: PositiveId | None = None

    @model_validator(mode="after")
    def _validate_outreach_shape(self) -> GeneratedOutreachPayload:
        if self.channel == Channel.EMAIL and self.draft_type == DraftKind.FIRST and not self.subject:
            raise ValueError("Email first-touch drafts require a subject")
        if self.channel == Channel.LINKEDIN:
            if self.subject is not None:
                raise ValueError("LinkedIn drafts must not include a subject")
            if self.linkedin_subtype is None:
                raise ValueError("LinkedIn drafts must specify linkedin_subtype")
        if self.draft_type in {DraftKind.FOLLOWUP, DraftKind.OBJECTION} and self.parent_draft_id is None:
            raise ValueError(f"{self.draft_type.value} drafts require parent_draft_id")
        return self
