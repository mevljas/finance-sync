"""Unit tests for Settings cron scheduling fields and shared.scheduler."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfoNotFoundError

import pytest
from config.settings import Settings
from pydantic import ValidationError
from shared.scheduler import (
    CronSchedule,
    next_cron_run,
    parse_cron_expression,
    resolve_timezone,
    run_periodic_sync,
)


class FakeCETDST(tzinfo):
    """OS-independent EU CET/CEST tzinfo for deterministic DST tests on Windows and Linux."""

    _SPRING_UTC = datetime(2026, 3, 29, 1, 0, 0, tzinfo=UTC)
    _FALL_UTC = datetime(2026, 10, 25, 1, 0, 0, tzinfo=UTC)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=1)
        naive = dt.replace(tzinfo=None)
        if dt.tzinfo is UTC:
            if self._SPRING_UTC.replace(tzinfo=None) <= naive < self._FALL_UTC.replace(tzinfo=None):
                return timedelta(hours=2)
            return timedelta(hours=1)
        spring_local = datetime(2026, 3, 29, 2, 0, 0)
        fall_start = datetime(2026, 10, 25, 2, 0, 0)
        fall_end = datetime(2026, 10, 25, 3, 0, 0)
        if spring_local <= naive < fall_start:
            return timedelta(hours=2)
        if fall_start <= naive < fall_end:
            return timedelta(hours=2 if dt.fold == 0 else 1)
        return timedelta(hours=1)

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt: datetime | None) -> str:
        return "CEST" if self.dst(dt) != timedelta(0) else "CET"

    def fromutc(self, dt: datetime) -> datetime:
        naive_utc = dt.replace(tzinfo=None)
        if self._SPRING_UTC.replace(tzinfo=None) <= naive_utc < self._FALL_UTC.replace(tzinfo=None):
            return (dt + timedelta(hours=2)).replace(tzinfo=self, fold=0)
        local = (dt + timedelta(hours=1)).replace(tzinfo=self)
        if (
            datetime(2026, 10, 25, 2, 0, 0)
            <= local.replace(tzinfo=None)
            < datetime(2026, 10, 25, 3, 0, 0)
        ):
            return local.replace(fold=1)
        return local.replace(fold=0)


class FakeClock:
    """Deterministic controllable clock and sleep recorder for scheduler tests."""

    def __init__(self, initial_utc: datetime) -> None:
        self.now_utc = initial_utc.astimezone(UTC)
        self.sleeps: list[float] = []
        self.run_timestamps_utc: list[datetime] = []

    def now(self) -> datetime:
        """Return current simulated UTC datetime."""
        return self.now_utc

    def sleep(self, seconds: float) -> None:
        """Advance simulated clock without real wall-clock delay."""
        self.sleeps.append(seconds)
        self.now_utc += timedelta(seconds=seconds)


def test_settings_cron_schedules_and_timezone_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Settings parses per-service cron expressions and SYNC_TIMEZONE."""
    monkeypatch.delenv("IBKR_CRON_SCHEDULE", raising=False)
    monkeypatch.delenv("TR_CRON_SCHEDULE", raising=False)
    monkeypatch.delenv("SYNC_TIMEZONE", raising=False)

    default_settings = Settings()
    assert default_settings.ibkr_cron_schedule == "0 */6 * * *"
    assert default_settings.tr_cron_schedule == "*/15 * * * *"
    assert default_settings.sync_timezone is None
    assert not hasattr(default_settings, "sync_start_time")
    assert not hasattr(default_settings, "ibkr_poll_interval_seconds")
    assert not hasattr(default_settings, "tr_poll_interval_seconds")

    monkeypatch.setenv("IBKR_CRON_SCHEDULE", "  0 8 20 * *  ")
    monkeypatch.setenv("TR_CRON_SCHEDULE", " @hourly ")
    monkeypatch.setenv("SYNC_TIMEZONE", "+01:00")
    custom_settings = Settings()
    assert custom_settings.ibkr_cron_schedule == "0 8 20 * *"
    assert custom_settings.tr_cron_schedule == "@hourly"
    assert custom_settings.sync_timezone == "+01:00"

    monkeypatch.setenv("SYNC_TIMEZONE", "   ")
    blank_tz_settings = Settings()
    assert blank_tz_settings.sync_timezone is None

    monkeypatch.setenv("IBKR_CRON_SCHEDULE", "   ")
    with pytest.raises(ValidationError):
        Settings()

    monkeypatch.setenv("IBKR_CRON_SCHEDULE", "* * *")
    with pytest.raises(ValidationError):
        Settings()

    monkeypatch.delenv("IBKR_CRON_SCHEDULE", raising=False)
    monkeypatch.setenv("TR_CRON_SCHEDULE", "0 0 31 2 *")
    with pytest.raises(ValidationError):
        Settings()

    monkeypatch.delenv("TR_CRON_SCHEDULE", raising=False)
    monkeypatch.setenv("SYNC_TIMEZONE", "Invalid/Nowhere_Zone")
    with pytest.raises(ValidationError):
        Settings()


def test_parse_cron_expression_fields_and_macros() -> None:
    """Verify standard 5-field Unix cron syntax, names, ranges, steps, and macros."""
    schedule = parse_cron_expression("5,10-14/2 8-10 20 jan,mar-may mon-fri")
    assert isinstance(schedule, CronSchedule)
    assert schedule.minutes == frozenset({5, 10, 12, 14})
    assert schedule.hours == frozenset({8, 9, 10})
    assert schedule.days_of_month == frozenset({20})
    assert schedule.months == frozenset({1, 3, 4, 5})
    assert schedule.days_of_week == frozenset({1, 2, 3, 4, 5})
    assert schedule.dom_restricted is True
    assert schedule.dow_restricted is True

    sunday_both = parse_cron_expression("0 9 * * 0,7,sun")
    assert sunday_both.days_of_week == frozenset({0})

    stepped_from_offset = parse_cron_expression("10/15 * * * *")
    assert stepped_from_offset.minutes == frozenset({10, 25, 40, 55})

    assert parse_cron_expression("@hourly").hours == frozenset(range(24))
    assert parse_cron_expression("@hourly").minutes == frozenset({0})
    assert parse_cron_expression("@daily").minutes == frozenset({0})
    assert parse_cron_expression("@daily").hours == frozenset({0})
    midnight = parse_cron_expression("@midnight")
    daily = parse_cron_expression("@daily")
    assert (
        midnight.minutes,
        midnight.hours,
        midnight.days_of_month,
        midnight.months,
        midnight.days_of_week,
    ) == (
        daily.minutes,
        daily.hours,
        daily.days_of_month,
        daily.months,
        daily.days_of_week,
    )
    assert parse_cron_expression("@weekly").days_of_week == frozenset({0})
    assert parse_cron_expression("@monthly").days_of_month == frozenset({1})
    yearly = parse_cron_expression("@yearly")
    annually = parse_cron_expression("@annually")
    assert yearly.months == annually.months == frozenset({1})
    assert yearly.days_of_month == annually.days_of_month == frozenset({1})


@pytest.mark.parametrize(
    ("bad_expr", "error_pattern"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("* * *", "5 fields"),
        ("* * * * * *", "5 fields"),
        ("60 * * * *", "out of range"),
        ("* 24 * * *", "out of range"),
        ("* * 0 * *", "out of range"),
        ("* * 32 * *", "out of range"),
        ("* * * 0 *", "out of range"),
        ("* * * 13 *", "out of range"),
        ("* * * * 8", "out of range"),
        ("*/0 * * * *", "positive"),
        ("10-5 * * * *", "Descending"),
        ("0 0 31 2 *", "Impossible calendar date"),
        ("0 0 31 4,6,9,11 *", "Impossible calendar date"),
        ("@unknown", "macro"),
        ("foo * * * *", "Invalid cron value"),
    ],
)
def test_parse_cron_expression_rejects_invalid_inputs(
    bad_expr: str,
    error_pattern: str,
) -> None:
    """Verify invalid or impossible cron expressions raise ValueError."""
    with pytest.raises(ValueError, match=error_pattern):
        parse_cron_expression(bad_expr)


def test_cron_vixie_dom_dow_or_semantics() -> None:
    """Verify Vixie cron OR behavior when both day-of-month and day-of-week are set."""
    # 20th of month OR Mondays in 2026-11:
    # 2026-11-16 is Monday (dow), 2026-11-20 is Friday (dom), 2026-11-17 is Tue (neither)
    schedule = parse_cron_expression("0 8 20 * 1")
    assert schedule.matches_date(date(2026, 11, 16)) is True
    assert schedule.matches_date(date(2026, 11, 20)) is True
    assert schedule.matches_date(date(2026, 11, 17)) is False

    # Only dom restricted -> AND semantics (only 20th)
    dom_only = parse_cron_expression("0 8 20 * *")
    assert dom_only.matches_date(date(2026, 11, 16)) is False
    assert dom_only.matches_date(date(2026, 11, 20)) is True


def test_resolve_timezone_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify resolve_timezone handles UTC, fixed offsets, and invalid IANA names."""
    assert resolve_timezone("UTC") is UTC
    assert resolve_timezone("z") is UTC
    assert resolve_timezone("+02:00") == timezone(timedelta(hours=2))
    assert resolve_timezone("-05:30") == timezone(timedelta(hours=-5, minutes=-30))

    monkeypatch.setenv("TZ", "UTC")
    assert resolve_timezone(None) is UTC

    with pytest.raises(ZoneInfoNotFoundError):
        resolve_timezone("Invalid/Nowhere_Zone")


def test_next_cron_run_minute_boundary_and_monthly_date() -> None:
    """Verify next_cron_run advances strictly to next matching minute and supports 20th."""
    # At 08:00:00 sharp, next run for 0 */6 * * * must be 12:00:00 (not 08:00:00 again)
    assert next_cron_run(
        "0 */6 * * *",
        after_utc=datetime(2026, 11, 18, 6, 0, 0, tzinfo=UTC),
        tz=UTC,
    ) == datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)

    # Monthly on the 20th at 08:00 in +01:00
    tz = resolve_timezone("+01:00")
    # 2026-11-20 07:30+01:00 == 06:30 UTC -> today's 08:00+01:00 (07:00 UTC)
    assert next_cron_run(
        "0 8 20 * *",
        after_utc=datetime(2026, 11, 20, 6, 30, 0, tzinfo=UTC),
        tz=tz,
    ) == datetime(2026, 11, 20, 7, 0, 0, tzinfo=UTC)

    # After 08:00+01:00 on Nov 20 -> Dec 20 08:00+01:00 (07:00 UTC)
    assert next_cron_run(
        "0 8 20 * *",
        after_utc=datetime(2026, 11, 20, 7, 0, 5, tzinfo=UTC),
        tz=tz,
    ) == datetime(2026, 12, 20, 7, 0, 0, tzinfo=UTC)


def test_next_cron_run_leap_year_and_dst_transitions() -> None:
    """Verify leap-day scheduling and DST spring-forward / fall-back handling."""
    # Feb 29 jump across non-leap years (2026 -> 2028)
    assert next_cron_run(
        "0 9 29 2 *",
        after_utc=datetime(2026, 3, 1, 0, 0, 0, tzinfo=UTC),
        tz=UTC,
    ) == datetime(2028, 2, 29, 9, 0, 0, tzinfo=UTC)

    tz = FakeCETDST()

    # Spring forward: 2026-03-29 jumps from 01:59+01:00 to 03:00+02:00 (02:30 does not exist)
    assert next_cron_run(
        "30 2 * * *",
        after_utc=datetime(2026, 3, 29, 0, 30, 0, tzinfo=UTC),  # 01:30+01:00
        tz=tz,
    ) == datetime(2026, 3, 30, 0, 30, 0, tzinfo=UTC)  # 2026-03-30 02:30+02:00

    # Fall back: 2026-10-25 repeats 02:00..02:59 (+02:00 -> +01:00)
    # Fixed-hour daily job at 02:00 fires once (at fold=0, 00:00 UTC) and skips fold=1
    assert next_cron_run(
        "0 2 * * *",
        after_utc=datetime(2026, 10, 25, 0, 0, 5, tzinfo=UTC),  # 02:00:05+02:00 (fold=0 passed)
        tz=tz,
    ) == datetime(2026, 10, 26, 1, 0, 0, tzinfo=UTC)  # next day 02:00+01:00

    # Every-15-minute job keeps running in chronological UTC order across both folds
    assert next_cron_run(
        "*/15 * * * *",
        after_utc=datetime(2026, 10, 25, 0, 10, 0, tzinfo=UTC),  # 02:10+02:00 (fold=0)
        tz=tz,
    ) == datetime(2026, 10, 25, 0, 15, 0, tzinfo=UTC)  # 02:15+02:00 (fold=0)
    assert next_cron_run(
        "*/15 * * * *",
        after_utc=datetime(2026, 10, 25, 0, 45, 0, tzinfo=UTC),  # 02:45+02:00 (fold=0)
        tz=tz,
    ) == datetime(2026, 10, 25, 1, 0, 0, tzinfo=UTC)  # 02:00+01:00 (fold=1)


def test_scheduler_waits_for_next_cron_tick_on_startup() -> None:
    """Verify pure Unix cron waits until the next matching cron tick on startup."""
    # Startup at 07:12 UTC with 0 */6 * * * -> runs at 12:00, 18:00, 00:00
    clock = FakeClock(datetime(2026, 11, 18, 7, 12, 0, tzinfo=UTC))

    def sync() -> None:
        clock.run_timestamps_utc.append(clock.now_utc)
        clock.now_utc += timedelta(seconds=30)

    run_periodic_sync(
        worker_name="ibkr",
        cron_expression="0 */6 * * *",
        sync_fn=sync,
        timezone_name="UTC",
        now_fn=clock.now,
        sleep_fn=clock.sleep,
        max_iterations=3,
    )

    assert clock.run_timestamps_utc == [
        datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 18, 18, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 19, 0, 0, 0, tzinfo=UTC),
    ]
    assert clock.sleeps == [
        17280.0,  # 07:12:00 -> 12:00:00 (4h 48m)
        21570.0,  # 12:00:30 -> 18:00:00
        21570.0,  # 18:00:30 -> 00:00:00
    ]


def test_scheduler_skips_missed_slots_on_overrun_and_continues_on_error() -> None:
    """Verify missed cron ticks during long runs are skipped and exceptions do not crash loop."""
    clock = FakeClock(datetime(2026, 11, 18, 7, 50, 0, tzinfo=UTC))
    attempts = 0

    def flaky_slow_sync() -> None:
        nonlocal attempts
        attempts += 1
        clock.run_timestamps_utc.append(clock.now_utc)
        if attempts == 1:
            # Takes 20 minutes (past 08:15) and raises; next tick must jump to 08:30
            clock.now_utc += timedelta(minutes=20)
            raise RuntimeError("transient error")

    run_periodic_sync(
        worker_name="tr",
        cron_expression="*/15 * * * *",
        sync_fn=flaky_slow_sync,
        timezone_name="UTC",
        now_fn=clock.now,
        sleep_fn=clock.sleep,
        max_iterations=2,
    )

    assert attempts == 2
    assert clock.run_timestamps_utc == [
        datetime(2026, 11, 18, 8, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 18, 8, 30, 0, tzinfo=UTC),
    ]
    assert clock.sleeps == [600.0, 600.0]
