"""Unix cron scheduling helpers for periodic worker execution."""

from __future__ import annotations

import logging
import os
import re
import time as time_module
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_OFFSET_PATTERN = re.compile(r"^([+-])(\d{2}):?(\d{2})$")

_CRON_MACROS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_DOW_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

_MAX_DAYS_IN_MONTH: dict[int, int] = {
    1: 31,
    2: 29,
    3: 31,
    4: 30,
    5: 31,
    6: 30,
    7: 31,
    8: 31,
    9: 30,
    10: 31,
    11: 30,
    12: 31,
}


@dataclass(frozen=True)
class CronSchedule:
    """Parsed 5-field standard Unix cron expression."""

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_restricted: bool
    dow_restricted: bool

    def matches_date(self, target_date: date) -> bool:
        """Return True if `target_date` matches month and Vixie DOM/DOW rules."""
        if target_date.month not in self.months:
            return False

        dom_match = target_date.day in self.days_of_month
        cron_dow = (target_date.weekday() + 1) % 7
        dow_match = cron_dow in self.days_of_week

        if self.dom_restricted and self.dow_restricted:
            return dom_match or dow_match
        if self.dom_restricted:
            return dom_match
        if self.dow_restricted:
            return dow_match
        return True


def _parse_cron_atom(
    atom: str,
    min_val: int,
    max_val: int,
    names: dict[str, int] | None = None,
) -> int:
    """Parse a single integer or named cron atom."""
    lowered = atom.strip().lower()
    if names is not None and lowered in names:
        value = names[lowered]
    else:
        if not lowered.isdigit():
            raise ValueError(f"Invalid cron value {atom!r}")
        value = int(lowered)

    if value < min_val or value > max_val:
        raise ValueError(f"Cron value {atom!r} out of range [{min_val}, {max_val}]")
    return value


def _parse_cron_field(
    token: str,
    min_val: int,
    max_val: int,
    *,
    names: dict[str, int] | None = None,
    map_7_to_0: bool = False,
) -> frozenset[int]:
    """Parse one comma/range/step cron field into a frozen set of integers."""
    if not token:
        raise ValueError("Empty cron field")

    values: set[int] = set()
    for part in token.split(","):
        if not part:
            raise ValueError(f"Empty list item in cron field {token!r}")

        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[1]:
                raise ValueError(f"Invalid step syntax in cron field {part!r}")
            base_part, step_part = pieces
            if not step_part.isdigit():
                raise ValueError(f"Invalid step value {step_part!r} in cron field {part!r}")
            step = int(step_part)
            if step <= 0:
                raise ValueError(f"Cron step must be positive, got {step} in {part!r}")
        else:
            base_part = part
            step = 1

        if base_part == "*":
            start, end = min_val, max_val
        elif "-" in base_part:
            bounds = base_part.split("-")
            if len(bounds) != 2 or not bounds[0] or not bounds[1]:
                raise ValueError(f"Invalid range syntax in cron field {part!r}")
            start = _parse_cron_atom(bounds[0], min_val, max_val, names)
            if map_7_to_0 and bounds[1].strip().lower() == "sun" and start > 0:
                end = 7
            else:
                end = _parse_cron_atom(bounds[1], min_val, max_val, names)
            if start > end:
                raise ValueError(f"Descending range in cron field {part!r}")
        else:
            single = _parse_cron_atom(base_part, min_val, max_val, names)
            if "/" in part:
                start, end = single, max_val
            else:
                start, end = single, single

        for val in range(start, end + 1, step):
            values.add(0 if (map_7_to_0 and val == 7) else val)

    if not values:
        raise ValueError(f"Cron field {token!r} matched no values")
    return frozenset(values)


def parse_cron_expression(expression: str) -> CronSchedule:
    """Parse and validate a standard 5-field Unix cron expression or @macro."""
    if not isinstance(expression, str):
        raise ValueError(f"Cron expression must be a string, got {type(expression).__name__}")

    stripped = expression.strip()
    if not stripped:
        raise ValueError("Cron expression must not be empty")

    expanded = stripped
    if stripped.startswith("@"):
        macro_key = stripped.lower()
        if macro_key not in _CRON_MACROS:
            raise ValueError(f"Unknown cron macro {stripped!r}")
        expanded = _CRON_MACROS[macro_key]

    fields = expanded.split()
    if len(fields) != 5:
        raise ValueError(
            f"Invalid cron expression {expression!r}; expected 5 fields "
            "(minute hour day-of-month month day-of-week)"
        )

    min_tok, hour_tok, dom_tok, month_tok, dow_tok = fields
    minutes = _parse_cron_field(min_tok, 0, 59)
    hours = _parse_cron_field(hour_tok, 0, 23)
    days_of_month = _parse_cron_field(dom_tok, 1, 31)
    months = _parse_cron_field(month_tok, 1, 12, names=_MONTH_NAMES)
    days_of_week = _parse_cron_field(dow_tok, 0, 7, names=_DOW_NAMES, map_7_to_0=True)

    dom_restricted = dom_tok != "*"
    dow_restricted = dow_tok != "*"

    if dom_restricted and not dow_restricted:
        has_valid_calendar_day = any(
            day <= _MAX_DAYS_IN_MONTH[month] for month in months for day in days_of_month
        )
        if not has_valid_calendar_day:
            raise ValueError(
                f"Impossible calendar date in cron expression {expression!r}: "
                f"days {sorted(days_of_month)} never occur in months {sorted(months)}"
            )

    return CronSchedule(
        expression=stripped,
        minutes=minutes,
        hours=hours,
        days_of_month=days_of_month,
        months=months,
        days_of_week=days_of_week,
        dom_restricted=dom_restricted,
        dow_restricted=dow_restricted,
    )


def resolve_timezone(tz_name: str | None = None) -> tzinfo:
    """Resolve explicit SYNC_TIMEZONE, TZ environment variable, or local system timezone."""
    candidate = (tz_name or "").strip() or os.environ.get("TZ", "").strip()
    if not candidate:
        return datetime.now().astimezone().tzinfo or UTC

    if candidate.upper() in {"UTC", "Z"}:
        return UTC

    offset_match = _OFFSET_PATTERN.fullmatch(candidate)
    if offset_match is not None:
        sign = 1 if offset_match.group(1) == "+" else -1
        hours = int(offset_match.group(2))
        minutes = int(offset_match.group(3))
        if hours >= 24 or minutes >= 60:
            raise ValueError(f"Invalid UTC offset timezone: {candidate!r}")
        return timezone(sign * timedelta(hours=hours, minutes=minutes))

    return ZoneInfo(candidate)


def _advance_to_matching_month(current_date: date, months: frozenset[int]) -> date:
    """Advance `current_date` to the first day of the next matching month if needed."""
    if current_date.month in months:
        return current_date
    for month in sorted(months):
        if month > current_date.month:
            return date(current_date.year, month, 1)
    return date(current_date.year + 1, min(months), 1)


def next_cron_run(
    schedule: CronSchedule | str,
    after_utc: datetime,
    tz: tzinfo,
) -> datetime:
    """Return the earliest UTC timestamp matching `schedule` strictly after `after_utc`."""
    parsed = parse_cron_expression(schedule) if isinstance(schedule, str) else schedule
    cursor_utc = after_utc.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    local_start = cursor_utc.astimezone(tz)

    sorted_hours = sorted(parsed.hours)
    sorted_minutes = sorted(parsed.minutes)
    allow_fold_1 = len(parsed.hours) == 24

    current_date = local_start.date()
    max_year = current_date.year + 8

    while current_date.year <= max_year:
        current_date = _advance_to_matching_month(current_date, parsed.months)
        if current_date.year > max_year:
            break

        if not parsed.matches_date(current_date):
            current_date += timedelta(days=1)
            continue

        min_hour = local_start.hour if current_date == local_start.date() else 0
        for hour in sorted_hours:
            if hour < min_hour:
                continue

            probe_fold0 = datetime(
                current_date.year,
                current_date.month,
                current_date.day,
                hour,
                0,
                0,
                tzinfo=tz,
                fold=0,
            )
            probe_fold1 = datetime(
                current_date.year,
                current_date.month,
                current_date.day,
                hour,
                0,
                0,
                tzinfo=tz,
                fold=1,
            )
            has_distinct_fold1 = allow_fold_1 and probe_fold1.utcoffset() != probe_fold0.utcoffset()
            folds = (0, 1) if has_distinct_fold1 else (0,)

            for fold in folds:
                for minute in sorted_minutes:
                    local_candidate = datetime(
                        current_date.year,
                        current_date.month,
                        current_date.day,
                        hour,
                        minute,
                        0,
                        tzinfo=tz,
                        fold=fold,
                    )
                    utc_candidate = local_candidate.astimezone(UTC)
                    if utc_candidate < cursor_utc:
                        continue

                    # Skip non-existent DST spring-forward gap times whose round-trip shifts.
                    round_trip = utc_candidate.astimezone(tz)
                    if (
                        round_trip.year == current_date.year
                        and round_trip.month == current_date.month
                        and round_trip.day == current_date.day
                        and round_trip.hour == hour
                        and round_trip.minute == minute
                    ):
                        return utc_candidate

        current_date += timedelta(days=1)

    raise ValueError(
        f"No matching run found within 8 years for cron schedule {parsed.expression!r}"
    )


def _run_safely(worker_name: str, sync_fn: Callable[[], object]) -> None:
    """Execute one sync iteration, logging exceptions so the worker loop survives."""
    try:
        sync_fn()
    except Exception:
        logger.exception("Error during %s sync iteration", worker_name)


def run_periodic_sync(
    *,
    worker_name: str,
    cron_expression: str | CronSchedule,
    sync_fn: Callable[[], object],
    timezone_name: str | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] = time_module.sleep,
    max_iterations: int | None = None,
) -> None:
    """Run `sync_fn` strictly according to a Unix cron schedule."""
    if max_iterations is not None and max_iterations <= 0:
        return

    schedule = (
        parse_cron_expression(cron_expression)
        if isinstance(cron_expression, str)
        else cron_expression
    )
    tz = resolve_timezone(timezone_name)
    clock = now_fn or (lambda: datetime.now(UTC))

    logger.info(
        "Starting %s worker loop (cron=%r, tz=%s)",
        worker_name,
        schedule.expression,
        tz,
    )

    iterations = 0
    while True:
        now_utc = clock().astimezone(UTC)
        next_run_utc = next_cron_run(schedule, now_utc, tz)
        delay = (next_run_utc - now_utc).total_seconds()
        logger.info(
            "Next %s sync scheduled for %s (in %.1fs)",
            worker_name,
            next_run_utc.astimezone(tz).isoformat(),
            max(delay, 0.0),
        )
        if delay > 0:
            sleep_fn(delay)

        _run_safely(worker_name, sync_fn)
        iterations += 1
        if max_iterations is not None and iterations >= max_iterations:
            return
