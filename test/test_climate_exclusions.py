"""Verify durable exclusions without sending device commands."""

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.climate_control_center.exclusions import ExclusionStore


DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
NOW = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)


def weekly(**days):
    return {day: days.get(day, []) for day in DAYS}


SCHEDULE = weekly(monday=[
    {"from": "06:00:00", "to": "09:00:00"},
    {"from": "17:00:00", "to": "21:00:00"},
])


class ExclusionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.store = ExclusionStore(self.hass)
        await self.store.async_load()

    async def asyncTearDown(self):
        await self.hass.async_stop()
        self.temp.cleanup()

    async def exclude(self, entity_id="climate.room", schedule=SCHEDULE, now=NOW):
        return await self.store.async_exclude(
            entity_id, "schedule.heat", schedule, timezone_name="Europe/London", now=now
        )

    async def test_next_period_and_restart_after_missed_transition(self):
        record = await self.exclude()
        self.assertEqual(record["resume_at"], "2026-12-14T17:00:00+00:00")
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.store = ExclusionStore(self.hass)
        self.assertIn("climate.room", await self.store.async_load())
        records, issues = await self.store.async_reconcile(
            {"schedule.heat": SCHEDULE}, device_schedules={"climate.room": "schedule.heat"},
            timezone_name="Europe/London",
            now=datetime(2026, 12, 14, 18, tzinfo=timezone.utc),
        )
        self.assertEqual(records, {})
        self.assertEqual(issues, [])
        self.assertEqual(await ExclusionStore(self.hass).async_load(), {})

    async def test_changed_or_missing_schedule_never_silently_resumes(self):
        await self.exclude()
        changed = weekly(monday=[{"from": "12:00", "to": "13:00"}])
        for schedules, zone in (
            ({}, "Europe/London"),
            ({"schedule.heat": changed}, "Europe/London"),
            ({"schedule.heat": SCHEDULE}, "UTC"),
        ):
            with self.subTest(schedules=schedules, zone=zone):
                records, issues = await self.store.async_reconcile(
                    schedules, device_schedules={"climate.room": "schedule.heat"},
                    timezone_name=zone, now=NOW + timedelta(days=2)
                )
                self.assertIn("climate.room", records)
                self.assertTrue(issues)

    async def test_clock_change_waits_for_observed_period_and_survives_reload(self):
        dst = weekly(sunday=[{"from": "01:30", "to": "03:30"}])
        now = datetime(2026, 10, 25, 0, tzinfo=timezone.utc)
        record = await self.exclude(schedule=dst, now=now)
        self.assertEqual(record["reason"], "clock_change")
        self.assertIsNone(record["resume_at"])
        self.store = ExclusionStore(self.hass)
        await self.store.async_load()
        records, issues = await self.store.async_reconcile(
            {"schedule.heat": dst}, device_schedules={"climate.room": "schedule.heat"},
            timezone_name="Europe/London", now=now + timedelta(hours=2)
        )
        self.assertIn("climate.room", records)
        self.assertTrue(issues)
        self.assertEqual(
            await self.store.async_observe_period_start(
                "schedule.heat", dst, occurred_at=now + timedelta(minutes=30),
                device_schedules={"climate.room": "schedule.heat"}, timezone_name="UTC"
            ), []
        )
        self.assertEqual(
            await self.store.async_observe_period_start(
                "schedule.heat", dst, occurred_at=now + timedelta(hours=1),
                device_schedules={"climate.room": "schedule.heat"}, timezone_name="Europe/London"
            ), []
        )
        changed = weekly(sunday=[{"from": "01:30", "to": "04:00"}])
        self.assertEqual(
            await self.store.async_observe_period_start(
                "schedule.heat", changed, occurred_at=now + timedelta(minutes=30),
                device_schedules={"climate.room": "schedule.heat"}, timezone_name="Europe/London",
            ), []
        )
        self.assertEqual(
            await self.store.async_observe_period_start(
                "schedule.heat", dst, occurred_at=now + timedelta(minutes=30),
                device_schedules={"climate.room": "schedule.heat"}, timezone_name="Europe/London",
            ),
            ["climate.room"],
        )
        self.assertEqual(await ExclusionStore(self.hass).async_load(), {})

    async def test_changed_device_mapping_does_not_resume_when_another_device_shares_schedule(self):
        await self.exclude("climate.one")
        await self.exclude("climate.two")
        records, issues = await self.store.async_reconcile(
            {"schedule.heat": SCHEDULE},
            device_schedules={"climate.one": "schedule.heat", "climate.two": "schedule.other"},
            timezone_name="Europe/London", now=NOW + timedelta(days=1),
        )
        self.assertNotIn("climate.one", records)
        self.assertIn("climate.two", records)
        self.assertTrue(any("climate.two" in issue for issue in issues))

    async def test_empty_schedule_and_concurrent_independent_exclusions(self):
        empty = weekly()
        results = await asyncio.gather(
            self.exclude("climate.one", empty),
            self.exclude("climate.two", empty),
        )
        self.assertEqual([item["reason"] for item in results], ["no_period", "no_period"])
        self.assertEqual(set(await ExclusionStore(self.hass).async_load()), {"climate.one", "climate.two"})
        await self.store.async_include("climate.one")
        self.assertEqual(set(await ExclusionStore(self.hass).async_load()), {"climate.two"})

    async def test_failed_write_cannot_leave_memory_writable(self):
        with patch.object(self.store._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await self.exclude()
        with self.assertRaisesRegex(RuntimeError, "loaded first"):
            await self.store.async_include("climate.room")
        self.assertEqual(await self.store.async_load(), {})


if __name__ == "__main__":
    unittest.main()
