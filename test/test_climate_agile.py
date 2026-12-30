"""Test Agile price scheduling and its integration with Home Assistant."""

import asyncio
from datetime import date, datetime, time, timedelta, timezone
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.climate_control_center import (
    async_setup, async_setup_entry, async_unload_entry,
)
from custom_components.climate_control_center.agile_schedule import (
    agile_intervals, check_window_conflicts, parse_rates, validate_windows, weekly_schedule,
)
from custom_components.climate_control_center.configuration import validate_configuration


LONDON = ZoneInfo("Europe/London")
DAY = date(2027, 1, 4)  # Monday


def utc(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), timezone.utc)


def rates(day, prices, tariff="E-1R-AGILE-TEST"):
    """Half-hour slots from local midnight with prices in GBP per kWh."""
    start = datetime.combine(day, time(), LONDON).astimezone(timezone.utc)
    return {
        "tariff_code": tariff,
        "rates": [{
            "start": start + timedelta(minutes=30 * index),
            "end": start + timedelta(minutes=30 * (index + 1)),
            "value_inc_vat": price,
        } for index, price in enumerate(prices)],
    }


def window(start, end, days=("monday",)):
    return {"days": list(days), "from": start, "to": end}


class AgileLogicTests(unittest.TestCase):
    def intervals(self, settings, slots):
        settings = {"max_price": 10, "must_have": [], "must_not_have": [], **settings}
        return agile_intervals(settings, slots, [DAY], LONDON)

    def test_price_cap_is_inclusive_and_windows_override_it(self):
        slots = parse_rates(rates(DAY, [0.10, 0.1001, -0.02, 0.30, 0.30, 0.05]), DAY, LONDON)
        on, covered = self.intervals({
            "must_have": [window("01:30", "02:00")],
            "must_not_have": [window("02:30", "03:00")],
        }, slots)
        self.assertEqual(on, [(utc(DAY, 0), utc(DAY, 0, 30)), (utc(DAY, 1), utc(DAY, 2))])
        self.assertEqual(covered, [(utc(DAY, 0), utc(DAY, 3))])

    def test_must_have_applies_without_rates_and_runs_overnight(self):
        on, covered = self.intervals({"must_have": [window("23:00", "01:00")]}, [])
        self.assertEqual(on, [(utc(DAY, 23), utc(DAY + timedelta(days=1), 1))])
        self.assertEqual(covered, on)

    def test_previous_nights_window_still_applies_the_next_morning(self):
        slots = parse_rates(rates(DAY, [0.01] * 48), DAY, LONDON)
        dates = [DAY - timedelta(days=1), DAY]
        on, _ = agile_intervals(
            {"max_price": 10, "must_have": [], "must_not_have": [window("21:00", "06:00", ("sunday", "monday"))]},
            slots, dates, LONDON,
        )
        self.assertEqual(on, [(utc(DAY, 6), utc(DAY, 21))])

    def test_overlapping_windows_are_rejected_including_week_wrap(self):
        check_window_conflicts([window("10:00", "11:00")], [window("11:00", "12:00")])
        with self.assertRaisesRegex(ValueError, "monday at 00:30"):
            check_window_conflicts(
                [window("23:00", "01:00", ("sunday",))], [window("00:30", "02:00")],
            )

    def test_invalid_windows_and_rates_are_rejected(self):
        for value in (window("10:00", "10:00"), window("24:00", "01:00"), window("1:00", "2:00"), {
            "days": [], "from": "01:00", "to": "02:00",
        }):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_windows([value], "must_have")
        overlapping = rates(DAY, [0.1, 0.1])
        overlapping["rates"][1]["start"] = overlapping["rates"][0]["start"]
        for attributes in (
            {}, {"rates": []}, rates(DAY - timedelta(days=1), [0.1]), overlapping,
            rates(DAY, ["0.1"]), rates(DAY, [float("nan")]),
        ):
            with self.subTest(attributes=attributes), self.assertRaises(ValueError):
                parse_rates(attributes, DAY, LONDON)

    def test_repeated_autumn_hour_is_covered_and_projected_once(self):
        day = date(2026, 10, 25)
        on, _ = agile_intervals(
            {"max_price": 0, "must_have": [window("01:00", "02:00", ("sunday",))], "must_not_have": []},
            [], [day], LONDON,
        )
        self.assertEqual(on, [(utc(day, 0), utc(day, 2))])
        self.assertEqual(
            weekly_schedule(on, [day], LONDON)["sunday"], [{"from": "01:00:00", "to": "02:00:00"}],
        )

    def test_projection_splits_at_midnight(self):
        result = weekly_schedule(
            [(utc(DAY, 23), utc(DAY + timedelta(days=1), 1))], [DAY, DAY + timedelta(days=1)], LONDON,
        )
        self.assertEqual(result["monday"], [{"from": "23:00:00", "to": "24:00:00"}])
        self.assertEqual(result["tuesday"], [{"from": "00:00:00", "to": "01:00:00"}])

    def test_configuration_validates_agile_settings(self):
        base = {"ac_schedule": "schedule.ac"}
        agile = {
            "schedule": "schedule.agile", "current_rates": "event.today",
            "next_rates": "event.tomorrow", "max_price": 12.5,
        }
        self.assertEqual(
            validate_configuration({**base, "agile": agile})["agile"],
            {**agile, "must_have": [], "must_not_have": []},
        )
        compared = validate_configuration({**base, "agile": {**agile, "show_comparison": True}})
        self.assertIs(compared["agile"]["show_comparison"], True)
        self.assertNotIn("agile", validate_configuration({**base, "agile": {}}))
        for change in (
            {"schedule": "schedule.ac"}, {"max_price": "12"}, {"next_rates": "event.today"},
            {"show_comparison": "yes"},
            {"current_rates": "sensor.today"}, {"must_have": [window("01:00", "03:00")],
            "must_not_have": [window("02:00", "04:00")]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_configuration({**base, "agile": {**agile, **change}})


class AgileIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        loader.async_setup(self.hass)
        self.hass.config_entries = ConfigEntries(self.hass, {})
        await self.hass.config_entries.async_initialize()
        dr.async_setup(self.hass)
        await dr.async_load(self.hass)
        await er.async_load(self.hass)
        await self.hass.async_start()
        self.hass.config.time_zone = "Europe/London"
        dt_util.set_default_time_zone(LONDON)
        self.addCleanup(dt_util.set_default_time_zone, timezone.utc)
        self.assertTrue(await async_setup_component(self.hass, "schedule", {}))
        self.response = asyncio.Event()
        self.connection = Mock()
        self.connection.user = SimpleNamespace(is_admin=True)
        self.connection.send_result.side_effect = lambda *args: self.response.set()
        self.connection.send_error.side_effect = lambda *args: self.response.set()
        for name in ("Normal AC", "Agile AC"):
            await self.command("schedule/create", name=name)
        await async_setup(self.hass, {})
        await async_setup_entry(self.hass, Mock())
        today = dt_util.now().date()
        self.hass.states.async_set("event.today", "ready", rates(today, [0.05] * 48))
        self.hass.states.async_set("event.tomorrow", "ready", rates(
            today + timedelta(days=1), [0.05] * 48, "E-1R-OTHER",
        ))
        self.config = {
            "ac_schedule": "schedule.normal_ac",
            "agile": {
                "schedule": "schedule.agile_ac", "current_rates": "event.today",
                "next_rates": "event.tomorrow", "max_price": 10,
                "must_have": [], "must_not_have": [],
            },
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=self.config)

    async def asyncTearDown(self):
        await async_unload_entry(self.hass, Mock())
        await self.hass.async_stop()
        self.temp.cleanup()

    async def command(self, kind, **values):
        handler, schema = self.hass.data["websocket_api"][kind]
        message = {"id": 1, "type": kind, **values}
        if schema:
            message = schema(message)
        self.response.clear()
        self.connection.send_result.reset_mock()
        self.connection.send_error.reset_mock()
        handler(self.hass, self.connection, message)
        await asyncio.wait_for(self.response.wait(), 5)
        self.connection.send_error.assert_not_called()
        return self.connection.send_result.call_args.args[1]

    async def test_generate_writes_helper_and_rejects_mismatched_next_day_tariff(self):
        status = await self.command("climate_control_center/agile/generate")
        self.assertIsNone(status["helper_error"])
        self.assertFalse(status["enabled"])
        self.assertTrue(status["days"][0]["rates_available"])
        self.assertFalse(status["days"][1]["rates_available"])
        self.assertIn("tariff", status["days"][1]["rates_error"])
        response = await self.hass.services.async_call(
            "schedule", "get_schedule", {"entity_id": "schedule.agile_ac"},
            blocking=True, return_response=True,
        )
        blocks = response["schedule.agile_ac"][status["days"][0]["weekday"]]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["from"], time(0, 0))

    async def test_switching_keeps_the_hold_timestamp_and_overrides_only_ac_schedule_state(self):
        runtime = self.hass.data["climate_control_center"]
        raw = self.hass.states.get("schedule.normal_ac")
        self.assertEqual(raw.state, "off")
        status = await self.command("climate_control_center/agile/enable", enabled=True)
        self.assertTrue(status["enabled"])
        effective = runtime.agile.effective("schedule.normal_ac", raw)
        self.assertEqual(effective.state, "on")
        self.assertEqual(effective.last_changed, raw.last_changed)
        self.assertEqual(self.hass.states.get("schedule.normal_ac").state, "off")
        preview = await self.command("climate_control_center/preview")
        self.assertEqual(preview["inputs"]["schedule.normal_ac"]["state"], "on")
        await self.command("climate_control_center/agile/enable", enabled=False)
        restored = runtime.agile.effective("schedule.normal_ac", raw)
        self.assertEqual(restored.state, "off")
        self.assertEqual(restored.last_changed, raw.last_changed)

    async def test_enabled_state_and_rates_survive_reload(self):
        await self.command("climate_control_center/agile/enable", enabled=True)
        await async_unload_entry(self.hass, Mock())
        self.hass.states.async_set("event.today", "unavailable")
        await async_setup_entry(self.hass, Mock())
        status = await self.command("climate_control_center/agile/status")
        self.assertTrue(status["enabled"])
        self.assertTrue(status["days"][0]["rates_available"])

    async def test_rate_change_switches_the_effective_schedule(self):
        await self.command("climate_control_center/agile/enable", enabled=True)
        runtime = self.hass.data["climate_control_center"]
        today = dt_util.now().date()
        self.hass.states.async_set("event.today", "new", rates(today, [0.5] * 48))
        await self.hass.async_block_till_done()
        raw = self.hass.states.get("schedule.normal_ac")
        self.assertEqual(runtime.agile.effective("schedule.normal_ac", raw).state, "off")
        self.assertGreater(
            runtime.agile.effective("schedule.normal_ac", raw).last_changed, raw.last_changed,
        )
        await runtime.transition_monitor.async_flush()
        history = runtime.action_history.snapshot(dt_util.utcnow())
        self.assertIn("on -> off", str(history))

    async def test_pause_made_in_agile_resumes_at_the_next_agile_on_period(self):
        today = dt_util.now().date()
        self.hass.states.async_set("event.today", "expensive", rates(today, [0.5] * 48))
        await self.command("climate_control_center/configuration/save", revision=1, configuration={
            **self.config, "occupancy": "input_boolean.occupied",
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.target",
                       "sensor": "sensor.room"}],
        })
        await self.command("climate_control_center/agile/enable", enabled=True)
        runtime = self.hass.data["climate_control_center"]
        await self.command(
            "climate_control_center/exclusion/set", entity_id="climate.ac", excluded=True, revision=2,
        )
        self.assertIn("climate.ac", await runtime.exclusions.async_load())
        self.hass.states.async_set("event.today", "cheap", rates(today, [0.05] * 48))
        await self.hass.async_block_till_done()
        self.assertEqual(await runtime.exclusions.async_load(), {})


if __name__ == "__main__":
    unittest.main()
