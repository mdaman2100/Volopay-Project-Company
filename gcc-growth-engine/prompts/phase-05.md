# Phase 5 Prompt Record

- **Phase**: Phase 5 — Personalized Outreach & Fact-Checking
- **Recorded Date**: 2026-12-11
- **Scope**:
  - Add source-grounded product knowledge registry (`data/product_knowledge.json`, `app/services/product_knowledge.py`) excluding unverified claims such as direct Tally integration and ungrounded ROI/pricing promises.
  - Extend `schema.sql` (`draft_metadata` preserving `schema_version = 1`), `app/schemas.py` (`GeneratedOutreachPayload`, `DraftLifecycleStatus`, `LinkedInSubtype`), and `app/services/claude_client.py` (`run_structured_generation` without web search).
  - Implement qualified lead selection & minimal evidence-tagged context builder (`app/services/outreach_context.py`) enforcing verified triggers, two-channel allocation (3 email / 2 LinkedIn default), and strict separation of verified facts from hypotheses.
  - Implement deterministic independent fact-checker (`app/services/fact_checker.py`) inspecting actual subject/body for invented recipients, wrong dates/cities/numbers, Tally/product claims, unverified pain-as-fact, fake familiarity, and length/CTA rules.
  - Implement versioned draft lifecycle & human review controls (`app/services/draft_manager.py`), outreach generator with at-most-once bounded regeneration (`app/services/outreach_generator.py`, `prompts/outreach.md`), CSV/Markdown formula-safe exporter (`app/services/exporter.py`), and `app/outreach.py` CLI (`--dry-run`, `--limit`, `--company-id`, `--follow-up`, `--objection`, `--review`, `--export`).
  - No sending functionality or automatic approval anywhere.
