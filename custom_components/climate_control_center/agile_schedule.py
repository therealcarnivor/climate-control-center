"""Pure Agile price scheduling: windows, rates and date-specific intervals."""

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from math import isfinite
from typing import Any, Iterable, Mapping


DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WEEK = 7 * 1440
Interval = tuple[datetime, datetime]


def _minutes(value: Any, *, end: bool) -> int:
    if not isinstance(value, str):
        raise ValueError("Window times must use HH:MM")
    if end and value == "24:00":
        return 1440
    parts = value.split(":")
    if len(parts) != 2 or not all(len(part) == 2 and part.isdigit() for part in parts):
        raise ValueError("Window times must use HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValueError(f"Invalid window time: {value}")
    return hour * 60 + minute


def validate_windows(value: Any, field: str) -> list[dict[str, Any]]:
    """Normalize weekly windows; an end before the start runs overnight."""
    if not isinstance(value, list) or len(value) > 50:
        raise ValueError(f"{field} must be a list of at most 50 windows")
    result = []
    for index, window in enumerate(value):
        label = f"{field}[{index}]"
        if not isinstance(window, dict) or set(window) != {"days", "from", "to"}:
            raise ValueError(f"{label} must contain days, from and to")
        days = window["days"]
        if not isinstance(days, list) or not days or any(day not in DAYS for day in days):
            raise ValueError(f"{label}.days must select at least one weekday")
        start = _minutes(window["from"], end=False)
        end = _minutes(window["to"], end=True)
        if start == end:
            raise ValueError(f"{label} must not start and end at the same time")
        result.append({"days": [day for day in DAYS if day in days], "from": window["from"], "to": window["to"]})
    return result


def _week_ranges(windows: Iterable[Mapping[str, Any]]) -> list[tuple[int, int]]:
    ranges = []
    for window in windows:
        start = _minutes(window["from"], end=False)
        end = _minutes(window["to"], end=True)
        if end < start:
            end += 1440
        for day in window["days"]:
            offset = DAYS.index(day) * 1440
            low, high = offset + start, offset + end
            if high > _WEEK:
                ranges.append((0, high - _WEEK))
                high = _WEEK
            ranges.append((low, high))
    return ranges


def check_window_conflicts(must_have: list[dict[str, Any]], must_not_have: list[dict[str, Any]]) -> None:
    """Reject any minute of the week that is both required and forbidden."""
    for low, high in _week_ranges(must_have):
        for other_low, other_high in _week_ranges(must_not_have):
            if low < other_high and other_low < high:
                day = DAYS[max(low, other_low) // 1440]
                minute = max(low, other_low) % 1440
                raise ValueError(
                    "Must have and must not have windows overlap on "
                    f"{day} at {minute // 60:02d}:{minute % 60:02d}"
                )


def parse_rates(attributes: Mapping[str, Any], day: date, zone: tzinfo) -> list[tuple[datetime, datetime, float]]:
    """Return validated (start, end, pence) slots for one local date, or raise."""
    rates = attributes.get("rates")
    if not isinstance(rates, list) or not rates:
        raise ValueError("no rates are available")
    slots = []
    for item in rates:
        if not isinstance(item, Mapping):
            raise ValueError("rates are malformed")
        values = []
        for key in ("start", "end"):
            value = item.get(key)
            if isinstance(value, str):
                value = datetime.fromisoformat(value)
            if not isinstance(value, datetime) or value.utcoffset() is None:
                raise ValueError("rate times must include a timezone")
            values.append(value.astimezone(timezone.utc))
        start, end = values
        price = item.get("value_inc_vat")
        if type(price) not in (int, float) or not isfinite(price):
            raise ValueError("rates contain an invalid price")
        if not timedelta(0) < end - start <= timedelta(hours=1):
            raise ValueError("rates contain an invalid period")
        if start.astimezone(zone).date() == day:
            slots.append((start, end, round(price * 100, 6)))
    if not slots:
        raise ValueError(f"no rates are published for {day.isoformat()}")
    slots.sort()
    if any(slots[index - 1][1] > slots[index][0] for index in range(1, len(slots))):
        raise ValueError("rates contain overlapping periods")
    return slots


def merge(intervals: Iterable[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for start, end in sorted(item for item in intervals if item[0] < item[1]):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def subtract(intervals: list[Interval], removed: list[Interval]) -> list[Interval]:
    result = []
    for start, end in intervals:
        for low, high in removed:
            if high <= start or low >= end:
                continue
            if low > start:
                result.append((start, low))
            start = high
            if start >= end:
                break
        if start < end:
            result.append((start, end))
    return result


def _instants(day: date, minutes: int, zone: tzinfo) -> list[datetime]:
    wall = datetime.combine(day, time()) + timedelta(minutes=minutes)
    return [wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1)]


def window_intervals(windows: Iterable[Mapping[str, Any]], dates: Iterable[date], zone: tzinfo) -> list[Interval]:
    """Expand weekly windows onto dates, covering both repeated clock hours."""
    dates = list(dates)
    intervals = []
    for window in windows:
        start = _minutes(window["from"], end=False)
        end = _minutes(window["to"], end=True)
        if end < start:
            end += 1440
        for day in dates:
            if DAYS[day.weekday()] in window["days"]:
                intervals.append((min(_instants(day, start, zone)), max(_instants(day, end, zone))))
    return merge(intervals)


def agile_intervals(
    settings: Mapping[str, Any], slots: Iterable[tuple[datetime, datetime, float]],
    dates: Iterable[date], zone: tzinfo,
) -> tuple[list[Interval], list[Interval]]:
    """Return (on, covered) intervals.

    Must-have windows override the price cap, and both window types apply even
    without rates. Time outside `covered` belongs to the normal AC schedule.
    """
    slots = list(slots)
    dates = list(dates)
    must_have = window_intervals(settings.get("must_have", []), dates, zone)
    must_not = window_intervals(settings.get("must_not_have", []), dates, zone)
    cheap = [(start, end) for start, end, pence in slots if pence <= settings["max_price"]]
    on = subtract(merge(cheap + must_have), must_not)
    covered = merge([(start, end) for start, end, _ in slots] + must_have + must_not)
    return on, covered


def contains(intervals: list[Interval], at: datetime) -> bool:
    return any(start <= at < end for start, end in intervals)


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


def weekly_schedule(intervals: list[Interval], dates: Iterable[date], zone: tzinfo) -> dict[str, list[dict[str, str]]]:
    """Project date-specific intervals onto a weekly schedule in local wall time."""
    dates = list(dates)
    wall: dict[date, list[tuple[int, int]]] = {day: [] for day in dates}
    for start, end in intervals:
        pieces = []
        cursor = start
        # Split at clock changes so each piece is monotonic in wall time.
        probe = start
        while probe < end:
            following = min(probe + timedelta(minutes=15), end)
            if following < end and following.astimezone(zone).utcoffset() != probe.astimezone(zone).utcoffset():
                pieces.append((cursor, following))
                cursor = following
            probe = following
        pieces.append((cursor, end))
        for low, high in pieces:
            local = low.astimezone(zone)
            minutes = local.hour * 60 + local.minute
            remaining = int((high - low).total_seconds() // 60)
            day = local.date()
            while remaining > 0:
                length = min(remaining, 1440 - minutes)
                if day in wall:
                    wall[day].append((minutes, minutes + length))
                remaining -= length
                minutes = 0
                day += timedelta(days=1)
    result: dict[str, list[dict[str, str]]] = {day: [] for day in DAYS}
    for day, ranges in wall.items():
        merged: list[list[int]] = []
        for low, high in sorted(ranges):
            if merged and low <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], high)
            else:
                merged.append([low, high])
        result[DAYS[day.weekday()]] = [{"from": _clock(low), "to": _clock(high)} for low, high in merged]
    return result


def clock_changes(day: date, zone: tzinfo) -> bool:
    return _instants(day, 0, zone)[0] + timedelta(hours=24) != _instants(day, 1440, zone)[0]
