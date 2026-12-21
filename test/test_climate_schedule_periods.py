"""Verify schedule period lookup across day, week, and clock boundaries."""

import unittest
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from custom_components.climate_control_center.schedule_periods import (
    AmbiguousSchedulePeriod,
    next_period_start,
)


DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
LONDON = ZoneInfo("Europe/London")


def schedule(**days):
    return {day: days.get(day, []) for day in DAYS}


def block(start, end):
    return {"from": start, "to": end}


class SchedulePeriodTests(unittest.TestCase):
    def test_selects_next_start_not_current_period_or_its_end(self):
        weekly = schedule(monday=[block("06:00", "09:00"), block("17:00", "21:00")])
        after = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)
        self.assertEqual(
            next_period_start(weekly, after=after, local_timezone=LONDON),
            datetime(2026, 12, 14, 17, tzinfo=timezone.utc),
        )
        after = datetime(2026, 12, 14, 17, tzinfo=timezone.utc)
        self.assertEqual(
            next_period_start(weekly, after=after, local_timezone=LONDON),
            datetime(2026, 12, 21, 6, tzinfo=timezone.utc),
        )

    def test_uses_local_day_and_accepts_midnight_and_home_assistant_time_values(self):
        weekly = schedule(
            sunday=[block(time(22), time.max)],
            monday=[block(time(0), time(1))],
        )
        after = datetime(2026, 6, 14, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(
            next_period_start(weekly, after=after, local_timezone=LONDON),
            datetime(2026, 6, 14, 23, tzinfo=timezone.utc),
        )

    def test_no_period_and_invalid_schedules_are_explicit(self):
        self.assertIsNone(next_period_start(
            schedule(), after=datetime(2026, 1, 1, tzinfo=timezone.utc), local_timezone=LONDON
        ))
        invalid = [
            {"monday": []},
            schedule(monday=[block("10:00", "09:00")]),
            schedule(monday=[block("06:00", "10:00"), block("09:00", "11:00")]),
            schedule(monday=[block("not a time", "12:00")]),
        ]
        for weekly in invalid:
            with self.subTest(weekly=weekly), self.assertRaises(ValueError):
                next_period_start(
                    weekly, after=datetime(2026, 1, 1, tzinfo=timezone.utc), local_timezone=LONDON
                )

    def test_clock_change_periods_are_not_guessed(self):
        for after in (
            datetime(2026, 3, 29, 0, tzinfo=timezone.utc),
            datetime(2026, 10, 25, 0, tzinfo=timezone.utc),
        ):
            with self.subTest(after=after), self.assertRaises(AmbiguousSchedulePeriod):
                next_period_start(
                    schedule(sunday=[block("01:30", "03:30")]),
                    after=after, local_timezone=LONDON,
                )

    def test_ordinary_start_before_clock_change_is_not_rejected(self):
        after = datetime(2026, 3, 28, 22, tzinfo=timezone.utc)
        weekly = schedule(saturday=[block("23:00", "23:30")], sunday=[block("01:30", "03:30")])
        self.assertEqual(
            next_period_start(weekly, after=after, local_timezone=LONDON),
            datetime(2026, 3, 28, 23, tzinfo=timezone.utc),
        )


if __name__ == "__main__":
    unittest.main()
