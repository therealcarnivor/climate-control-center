"""Find future schedule periods without guessing at DST transitions."""

from datetime import datetime, time, timedelta, timezone, tzinfo
from hashlib import sha256
import json
from typing import Any, Mapping


_DAYS = (
    "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday",
)


class AmbiguousSchedulePeriod(ValueError):
    """A schedule period cannot safely be predicted across a clock change."""


def _time(value: Any, *, end: bool) -> time:
    if end and value in ("24:00", "24:00:00"):
        return time.max
    if isinstance(value, str):
        try:
            value = time.fromisoformat(value)
        except ValueError as err:
            raise ValueError(f"Invalid schedule time: {value}") from err
    if not isinstance(value, time) or value.tzinfo is not None:
        raise ValueError("Schedule times must be local times without a timezone")
    return value


def _periods(schedule: Mapping[str, Any]) -> list[list[tuple[time, time]]]:
    if set(schedule) != set(_DAYS):
        raise ValueError("Schedule must contain all seven weekdays")

    result: list[list[tuple[time, time]]] = []
    for day in _DAYS:
        blocks = schedule[day]
        if not isinstance(blocks, list):
            raise ValueError(f"{day} must contain a list of schedule periods")
        periods: list[tuple[time, time]] = []
        for block in blocks:
            if not isinstance(block, dict) or "from" not in block or "to" not in block:
                raise ValueError(f"{day} contains an invalid period")
            start = _time(block["from"], end=False)
            end = _time(block["to"], end=True)
            if start >= end:
                raise ValueError(f"{day} contains a period that does not end after it starts")
            periods.append((start, end))
        periods.sort()
        if any(periods[index - 1][1] > periods[index][0] for index in range(1, len(periods))):
            raise ValueError(f"{day} contains overlapping periods")
        result.append(periods)
    return result


def schedule_signature(schedule: Mapping[str, Any]) -> str:
    """Fingerprint period boundaries independently of custom block data."""
    periods = _periods(schedule)
    payload = [[(start.isoformat(), end.isoformat()) for start, end in day] for day in periods]
    return sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def is_observed_period_start(
    schedule: Mapping[str, Any], *, occurred_at: datetime, local_timezone: tzinfo
) -> bool:
    """Match a schedule-on event close to a configured local period boundary."""
    if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
        raise ValueError("occurred_at must be timezone-aware")
    local = occurred_at.astimezone(local_timezone)
    elapsed = timedelta(minutes=1)
    periods = _periods(schedule)
    for day in (local.date(), (local - elapsed).date()):
        for start, _ in periods[day.weekday()]:
            boundary = datetime.combine(day, start)
            wall_time = local.replace(tzinfo=None)
            if timedelta(0) <= wall_time - boundary < elapsed:
                return True
    return False


def next_period_start(
    schedule: Mapping[str, Any], *, after: datetime, local_timezone: tzinfo
) -> datetime | None:
    """Return the next period start in UTC, or None for an empty schedule.

    An ambiguous or nonexistent next start is reported rather than inferred.
    """
    if after.tzinfo is None or after.utcoffset() is None:
        raise ValueError("after must be timezone-aware")
    periods = _periods(schedule)

    local_after = after.astimezone(local_timezone)
    utc_after = after.astimezone(timezone.utc)
    candidates: list[tuple[datetime, bool]] = []
    for day_offset in range(8):
        date = local_after.date() + timedelta(days=day_offset)
        for start, _ in periods[date.weekday()]:
            wall_time = datetime.combine(date, start)
            possibilities = [
                wall_time.replace(tzinfo=local_timezone, fold=fold).astimezone(timezone.utc)
                for fold in (0, 1)
            ]
            valid = {
                instant for instant in possibilities
                if instant.astimezone(local_timezone).replace(tzinfo=None) == wall_time
            }
            uncertain = len(valid) != 1
            for instant in valid or set(possibilities):
                if instant > utc_after:
                    candidates.append((instant, uncertain))
    if not candidates:
        return None
    instant, uncertain = min(candidates, key=lambda candidate: candidate[0])
    if uncertain:
        raise AmbiguousSchedulePeriod(
            "The next schedule period occurs during a clock change and cannot be predicted safely"
        )
    return instant
