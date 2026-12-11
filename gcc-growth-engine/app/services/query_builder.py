"""Dynamic date-window and search query plan builder for India GCC discovery."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from app.config import parse_target_cities, resolve_timezone
from app.schemas import DateWindow, DiscoveryQueryPlan, RunConfig, SearchQuerySpec

EXCLUSION_RULES: tuple[str, ...] = (
    "manufacturing plants, factories, or industrial assembly lines",
    "logistics fleets, trucking, or transport depots",
    "generic job postings or routine hiring without a GCC launch or expansion trigger",
    "rumors, unconfirmed speculation, or analyst opinion pieces without a concrete announcement",
    "events occurring outside the configured inclusive date window",
)


def calculate_date_window(
    window_days: int,
    reference_date: date | None = None,
    timezone_name: str = "Asia/Kolkata",
) -> DateWindow:
    """Calculate the inclusive date window [start_date, end_date] in research timezone."""
    if window_days <= 0:
        raise ValueError("window_days must be positive")
    if reference_date is not None:
        end_date = reference_date
    else:
        end_date = datetime.now(resolve_timezone(timezone_name)).date()
    start_date = end_date - timedelta(days=window_days)
    return DateWindow(start_date=start_date, end_date=end_date, window_days=window_days)


def build_discovery_queries(
    run_config: RunConfig,
    reference_date: date | None = None,
    timezone_name: str = "Asia/Kolkata",
) -> DiscoveryQueryPlan:
    """Generate 8-10 targeted search queries from runtime configuration."""
    window = calculate_date_window(
        run_config.window_days,
        reference_date=reference_date,
        timezone_name=timezone_name,
    )
    cities = parse_target_cities(run_config.target_cities)
    date_span = f"{window.start_date.isoformat()} to {window.end_date.isoformat()}"
    month_year = window.end_date.strftime("%Y")

    queries: list[SearchQuerySpec] = [
        SearchQuerySpec(
            query=f'"global capability centre" OR "global capability center" India launched OR opened {month_year}',
            signal_category="new_gcc",
        ),
        SearchQuerySpec(
            query=f'GCC inauguration OR "new GCC" India press release {window.start_date.strftime("%b %Y")} {window.end_date.strftime("%b %Y")}',
            signal_category="inauguration",
        ),
        SearchQuerySpec(
            query=f'"global capability" India expansion OR "second centre" OR "new campus" {month_year}',
            signal_category="gcc_expansion",
        ),
        SearchQuerySpec(
            query=f'multinational opens "technology centre" OR "R&D centre" OR "innovation hub" India {month_year}',
            signal_category="tech_rd_centre",
        ),
        SearchQuerySpec(
            query=f'India GCC investment OR hiring announcement crore OR million {month_year}',
            signal_category="investment_hiring",
        ),
        SearchQuerySpec(
            query=f'site:economictimes.indiatimes.com OR site:livemint.com OR site:business-standard.com "global capability" India {month_year}',
            signal_category="business_publications",
        ),
        SearchQuerySpec(
            query=f'site:pib.gov.in OR "state government" "global capability" OR "GCC" India {month_year}',
            signal_category="official_gov_release",
        ),
    ]

    # Add 2-3 city-specific queries grouped cleanly across configured target_cities (total 8-10).
    city_groups = _group_cities(cities, max_groups=3)
    for group in city_groups:
        city_expr = " OR ".join(f'"{city}"' for city in group)
        queries.append(
            SearchQuerySpec(
                query=f'({city_expr}) ("global capability" OR "GCC" OR "R&D centre") launch OR expansion {month_year}',
                signal_category="city_specific",
                target_city=", ".join(group),
            )
        )

    # Guarantee 8-10 queries even for minimal city configurations.
    if len(queries) < 8:
        queries.append(
            SearchQuerySpec(
                query=f'"global in-house centre" OR "capability hub" India announced {date_span}',
                signal_category="gcc_alias_fallback",
                target_city=cities[0],
            )
        )

    return DiscoveryQueryPlan(
        date_window=window,
        target_cities=cities,
        queries=queries[:10],
        exclusions=list(EXCLUSION_RULES),
    )


def _group_cities(cities: list[str], *, max_groups: int = 3) -> list[list[str]]:
    """Distribute configured cities into up to max_groups balanced batches."""
    if not cities:
        return []
    group_count = min(max_groups, len(cities))
    groups: list[list[str]] = [[] for _ in range(group_count)]
    for idx, city in enumerate(cities):
        groups[idx % group_count].append(city)
    return [g for g in groups if g]
