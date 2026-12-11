"""Tests for dynamic date windows, city aliases, and query builder."""

from __future__ import annotations

from datetime import date

import pytest

from app.schemas import RunConfig
from app.services.query_builder import build_discovery_queries, calculate_date_window


def test_dynamic_date_window_inclusive_boundaries() -> None:
    ref = date(2026, 12, 11)
    win = calculate_date_window(60, reference_date=ref)
    assert win.end_date == date(2026, 12, 11)
    assert win.start_date == date(2026, 10, 12)
    assert win.window_days == 60

    with pytest.raises(ValueError):
        calculate_date_window(0, reference_date=ref)


def test_query_builder_generates_8_to_10_queries_with_city_aliases() -> None:
    cfg = RunConfig(
        window_days=45,
        target_cities=["Bangalore", "Gurgaon", "Pune", "Hyderabad"],
    )
    plan = build_discovery_queries(cfg, reference_date=date(2026, 12, 11))
    assert plan.target_cities == ["Bengaluru", "Gurugram", "Pune", "Hyderabad"]
    assert 8 <= len(plan.queries) <= 10
    joined = " ".join(q.query for q in plan.queries)
    assert "Bengaluru" in joined
    assert "Gurugram" in joined
    assert any("manufacturing" in ex for ex in plan.exclusions)
    assert any("logistics" in ex for ex in plan.exclusions)


def test_query_builder_handles_single_city_config() -> None:
    cfg = RunConfig(window_days=60, target_cities=["Bombay"])
    plan = build_discovery_queries(cfg, reference_date=date(2026, 12, 11))
    assert plan.target_cities == ["Mumbai"]
    assert 8 <= len(plan.queries) <= 10
