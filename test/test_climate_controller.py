"""Exercise the inactive controller using simulated Home Assistant services."""

import asyncio
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from homeassistant.core import (
    Context, Event, HomeAssistant, State, SupportsResponse, callback, is_callback,
)

from custom_components.climate_control_center import async_setup, async_setup_entry, async_unload_entry
from custom_components.climate_control_center.planner import Action
from custom_components.climate_control_center.controller import _next_override_end


LEGACY = ("automation.radiators", "automation.ac", "automation.boiler")


def without_state_reports(test):
    """Exercise manual review when no matching report reaches the controller."""
    @wraps(test)
    async def run(self):
        with patch("custom_components.climate_control_center.controller.Controller._observe_outside_state"):
            await test(self)
    return run


class TimedOverrideTimeTests(unittest.TestCase):
    def test_next_day_and_clock_change_validation(self):
        zone = ZoneInfo("Europe/London")
        self.assertEqual(
            _next_override_end("06:00", datetime(2026, 12, 24, 21, tzinfo=timezone.utc), zone),
            datetime(2026, 12, 25, 6, tzinfo=timezone.utc),
        )
        for selected, now in (
            ("06:03", datetime(2026, 12, 24, tzinfo=timezone.utc)),
            ("01:30", datetime(2026, 3, 29, tzinfo=timezone.utc)),
            ("01:30", datetime(2026, 10, 25, tzinfo=timezone.utc)),
        ):
            with self.subTest(selected=selected, now=now), self.assertRaises(ValueError):
                _next_override_end(selected, now, zone)


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        await async_setup(self.hass, {})
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.calls = []
        for entity_id in LEGACY:
            self.hass.states.async_set(entity_id, "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("timer.boost", "idle")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18, "hvac_action": "idle"})
        self.hass.states.async_set("climate.boiler", "off")

        @callback
        def mode_service(call):
            self.calls.append((call.domain, call.service, dict(call.data)))
            entity_id = call.data["entity_id"]
            state = self.hass.states.get(entity_id)
            attributes = dict(state.attributes)
            if entity_id == "climate.room":
                attributes["hvac_action"] = "heating" if call.data["hvac_mode"] == "heat" else "off"
            self.hass.states.async_set(entity_id, call.data["hvac_mode"], attributes, context=call.context)

        @callback
        def temperature_service(call):
            self.calls.append((call.domain, call.service, dict(call.data)))
            state = self.hass.states.get(call.data["entity_id"])
            attributes = dict(state.attributes)
            attributes["temperature"] = call.data["temperature"]
            self.hass.states.async_set(state.entity_id, state.state, attributes, context=call.context)

        self.hass.services.async_register("climate", "set_hvac_mode", mode_service)
        self.hass.services.async_register("climate", "set_temperature", temperature_service)
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "boiler": "climate.boiler",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target",
                       "heat_boost": "timer.boost"}],
        }
        async with self.runtime.lock:
            result = await self.runtime.configuration.async_save(config, 0)
            self.runtime.transition_monitor.update_configuration(result)
        await self.hass.async_block_till_done()

    async def asyncTearDown(self):
        if "climate_control_center" in self.hass.data:
            await async_unload_entry(self.hass, Mock())
        await self.hass.async_stop()
        self.temp.cleanup()

    async def test_no_device_writes_without_activation(self):
        self.hass.states.async_set("input_number.target", "22")
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])

    async def test_radiator_helper_steps_are_ingested_and_retained_at_schedule_boundaries(self):
        self.hass.states.async_set("input_number.target", "21", {"min": 16, "max": 21, "step": 0.5})

        @callback
        def step_value(call):
            state = self.hass.states.get(call.data["entity_id"])
            value = float(state.state) + (0.5 if call.service == "increment" else -0.5)
            self.hass.states.async_set(
                state.entity_id, str(min(21, max(16, value))), dict(state.attributes), context=call.context,
            )

        for operation in ("increment", "decrement"):
            self.hass.services.async_register("input_number", operation, step_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        for schedule in ("off", "on"):
            self.hass.states.async_set("schedule.heat", schedule)
            await self.hass.async_block_till_done()
            for operation, expected in (("increment", 21), ("decrement", 20.5), ("increment", 21)):
                await self.hass.services.async_call(
                    "input_number", operation, {"entity_id": "input_number.target"}, blocking=True,
                )
                await self.hass.async_block_till_done()
                self.assertFalse(self.controller.external_review_required)
                self.assertFalse(self.controller.pending_targets)
                self.assertEqual(float(self.hass.states.get("input_number.target").state), expected)
                if schedule == "on":
                    self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], expected)

    async def test_ac_helper_steps_are_ingested_without_review(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.ac_mode"}],
            "rooms": [{
                "name": "AC", "ac": "climate.ac", "ac_target": "input_number.ac_target",
                "sensor": "sensor.ac", "ac_system": "split",
            }],
        }
        self.hass.states.async_set("schedule.ac", "off")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("input_select.ac_mode", "heat")
        self.hass.states.async_set("input_number.ac_target", "21", {"min": 16, "max": 30, "step": 0.5})
        self.hass.states.async_set("sensor.ac", "18")
        self.hass.states.async_set("climate.ac", "off", {"temperature": 18})
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)

        @callback
        def step_value(call):
            state = self.hass.states.get(call.data["entity_id"])
            value = float(state.state) + (0.5 if call.service == "increment" else -0.5)
            self.hass.states.async_set(state.entity_id, str(value), dict(state.attributes), context=call.context)

        for operation in ("increment", "decrement"):
            self.hass.services.async_register("input_number", operation, step_value)

        @callback
        def select_service(call):
            self.hass.states.async_set(call.data["entity_id"], call.data["option"], context=call.context)

        self.hass.services.async_register("input_select", "select_option", select_service)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(())
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "input_number", "increment", {"entity_id": "input_number.ac_target"},
            blocking=True, context=Context(user_id="user"),
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.ac_target").state), 21.5)

    async def test_physical_radiator_adjustments_update_target_only_while_active(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 18, "hvac_action": "heating"},
        )
        await self.hass.async_block_till_done()
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 19, "hvac_action": "heating"},
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)

        self.hass.states.async_set(
            "climate.room", "off", {"temperature": 7, "hvac_action": "off"},
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)

        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 19)

    async def test_frost_target_report_as_radiator_turns_on_is_not_ingested(self):
        self.hass.states.async_set("schedule.heat", "off")
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 7, "temperature_unit": "\u00b0C", "hvac_action": "idle"},
        )
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)
        self.assertFalse(self.controller.pending_targets)

    @without_state_reports
    async def test_explicit_user_frost_target_on_turn_on_is_still_tracked(self):
        self.hass.states.async_set("schedule.heat", "off")
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.states.async_set(
            "climate.room", "heat",
            {"temperature": 7, "temperature_unit": "\u00b0C", "hvac_action": "idle"},
            context=Context(user_id="user"),
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_targets["input_number.target"]["value"], 7)

    async def test_radiator_helper_state_change_is_ingested_without_service_call(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.states.async_set("input_number.target", "19")
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 19)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            item["status"] == "observed" and item["entity_id"] == "input_number.target"
            and item["value"] == 19 for item in history
        ))

    async def test_unconfirmed_radiator_helper_step_remains_held(self):
        self.hass.states.async_set("input_number.target", "21", {"min": 5, "max": 30, "step": 0.5})
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("input_number", "decrement", lambda _call: None)
        await self.hass.services.async_call(
            "input_number", "decrement", {"entity_id": "input_number.target"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertEqual(self.controller.pending_targets["input_number.target"]["value"], 20.5)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)

    async def test_new_physical_radiator_target_wins_during_helper_sync(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def set_value(call):
            if call.data["value"] == 19:
                entered.set()
                await release.wait()
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        state = self.hass.states.get("climate.room")
        self.hass.states.async_set(state.entity_id, state.state, {**state.attributes, "temperature": 19})
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set(state.entity_id, state.state, {**state.attributes, "temperature": 20})
        finally:
            release.set()
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertFalse(self.controller.pending_targets)
        self.assertFalse(self.controller.external_review_required)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 20)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)

    async def test_failed_physical_radiator_helper_sync_remains_held(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        state = self.hass.states.get("climate.room")
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            self.hass.states.async_set(state.entity_id, state.state, {**state.attributes, "temperature": 19})
            await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_targets["input_number.target"]["value"], 19)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 19)
        self.assertTrue(any("target helper could not be updated" in issue for issue in self.controller.issues))

    async def test_radiator_ingestion_ignores_own_reports_and_reconnection_values(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        state = self.hass.states.get("climate.room")
        self.hass.states.async_set(
            state.entity_id, state.state, {**state.attributes, "current_temperature": 18},
        )
        await self.hass.async_block_till_done()
        self.hass.states.async_set(state.entity_id, "unavailable", dict(state.attributes))
        await self.hass.async_block_till_done()
        self.hass.states.async_set(state.entity_id, state.state, {**state.attributes, "temperature": 19})
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)
        self.assertFalse(self.controller.pending_targets)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertFalse(any(item["mode"] == "external" for item in history))

    async def test_ac_start_settings_are_paced_per_unit_and_outside_changes_do_not_hold_control(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{
                "name": name, "ac": f"climate.{name}", "ac_target": "input_number.target",
                "sensor": "sensor.room", "ac_system": "split",
                "fan_mode": "auto", "swing_mode": "vertical", "swing_horizontal_mode": "left",
            } for name in ("first", "second")],
        }
        attributes = {
            "temperature": 18, "fan_mode": "low", "fan_modes": ["low", "auto"],
            "swing_mode": "off", "swing_modes": ["off", "vertical"],
            "swing_horizontal_mode": "off", "swing_horizontal_modes": ["off", "left"],
        }
        for name in ("first", "second"):
            self.hass.states.async_set(f"climate.{name}", "off", attributes)
        for entity_id, value in (("schedule.ac", "on"), ("sensor.outside", "22"),
                                 ("sensor.room", "18"), ("input_select.mode", "heat")):
            self.hass.states.async_set(entity_id, value)
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        sent = []

        @callback
        def setting_service(call):
            entity_id = call.data["entity_id"]
            sent.append((entity_id, call.service, self.hass.loop.time()))
            state = self.hass.states.get(entity_id)
            self.hass.states.async_set(entity_id, state.state, {
                **state.attributes, call.service.removeprefix("set_"): call.data[call.service.removeprefix("set_")],
            }, context=call.context)

        for operation in ("set_fan_mode", "set_swing_mode", "set_swing_horizontal_mode"):
            self.hass.services.async_register("climate", operation, setting_service)

        @callback
        def select_service(call):
            self.hass.states.async_set(call.data["entity_id"], call.data["option"], context=call.context)

        self.hass.services.async_register("input_select", "select_option", select_service)
        await self.controller.async_activate(())
        await self.hass.async_block_till_done()
        for name in ("first", "second"):
            unit_calls = [call for call in sent if call[0] == f"climate.{name}"]
            self.assertEqual([call[1] for call in unit_calls],
                             ["set_fan_mode", "set_swing_mode", "set_swing_horizontal_mode"])
            for previous, current in zip(unit_calls, unit_calls[1:]):
                self.assertGreaterEqual(current[2] - previous[2], 1)
            self.assertEqual(self.hass.states.get(f"climate.{name}").state, "heat")
        first_times = [call[2] for call in sent if call[1] == "set_fan_mode"]
        self.assertLess(max(first_times) - min(first_times), 1)
        for operation, field, value in (
            ("set_fan_mode", "fan_mode", "low"), ("set_swing_mode", "swing_mode", "off"),
            ("set_swing_horizontal_mode", "swing_horizontal_mode", "off"),
        ):
            for _ in range(2):
                await self.hass.services.async_call(
                    "climate", operation, {"entity_id": "climate.first", field: value},
                    blocking=True, context=Context(user_id="user"),
                )
                await self.hass.async_block_till_done()
            self.assertFalse(self.controller.external_review_required)
            self.assertEqual(self.hass.states.get("climate.first").attributes[field], value)
        observations = await self.runtime.control_state.async_snapshot()
        self.assertFalse(observations["manual_ac"])
        snapshot = await self.runtime.configuration.async_load()
        for field, value in (("fan_mode", "low"), ("swing_mode", "off"), ("swing_horizontal_mode", "off")):
            self.assertEqual(snapshot["configuration"]["rooms"][0][field], value)
        self.assertEqual(snapshot["configuration"]["rooms"][1]["fan_mode"], "auto")
        self.assertEqual((await self.runtime.handover.async_snapshot())["revision"], snapshot["revision"])
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            await self.controller.async_save_configuration(config, saved["revision"])
        self.hass.states.async_set("schedule.ac", "off")
        await self.hass.async_block_till_done()
        state = self.hass.states.get("climate.first")
        self.hass.states.async_set(state.entity_id, state.state, {
            **state.attributes, "fan_mode": "auto", "swing_mode": "vertical",
            "swing_horizontal_mode": "left",
        })
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.ac", "on")
        await self.hass.async_block_till_done()
        for field, value in (("fan_mode", "low"), ("swing_mode", "off"), ("swing_horizontal_mode", "off")):
            self.assertEqual(self.hass.states.get("climate.first").attributes[field], value)
        self.assertIsNone(self.controller.last_error)
        snapshot = await self.runtime.configuration.async_load()
        snapshot["configuration"]["rooms"][0]["fan_mode"] = "auto"
        edited = await self.controller.async_save_configuration(snapshot["configuration"], snapshot["revision"])
        self.assertEqual(edited["configuration"]["rooms"][0]["fan_mode"], "auto")
        edited["configuration"]["rooms"][0]["fan_mode"] = ""
        cleared = await self.controller.async_save_configuration(edited["configuration"], edited["revision"])
        self.assertNotIn("fan_mode", cleared["configuration"]["rooms"][0])

    async def test_outside_ac_settings_update_setup_when_initially_unset(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.ac_mode"}],
            "rooms": [{
                "name": "AC", "ac": "climate.ac", "ac_target": "input_number.ac_target",
                "sensor": "sensor.ac", "ac_system": "split",
            }],
        }
        attributes = {
            "temperature": 21, "fan_mode": "low", "fan_modes": ["low", "auto"],
            "swing_mode": "off", "swing_modes": ["off", "vertical"],
            "swing_horizontal_mode": "off", "swing_horizontal_modes": ["off", "left"],
        }
        self.hass.states.async_set("schedule.ac", "off")
        self.hass.states.async_set("input_select.ac_mode", "heat")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("sensor.ac", "18")
        self.hass.states.async_set("input_number.ac_target", "21")
        self.hass.states.async_set("climate.ac", "off", attributes)
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()

        @callback
        def setting_service(call):
            field = call.service.removeprefix("set_")
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, field: call.data[field]},
                context=call.context,
            )

        for operation in ("set_fan_mode", "set_swing_mode", "set_swing_horizontal_mode"):
            self.hass.services.async_register("climate", operation, setting_service)

        @callback
        def select_service(call):
            self.hass.states.async_set(call.data["entity_id"], call.data["option"], context=call.context)

        self.hass.services.async_register("input_select", "select_option", select_service)
        await self.controller.async_activate(())
        await self.hass.async_block_till_done()
        selected = (
            ("set_fan_mode", "fan_mode", "auto"),
            ("set_swing_mode", "swing_mode", "vertical"),
            ("set_swing_horizontal_mode", "swing_horizontal_mode", "left"),
        )
        for operation, field, value in selected:
            await self.hass.services.async_call(
                "climate", operation, {"entity_id": "climate.ac", field: value},
                blocking=True, context=Context(user_id="user"),
            )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        handover = await self.runtime.handover.async_load()
        snapshot = await self.runtime.configuration.async_load()
        for _, field, value in selected:
            self.assertEqual(snapshot["configuration"]["rooms"][0][field], value)
        self.assertEqual(handover["revision"], snapshot["revision"])

        await self.controller.async_deactivate()
        inactive = await self.runtime.handover.async_load()
        self.assertFalse(inactive["active"])
        self.assertEqual((await self.runtime.configuration.async_load()), snapshot)
        await self.controller.async_activate(())
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.ac", "on")
        await self.hass.async_block_till_done()
        current = self.hass.states.get("climate.ac")
        for field, value in (
            ("fan_mode", "auto"), ("swing_mode", "vertical"),
            ("swing_horizontal_mode", "left"),
        ):
            self.assertEqual(current.attributes[field], value)

    async def test_occupancy_service_delays_shutdown_and_return_restores_scheduled_control(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "ac_schedule": "schedule.ac", "outdoor": "sensor.outside",
            "boiler": "climate.boiler",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{
                "name": "Room", "radiator": "climate.room", "heat_target": "input_number.target",
                "heat_boost": "timer.boost", "ac": "climate.ac", "ac_target": "input_number.ac",
                "sensor": "sensor.room", "ac_system": "split",
            }],
        }
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("sensor.room", "19")
        self.hass.states.async_set("input_number.ac", "22")
        self.hass.states.async_set("input_select.mode", "heat")
        self.hass.states.async_set("climate.ac", "heat", {"temperature": 22})
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()

        @callback
        def occupancy_service(call):
            self.hass.states.async_set(
                "input_boolean.occupied", "off" if call.service == "turn_off" else "on",
                context=call.context,
            )

        self.hass.services.async_register("input_boolean", "turn_off", occupancy_service)
        self.hass.services.async_register("input_boolean", "turn_on", occupancy_service)
        scheduled = []

        def track(_hass, callback_fn, deadline):
            unsubscribe = Mock()
            scheduled.append((callback_fn, deadline, unsubscribe))
            return unsubscribe

        with patch("custom_components.climate_control_center.controller.async_track_point_in_utc_time", track):
            await self.controller.async_activate(LEGACY)
            await self.hass.async_block_till_done()
            await self.hass.services.async_call(
                "input_boolean", "turn_off", {"entity_id": "input_boolean.occupied"}, blocking=True,
            )
            await self.hass.async_block_till_done()
            self.assertFalse(self.controller.external_review_required)
            self.assertEqual(self.hass.states.get("climate.room").state, "heat")
            self.assertEqual(self.hass.states.get("climate.ac").state, "heat")
            self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")
            self.assertEqual(scheduled[0][1], self.hass.states.get("input_boolean.occupied").last_changed + timedelta(minutes=5))
            with (
                patch("custom_components.climate_control_center.controller.dt_util.utcnow", return_value=scheduled[0][1]),
                patch.object(self.runtime.action_history, "record_away_decision", wraps=self.runtime.action_history.record_away_decision) as decisions,
            ):
                scheduled[0][0](scheduled[0][1])
                await self.hass.async_block_till_done()
                for entity_id in ("climate.room", "climate.ac", "climate.boiler"):
                    self.assertEqual(self.hass.states.get(entity_id).state, "off")
                self.assertTrue(any(call.args[1] is True for call in decisions.call_args_list))
                await self.hass.services.async_call(
                    "input_boolean", "turn_on", {"entity_id": "input_boolean.occupied"}, blocking=True,
                )
                await self.hass.async_block_till_done()
                self.assertFalse(self.controller.external_review_required)
                self.assertEqual(self.hass.states.get("climate.room").state, "heat")
                self.assertEqual(self.hass.states.get("climate.ac").state, "heat")
                self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")
                self.assertTrue(any(call.args[1] is False for call in decisions.call_args_list))

    async def test_occupancy_return_cancels_pending_away_timer(self):
        scheduled = []

        def track(_hass, callback_fn, deadline):
            unsubscribe = Mock()
            scheduled.append((callback_fn, deadline, unsubscribe))
            return unsubscribe

        with patch("custom_components.climate_control_center.controller.async_track_point_in_utc_time", track):
            await self.controller.async_activate(LEGACY)
            self.hass.states.async_set("input_boolean.occupied", "off")
            await self.hass.async_block_till_done()
            self.hass.states.async_set("input_boolean.occupied", "on")
            await self.hass.async_block_till_done()
            scheduled[0][2].assert_called_once()
            with patch("custom_components.climate_control_center.controller.dt_util.utcnow", return_value=scheduled[0][1]):
                scheduled[0][0](scheduled[0][1])
                await self.hass.async_block_till_done()
            self.assertEqual(self.hass.states.get("climate.room").state, "heat")

    async def test_away_shutdown_is_not_blocked_by_pending_manual_requests(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.controller._pending_modes["climate.room"] = {
            "mode": "heat", "schedule": "schedule.heat", "at": datetime.now(timezone.utc).isoformat(),
        }
        snapshot = await self.runtime.configuration.async_load()
        observations = await self.runtime.control_state.async_snapshot()
        self.hass.states.async_set("input_boolean.occupied", "off")
        states = {state.entity_id: state for state in self.hass.states.async_all()}
        action = Action("climate.room", "set_hvac_mode", "off")
        self.assertTrue(self.controller.target_action_held(action, snapshot["configuration"], observations, states))
        deadline = states["input_boolean.occupied"].last_changed + timedelta(minutes=5)
        with patch("custom_components.climate_control_center.controller.dt_util.utcnow", return_value=deadline):
            self.assertFalse(self.controller.target_action_held(action, snapshot["configuration"], observations, states))
        self.controller._pending_modes.clear()

    async def test_direct_mode_is_automatically_accepted_after_report_and_logged(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        entries = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            entry["mode"] == "external" and entry["status"] == "observed"
            and entry["entity_id"] == "climate.room" and entry["value"] == "off"
            for entry in entries
        ))
        await self.runtime.action_history.async_flush()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        restored = self.hass.data["climate_control_center"].action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            entry["status"] == "observed" and entry["entity_id"] == "climate.room"
            and entry["value"] == "off" for entry in restored
        ))

    async def test_direct_target_is_automatically_synchronized_after_report_and_logged(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)
        entries = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            entry["mode"] == "external" and entry["status"] == "observed"
            and entry["entity_id"] == "climate.room" and entry["value"] == 19
            for entry in entries
        ))

    async def test_no_matching_mode_report_remains_held_even_if_current_state_matches(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_hvac_mode", lambda _call: None)
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.pending_modes)
        self.assertFalse(any(
            entry["status"] == "observed" for entry in self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        ))

    async def test_automatic_mode_acceptance_retries_after_unrelated_state_change(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        entered, release = asyncio.Event(), asyncio.Event()
        original_save = self.runtime.handover.async_set_mode_state
        delayed = False

        async def delay_first_acceptance(pending, manual):
            nonlocal delayed
            if not pending and not delayed:
                delayed = True
                entered.set()
                await release.wait()
            await original_save(pending, manual)

        with patch.object(self.runtime.handover, "async_set_mode_state", side_effect=delay_first_acceptance):
            await self.hass.services.async_call(
                "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
            )
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.hass.states.async_set("input_boolean.occupied", "off")
                await asyncio.sleep(0)
            finally:
                release.set()
            await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        observed = [
            entry for entry in self.runtime.action_history.snapshot(datetime.now(timezone.utc))
            if entry["status"] == "observed" and entry["entity_id"] == "climate.room"
        ]
        self.assertEqual(len(observed), 1)

    async def test_observed_mode_is_accepted_after_global_review(self):
        self.hass.services.async_register("climate", "manual_test", lambda _call: None)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
        )
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.external_review_required)
        self.assertIn("climate.room", self.controller.pending_modes)
        await self.controller.async_resume_after_external_review()
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_matching_same_state_report_is_accepted(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.controller.manual_modes["climate.room"]["mode"], "heat")

    async def test_matching_helper_in_multi_target_request_is_accepted_independently(self):
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"].append({"name": "Other", "radiator": "climate.other", "heat_target": "input_number.other"})
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        self.hass.states.async_set("input_number.other", "21")
        self.hass.states.async_set("climate.other", "heat", {"temperature": 21, "hvac_action": "idle"})

        @callback
        def partial(call):
            self.hass.states.async_set("input_number.target", str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", partial)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "input_number", "set_value",
            {"entity_id": ["input_number.target", "input_number.other"], "value": 20}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertNotIn("input_number.target", self.controller.pending_targets)
        self.assertIn("input_number.other", self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)
        self.assertEqual(self.hass.states.get("climate.other").attributes["temperature"], 21)

    async def test_multi_device_modes_are_accepted_independently(self):
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"].append({"name": "Other", "radiator": "climate.other", "heat_target": "input_number.other"})
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        self.hass.states.async_set("input_number.other", "21")
        self.hass.states.async_set("climate.other", "heat", {"temperature": 21, "hvac_action": "idle"})
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()

        @callback
        def partial(call):
            state = self.hass.states.get("climate.room")
            self.hass.states.async_set(state.entity_id, call.data["hvac_mode"], dict(state.attributes), context=call.context)

        self.hass.services.async_register("climate", "set_hvac_mode", partial)
        await self.hass.services.async_call(
            "climate", "set_hvac_mode",
            {"entity_id": ["climate.room", "climate.other"], "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertNotIn("climate.room", self.controller.pending_modes)
        self.assertIn("climate.other", self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.other").state, "heat")

    async def test_combined_mode_and_temperature_are_accepted_and_logged(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        @callback
        def set_temperature(call):
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, call.data["hvac_mode"],
                {**state.attributes, "temperature": call.data["temperature"], "hvac_action": "off"},
                context=call.context,
            )

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        await self.hass.services.async_call(
            "climate", "set_temperature",
            {"entity_id": "climate.room", "temperature": 19, "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_modes)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)
        entries = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        observed = {entry["operation"] for entry in entries if entry["status"] == "observed" and entry["entity_id"] == "climate.room"}
        self.assertEqual(observed, {"set_hvac_mode", "set_temperature"})

    async def test_multi_device_temperatures_sync_distinct_helpers(self):
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"].append({"name": "Other", "radiator": "climate.other", "heat_target": "input_number.other"})
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        self.hass.states.async_set("input_number.other", "21")
        self.hass.states.async_set("climate.other", "heat", {"temperature": 21, "hvac_action": "idle"})

        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        @callback
        def set_temperature(call):
            for entity_id in call.data["entity_id"]:
                state = self.hass.states.get(entity_id)
                self.hass.states.async_set(
                    entity_id, state.state, {**state.attributes, "temperature": call.data["temperature"]},
                    context=call.context,
                )

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        await self.hass.services.async_call(
            "climate", "set_temperature",
            {"entity_id": ["climate.room", "climate.other"], "temperature": 19}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)
        self.assertEqual(float(self.hass.states.get("input_number.other").state), 19)

    async def create_pause(self):
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
        )}
        async with self.runtime.lock:
            await self.runtime.exclusions.async_load()
            await self.runtime.exclusions.async_exclude(
                "climate.room", "schedule.heat", schedule,
                timezone_name="UTC", now=datetime.now(timezone.utc),
            )
        return schedule

    async def test_takeover_clears_simulated_pauses_only_after_revision_check(self):
        await self.create_pause()
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            await self.controller.async_activate(LEGACY, expected_revision=0, clear_simulations=True)
        self.assertIn("climate.room", await self.runtime.exclusions.async_load())
        self.hass.states.async_set(LEGACY[0], "on")
        with self.assertRaisesRegex(ValueError, "automations must be present"):
            await self.controller.async_activate(LEGACY, expected_revision=1, clear_simulations=True)
        self.assertIn("climate.room", await self.runtime.exclusions.async_load())
        self.hass.states.async_set(LEGACY[0], "off")
        await self.controller.async_activate(LEGACY, expected_revision=1, clear_simulations=True)
        self.assertEqual(await self.runtime.exclusions.async_load(), {})
        self.assertTrue(self.controller.enabled)

    async def test_outside_command_during_takeover_prevents_activation(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        original_arm = self.runtime.handover.async_arm

        async def delayed_arm(legacy, revision):
            entered.set()
            await release.wait()
            await original_arm(legacy, revision)

        @callback
        def no_op(_call):
            return None

        self.hass.services.async_register("climate", "manual_test", no_op)
        with patch.object(self.runtime.handover, "async_arm", side_effect=delayed_arm):
            activation = asyncio.create_task(self.controller.async_activate(LEGACY))
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
            )
            release.set()
            with self.assertRaisesRegex(ValueError, "external control command requires review"):
                await activation
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])
        self.assertEqual(await self.runtime.handover.async_snapshot(), {"active": False})

    async def test_live_pause_waits_for_inflight_action_and_invalidates_remaining_actions(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        room_calls = []
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
        )}

        async def delayed_mode(call):
            if call.data["entity_id"] == "climate.room":
                room_calls.append(call.service)
                entered.set()
                await release.wait()
                self.hass.states.async_set(
                    "climate.room", "heat", {"temperature": 18, "hvac_action": "heating"}, context=call.context,
                )

        self.hass.services.async_register("climate", "set_hvac_mode", delayed_mode)
        await self.controller.async_activate(LEGACY)
        await asyncio.wait_for(entered.wait(), 2)

        async def update():
            await self.runtime.exclusions.async_load()
            return await self.runtime.exclusions.async_exclude(
                "climate.room", "schedule.heat", schedule,
                timezone_name="UTC", now=datetime.now(timezone.utc),
            )

        pause = asyncio.create_task(self.controller.async_change_live_pauses(update))
        await asyncio.sleep(0)
        self.assertFalse(pause.done())
        release.set()
        await pause
        await self.hass.async_block_till_done()
        self.assertEqual(room_calls, ["set_hvac_mode"])
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 18)
        self.assertIn("climate.room", await self.runtime.exclusions.async_load())

    async def test_handover_recovery_preserves_live_schedule_pauses(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.create_pause()
        await async_unload_entry(self.hass, Mock())
        self.hass.states.async_set("schedule.heat", "off")
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        self.calls.clear()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertIn("climate.room", await self.runtime.exclusions.async_load())
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertFalse(any(call[2]["entity_id"] == "climate.room" for call in self.calls))

    async def test_handover_is_recorded_before_actions_and_cleared_after_stop(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def service(_call):
            entered.set()
            await release.wait()

        self.hass.services.async_register("climate", "set_hvac_mode", service)
        await self.controller.async_activate(LEGACY)
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual(await self.runtime.handover.async_snapshot(), {
                "active": True, "legacy": list(LEGACY), "revision": 1,
            })
        finally:
            release.set()
            await self.controller.async_deactivate()
        self.assertEqual(await self.runtime.handover.async_snapshot(), {"active": False})

    async def test_reload_after_active_handover_requires_review_and_never_controls(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        self.calls.clear()
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])
        with self.assertRaisesRegex(ValueError, "earlier handover requires review"):
            await self.controller.async_activate(LEGACY)
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])

    async def test_home_assistant_restart_remembers_handover_without_actuating(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        await async_setup(self.hass, {})
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.calls.clear()

        @callback
        def capture(call):
            self.calls.append(call)

        self.hass.services.async_register("climate", "set_hvac_mode", capture)
        self.hass.services.async_register("climate", "set_temperature", capture)
        for entity_id in LEGACY:
            self.hass.states.async_set(entity_id, "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("timer.boost", "idle")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18, "hvac_action": "idle"})
        self.hass.states.async_set("climate.boiler", "off")
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.recovery_required)
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")

    async def restart_for_auto_recovery(
        self, *, schedule="on", legacy_on=False, target=True, startup_command=False, paused=False,
        legacy=LEGACY, startup_occupancy=False,
    ):
        await self.controller.async_activate(legacy)
        await self.hass.async_block_till_done()
        pause_schedule = await self.create_pause() if paused else None
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await async_setup(self.hass, {})
        if pause_schedule is not None:
            @callback
            def schedule_service(_call):
                return {"schedule.heat": pause_schedule}

            self.hass.services.async_register(
                "schedule", "get_schedule", schedule_service, supports_response=SupportsResponse.ONLY
            )
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.calls.clear()
        for index, entity_id in enumerate(LEGACY):
            self.hass.states.async_set(entity_id, "on" if legacy_on and index == 0 else "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", schedule)
        if target:
            self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("timer.boost", "idle")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.hass.states.async_set("climate.boiler", "heat")

        @callback
        def mode_service(call):
            self.calls.append((call.domain, call.service, dict(call.data)))
            state = self.hass.states.get(call.data["entity_id"])
            attributes = dict(state.attributes)
            if state.entity_id == "climate.room":
                attributes["hvac_action"] = "heating" if call.data["hvac_mode"] == "heat" else "off"
            self.hass.states.async_set(
                state.entity_id, call.data["hvac_mode"], attributes, context=call.context
            )

        self.hass.services.async_register("climate", "set_hvac_mode", mode_service)
        if startup_occupancy:
            @callback
            def occupancy_service(call):
                current = self.hass.states.get("input_boolean.occupied")
                if call.service == "toggle":
                    value = "off" if current.state == "on" else "on"
                else:
                    value = "on" if call.service == "turn_on" else "off"
                self.hass.states.async_set("input_boolean.occupied", value, context=call.context)

            for operation in ("turn_on", "turn_off", "toggle"):
                self.hass.services.async_register("input_boolean", operation, occupancy_service)
                await self.hass.services.async_call(
                    "input_boolean", operation,
                    {"entity_id": ["input_boolean.occupied"] if operation == "toggle" else "input_boolean.occupied"},
                    blocking=True,
                )
                await self.hass.async_block_till_done()
        if startup_command:
            await self.hass.services.async_call(
                "climate", "set_hvac_mode",
                {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
            )
            await self.hass.async_block_till_done()
            self.calls.clear()
        await self.hass.async_start()
        await self.hass.async_block_till_done()

    async def test_auto_recovery_rechecks_current_schedule_after_restart(self):
        await self.restart_for_auto_recovery(schedule="off")
        self.assertTrue(self.controller.enabled)
        self.assertFalse(self.controller.recovery_required)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")

    async def test_auto_recovery_accepts_explicit_occupancy_commands_during_startup(self):
        await self.restart_for_auto_recovery(schedule="off", startup_occupancy=True)
        self.assertTrue(self.controller.enabled)
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.recovery_required)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")

    async def test_handover_accepts_explicit_occupancy_command(self):
        @callback
        def occupancy_service(call):
            self.hass.states.async_set("input_boolean.occupied", "on", context=call.context)

        self.hass.services.async_register("input_boolean", "turn_on", occupancy_service)
        original_arm = self.runtime.handover.async_arm

        async def arm(*args, **kwargs):
            await original_arm(*args, **kwargs)
            await self.hass.services.async_call(
                "input_boolean", "turn_on", {"entity_id": "input_boolean.occupied"}, blocking=True,
            )
            await self.hass.async_block_till_done()

        with patch.object(self.runtime.handover, "async_arm", side_effect=arm):
            await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertFalse(self.controller.external_review_required)

    async def test_occupancy_commands_with_mixed_or_ambiguous_targets_still_require_review(self):
        self.controller._occupancy = "input_boolean.occupied"
        self.controller._relevant = {"input_boolean.occupied"}
        for handler in (self.controller._service_called, self.controller._handover_service_called):
            for data in (
                {"entity_id": ["input_boolean.occupied", "input_boolean.other"]},
                {"entity_id": "input_boolean.occupied", "area_id": "house"},
                {},
            ):
                with self.subTest(handler=handler.__name__, data=data):
                    self.controller._external_call_review = False
                    handler(Event("call_service", {
                        "domain": "input_boolean", "service": "turn_on", "service_data": data,
                    }))
                    self.assertTrue(self.controller.external_review_required)

    async def test_auto_recovery_supports_a_handover_without_legacy_automations(self):
        await self.restart_for_auto_recovery(schedule="off", legacy=())
        self.assertTrue(self.controller.enabled)
        self.assertEqual((await self.runtime.handover.async_snapshot())["legacy"], [])

    async def test_auto_recovery_preserves_live_pause_after_restart(self):
        await self.restart_for_auto_recovery(schedule="off", paused=True)
        self.assertTrue(self.controller.enabled)
        self.assertIn("climate.room", await self.runtime.exclusions.async_load())
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertFalse(any(call[2]["entity_id"] == "climate.room" for call in self.calls))

    async def test_auto_recovery_waits_for_interrupted_radiator_review_after_restart(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.runtime.handover.async_mark_recovery("climate.room")
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await async_setup(self.hass, {})
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.calls.clear()
        for entity_id in LEGACY:
            self.hass.states.async_set(entity_id, "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("timer.boost", "idle")
        self.hass.states.async_set("climate.room", "off", {"temperature": 21, "hvac_action": "off"})
        self.hass.states.async_set("climate.boiler", "off")

        @callback
        def capture(call):
            self.calls.append(call)

        self.hass.services.async_register("climate", "set_hvac_mode", capture)
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.hass.async_start()
            await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertIn("interrupted radiator recovery", self.controller.last_error)
        self.assertEqual(self.calls, [])

    async def test_auto_recovery_waits_for_disabled_original_automation(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(legacy_on=True, schedule="off")
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])
        self.hass.states.async_set(LEGACY[0], "off")
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_auto_recovery_waits_for_missing_input_then_retries(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(target=False, schedule="off")
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])
        self.hass.states.async_set("input_number.target", "21")
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_auto_recovery_preserves_external_command_observed_during_retry(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(target=False, schedule="off")
        entered = asyncio.Event()
        release = asyncio.Event()
        original_flush = self.runtime.transition_monitor.async_flush

        async def delayed_flush():
            entered.set()
            await release.wait()
            await original_flush()

        with patch.object(self.runtime.transition_monitor, "async_flush", side_effect=delayed_flush):
            self.hass.states.async_set("input_number.target", "21")
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_hvac_mode",
                {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
            )
            with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
                release.set()
                await self.hass.async_block_till_done()
            self.hass.states.async_set("input_number.target", "22")
            await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertIn("external control command", self.controller.last_error)
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")

    async def test_auto_recovery_pauses_for_external_command_during_startup(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(schedule="off", startup_command=True)
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertIn("external control command", self.controller.last_error)
        self.assertEqual(self.calls, [])

    async def test_auto_recovery_rejects_changed_configuration(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(target=False, schedule="off")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            await self.runtime.configuration.async_save(snapshot["configuration"], snapshot["revision"])
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            self.hass.states.async_set("input_number.target", "21")
            await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertIn("configuration changed", self.controller.last_error)
        self.assertEqual(self.calls, [])

    async def test_auto_recovery_retries_input_change_during_attempt(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(target=False, schedule="off")
        entered = asyncio.Event()
        release = asyncio.Event()
        original_resume = self.controller._resume_handover
        attempts = 0

        async def delayed_resume(*, automatic):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                entered.set()
                await release.wait()
                raise ValueError("Inputs changed during recovery")
            await original_resume(automatic=automatic)

        with patch.object(self.controller, "_resume_handover", side_effect=delayed_resume):
            self.hass.states.async_set("input_number.target", "21")
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("input_number.target", "22")
            await asyncio.sleep(0)
            with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
                release.set()
                await self.hass.async_block_till_done()
        self.assertGreaterEqual(attempts, 2)
        self.assertTrue(self.controller.enabled)

    async def test_unload_during_auto_recovery_prevents_actuation(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(target=False, schedule="off")
        entered = asyncio.Event()
        release = asyncio.Event()
        original_flush = self.runtime.transition_monitor.async_flush

        async def delayed_flush():
            entered.set()
            await release.wait()
            await original_flush()

        with patch.object(self.runtime.transition_monitor, "async_flush", side_effect=delayed_flush):
            self.hass.states.async_set("input_number.target", "21")
            await asyncio.wait_for(entered.wait(), 2)
            unload = asyncio.create_task(async_unload_entry(self.hass, Mock()))
            await asyncio.sleep(0)
            release.set()
            await unload
            await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])

    async def test_rollback_stops_pending_automatic_recovery(self):
        with self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"):
            await self.restart_for_auto_recovery(target=False, schedule="off")
        await self.controller.async_abandon_handover_after_review()
        self.hass.states.async_set("input_number.target", "21")
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.enabled)
        self.assertFalse(self.controller.recovery_required)
        self.assertEqual(await self.runtime.handover.async_snapshot(), {"active": False})
        self.assertEqual(self.calls, [])

    async def test_reviewed_handover_can_be_abandoned_without_equipment_actions(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        self.calls.clear()
        await self.controller.async_abandon_handover_after_review()
        self.assertFalse(self.controller.recovery_required)
        self.assertFalse(self.controller.enabled)
        self.assertEqual(await self.runtime.handover.async_snapshot(), {"active": False})
        self.assertEqual(self.calls, [])
        self.assertTrue(all(self.hass.states.get(entity_id).state == "off" for entity_id in LEGACY))
        with self.assertRaisesRegex(ValueError, "no handover requiring review"):
            await self.controller.async_abandon_handover_after_review()

    async def test_reviewed_handover_rechecks_schedule_before_resuming(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        self.hass.states.async_set("schedule.heat", "off")
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        self.calls.clear()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertFalse(self.controller.recovery_required)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")
        self.assertTrue((await self.runtime.handover.async_snapshot())["active"])

    async def test_new_command_during_recorded_handover_review_blocks_resume(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        entered = asyncio.Event()
        release = asyncio.Event()
        original_load = self.runtime.handover.async_load

        async def delayed_load():
            entered.set()
            await release.wait()
            return await original_load()

        @callback
        def no_op(_call):
            return None

        self.hass.services.async_register("climate", "manual_test", no_op)
        with patch.object(self.runtime.handover, "async_load", side_effect=delayed_load):
            resume = asyncio.create_task(self.controller.async_resume_handover_after_review())
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
            )
            release.set()
            with self.assertRaisesRegex(ValueError, "external control command requires review"):
                await resume
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)

    async def test_handover_recovery_rejects_enabled_legacy_or_changed_configuration(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        self.calls.clear()
        self.hass.states.async_set(LEGACY[0], "on")
        with self.assertRaisesRegex(ValueError, "must be present and disabled"):
            await self.controller.async_resume_handover_after_review()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])
        self.hass.states.async_set(LEGACY[0], "off")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(
                snapshot["configuration"], snapshot["revision"]
            )
            self.runtime.transition_monitor.update_configuration(saved)
        with self.assertRaisesRegex(ValueError, "configuration changed during handover"):
            await self.controller.async_resume_handover_after_review()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])

    async def test_stopping_during_handover_recovery_prevents_actions(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        self.calls.clear()
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.runtime.control_state.async_snapshot

        async def slow_snapshot():
            entered.set()
            await release.wait()
            return await original()

        with patch.object(self.runtime.control_state, "async_snapshot", side_effect=slow_snapshot):
            recovery = asyncio.create_task(self.controller.async_resume_handover_after_review())
            await asyncio.wait_for(entered.wait(), 2)
            stop = asyncio.create_task(self.controller.async_deactivate())
            await asyncio.sleep(0)
            release.set()
            with self.assertRaisesRegex(RuntimeError, "activation was cancelled"):
                await recovery
            await stop
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertTrue((await self.runtime.handover.async_snapshot())["active"])
        self.assertEqual(self.calls, [])

    async def test_handover_storage_failure_prevents_control(self):
        with patch.object(self.runtime.handover._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await self.controller.async_activate(LEGACY)
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        self.assertEqual(self.calls, [])

    async def test_failed_stop_write_leaves_active_handover_for_review(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        with patch.object(self.runtime.handover._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await self.controller.async_deactivate()
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.assertTrue(self.controller.recovery_required)

    async def test_requires_all_original_automations_to_be_disabled(self):
        self.hass.states.async_set(LEGACY[1], "on")
        with self.assertRaisesRegex(ValueError, "must be present and disabled"):
            await self.controller.async_activate(LEGACY)
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])
        self.hass.states.async_remove(LEGACY[1])
        with self.assertRaisesRegex(ValueError, "must be present and disabled"):
            await self.controller.async_activate(LEGACY)

    async def test_invalid_automation_ids_do_not_create_a_handover(self):
        for legacy in (
            (LEGACY[0], LEGACY[0], LEGACY[2]),
            (LEGACY[0], "climate.room", LEGACY[2]),
        ):
            with self.subTest(legacy=legacy), self.assertRaisesRegex(ValueError, "distinct automation"):
                await self.controller.async_activate(legacy)
        self.assertEqual(await self.runtime.handover.async_snapshot(), {"active": False})
        self.assertFalse(self.controller.recovery_required)
        self.assertEqual(self.calls, [])

    async def test_internal_activation_controls_radiator_and_boiler_then_schedule_stops_them(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)
        self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")
        await self.controller.async_deactivate()
        count = len(self.calls)
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.assertEqual(len(self.calls), count)
        self.assertTrue(all(self.hass.states.get(entity_id).state == "off" for entity_id in LEGACY))

    async def test_live_actions_are_recorded_without_needing_preview(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        live = [entry for entry in history if entry["mode"] == "live"]
        self.assertTrue(live)
        self.assertTrue(all(entry["status"] == "attempted" for entry in live))
        self.assertTrue(any(entry["entity_id"] == "climate.room" and entry["operation"] == "set_hvac_mode" for entry in live))
        await self.controller.async_deactivate()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        restored = self.hass.data["climate_control_center"].action_history.snapshot(datetime.now(timezone.utc))
        self.assertEqual(restored, history)

    async def test_history_write_failure_does_not_stop_equipment_control(self):
        history = self.runtime.action_history
        with (
            patch.object(history._store, "async_save", new=AsyncMock(side_effect=OSError("disk unavailable"))),
            self.assertLogs("custom_components.climate_control_center.action_history", level="ERROR"),
        ):
            await self.controller.async_activate(LEGACY)
            await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertTrue(self.controller.enabled)
        self.assertIn("disk unavailable", history.error)
        await history.async_flush()
        self.assertIsNone(history.error)

    async def test_live_preview_does_not_record_its_proposals_as_simulated(self):
        from custom_components.climate_control_center.planner import Plan
        from custom_components.climate_control_center.websocket import _preview

        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        proposed = Action("climate.room", "set_hvac_mode", "off")
        with patch("custom_components.climate_control_center.websocket.build_plan", return_value=Plan(actions=[proposed])):
            async with self.runtime.lock:
                preview = await _preview(self.hass, self.runtime)
        self.assertEqual(preview["actions"][0]["entity_id"], "climate.room")
        self.assertFalse(any(entry["mode"] == "simulation" for entry in preview["action_history"]))

    async def test_running_sensor_updates_controlled_boiler_demand(self):
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            configuration = snapshot["configuration"]
            configuration["rooms"][0]["running"] = "sensor.running"
            saved = await self.runtime.configuration.async_save(configuration, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.hass.states.async_set("sensor.running", "idle")
        self.hass.states.async_set("climate.boiler", "heat")
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")

        self.hass.states.async_set("sensor.running", "heat")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")

        self.hass.states.async_set("sensor.running", "unavailable")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")
        self.assertTrue(any("sensor.running" in issue and "assumed idle" in issue for issue in self.controller.issues))

    async def test_enabling_original_automation_stops_control_without_more_calls(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def blocking_service(call):
            self.calls.append((call.domain, call.service, dict(call.data)))
            entered.set()
            await release.wait()

        self.hass.services.async_register("climate", "set_hvac_mode", blocking_service)
        await self.controller.async_activate(LEGACY)
        await asyncio.wait_for(entered.wait(), 2)
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            self.hass.states.async_set(LEGACY[0], "on")
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        self.assertFalse(self.controller.enabled)
        release.set()
        await self.controller.async_deactivate()
        self.assertEqual(len(self.calls), 1)

    async def test_deactivation_cancels_in_progress_activation(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.runtime.control_state.async_snapshot

        async def slow_snapshot():
            entered.set()
            await release.wait()
            return await original()

        with patch.object(self.runtime.control_state, "async_snapshot", side_effect=slow_snapshot):
            activation = asyncio.create_task(self.controller.async_activate(LEGACY))
            await asyncio.wait_for(entered.wait(), 2)
            deactivation = asyncio.create_task(self.controller.async_deactivate())
            await asyncio.sleep(0)
            release.set()
            with self.assertRaisesRegex(RuntimeError, "activation was cancelled"):
                await activation
            await deactivation
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])

    async def test_configuration_change_during_handover_cancels_activation(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.runtime.handover.async_arm

        async def delayed_arm(legacy, revision):
            entered.set()
            await release.wait()
            await original(legacy, revision)

        with patch.object(self.runtime.handover, "async_arm", side_effect=delayed_arm):
            activation = asyncio.create_task(self.controller.async_activate(LEGACY))
            await asyncio.wait_for(entered.wait(), 2)
            async with self.runtime.lock:
                snapshot = await self.runtime.configuration.async_load()
                saved = await self.runtime.configuration.async_save(
                    snapshot["configuration"], snapshot["revision"]
                )
                self.runtime.transition_monitor.update_configuration(saved)
            release.set()
            with self.assertRaisesRegex(ValueError, "configuration changed during handover"):
                await activation
        self.assertFalse(self.controller.enabled)
        self.assertEqual(await self.runtime.handover.async_snapshot(), {"active": False})
        self.assertEqual(self.calls, [])

    async def test_cancelled_handover_write_is_recovered_as_uncertain(self):
        entered = asyncio.Event()
        original = self.runtime.handover._store.async_save

        async def save_then_wait(record):
            await original(record)
            entered.set()
            await asyncio.Event().wait()

        with patch.object(self.runtime.handover._store, "async_save", side_effect=save_then_wait):
            activation = asyncio.create_task(self.controller.async_activate(LEGACY))
            await asyncio.wait_for(entered.wait(), 2)
            activation.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await activation
        self.assertTrue(self.controller.recovery_required)
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.assertTrue(self.controller.recovery_required)

    async def test_excluded_radiator_keeps_manual_state_and_can_request_boiler(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in days}
        async with self.runtime.lock:
            await self.runtime.exclusions.async_exclude(
                "climate.room", "schedule.heat", schedule,
                timezone_name=self.hass.config.time_zone, now=datetime.now(timezone.utc),
            )
            self.runtime.transition_monitor.refresh()
            self.controller.request_evaluation()
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")
        self.hass.states.async_set(
            "climate.room", "off", {"temperature": 21, "hvac_action": "off"},
            context=Context(user_id="user"),
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")

    async def test_boost_end_turns_off_excluded_radiator_once_then_allows_manual_heat(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in days}
        async with self.runtime.lock:
            await self.runtime.exclusions.async_exclude(
                "climate.room", "schedule.heat", schedule,
                timezone_name=self.hass.config.time_zone, now=datetime.now(timezone.utc),
            )
            self.runtime.transition_monitor.refresh()
            self.controller.request_evaluation()
        await self.hass.async_block_till_done()
        self.hass.states.async_set("timer.boost", "active")
        await self.hass.async_block_till_done()
        self.hass.states.async_set("timer.boost", "idle")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        state = await self.runtime.control_state.async_snapshot()
        self.assertIsNone(state["boosts"]["climate.room"]["pending"])
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 21, "hvac_action": "heating"},
            context=Context(user_id="user"),
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")

    async def test_service_failure_is_reported_without_followup_actions(self):
        async def broken_service(_call):
            raise RuntimeError("device unavailable")

        self.hass.services.async_register("climate", "set_hvac_mode", broken_service)
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            await self.controller.async_activate(LEGACY)
            await self.hass.async_block_till_done()
        self.assertIn("device unavailable", self.controller.last_error)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")

    async def test_external_command_reporting_before_completion_keeps_control_paused(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.calls.clear()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delayed_service(call):
            state = self.hass.states.get("climate.room")
            self.hass.states.async_set(
                state.entity_id, state.state, dict(state.attributes), context=call.context
            )
            entered.set()
            await release.wait()
            self.hass.states.async_set(
                state.entity_id, "heat", dict(state.attributes), context=call.context
            )

        self.hass.services.async_register("climate", "manual_delayed", delayed_service)
        manual = asyncio.create_task(self.hass.services.async_call(
            "climate", "manual_delayed", {"entity_id": "climate.room"},
            context=Context(user_id="user"), blocking=True,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("schedule.heat", "off")
            await self.hass.async_block_till_done()
            self.assertEqual(self.calls, [])
            self.assertTrue(any("external control command" in issue for issue in self.controller.issues))
        finally:
            release.set()
            await manual
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        await self.controller.async_deactivate()
        with self.assertRaisesRegex(ValueError, "external control command requires review"):
            await self.controller.async_activate(LEGACY)

    async def test_direct_radiator_off_waits_for_next_day_schedule_on(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        manual = self.controller.manual_modes["climate.room"]
        zone = ZoneInfo(self.hass.config.time_zone)
        expected_resume_date = (
            datetime.fromisoformat(manual["at"]).astimezone(zone).date() + timedelta(days=1)
        ).isoformat()
        self.assertEqual(manual["resume_after"], expected_resume_date)
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.manual_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

        next_day_on = datetime.combine(
            date.fromisoformat(expected_resume_date), datetime.min.time(), tzinfo=zone,
        ) + timedelta(hours=6)
        next_day_off = next_day_on - timedelta(minutes=30)
        event = Mock(
            data={
                "entity_id": "schedule.heat",
                "old_state": State("schedule.heat", "on", last_changed=next_day_off - timedelta(minutes=1)),
                "new_state": State("schedule.heat", "off", last_changed=next_day_off),
            },
            time_fired=next_day_off,
            context=Context(),
        )
        self.controller._state_changed(event)
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.manual_modes)

        event = Mock(
            data={
                "entity_id": "schedule.heat",
                "old_state": State("schedule.heat", "off", last_changed=next_day_on - timedelta(minutes=1)),
                "new_state": State("schedule.heat", "on", last_changed=next_day_on),
            },
            time_fired=next_day_on,
            context=Context(),
        )
        self.controller._state_changed(event)
        await self.hass.async_block_till_done()
        self.assertNotIn("climate.room", self.controller.manual_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")

    async def test_direct_radiator_heat_outside_schedule_drives_boiler_after_review(self):
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "heat"},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "heat")
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_mode_report_is_accepted_even_if_service_later_fails(self):
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"].append({"name": "Other", "radiator": "climate.other", "heat_target": "input_number.other"})
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        self.hass.states.async_set("input_number.other", "21")
        self.hass.states.async_set("climate.other", "heat", {"temperature": 21, "hvac_action": "idle"})
        entered, release = asyncio.Event(), asyncio.Event()
        async def delayed_mode(call):
            if call.data["entity_id"] != "climate.room":
                state = self.hass.states.get(call.data["entity_id"])
                self.hass.states.async_set(
                    state.entity_id, call.data["hvac_mode"], dict(state.attributes), context=call.context,
                )
                return
            state = self.hass.states.get("climate.room")
            self.hass.states.async_set(state.entity_id, "off", dict(state.attributes), context=call.context)
            entered.set()
            await release.wait()
            raise RuntimeError("Climate mode command failed")

        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_hvac_mode", delayed_mode)
        command = asyncio.create_task(self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("climate.other", "off", {"temperature": 21, "hvac_action": "idle"})
            await self.hass.async_block_till_done()
            self.assertFalse(self.controller.external_review_required)
            self.assertFalse(self.controller.pending_modes)
            self.assertEqual(self.hass.states.get("climate.room").state, "off")
            self.assertEqual(self.hass.states.get("climate.other").state, "heat")
        finally:
            release.set()
            with self.assertRaisesRegex(RuntimeError, "Climate mode command failed"):
                await command
        self.assertFalse(self.controller.pending_modes)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(entry["status"] == "observed" and entry["entity_id"] == "climate.room" for entry in history))

    async def test_confirmed_manual_mode_survives_reload_and_requires_review_after_restart(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        await async_unload_entry(self.hass, Mock())
        self.hass.data["climate_control_center.boot_id"] = "0" * 32
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_mode_and_temperature_requests_do_not_overwrite_each_other(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_modes)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)

    async def test_manual_off_outside_schedule_stays_off_for_same_day_schedule_periods(self):
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertIn("climate.room", self.controller.manual_modes)

    async def test_direct_turn_off_and_turn_on_commands_are_scoped(self):
        @callback
        def turn(call):
            state = self.hass.states.get(call.data["entity_id"])
            mode = "heat" if call.service == "turn_on" else "off"
            self.hass.states.async_set(state.entity_id, mode, dict(state.attributes), context=call.context)

        self.hass.services.async_register("climate", "turn_on", turn)
        self.hass.services.async_register("climate", "turn_off", turn)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        for service, mode in (("turn_off", "off"), ("turn_on", "heat")):
            await self.hass.services.async_call("climate", service, {"entity_id": "climate.room"}, blocking=True)
            await self.hass.async_block_till_done()
            self.assertFalse(self.controller.external_review_required)
            self.assertEqual(self.hass.states.get("climate.room").state, mode)
            self.assertFalse(self.controller.pending_modes)
            self.assertEqual(self.hass.states.get("climate.room").state, mode)

    @without_state_reports
    async def test_boundary_during_pending_mode_does_not_create_late_override(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        self.hass.states.async_set("schedule.heat", "off")
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        await self.controller.async_resume_after_mode_review()
        await self.hass.async_block_till_done()
        self.assertNotIn("manual_modes", await self.runtime.handover.async_snapshot())
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")

    @without_state_reports
    async def test_pending_mode_survives_reload(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    @without_state_reports
    async def test_new_mode_during_review_remains_held_and_persisted(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        entered, release = asyncio.Event(), asyncio.Event()
        original_save = self.runtime.handover.async_set_mode_state

        async def delayed_save(pending, manual):
            if not pending:
                entered.set()
                await release.wait()
            await original_save(pending, manual)

        with patch.object(self.runtime.handover, "async_set_mode_state", side_effect=delayed_save):
            review = asyncio.create_task(self.controller.async_resume_after_mode_review())
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
            )
            release.set()
            with self.assertRaisesRegex(ValueError, "changed during mode review"):
                await review
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_modes["climate.room"]["mode"], "heat")
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_modes"]["climate.room"]["mode"], "heat")
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")

    async def test_unknown_schedule_does_not_silently_expire_manual_mode(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "off"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "unavailable")
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.pending_modes)
        self.hass.states.async_set("schedule.heat", "on")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        await self.controller.async_resume_after_mode_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")

    async def test_explicit_mode_request_is_not_global_review_when_schedule_unavailable(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "unavailable")
        await self.hass.async_block_till_done()

        await self.hass.services.async_call(
            "climate", "set_hvac_mode",
            {"entity_id": "climate.room", "hvac_mode": "off"},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()

        self.assertFalse(self.controller.external_review_required)
        self.assertEqual(self.controller.pending_modes["climate.room"]["mode"], "off")
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_external_multi_target_command_remains_paused_after_all_states_report(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.calls.clear()

        @callback
        def report_states(call):
            for entity_id in call.data["entity_id"]:
                state = self.hass.states.get(entity_id)
                self.hass.states.async_set(
                    entity_id, state.state, dict(state.attributes), context=call.context
                )

        self.hass.services.async_register("homeassistant", "manual_test", report_states)
        await self.hass.services.async_call(
            "homeassistant", "manual_test", {"entity_id": ["climate.room", "climate.boiler"]},
            context=Context(user_id="user"), blocking=True,
        )
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        self.assertTrue(any("external control command" in issue for issue in self.controller.issues))

    async def test_cancelled_complex_target_command_remains_paused(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.calls.clear()
        entered = asyncio.Event()

        async def delayed_service(_call):
            entered.set()
            await asyncio.Event().wait()

        self.hass.services.async_register("homeassistant", "manual_test", delayed_service)
        manual = asyncio.create_task(self.hass.services.async_call(
            "homeassistant", "manual_test", {"area_id": "some_area"},
            context=Context(user_id="user"), blocking=True,
        ))
        await asyncio.wait_for(entered.wait(), 2)
        manual.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await manual
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        self.assertTrue(any("external control command" in issue for issue in self.controller.issues))

    async def test_unrelated_helper_command_does_not_pause_control(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.calls.clear()

        @callback
        def no_op(_call):
            return None

        self.hass.services.async_register("input_boolean", "manual_test", no_op)
        await self.hass.services.async_call(
            "input_boolean", "manual_test", {"entity_id": "input_boolean.unrelated"},
            context=Context(user_id="user"), blocking=True,
        )
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")
        self.assertFalse(any("external control command" in issue for issue in self.controller.issues))

    async def test_unrelated_generic_light_and_group_commands_do_not_pause_or_log(self):
        self.hass.states.async_set(
            "group.loftoffice_automations", "on", {"entity_id": ["automation.loft_light", "automation.loft_fan"]},
        )
        self.hass.services.async_register("homeassistant", "toggle", lambda _call: None)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        for target in ("light.loft_office_lights", "group.loftoffice_automations", "climate.other_room"):
            await self.hass.services.async_call(
                "homeassistant", "toggle", {"entity_id": target}, blocking=True,
            )
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertEqual(self.controller.external_commands, [])
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        entries = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertFalse(any(entry["mode"] == "external" for entry in entries))

    async def test_stale_outside_command_review_does_not_release_pause(self):
        self.hass.services.async_register("climate", "manual_test", lambda _call: None)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        reviewed = self.controller.external_commands
        await self.hass.services.async_call(
            "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        with self.assertRaisesRegex(ValueError, "commands changed"):
            await self.controller.async_resume_after_external_review(expected_commands=reviewed)
        self.assertTrue(self.controller.external_review_required)

    async def test_unrelated_light_command_during_handover_does_not_block_control(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.runtime.handover.async_arm

        async def delayed_arm(legacy, revision):
            entered.set()
            await release.wait()
            await original(legacy, revision)

        self.hass.services.async_register("homeassistant", "toggle", lambda _call: None)
        with patch.object(self.runtime.handover, "async_arm", side_effect=delayed_arm):
            activation = asyncio.create_task(self.controller.async_activate(LEGACY))
            await asyncio.wait_for(entered.wait(), 2)
            try:
                await self.hass.services.async_call(
                    "homeassistant", "toggle", {"entity_id": "light.loft_office_lights"}, blocking=True,
                )
            finally:
                release.set()
            await activation
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertFalse(self.controller.external_review_required)

    async def test_generic_mixed_or_group_target_containing_configured_entity_requires_review(self):
        self.hass.states.async_set("group.climate", "on", {"entity_id": ["climate.room", "light.other"]})
        self.hass.states.async_set("group.nested", "on", {"entity_id": ["group.climate"]})
        self.hass.services.async_register("homeassistant", "toggle", lambda _call: None)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        for target in (["light.other", "climate.room"], "group.nested", "group.missing", "all"):
            with self.subTest(target=target):
                await self.hass.services.async_call(
                    "homeassistant", "toggle", {"entity_id": target}, blocking=True,
                )
                await self.hass.async_block_till_done()
                self.assertTrue(self.controller.external_review_required)
                await self.controller.async_resume_after_external_review()
                await self.hass.async_block_till_done()

    async def test_external_target_report_is_accepted_even_if_service_later_fails(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)
            entered.set()
            await release.wait()
            raise RuntimeError("External service failed after reporting its state")

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        command = asyncio.create_task(self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 20},
            context=Context(user_id="user"), blocking=True,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("schedule.heat", "off")
            await self.hass.async_block_till_done()
            self.assertEqual(self.hass.states.get("input_number.target").state, "20")
            self.assertFalse(self.controller.external_review_required)
            self.assertFalse(self.controller.pending_targets)
            self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)
        finally:
            release.set()
            with self.assertRaisesRegex(RuntimeError, "External service failed"):
                await command
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(entry["status"] == "observed" and entry["entity_id"] == "input_number.target" for entry in history))

    async def test_direct_target_survives_older_inflight_controller_temperature(self):
        entered, release = asyncio.Event(), asyncio.Event()

        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        async def set_temperature(call):
            if call.data["temperature"] == 22:
                entered.set()
                await release.wait()
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, "temperature": call.data["temperature"]},
                context=call.context,
            )

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        self.hass.states.async_set("input_number.target", "22")
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 17},
                context=Context(user_id="user"), blocking=True,
            )
        finally:
            release.set()
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 17)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 17)

    async def test_later_outside_report_prevents_automatic_target_repair(self):
        entered, release = asyncio.Event(), asyncio.Event()

        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        async def set_temperature(call):
            if call.data["temperature"] == 22:
                entered.set()
                await release.wait()
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, "temperature": call.data["temperature"]},
                context=call.context,
            )

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        self.hass.states.async_set("input_number.target", "22")
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 17},
                context=Context(user_id="user"), blocking=True,
            )
            state = self.hass.states.get("climate.room")
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, "temperature": 20},
                context=Context(user_id="user"),
            )
            async def wait_for_mismatch():
                while "input_number.target" not in self.controller._target_report_mismatches:
                    await asyncio.sleep(0)
            await asyncio.wait_for(wait_for_mismatch(), 2)
        finally:
            release.set()
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertIn("input_number.target", self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 22)
        state = self.hass.states.get("climate.room")
        self.hass.states.async_set(
            state.entity_id, state.state, {**state.attributes, "temperature": 17},
            context=Context(user_id="user"),
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 17)

    @without_state_reports
    async def test_review_can_retry_or_accept_reported_direct_target(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", lambda _call: None)
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 17},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        pending = self.controller.pending_targets
        with self.assertRaisesRegex(ValueError, "reported target changed"):
            await self.controller.async_resume_after_target_review(
                expected=pending, resolution="reported", reported=19,
            )
        self.assertEqual(self.controller.pending_targets, pending)
        await self.controller.async_resume_after_target_review(
            expected=pending, resolution="reported", reported=21,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)

        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 17},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        pending = self.controller.pending_targets
        with self.assertRaisesRegex(ValueError, "requested target is not confirmed"):
            await self.controller.async_resume_after_target_review(
                expected=pending, resolution="retry", reported=21,
            )
        self.assertEqual(self.controller.pending_targets, pending)

        @callback
        def set_temperature(call):
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, "temperature": call.data["temperature"]},
                context=call.context,
            )

        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        await self.controller.async_resume_after_target_review(
            expected=pending, resolution="retry", reported=21,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 17)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 17)

    @without_state_reports
    async def test_new_target_during_review_retry_remains_held(self):
        entered, release = asyncio.Event(), asyncio.Event()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", lambda _call: None)
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 17},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        pending = self.controller.pending_targets

        async def set_temperature(call):
            if call.data["temperature"] == 17:
                entered.set()
                await release.wait()
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, "temperature": call.data["temperature"]},
                context=call.context,
            )

        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        review = asyncio.create_task(self.controller.async_resume_after_target_review(
            expected=pending, resolution="retry", reported=21,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19},
                blocking=True,
            )
        finally:
            release.set()
        with self.assertRaisesRegex(ValueError, "changed during target review"):
            await review
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_targets["input_number.target"]["value"], 19)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)

    @without_state_reports
    async def test_target_review_explains_helper_command_pause_and_preserves_target(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", lambda _call: None)
        self.hass.services.async_register("input_number", "decrement", lambda _call: None)
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 17},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        pending = self.controller.pending_targets
        await self.hass.services.async_call(
            "input_number", "decrement", {"entity_id": "input_number.target"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        for resolution in ("retry", "reported"):
            with self.subTest(resolution=resolution):
                with self.assertRaisesRegex(ValueError, "Review outside commands before resolving targets"):
                    await self.controller.async_resume_after_target_review(
                        expected=pending, resolution=resolution, reported=21,
                    )
                self.assertEqual(self.controller.pending_targets, pending)
                self.assertTrue(self.controller.external_review_required)
        await self.controller.async_resume_after_external_review(
            expected_commands=self.controller.external_commands,
        )
        await self.controller.async_resume_after_target_review(
            expected=pending, resolution="reported", reported=21,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)

    @without_state_reports
    async def test_review_resolves_an_unconfirmed_helper_target(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("input_number", "set_value", lambda _call: None)
        await self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 17},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        pending = self.controller.pending_targets
        with self.assertRaisesRegex(ValueError, "requested target is not confirmed"):
            await self.controller.async_resume_after_target_review(
                expected=pending, resolution="retry", reported=21,
            )
        self.assertEqual(self.controller.pending_targets, pending)
        self.controller._pending_modes["climate.room"] = {
            "mode": "heat", "schedule": "schedule.heat", "at": datetime.now(timezone.utc).isoformat(),
        }
        with self.assertRaisesRegex(ValueError, "pending mode changes"):
            await self.controller.async_resume_after_target_review(
                expected=pending, resolution="reported", reported=21,
            )
        self.controller._pending_modes.clear()
        self.controller._recovery_holds.add("climate.room")
        with self.assertRaisesRegex(ValueError, "interrupted recovery"):
            await self.controller.async_resume_after_target_review(
                expected=pending, resolution="retry", reported=21,
            )
        self.controller._recovery_holds.clear()
        self.assertEqual(self.controller.pending_targets, pending)
        await self.controller.async_resume_after_target_review(
            expected=pending, resolution="reported", reported=21,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)

    @without_state_reports
    async def test_direct_temperature_is_held_then_synchronized_to_helper(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 19)
        self.assertEqual(self.hass.states.get("input_number.target").state, "21")
        self.assertEqual(self.controller.pending_targets["input_number.target"]["source"], "climate.room")
        await self.controller.async_resume_after_target_review()
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 19)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 19)
        self.assertFalse(self.controller.pending_targets)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            entry["mode"] == "external" and entry["status"] == "requested"
            and entry["entity_id"] == "climate.room" and entry["value"] == 19
            for entry in history
        ))

    async def test_failed_automatic_helper_sync_stays_held_and_reports_error(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def set_temperature(call):
            state = self.hass.states.get("climate.room")
            self.hass.states.async_set(
                state.entity_id, state.state, {**state.attributes, "temperature": call.data["temperature"]},
                context=call.context,
            )
            entered.set()
            await release.wait()
            raise RuntimeError("Climate command failed")

        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            command = asyncio.create_task(self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19},
                blocking=True,
            ))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await self.hass.async_block_till_done()
                self.assertIn("input_number.target", self.controller.pending_targets)
                self.assertEqual(self.hass.states.get("input_number.target").state, "21")
                self.assertTrue(any("automatic acceptance is waiting" in issue for issue in self.controller.issues))
            finally:
                release.set()
                with self.assertRaisesRegex(RuntimeError, "Climate command failed"):
                    await command
        await self.hass.async_block_till_done()
        self.assertIn("input_number.target", self.controller.pending_targets)

    async def test_direct_temperature_hold_survives_reload_and_helper_failure(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            await self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19},
                blocking=True,
            )
            await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_targets["input_number.target"]["source"], "climate.room")
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            with self.assertRaisesRegex(ValueError, "target helper could not be updated"):
                await self.controller.async_resume_after_target_review()
        self.assertIn("input_number.target", self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 19)

    async def test_new_direct_target_during_automatic_sync_wins(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def set_value(call):
            if call.data["value"] == 19:
                entered.set()
                await release.wait()
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19}, blocking=True,
        )
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 20}, blocking=True,
            )
        finally:
            release.set()
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 20)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        observed = [item["value"] for item in history if item["status"] == "observed" and item["entity_id"] == "climate.room"]
        self.assertIn(20, observed)
        self.assertNotIn(19, observed)

    @without_state_reports
    async def test_newer_helper_target_supersedes_direct_climate_target(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19},
            blocking=True,
        )
        await self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 20},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertNotIn("source", self.controller.pending_targets["input_number.target"])
        await self.controller.async_resume_after_target_review()
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 20)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)

    @without_state_reports
    async def test_new_direct_target_during_helper_sync_remains_held(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def set_value(call):
            entered.set()
            await release.wait()
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 19}, blocking=True,
        )
        await self.hass.async_block_till_done()
        review = asyncio.create_task(self.controller.async_resume_after_target_review())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "set_temperature", {"entity_id": "climate.room", "temperature": 20}, blocking=True,
            )
        finally:
            release.set()
        with self.assertRaisesRegex(ValueError, "changed during target review"):
            await review
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_targets["input_number.target"]["value"], 20)
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_targets"]["input_number.target"]["value"], 20)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)
        await self.controller.async_resume_after_target_review()
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 20)

    async def test_external_target_holds_only_affected_room_until_review(self):
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"].append({
                "name": "Other", "radiator": "climate.other", "heat_target": "input_number.other",
            })
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        self.hass.states.async_set("input_number.other", "21")
        self.hass.states.async_set("climate.other", "off", {"temperature": 18, "hvac_action": "idle"})
        entered, release = asyncio.Event(), asyncio.Event()

        async def set_value(call):
            entered.set()
            await release.wait()
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        command = asyncio.create_task(self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 20},
            context=Context(user_id="user"), blocking=True,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("climate.other", "off", {"temperature": 21, "hvac_action": "idle"})
            await self.hass.async_block_till_done()
            self.assertFalse(self.controller.external_review_required)
            self.assertEqual(self.hass.states.get("climate.other").state, "heat")
            self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)
            with self.assertRaisesRegex(ValueError, "not confirmed"):
                await self.controller.async_resume_after_target_review()
        finally:
            release.set()
            await command
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            entry["mode"] == "external" and entry["status"] == "requested"
            and entry["entity_id"] == "input_number.target" and entry["value"] == 20
            for entry in history
        ))

    @without_state_reports
    async def test_pending_external_target_survives_reload(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 20},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await self.hass.async_block_till_done()
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertIn("input_number.target", self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)
        await self.controller.async_resume_after_target_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 20)

    async def test_window_safety_shutdown_is_not_blocked_by_pending_target(self):
        self.hass.states.async_set("binary_sensor.window", "off")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"][0]["window"] = "binary_sensor.window"
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("input_number", "set_value", lambda _call: None)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 20}, blocking=True,
        )
        self.hass.states.async_set(
            "binary_sensor.window", "on",
            timestamp=(datetime.now(timezone.utc) - timedelta(minutes=6)).timestamp(),
        )
        await self.hass.async_block_till_done()
        self.assertIn("input_number.target", self.controller.pending_targets)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    @without_state_reports
    async def test_window_safety_shutdown_is_not_blocked_by_pending_mode(self):
        self.hass.states.async_set("binary_sensor.window", "off")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"][0]["window"] = "binary_sensor.window"
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
        )
        self.hass.states.async_set(
            "binary_sensor.window", "on",
            timestamp=(datetime.now(timezone.utc) - timedelta(minutes=6)).timestamp(),
        )
        await self.hass.async_block_till_done()
        self.assertIn("climate.room", self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    @without_state_reports
    async def test_new_target_during_review_remains_held_and_persisted(self):
        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 20}, blocking=True,
        )
        await self.hass.async_block_till_done()
        entered, release = asyncio.Event(), asyncio.Event()
        original_save = self.runtime.handover.async_set_pending_targets

        async def delayed_save(targets):
            if not targets:
                entered.set()
                await release.wait()
            await original_save(targets)

        with patch.object(self.runtime.handover, "async_set_pending_targets", side_effect=delayed_save):
            review = asyncio.create_task(self.controller.async_resume_after_target_review())
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "input_number", "set_value", {"entity_id": "input_number.target", "value": 19}, blocking=True,
            )
            release.set()
            with self.assertRaisesRegex(ValueError, "changed during target review"):
                await review
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.pending_targets["input_number.target"]["value"], 19)
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_targets"]["input_number.target"]["value"], 19)
        self.assertEqual(self.hass.states.get("climate.room").attributes["temperature"], 21)

    async def test_radiator_temperature_sync_does_not_pause_when_target_is_unconfigured(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("number", "set_value", lambda _call: None)
        self.hass.services.async_register("select", "select_option", lambda _call: None)
        await self.hass.services.async_call(
            "number", "set_value", {"value": 20},
            target={"entity_id": ["number.b1_radiator_external_temperature_input"]}, blocking=True,
        )
        await self.hass.services.async_call(
            "select", "select_option",
            {"entity_id": "select.radiator_temperature_source", "option": "remote_temperature"},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.controller.external_review_required)
        self.assertEqual(self.controller.external_commands, [])

    async def test_review_identifies_flagged_service_and_persists_metadata(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("climate", "manual_test", lambda _call: None)
        await self.hass.services.async_call(
            "climate", "manual_test", {"entity_id": "climate.room", "value": "not recorded"},
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.external_review_required)
        command = self.controller.external_commands[-1]
        self.assertEqual(command["service"], "climate.manual_test")
        self.assertEqual(command["targets"], "entity_id: climate.room")
        self.assertNotIn("not recorded", str(command))
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        external = [entry for entry in history if entry["mode"] == "external"]
        self.assertEqual(len(external), 1)
        self.assertEqual(external[0]["operation"], "climate.manual_test")
        self.assertEqual(external[0]["entity_id"], "entity_id: climate.room")
        self.assertNotIn("not recorded", str(external))
        await self.controller.async_resume_after_external_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.controller.external_commands, [])
        await self.controller.async_deactivate()
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        restored = self.hass.data["climate_control_center"].action_history.snapshot(datetime.now(timezone.utc))
        self.assertIn(external[0], restored)

    async def test_review_shows_ambiguous_device_target(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("number", "set_value", lambda _call: None)
        await self.hass.services.async_call(
            "number", "set_value", {"device_id": "device_1", "value": 20}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.external_review_required)
        self.assertEqual(self.controller.external_commands[-1]["targets"], "device_id: device_1")

    async def test_review_resumes_control_after_external_command_finishes(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.calls.clear()

        @callback
        def no_op(_call):
            return None

        self.hass.services.async_register("climate", "manual_test", no_op)
        await self.hass.services.async_call(
            "climate", "manual_test", {"entity_id": "climate.room"},
            context=Context(user_id="user"), blocking=True,
        )
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        await self.controller.async_resume_after_external_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.boiler").state, "off")
        self.assertFalse(any("external control command" in issue for issue in self.controller.issues))
        with self.assertRaisesRegex(ValueError, "no active external-command pause"):
            await self.controller.async_resume_after_external_review()

    async def test_new_command_during_review_requires_review_again(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()

        @callback
        def no_op(_call):
            return None

        self.hass.services.async_register("climate", "manual_test", no_op)

        async def manual_call():
            await self.hass.services.async_call(
                "climate", "manual_test", {"entity_id": "climate.room"},
                context=Context(user_id="user"), blocking=True,
            )

        await manual_call()
        await self.hass.async_block_till_done()
        entered = asyncio.Event()
        release = asyncio.Event()
        original = self.runtime.transition_monitor.async_flush

        async def slow_flush():
            entered.set()
            await release.wait()
            await original()

        with patch.object(self.runtime.transition_monitor, "async_flush", side_effect=slow_flush):
            review = asyncio.create_task(self.controller.async_resume_after_external_review())
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await manual_call()
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "changed during review"):
                await review
        self.calls.clear()
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        await self.controller.async_resume_after_external_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_simulation_manual_command_finishes_before_activation(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def set_value(call):
            entered.set()
            await release.wait()
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        manual = asyncio.create_task(self.controller.async_manual_action(
            Action("input_number.target", "set_value", 22), Context(user_id="user")
        ))
        await asyncio.wait_for(entered.wait(), 2)
        activation = asyncio.create_task(self.controller.async_activate(LEGACY))
        await asyncio.sleep(0)
        self.assertFalse(self.controller.enabled)
        release.set()
        await manual
        await activation
        self.assertTrue(self.controller.enabled)
        self.assertEqual(self.hass.states.get("input_number.target").state, "22")

    async def test_cancelled_simulation_command_blocks_future_activation(self):
        entered = asyncio.Event()

        async def set_value(_call):
            entered.set()
            await asyncio.Event().wait()

        self.hass.services.async_register("input_number", "set_value", set_value)
        manual = asyncio.create_task(self.controller.async_manual_action(
            Action("input_number.target", "set_value", 22), Context(user_id="user")
        ))
        await asyncio.wait_for(entered.wait(), 2)
        manual.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await manual
        with self.assertRaisesRegex(ValueError, "external control command requires review"):
            await self.controller.async_activate(LEGACY)
        self.assertFalse(self.controller.enabled)
        self.assertIn("interrupted", self.controller.last_error)
        await self.controller.async_review_before_activation()
        await self.controller.async_activate(LEGACY)
        self.assertTrue(self.controller.enabled)

    async def test_new_command_during_inactive_review_requires_another_review(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        original_flush = self.runtime.transition_monitor.async_flush

        async def delayed_flush():
            entered.set()
            await release.wait()
            await original_flush()

        @callback
        def no_op(_call):
            return None

        self.controller._external_call_review = True
        self.hass.services.async_register("climate", "manual_test", no_op)
        with patch.object(self.runtime.transition_monitor, "async_flush", side_effect=delayed_flush):
            review = asyncio.create_task(self.controller.async_review_before_activation())
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
            )
            release.set()
            with self.assertRaisesRegex(ValueError, "new command occurred during review"):
                await review
        self.assertTrue(self.controller.external_review_required)

    async def test_manual_target_command_is_serialized_and_preserves_user_context(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.calls.clear()
        entered = asyncio.Event()
        release = asyncio.Event()
        contexts = []

        async def set_value(call):
            contexts.append(call.context)
            entered.set()
            await release.wait()
            self.hass.states.async_set(
                call.data["entity_id"], str(call.data["value"]), context=call.context
            )

        self.hass.services.async_register("input_number", "set_value", set_value)
        user = Context(user_id="user")
        manual = asyncio.create_task(self.controller.async_manual_action(
            Action("input_number.target", "set_value", 22), user,
        ))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("schedule.heat", "off")
            for _ in range(10):
                await asyncio.sleep(0)
            self.assertEqual(self.calls, [])
        finally:
            release.set()
            await manual
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("input_number.target").state, "22")
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(contexts[0].user_id, "user")
        self.assertEqual(contexts[0].parent_id, user.id)
        self.assertNotEqual(contexts[0].id, user.id)
        self.assertFalse(any("external control command" in issue for issue in self.controller.issues))

    async def test_manual_boost_and_invalid_commands(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        context = Context(user_id="user")

        @callback
        def timer_service(call):
            state = "active" if call.service == "start" else "idle"
            self.hass.states.async_set(call.data["entity_id"], state, context=call.context)

        self.hass.services.async_register("timer", "start", timer_service)
        self.hass.services.async_register("timer", "cancel", timer_service)
        await self.controller.async_manual_action(Action("timer.boost", "start"), context)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("timer.boost").state, "active")
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        await self.controller.async_manual_action(Action("timer.boost", "cancel"), context)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("timer.boost").state, "idle")
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        for action in (
            Action("input_number.other", "set_value", 20),
            Action("input_number.target", "set_value", float("nan")),
            Action("timer.boost", "start", 10),
            Action("climate.room", "set_hvac_mode", "off"),
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                await self.controller.async_manual_action(action, context)
        with self.assertRaisesRegex(ValueError, "user context"):
            await self.controller.async_manual_action(Action("timer.boost", "start"), Context())
        self.assertFalse(any("external control command" in issue for issue in self.controller.issues))

    async def test_failed_manual_command_pauses_until_reviewed(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()

        async def broken_service(_call):
            raise RuntimeError("helper unavailable")

        self.hass.services.async_register("input_number", "set_value", broken_service)
        with self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "helper unavailable"):
                await self.controller.async_manual_action(
                    Action("input_number.target", "set_value", 22), Context(user_id="user")
                )
        self.calls.clear()
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        self.assertTrue(any("external control command" in issue for issue in self.controller.issues))

    async def test_cancelled_manual_command_pauses_until_reviewed(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        entered = asyncio.Event()

        async def delayed_service(_call):
            entered.set()
            await asyncio.Event().wait()

        self.hass.services.async_register("input_number", "set_value", delayed_service)
        manual = asyncio.create_task(self.controller.async_manual_action(
            Action("input_number.target", "set_value", 22), Context(user_id="user")
        ))
        await asyncio.wait_for(entered.wait(), 2)
        manual.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await manual
        self.calls.clear()
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.calls, [])
        self.assertTrue(any("external control command" in issue for issue in self.controller.issues))

    async def test_deactivation_waits_for_inflight_manual_command(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delayed_service(_call):
            entered.set()
            await release.wait()

        self.hass.services.async_register("input_number", "set_value", delayed_service)
        manual = asyncio.create_task(self.controller.async_manual_action(
            Action("input_number.target", "set_value", 22), Context(user_id="user")
        ))
        await asyncio.wait_for(entered.wait(), 2)
        stop = asyncio.create_task(self.controller.async_deactivate())
        await asyncio.sleep(0)
        self.assertFalse(self.controller.enabled)
        self.assertFalse(stop.done())
        release.set()
        await manual
        await stop
        self.assertFalse(self.controller.enabled)

    async def test_restore_waits_for_inflight_manual_command_before_enabling_automations(self):
        self.hass.states.async_set(LEGACY[0], "on")
        restored = []

        @callback
        def turn_off(call):
            for entity_id in call.data["entity_id"]:
                self.hass.states.async_set(entity_id, "off")

        @callback
        def turn_on(call):
            restored.extend(call.data["entity_id"])
            for entity_id in call.data["entity_id"]:
                self.hass.states.async_set(entity_id, "on")

        self.hass.services.async_register("automation", "turn_off", turn_off)
        self.hass.services.async_register("automation", "turn_on", turn_on)
        await self.controller.async_activate(LEGACY, disable_legacy=True)
        await self.hass.async_block_till_done()
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_service(_call):
            entered.set()
            await release.wait()

        self.hass.services.async_register("input_number", "set_value", delayed_service)
        manual = asyncio.create_task(self.controller.async_manual_action(
            Action("input_number.target", "set_value", 22), Context(user_id="user")
        ))
        await asyncio.wait_for(entered.wait(), 2)
        stop = asyncio.create_task(self.controller.async_stop_and_restore())
        await asyncio.sleep(0)
        self.assertFalse(self.controller.enabled)
        self.assertEqual(restored, [])
        self.assertFalse(stop.done())
        release.set()
        await manual
        await stop
        self.assertEqual(restored, [LEGACY[0]])

    async def test_frost_target_report_during_recovery_does_not_interrupt_or_change_target(self):
        self.hass.states.async_set(
            "climate.room", "heat",
            {"temperature": 21, "temperature_unit": "\u00b0C", "hvac_action": "idle", "current_temperature": 18}
        )
        self.hass.states.async_set("sensor.running", "idle")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"][0]["running"] = "sensor.running"
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()

        async def delay():
            await self.hass.async_block_till_done()
            state = self.hass.states.get("climate.room")
            self.hass.states.async_set(
                state.entity_id, "off", {**state.attributes, "temperature": 7},
            )
            await self.hass.async_block_till_done()

        with (
            patch("custom_components.climate_control_center.planner.radiator_recovery_needed", return_value=True),
            patch("custom_components.climate_control_center.executor._recovery_delay", delay),
        ):
            await self.controller.async_activate(LEGACY)
            await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(float(self.hass.states.get("input_number.target").state), 21)
        self.assertFalse(self.controller.pending_targets)
        self.assertFalse(self.controller.recovery_holds)
        self.assertNotIn("pending_recovery", await self.runtime.handover.async_snapshot())

    async def test_interrupted_recovery_does_not_immediately_reenable_radiator(self):
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 21, "hvac_action": "idle", "current_temperature": 18}
        )
        self.hass.states.async_set("sensor.running", "idle")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"][0]["running"] = "sensor.running"
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delay():
            entered.set()
            await release.wait()

        @callback
        def no_op(_call):
            return None

        self.hass.services.async_register("homeassistant", "turn_off", no_op)
        with (
            patch("custom_components.climate_control_center.planner.radiator_recovery_needed", return_value=True),
            patch("custom_components.climate_control_center.executor._recovery_delay", delay),
            self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"),
        ):
            await self.controller.async_activate(LEGACY)
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "homeassistant", "turn_off", {"entity_id": "climate.room"},
                context=Context(user_id="user"), blocking=True,
            )
            await asyncio.sleep(0)
            release.set()
            await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertTrue(any("recovery was interrupted" in issue for issue in self.controller.issues))
        record = await self.runtime.handover.async_snapshot()
        self.assertEqual(record["pending_recovery"], "climate.room")
        state = self.hass.states.get("climate.room")
        with self.assertRaisesRegex(ValueError, "Review outside commands"):
            await self.controller.async_release_recovery_after_review(
                state.entity_id, state.state, state.last_updated.isoformat(),
            )
        await self.controller.async_resume_after_external_review()
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        state = self.hass.states.get("climate.room")
        await self.controller.async_release_recovery_after_review(
            state.entity_id, state.state, state.last_updated.isoformat(),
        )
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertFalse(self.controller.recovery_holds)
        self.assertNotIn("pending_recovery", await self.runtime.handover.async_snapshot())

    async def test_recovery_review_keeps_hold_when_state_changes(self):
        self.hass.states.async_set("schedule.heat", "off")
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.runtime.handover.async_mark_recovery("climate.room")
        self.controller._recovery_holds.add("climate.room")
        state = self.hass.states.get("climate.room")
        original_updated = state.last_updated.isoformat()
        self.hass.states.async_set("climate.room", "off", {"temperature": 7})
        await self.hass.async_block_till_done()
        with self.assertRaisesRegex(ValueError, "state changed"):
            await self.controller.async_release_recovery_after_review(
                "climate.room", "off", original_updated,
            )
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_recovery"], "climate.room")

        state = self.hass.states.get("climate.room")
        clear = self.runtime.handover.async_clear_recovery

        async def change_during_save(entity_id):
            await clear(entity_id)
            self.hass.states.async_set("climate.room", "off", {"temperature": 8})
            await asyncio.sleep(0)

        with patch.object(self.runtime.handover, "async_clear_recovery", change_during_save):
            with self.assertRaisesRegex(ValueError, "Control changed"):
                await self.controller.async_release_recovery_after_review(
                    state.entity_id, state.state, state.last_updated.isoformat(),
                )
        self.assertTrue(self.controller.enabled)
        self.assertIn("climate.room", self.controller.recovery_holds)
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_recovery"], "climate.room")

    async def test_cancelled_recovery_review_preserves_the_recorded_hold(self):
        self.hass.states.async_set("schedule.heat", "off")
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.runtime.handover.async_mark_recovery("climate.room")
        self.controller._recovery_holds.add("climate.room")
        state = self.hass.states.get("climate.room")
        clear = self.runtime.handover.async_clear_recovery
        entered, finish = asyncio.Event(), asyncio.Event()

        async def delayed_clear(entity_id):
            entered.set()
            await finish.wait()
            await clear(entity_id)

        with patch.object(self.runtime.handover, "async_clear_recovery", delayed_clear):
            task = asyncio.create_task(self.controller.async_release_recovery_after_review(
                state.entity_id, state.state, state.last_updated.isoformat(),
            ))
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIn("climate.room", self.controller.recovery_holds)
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_recovery"], "climate.room")

    async def test_radiator_recovery_is_recorded_before_turn_off_and_survives_reload(self):
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 21, "hvac_action": "idle", "current_temperature": 18}
        )
        self.hass.states.async_set("sensor.running", "idle")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"][0]["running"] = "sensor.running"
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delay():
            entered.set()
            await release.wait()

        with (
            patch("custom_components.climate_control_center.planner.radiator_recovery_needed", return_value=True),
            patch("custom_components.climate_control_center.executor._recovery_delay", delay),
            self.assertLogs("custom_components.climate_control_center.controller", level="WARNING"),
        ):
            await self.controller.async_activate(LEGACY)
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual((await self.runtime.handover.async_snapshot())["pending_recovery"], "climate.room")
            unload = asyncio.create_task(async_unload_entry(self.hass, Mock()))
            await asyncio.sleep(0)
            release.set()
            await unload
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, "interrupted radiator recovery"):
            await self.controller.async_resume_handover_after_review()
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])
        state = self.hass.states.get("climate.room")
        await self.controller.async_release_recovery_after_review(
            state.entity_id, state.state, state.last_updated.isoformat(),
        )
        self.assertNotIn("pending_recovery", await self.runtime.handover.async_snapshot())
        self.assertFalse(self.controller.enabled)
        await self.controller.async_resume_handover_after_review()
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.enabled)

    async def test_failed_radiator_recovery_remains_held_and_recorded(self):
        self.hass.states.async_set(
            "climate.room", "heat", {"temperature": 21, "hvac_action": "idle", "current_temperature": 18}
        )
        self.hass.states.async_set("sensor.running", "idle")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            config = snapshot["configuration"]
            config["rooms"][0]["running"] = "sensor.running"
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()

        async def failing_mode(call):
            self.hass.states.async_set(
                call.data["entity_id"], "off", {"temperature": 21, "hvac_action": "off"},
                context=call.context,
            )
            raise RuntimeError("Device did not confirm")

        self.hass.services.async_register("climate", "set_hvac_mode", failing_mode)
        with (
            patch("custom_components.climate_control_center.planner.radiator_recovery_needed", return_value=True),
            self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"),
        ):
            await self.controller.async_activate(LEGACY)
            await self.hass.async_block_till_done()
        self.assertEqual((await self.runtime.handover.async_snapshot())["pending_recovery"], "climate.room")
        self.assertIn("climate.room", self.controller.recovery_holds)
        self.hass.states.async_set("input_number.target", "22")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")

    async def test_multisplit_control_honors_manual_ac_override_and_helper_reset(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room", "override": "input_boolean.override", "ac_system": "split"}],
        }
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("sensor.room", "19")
        self.hass.states.async_set("input_number.ac", "22")
        self.hass.states.async_set("input_select.mode", "idle")
        self.hass.states.async_set("input_boolean.override", "off")
        self.hass.states.async_set("climate.ac", "off", {"temperature": 18})

        @callback
        def select(call):
            self.calls.append((call.domain, call.service, dict(call.data)))
            self.hass.states.async_set(call.data["entity_id"], call.data["option"], context=call.context)

        @callback
        def toggle(call):
            self.calls.append((call.domain, call.service, dict(call.data)))
            value = "on" if call.service == "turn_on" else "off"
            self.hass.states.async_set(call.data["entity_id"], value, context=call.context)

        self.hass.services.async_register("input_select", "select_option", select)
        self.hass.services.async_register("input_boolean", "turn_on", toggle)
        self.hass.services.async_register("input_boolean", "turn_off", toggle)

        @callback
        def set_value(call):
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", set_value)
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.ac").state, "heat")
        self.assertEqual(self.hass.states.get("input_select.mode").state, "heat")
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.ac", "temperature": 19.5},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.ac").state), 19.5)
        self.assertFalse(self.controller.pending_targets)
        self.assertFalse((await self.runtime.control_state.async_snapshot())["manual_ac"])
        self.assertEqual(self.hass.states.get("input_boolean.override").state, "off")
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "cool"},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.ac").state, "cool")
        self.assertFalse(self.controller.pending_modes)
        self.assertEqual(self.hass.states.get("climate.ac").state, "cool")
        self.assertEqual(self.hass.states.get("input_boolean.override").state, "on")
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.ac", "temperature": 20.5},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.ac").state), 20.5)
        self.assertEqual(self.hass.states.get("input_boolean.override").state, "on")
        self.hass.states.async_set("input_boolean.override", "off", context=Context(user_id="user"))
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.ac").state, "cool")
        self.hass.states.async_set("schedule.ac", "off")
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.ac", "temperature": 18.5},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(float(self.hass.states.get("input_number.ac").state), 18.5)
        self.assertEqual(self.hass.states.get("climate.ac").state, "off")
        self.assertEqual(self.hass.states.get("input_boolean.override").state, "off")
        self.assertFalse((await self.runtime.control_state.async_snapshot())["manual_ac"])

    async def _exercise_timed_ac_override(self, final_schedule):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room", "override": "input_boolean.override", "ac_system": "split"}],
        }
        for entity, state, attributes in (
            ("schedule.ac", "on", {}), ("sensor.outside", "22", {}),
            ("sensor.room", "19", {}), ("input_number.ac", "22", {}),
            ("input_select.mode", "idle", {}), ("input_boolean.override", "on", {}),
            ("climate.ac", "off", {"temperature": 22}),
        ):
            self.hass.states.async_set(entity, state, attributes)
        helper_id = None if final_schedule == "helperless" else "input_boolean.override"
        if helper_id is None:
            del config["rooms"][0]["override"]
        if final_schedule == "shared":
            config["rooms"].append({**config["rooms"][0], "name": "Other", "ac": "climate.other"})
            self.hass.states.async_set("climate.other", "off", {"temperature": 22})

        @callback
        def toggle(call):
            self.hass.states.async_set(
                call.data["entity_id"], "on" if call.service == "turn_on" else "off", context=call.context,
            )

        @callback
        def select(call):
            self.hass.states.async_set(call.data["entity_id"], call.data["option"], context=call.context)

        self.hass.services.async_register("input_boolean", "turn_on", toggle)
        self.hass.services.async_register("input_boolean", "turn_off", toggle)
        self.hass.services.async_register("input_select", "select_option", select)
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        if final_schedule == "helperless":
            await self.hass.services.async_call(
                "climate", "set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "off"},
                context=Context(user_id="user"), blocking=True,
            )
            await self.hass.async_block_till_done()
        local_now = datetime.now(timezone.utc)
        future = local_now + timedelta(hours=1)
        selected = f"{future.hour:02}:{future.minute // 5 * 5:02}"
        if final_schedule == "shared":
            with self.assertRaisesRegex(ValueError, "unshared"):
                await self.controller.async_set_manual_override_end(
                    "climate.ac", selected, expected_helper="input_boolean.override",
                )
            return
        if final_schedule == "saveerror":
            with (
                patch.object(self.runtime.handover, "async_set_mode_state", new=AsyncMock(side_effect=RuntimeError("storage failure"))),
                self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"),
                self.assertRaisesRegex(RuntimeError, "storage failure"),
            ):
                await self.controller.async_set_manual_override_end(
                    "climate.ac", selected, expected_helper=helper_id,
                )
            self.assertFalse(self.controller.enabled)
            self.assertTrue(self.controller.recovery_required)
            return
        callbacks = []

        def track_deadline(_hass, callback, _deadline):
            self.assertTrue(is_callback(callback))
            callbacks.append(callback)
            return lambda: None

        with patch(
            "custom_components.climate_control_center.controller.async_track_point_in_utc_time",
            side_effect=track_deadline,
        ):
            until = await self.controller.async_set_manual_override_end(
                "climate.ac", selected, expected_helper=helper_id,
            )
            with self.assertRaises(ValueError):
                await self.controller.async_set_manual_override_end(
                    "climate.ac", "06:03", expected_helper=helper_id,
                )
            await self.controller.async_set_manual_override_end(
                "climate.ac", None, expected_helper=helper_id,
            )
            self.assertNotIn("until", self.controller.manual_modes["climate.ac"])
            self.assertEqual(self.hass.states.get("input_boolean.override").state, "on")
            until = await self.controller.async_set_manual_override_end(
                "climate.ac", selected, expected_helper=helper_id,
            )
        self.assertIn("until", (await self.runtime.handover.async_snapshot())["manual_modes"]["climate.ac"])
        if final_schedule == "off":
            changed = {**config, "rooms": [
                config["rooms"][0],
                {**config["rooms"][0], "name": "Other", "ac": "climate.other"},
            ]}
            with self.assertRaisesRegex(ValueError, "cannot be shared"):
                await self.controller.async_save_configuration(changed, saved["revision"])
        self.hass.states.async_set("schedule.ac", "off")
        await self.hass.async_block_till_done()
        if final_schedule in ("off", "restart"):
            await async_unload_entry(self.hass, Mock())
            if final_schedule == "restart":
                self.hass.data["climate_control_center.boot_id"] = "0" * 32
            await async_setup_entry(self.hass, Mock())
            self.runtime = self.hass.data["climate_control_center"]
            self.controller = self.runtime.controller
            await self.hass.async_block_till_done()
            with patch(
                "custom_components.climate_control_center.controller.async_track_point_in_utc_time",
                side_effect=track_deadline,
            ):
                await self.controller.async_resume_handover_after_review()
                await self.hass.async_block_till_done()
            if final_schedule == "restart":
                self.assertIn("climate.ac", self.controller.pending_modes)
                self.assertNotIn("climate.ac", self.controller.manual_modes)
                if helper_id:
                    self.assertEqual(self.hass.states.get("input_boolean.override").state, "on")
                self.assertEqual(self.hass.states.get("climate.ac").state, "off")
                return
            self.assertEqual(self.controller.manual_modes["climate.ac"]["until"], until)
        if final_schedule in ("on", "manualchange"):
            self.hass.states.async_set("schedule.ac", "on")
            await self.hass.async_block_till_done()
        if final_schedule == "passive":
            self.hass.states.async_set("climate.ac", "heat", {"temperature": 22})
            await self.hass.async_block_till_done()
        if final_schedule == "manualchange":
            await self.hass.services.async_call(
                "climate", "set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "heat"},
                context=Context(user_id="user"), blocking=True,
            )
            await self.hass.async_block_till_done()
            self.assertEqual(self.controller.manual_modes["climate.ac"]["until"], until)
            self.assertNotIn("behavior", self.controller.manual_modes["climate.ac"])
        self.assertEqual(
            self.hass.states.get("climate.ac").state,
            "heat" if final_schedule in ("passive", "manualchange") else "off",
        )
        self.assertEqual(self.hass.states.get("input_boolean.override").state, "on")
        self.assertIn("climate.ac", self.controller.manual_modes)
        self.assertIn("climate.ac", self.controller._timed_mode_timers)
        self.controller._track_occupancy(self.hass.states.get("input_boolean.occupied"))
        self.assertIn("climate.ac", self.controller._timed_mode_timers)
        if final_schedule == "error":
            self.hass.services.async_register("input_boolean", "turn_off", lambda _call: None)
            with (
                patch(
                    "custom_components.climate_control_center.controller.dt_util.utcnow",
                    return_value=datetime.fromisoformat(until) + timedelta(seconds=1),
                ),
                self.assertLogs("custom_components.climate_control_center.controller", level="ERROR"),
            ):
                callbacks[-1](datetime.fromisoformat(until))
                await self.hass.async_block_till_done()
            self.assertFalse(self.controller.enabled)
            self.assertIn("climate.ac", self.controller.manual_modes)
            self.assertIn("until", (await self.runtime.handover.async_snapshot())["manual_modes"]["climate.ac"])
            return
        with patch(
            "custom_components.climate_control_center.controller.dt_util.utcnow",
            return_value=datetime.fromisoformat(until) + timedelta(seconds=1),
        ):
            callbacks[-1](datetime.fromisoformat(until))
            await self.hass.async_block_till_done()
        if helper_id:
            self.assertEqual(self.hass.states.get("input_boolean.override").state, "off")
        self.assertNotIn("climate.ac", self.controller.manual_modes)
        self.assertEqual(
            self.hass.states.get("climate.ac").state,
            "heat" if final_schedule in ("on", "manualchange") else "off",
        )

    async def test_timed_override_ends_into_schedule_off(self):
        await self._exercise_timed_ac_override("off")

    async def test_timed_override_ends_into_schedule_on(self):
        await self._exercise_timed_ac_override("on")

    async def test_timed_override_failure_stops_control_and_keeps_record(self):
        await self._exercise_timed_ac_override("error")

    async def test_timed_helper_override_does_not_force_its_initial_mode(self):
        await self._exercise_timed_ac_override("passive")

    async def test_timed_override_retains_deadline_after_a_new_manual_mode(self):
        await self._exercise_timed_ac_override("manualchange")

    async def test_timed_override_requires_review_after_restart(self):
        await self._exercise_timed_ac_override("restart")

    async def test_timed_override_rejects_shared_helpers(self):
        await self._exercise_timed_ac_override("shared")

    async def test_timed_override_without_helper(self):
        await self._exercise_timed_ac_override("helperless")

    async def test_timed_override_storage_failure_stops_control(self):
        await self._exercise_timed_ac_override("saveerror")

    async def test_control_rejects_ac_without_a_multisplit_mode_helper(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room"}],
        }
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        with self.assertRaisesRegex(ValueError, "mode helper is required"):
            await self.controller.async_activate(LEGACY)
        self.assertFalse(self.controller.enabled)
        self.assertEqual(self.calls, [])

    async def test_window_sensor_can_be_added_during_control_and_is_monitored(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room", "ac_system": "split"}],
        }
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("sensor.room", "19")
        self.hass.states.async_set("input_number.ac", "22")
        self.hass.states.async_set("input_select.mode", "heat")
        self.hass.states.async_set("climate.ac", "heat", {"temperature": 22})
        self.hass.states.async_set("binary_sensor.window", "on")
        await self.controller.async_save_configuration(config, 1)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        config["rooms"][0]["window"] = "binary_sensor.window"
        scheduled = []

        def track(_hass, callback_fn, deadline):
            scheduled.append((callback_fn, deadline))
            return Mock()

        with patch("custom_components.climate_control_center.controller.async_track_point_in_utc_time", track):
            result = await self.controller.async_save_configuration(config, 2)
            self.assertEqual(result["revision"], 3)
            self.assertEqual((await self.runtime.handover.async_snapshot())["revision"], 3)
            self.assertEqual(len(scheduled), 1)
            await self.hass.async_block_till_done()
            with patch("custom_components.climate_control_center.controller.dt_util.utcnow", return_value=scheduled[0][1]):
                scheduled[0][0](scheduled[0][1])
                await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.ac").state, "off")
        await self.controller.async_deactivate(preserve_handover=True)
        await self.controller.async_resume_handover_after_review()
        self.assertTrue(self.controller.enabled)

    async def test_live_configuration_waits_for_inflight_action_and_invalidates_old_plan(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def mode_service(call):
            entity_id = call.data["entity_id"]
            calls.append((entity_id, call.service))
            if entity_id == "climate.room":
                entered.set()
                await release.wait()
                self.hass.states.async_set(
                    entity_id, "heat", {"temperature": 18, "hvac_action": "heating"}, context=call.context,
                )
            else:
                self.hass.states.async_set(entity_id, call.data["hvac_mode"], context=call.context)

        self.hass.services.async_register("climate", "set_hvac_mode", mode_service)
        self.hass.states.async_set("input_number.new", "21")
        self.hass.states.async_set("climate.new", "heat", {"temperature": 21, "hvac_action": "heating"})
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await asyncio.wait_for(entered.wait(), 2)
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "boiler": "climate.boiler",
            "rooms": [{"name": "New", "radiator": "climate.new", "heat_target": "input_number.new"}],
        }
        update = asyncio.create_task(self.controller.async_save_configuration(config, 1))
        await asyncio.sleep(0)
        self.assertFalse(update.done())
        self.assertEqual((await self.runtime.configuration.async_load())["revision"], 1)
        release.set()
        await update
        await self.hass.async_block_till_done()
        self.assertEqual([call for call in calls if call[0] == "climate.room"], [("climate.room", "set_hvac_mode")])
        self.assertFalse(any(call[2]["entity_id"] == "climate.room" for call in self.calls))
        self.assertEqual((await self.runtime.handover.async_snapshot())["revision"], 2)

    async def test_forced_trigger_of_a_disabled_legacy_automation_requires_review(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        self.hass.services.async_register("automation", "trigger", lambda _call: None)
        await self.hass.services.async_call(
            "automation", "trigger", {"entity_id": LEGACY[0]}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertTrue(self.controller.external_review_required)
        self.assertTrue(self.controller.enabled)

    async def test_state_change_during_live_configuration_write_stops_and_records_review(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        snapshot = await self.runtime.configuration.async_load()
        config = snapshot["configuration"]
        config["rooms"][0]["name"] = "Updated"
        entered, release = asyncio.Event(), asyncio.Event()
        original_save = self.runtime.configuration.async_save

        async def delayed_save(configuration, revision):
            entered.set()
            await release.wait()
            return await original_save(configuration, revision)

        with patch.object(self.runtime.configuration, "async_save", side_effect=delayed_save):
            update = asyncio.create_task(self.controller.async_save_configuration(config, snapshot["revision"]))
            await asyncio.wait_for(entered.wait(), 2)
            generation = self.controller._generation
            self.hass.states.async_set("input_number.target", "22")
            for _ in range(10):
                if self.controller._generation != generation:
                    break
                await asyncio.sleep(0)
            self.assertNotEqual(self.controller._generation, generation)
            release.set()
            with self.assertRaisesRegex(ValueError, "changed during configuration"):
                await update
        self.assertFalse(self.controller.enabled)
        self.assertTrue(self.controller.recovery_required)
        record = await self.runtime.handover.async_snapshot()
        self.assertEqual(record["configuration_pending"], 2)
        await self.controller.async_deactivate(preserve_handover=True)
        with self.assertRaisesRegex(ValueError, "Interrupted configuration change"):
            await self.controller.async_resume_handover_after_review()

    async def test_live_configuration_finalization_race_remains_held_after_restart(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        snapshot = await self.runtime.configuration.async_load()
        config = snapshot["configuration"]
        config["rooms"][0]["name"] = "Updated"
        entered, release = asyncio.Event(), asyncio.Event()
        original_finish = self.runtime.handover.async_finish_configuration

        async def delayed_finish(revision):
            await original_finish(revision)
            entered.set()
            await release.wait()

        with patch.object(self.runtime.handover, "async_finish_configuration", side_effect=delayed_finish):
            update = asyncio.create_task(self.controller.async_save_configuration(config, snapshot["revision"]))
            await asyncio.wait_for(entered.wait(), 2)
            generation = self.controller._generation
            self.hass.states.async_set("input_number.target", "22")
            for _ in range(10):
                if self.controller._generation != generation:
                    break
                await asyncio.sleep(0)
            self.assertNotEqual(self.controller._generation, generation)
            release.set()
            with self.assertRaisesRegex(ValueError, "changed during configuration"):
                await update
        self.assertFalse(self.controller.enabled)
        record = await self.runtime.handover.async_snapshot()
        self.assertEqual(record["revision"], 2)
        self.assertEqual(record["configuration_pending"], 3)
        await self.controller.async_deactivate(preserve_handover=True)
        with self.assertRaisesRegex(ValueError, "Interrupted configuration change"):
            await self.controller.async_resume_handover_after_review()

    async def test_migration_finalization_race_remains_held_after_restart(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original_finish = self.runtime.handover.async_finish_migration
        self.hass.services.async_register("automation", "turn_off", lambda _call: None)
        self.hass.services.async_register("climate", "manual_test", lambda _call: None)

        async def delayed_finish():
            await original_finish()
            entered.set()
            await release.wait()

        with patch.object(self.runtime.handover, "async_finish_migration", side_effect=delayed_finish):
            activation = asyncio.create_task(self.controller.async_activate(
                LEGACY, expected_revision=1, disable_legacy=True, context=Context(user_id="admin")
            ))
            await asyncio.wait_for(entered.wait(), 2)
            await self.hass.services.async_call(
                "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
            )
            for _ in range(10):
                if self.controller.external_review_required:
                    break
                await asyncio.sleep(0)
            self.assertTrue(self.controller.external_review_required)
            release.set()
            with self.assertRaisesRegex(ValueError, "changed during migration"):
                await activation
        self.assertFalse(self.controller.enabled)
        self.assertTrue((await self.runtime.handover.async_snapshot())["migration_pending"])
        await self.controller.async_deactivate(preserve_handover=True)
        with self.assertRaisesRegex(ValueError, "Interrupted automation migration"):
            await self.controller.async_resume_handover_after_review()

    async def test_cancelled_live_finalization_restores_the_review_marker(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        snapshot = await self.runtime.configuration.async_load()
        config = snapshot["configuration"]
        config["rooms"][0]["name"] = "Updated"
        entered, release = asyncio.Event(), asyncio.Event()
        original_finish = self.runtime.handover.async_finish_configuration

        async def delayed_finish(revision):
            await original_finish(revision)
            entered.set()
            await release.wait()

        with patch.object(self.runtime.handover, "async_finish_configuration", side_effect=delayed_finish):
            update = asyncio.create_task(self.controller.async_save_configuration(config, snapshot["revision"]))
            await asyncio.wait_for(entered.wait(), 2)
            update.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await update
        self.assertFalse(self.controller.enabled)
        record = await self.runtime.handover.async_snapshot()
        self.assertEqual(record["revision"], 2)
        self.assertEqual(record["configuration_pending"], 3)

    async def test_rejected_live_edit_does_not_watch_unapplied_entities(self):
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        config = (await self.runtime.configuration.async_load())["configuration"]
        config["outdoor"] = "sensor.not_applied"
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            await self.controller.async_save_configuration(config, 0)
        self.assertNotIn("sensor.not_applied", self.controller._relevant)
        self.assertTrue(self.controller.enabled)

    async def test_window_protection_runs_at_five_minutes_and_cancels_when_closed(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room", "window": "binary_sensor.window", "ac_system": "split"}],
        }
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("sensor.room", "19")
        self.hass.states.async_set("input_number.ac", "22")
        self.hass.states.async_set("input_select.mode", "heat")
        self.hass.states.async_set("climate.ac", "heat", {"temperature": 22})
        self.hass.states.async_set("binary_sensor.window", "on")
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        scheduled = []

        def track(_hass, callback_fn, deadline):
            unsubscribe = Mock()
            scheduled.append((callback_fn, deadline, unsubscribe))
            return unsubscribe

        with patch("custom_components.climate_control_center.controller.async_track_point_in_utc_time", track):
            await self.controller.async_activate(LEGACY)
            await self.hass.async_block_till_done()
            self.assertEqual(
                scheduled[0][1],
                self.hass.states.get("binary_sensor.window").last_changed + timedelta(minutes=5),
            )
            self.hass.states.async_set("binary_sensor.window", "off")
            await self.hass.async_block_till_done()
            scheduled[0][2].assert_called_once()
            with patch("custom_components.climate_control_center.controller.dt_util.utcnow", return_value=scheduled[0][1]):
                scheduled[0][0](scheduled[0][1])
                await self.hass.async_block_till_done()
            self.assertEqual(self.hass.states.get("climate.ac").state, "heat")
            self.hass.states.async_set("binary_sensor.window", "on")
            await self.hass.async_block_till_done()
            self.assertEqual(len(scheduled), 2)
            with patch("custom_components.climate_control_center.controller.dt_util.utcnow", return_value=scheduled[1][1]):
                scheduled[1][0](scheduled[1][1])
                await self.hass.async_block_till_done()
            self.assertEqual(self.hass.states.get("climate.ac").state, "off")

    async def test_window_stops_both_devices_and_boosts_wait_for_their_schedules(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "ac_schedule": "schedule.ac", "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{
                "name": "Room", "radiator": "climate.room", "heat_target": "input_number.target",
                "heat_boost": "timer.boost", "ac": "climate.ac", "ac_target": "input_number.ac",
                "ac_boost": "timer.ac", "sensor": "sensor.room", "window": "binary_sensor.window",
                "ac_system": "split",
            }],
        }
        self.hass.states.async_set("schedule.heat", "off")
        self.hass.states.async_set("schedule.ac", "off")
        self.hass.states.async_set("timer.boost", "active")
        self.hass.states.async_set("timer.ac", "active")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("sensor.room", "19")
        self.hass.states.async_set("input_number.ac", "22")
        self.hass.states.async_set("input_select.mode", "idle")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.hass.states.async_set("climate.ac", "heat", {"temperature": 22})
        self.hass.states.async_set(
            "binary_sensor.window", "on",
            timestamp=(datetime.now(timezone.utc) - timedelta(minutes=6)).timestamp(),
        )

        @callback
        def select_mode(call):
            self.hass.states.async_set(call.data["entity_id"], call.data["option"], context=call.context)

        self.hass.services.async_register("input_select", "select_option", select_mode)
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        await self.controller.async_activate(LEGACY)
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.ac").state, "off")

        self.hass.states.async_set("binary_sensor.window", "off")
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        observations = await self.runtime.control_state.async_snapshot()
        self.assertTrue(observations["windows"]["climate.room"]["resume_hold"])
        self.assertTrue(observations["windows"]["climate.ac"]["resume_hold"])
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.ac").state, "off")

        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.runtime = self.hass.data["climate_control_center"]
        self.controller = self.runtime.controller
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        await self.controller.async_resume_handover_after_review()
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(self.hass.states.get("climate.ac").state, "off")

        self.hass.states.async_set("schedule.heat", "on")
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(self.hass.states.get("climate.ac").state, "off")
        self.hass.states.async_set("schedule.ac", "on")
        await asyncio.wait_for(self.hass.async_block_till_done(), 5)
        self.assertEqual(self.hass.states.get("climate.ac").state, "heat")


    async def test_conflicting_multisplit_unit_is_stopped_and_reason_recorded(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [
                {"name": "First", "ac": "climate.first", "ac_target": "input_number.first",
                 "sensor": "sensor.first", "ac_system": "split"},
                {"name": "Second", "ac": "climate.second", "ac_target": "input_number.second",
                 "sensor": "sensor.second", "ac_system": "split"},
            ],
        }
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("sensor.outside", "22")
        self.hass.states.async_set("input_select.mode", "heat")
        for name in ("first", "second"):
            self.hass.states.async_set(f"sensor.{name}", "19")
            self.hass.states.async_set(f"input_number.{name}", "22")
            self.hass.states.async_set(f"climate.{name}", "heat", {"temperature": 22})
        await self.hass.async_block_till_done()
        async with self.runtime.lock:
            snapshot = await self.runtime.configuration.async_load()
            saved = await self.runtime.configuration.async_save(config, snapshot["revision"])
            self.runtime.transition_monitor.update_configuration(saved)
        await self.hass.async_block_till_done()
        await self.controller.async_activate(LEGACY)
        await self.hass.async_block_till_done()
        await self.hass.services.async_call(
            "climate", "set_hvac_mode",
            {"entity_id": "climate.second", "hvac_mode": "cool"},
            context=Context(user_id="user"), blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.first").state, "heat")
        self.assertEqual(self.hass.states.get("climate.second").state, "off")
        history = self.runtime.action_history.snapshot(datetime.now(timezone.utc))
        self.assertTrue(any(
            entry["mode"] == "live" and entry["status"] == "attempted"
            and entry["entity_id"] == "climate.second"
            and entry["operation"] == "multisplit_conflict_off" and entry["value"] == "heat"
            for entry in history
        ))


if __name__ == "__main__":
    unittest.main()
