"""Source-grounded Volopay product knowledge registry for Phase 5 outreach."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from app.config import BASE_DIR

DEFAULT_KNOWLEDGE_PATH = BASE_DIR / "data" / "product_knowledge.json"


@dataclass(frozen=True)
class ProductCapability:
    """Single Volopay capability entry with verification provenance."""

    id: str
    key: str
    name: str
    approved_statement: str
    source_ref: str
    verified: bool


class ProductKnowledgeRegistry:
    """Loads and enforces approved Volopay product claims."""

    def __init__(
        self,
        capabilities: list[ProductCapability],
        disallowed_patterns: list[str],
    ) -> None:
        self._capabilities = capabilities
        self._disallowed_patterns = [p.lower() for p in disallowed_patterns]

    @classmethod
    def load(cls, path: Path | None = None) -> ProductKnowledgeRegistry:
        target = path or DEFAULT_KNOWLEDGE_PATH
        data = json.loads(target.read_text(encoding="utf-8"))
        caps = [
            ProductCapability(
                id=str(item["id"]),
                key=str(item["key"]),
                name=str(item["name"]),
                approved_statement=str(item["approved_statement"]),
                source_ref=str(item["source_ref"]),
                verified=bool(item.get("verified", False)),
            )
            for item in data.get("capabilities", [])
        ]
        disallowed = [str(p) for p in data.get("disallowed_claim_patterns", [])]
        return cls(capabilities=caps, disallowed_patterns=disallowed)

    def approved_capabilities(self) -> list[ProductCapability]:
        """Return only independently verified / assignment-grounded capabilities."""
        return [cap for cap in self._capabilities if cap.verified]

    def approved_ids(self) -> set[str]:
        """Return IDs of approved capabilities."""
        return {cap.id for cap in self._capabilities if cap.verified}

    def find_disallowed_claims(self, text: str) -> list[str]:
        """Detect prohibited or unverified product/Tally claims in draft text."""
        normalized = " ".join(text.lower().split())
        hits: list[str] = []
        for pattern in self._disallowed_patterns:
            if pattern in normalized:
                hits.append(pattern)

        # Also catch broader unsupported Tally integration phrasing
        if re.search(
            r"\b(?:integrat(?:e|es|ing|ion)|sync(?:s|ing)?|plug(?:s|ging)?\s+into|connect(?:s|ing)?)\b.{0,25}\btally\b",
            normalized,
        ) or re.search(
            r"\btally\b.{0,25}\b(?:integrat(?:e|es|ing|ion)|sync(?:s|ing)?|connector|plugin)\b",
            normalized,
        ):
            hits.append("tally_integration_claim")

        return list(dict.fromkeys(hits))
