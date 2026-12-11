# Phase 3 Prompt Record

- **Phase**: Phase 3 — Independent Evidence Verification & Hallucination Control
- **Recorded Date**: 2026-12-11
- **Scope**:
  - Add `RESEARCH_TIMEZONE=Asia/Kolkata` and bounded fetch configuration (`FETCH_MAX_BYTES`, `FETCH_MAX_REDIRECTS`, `FETCH_CONCURRENCY`) in `app/config.py` and `.env.example`, keeping stored DB timestamps in UTC.
  - Implement SSRF-safe HTTPX source fetcher (`app/services/source_fetcher.py`) blocking non-HTTP(S) schemes, embedded credentials, unsafe ports, private/loopback/link-local/reserved/multicast/metadata IPs (IPv4, IPv6, encoded IP variants), DNS rebinding (`PinningSyncBackend`), unsafe redirects (`follow_redirects=False`), oversized/unsupported responses, and detecting 404/403/paywall/login-wall/CAPTCHA/soft-404 without bypassing restrictions.
  - Implement independent HTML/JSON-LD/Open Graph/text evidence extractor (`app/services/evidence_extractor.py`) stripping scripts, hidden nodes, comments, cookie banners, and embedded prompt-injection text.
  - Implement URL canonicalization, source authority ranking, and multi-publication deduplication/conflict detection (`app/services/deduplication.py`).
  - Implement deterministic Checks A–G verification engine (`app/services/verification.py`) and `app/verify.py` CLI (`--dry-run`, `--run-id`, `--limit`, `--force`), preserving original AI fields, protecting existing verified records unless `--force`, recording audit logs, and syncing run counts.
  - Add comprehensive offline mocked tests covering all verification, SSRF, deduplication, and CLI edge cases.
