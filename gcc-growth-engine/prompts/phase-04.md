# Phase 4 Prompt Record

- **Phase**: Phase 4 — Finance Contact Intelligence & Lead Scoring
- **Recorded Date**: 2026-12-11
- **Scope**:
  - Add `CONTACT_MAX_SEARCHES_PER_COMPANY`, `CONTACT_RECENCY_DAYS`, `ContactCandidateInput`, and additive SQLite tables (`contact_verification_details`, `company_scores`) preserving `schema_version = 1`.
  - Implement independent contact verification (`app/services/contact_verification.py`) reusing Phase 3 `SourceFetcher`, rejecting wrong employers, non-finance roles, former employees, Global CFOs without India scope, and placeholder names, downgrading inaccessible profiles to `low` for human review, and enforcing `not_found` role-only fallback.
  - Implement bounded Claude contact discovery (`app/services/contact_discovery.py`, `prompts/contact-discovery.md`, `app/people.py` CLI) processing verified-trigger companies only, protecting manually approved contacts, reusing recent evidence, and archiving raw contact search results.
  - Implement grounded deterministic Why-Now generator (`app/services/why_now.py`) and pure 0–8 lead scoring & ranking (`app/services/lead_scoring.py`, `app/score.py` CLI) with explicit `as_of_date`, `rule_version="v1.0"`, and score breakdown persistence without Claude API calls.
  - Add comprehensive offline tests and update documentation/skills.
