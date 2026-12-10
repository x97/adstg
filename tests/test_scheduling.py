from __future__ import annotations

import random
from datetime import UTC, date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.domain.enums import FrequencyType
from app.services.scheduling import (
    build_period_dates,
    period_bounds,
    period_key,
    quota_for_period,
)

TZ = ZoneInfo("Asia/Shanghai")


def test_period_bounds_weekly() -> None:
    now = datetime(2026, 11, 22, 12, 0, tzinfo=TZ)  # Sunday
    start, end = period_bounds(now, TZ, FrequencyType.WEEKLY)
    assert start.date() == date(2026, 11, 16)
    assert end.date() == date(2026, 11, 23)
    assert period_key(start, FrequencyType.WEEKLY) == "2026-W47"


def test_period_bounds_monthly() -> None:
    now = datetime(2026, 11, 22, 12, 0, tzinfo=TZ)
    start, end = period_bounds(now, TZ, FrequencyType.MONTHLY)
    assert start.date() == date(2026, 11, 1)
    assert end.date() == date(2026, 12, 1)
    assert period_key(start, FrequencyType.MONTHLY) == "2026-11"


def test_strict_weekly_dates_are_inside_period_and_sorted() -> None:
    rng = random.Random(1)
    dates = build_period_dates(
        date(2026, 11, 16),
        7,
        3,
        1,
        strict=True,
        rng=rng,
    )
    assert len(dates) == 3
    assert dates == sorted(dates)
    assert all(date(2026, 11, 16) <= day < date(2026, 11, 23) for day in dates)


def test_jittered_weekly_dates_stay_in_period_and_are_unique() -> None:
    rng = random.Random(42)
    dates = build_period_dates(
        date(2026, 11, 16),
        7,
        3,
        3,
        strict=False,
        rng=rng,
    )
    assert len(dates) == 3
    assert len(set(dates)) == 3
    assert dates == sorted(dates)
    assert all(date(2026, 11, 16) <= day < date(2026, 11, 23) for day in dates)


def test_quota_is_prorated_for_mid_period_activation() -> None:
    campaign = SimpleNamespace(frequency_value=3)
    period_start = datetime(2026, 11, 16, 0, 0, tzinfo=TZ)
    period_end = datetime(2026, 11, 23, 0, 0, tzinfo=TZ)
    anchor = datetime(2026, 11, 19, 10, 0, tzinfo=TZ)  # Thursday
    state = SimpleNamespace(anchor_at=anchor.astimezone(UTC))
    quota = quota_for_period(campaign, state, period_start, period_end)
    assert 1 <= quota < 3
