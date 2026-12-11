# Phase 2 Prompt Record

- **Phase**: Phase 2 — Claude-Powered Discovery
- **Recorded Date**: 2026-12-11
- **Scope**:
  - Implement Anthropic SDK client wrapper (`app/services/claude_client.py`) using `web_search_20250305` and `output_config` structured outputs with bounded timeouts, exponential backoff + jitter, `Retry-After` handling, non-retryable auth/4xx handling, citation/search-result extraction, and `pause_turn`/`max_tokens` handling.
  - Implement dynamic inclusive date-window and 8–10 batched query builder (`app/services/query_builder.py`).
  - Implement token, cache, API request, and web search budget tracking (`app/services/usage_tracker.py`).
  - Implement discovery pipeline, strict validation, citation grounding, parent/subsidiary ambiguity flagging, idempotent upsert (`verification_status='pending'`), raw archiving under `data/raw/<run_id>/`, and audit logging (`app/services/discovery.py`).
  - Implement `prompts/discovery.md`, `app/discover.py` CLI (`--dry-run` and live discovery), `.claude/skills/gcc-trigger-research/SKILL.md`, and comprehensive offline mocked tests.
