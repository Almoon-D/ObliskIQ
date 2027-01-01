"""The source jobs: each built source at its configured moments of a venue's session, named
``<source>.<n>`` so two runs a day are two jobs, and the venues their calendars must cover.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from obliskiq.calendars.service import Calendars
from obliskiq.config import ObliskConfig
from obliskiq.orchestration.assemble import calendar_extras, source_plan
from obliskiq.orchestration.schedule import (
    ANALYST,
    COMPUTE,
    SOURCE,
    AnalysisPlan,
    jobs_on,
    next_job,
)

WEDNESDAY = date(2026, 10, 21)


def test_the_plan_names_each_moment_of_each_built_source(shipped_settings: ObliskConfig) -> None:
    plan = source_plan(shipped_settings)
    names = {m.name: m for m in plan.moments}
    assert {"polymarket.1", "polymarket.2", "rss.5", "cftc.1"} <= set(names)
    assert names["polymarket.1"].venue == "XETR"
    assert names["polymarket.2"].venue == "XNYS"
    assert not any(m.source == "nasdaq_trader" for m in plan.moments)  # the heartbeat's
    assert not any(m.source == "eurostat" for m in plan.moments)  # declared, not built
    assert {"XETR", "XNYS", "XTKS"} <= set(plan.venues)


def test_source_jobs_follow_their_venue_s_session(
    shipped_settings: ObliskConfig, calendars: Calendars
) -> None:
    plan = source_plan(shipped_settings)
    jobs = [
        j
        for j in jobs_on(calendars, shipped_settings.runtime, WEDNESDAY, sources=plan)
        if j.kind == SOURCE
    ]
    by_name = {j.name: j for j in jobs}
    kalshi = by_name["kalshi.2"]
    assert kalshi.at == datetime(2026, 10, 21, 20, 15, tzinfo=UTC)  # 16:00 EDT close + 15 min
    assert kalshi.command == "source:kalshi.2"
    assert plan.source_of(kalshi) == "kalshi"
    saturday = jobs_on(calendars, shipped_settings.runtime, date(2026, 10, 24), sources=plan)
    assert [j for j in saturday if j.kind == SOURCE] == []
    upcoming = next_job(
        calendars,
        shipped_settings.runtime,
        datetime(2026, 10, 21, 20, 14, tzinfo=UTC),
        sources=plan,
    )
    assert upcoming is not None
    assert upcoming.at == datetime(2026, 10, 21, 20, 15, tzinfo=UTC)


def test_the_service_s_calendars_cover_the_sources_and_the_halt_feed(
    shipped_settings: ObliskConfig,
) -> None:
    extras = set(calendar_extras(shipped_settings))
    assert {"XTKS", "XETR", "XNYS", "XNAS"} <= extras


#: The areas of ``config/sources.yaml`` the analyst's fact sheet and the views under it read.
ON_THE_SHEET = {"macro", "positioning", "insiders", "filings", "stocks", "events", "news"}


@pytest.mark.parametrize(
    "day", [date(2026, 7, 8), date(2026, 10, 28), date(2026, 12, 9), date(2027, 3, 17)]
)
def test_the_analyst_reads_the_night_s_data_before_europe_s_cycle(
    shipped_settings: ObliskConfig, day: date
) -> None:
    """DECISIONS D243: it ran before the night's prices, accounts and filings were read. In
    summer, in winter and in the weeks when only one side of the Atlantic has changed the clock."""
    calendars = Calendars.from_settings(shipped_settings, reference=day)
    plan = source_plan(shipped_settings)
    jobs = jobs_on(
        calendars,
        shipped_settings.runtime,
        day,
        sources=plan,
        analysis=AnalysisPlan(compute=True, analyst=True),
    )
    at = {job.kind: job.at for job in jobs if job.kind in (COMPUTE, ANALYST)}
    providers = shipped_settings.sources.providers
    night = {
        plan.source_of(job): job.at
        for job in jobs
        if job.kind == SOURCE and providers[plan.source_of(job)].area in ON_THE_SHEET
    }
    assert {"stock_bars", "stock_fundamentals", "sec_filings", "sec_edgar", "fred"} <= set(night)
    assert max(night.values()) < at[COMPUTE] < at[ANALYST]
    following = jobs_on(calendars, shipped_settings.runtime, day + timedelta(days=1))
    (europe,) = [job for job in following if job.command == "cycle:europe"]
    assert at[ANALYST] < europe.at - timedelta(hours=3)


def test_the_compute_step_and_the_analyst_run_after_new_york_s_close(
    shipped_settings: ObliskConfig, calendars: Calendars
) -> None:
    runtime = shipped_settings.runtime
    plan = AnalysisPlan(compute=True, analyst=True)
    jobs = {
        j.kind: j
        for j in jobs_on(calendars, runtime, WEDNESDAY, analysis=plan)
        if j.kind in (COMPUTE, ANALYST)
    }
    # 16:00 EDT, then 6 h 15 min and 6 h 30 min.
    assert jobs[COMPUTE].at == datetime(2026, 10, 22, 2, 15, tzinfo=UTC)
    assert jobs[ANALYST].at == datetime(2026, 10, 22, 2, 30, tzinfo=UTC)
    assert (jobs[COMPUTE].command, jobs[ANALYST].command) == ("compute", "analyst")
    only = jobs_on(
        calendars, runtime, WEDNESDAY, analysis=AnalysisPlan(compute=False, analyst=True)
    )
    assert [j.kind for j in only if j.kind in (COMPUTE, ANALYST)] == [ANALYST]
    without = jobs_on(calendars, runtime, WEDNESDAY)
    assert not [j for j in without if j.kind in (COMPUTE, ANALYST)]
    upcoming = next_job(
        calendars, runtime, datetime(2026, 10, 22, 2, 20, tzinfo=UTC), analysis=plan
    )
    assert upcoming is not None
    assert upcoming.kind == ANALYST
