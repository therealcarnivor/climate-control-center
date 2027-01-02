"""Exercise the configuration-only API against a Home Assistant core."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from homeassistant import loader
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context, HomeAssistant, State, SupportsResponse, callback
from homeassistant.exceptions import Unauthorized

from custom_components.climate_control_center import (
    async_setup,
    async_setup_entry,
    async_unload_entry,
)


class ConfigurationApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        await async_setup(self.hass, {})
        await async_setup_entry(self.hass, Mock())
        self.response = asyncio.Event()
        self.connection = Mock()
        self.connection.user = SimpleNamespace(is_admin=True)
        self.connection.send_result.side_effect = lambda *args: self.response.set()
        self.connection.send_error.side_effect = lambda *args: self.response.set()

    async def asyncTearDown(self):
        if "climate_control_center" in self.hass.data:
            await async_unload_entry(self.hass, Mock())
        await self.hass.async_stop()
        self.temp.cleanup()

    async def command(self, name, **values):
        handler, schema = self.hass.data["websocket_api"][name]
        message = {"id": 1, "type": name, **values}
        if schema:
            message = schema(message)
        self.response.clear()
        handler(self.hass, self.connection, message)
        await asyncio.wait_for(self.response.wait(), 2)

    async def test_admin_can_save_preview_and_reject_stale_or_invalid_edits(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "outdoor": "sensor.outdoor_missing",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration")
        self.assertFalse(self.connection.send_result.call_args.args[1]["control_enabled"])
        self.assertEqual(self.connection.send_result.call_args.args[1]["control_status"], {
            "enabled": False, "starting": False, "recovery_required": False, "issues": [], "last_error": None,
            "external_review_required": False, "external_commands": [], "pending_targets": {},
            "pending_modes": {}, "recovery_holds": [],
        })
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.assertEqual(self.connection.send_result.call_args.args[1]["revision"], 1)
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.assertEqual(self.connection.send_error.call_args.args[1], "conflict")
        await self.command("climate_control_center/configuration/save", revision=1, configuration={"unknown": True})
        self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_configuration")

        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18, "current_temperature": 19, "hvac_action": "off", "ignored": "private"})
        with patch.object(type(self.hass.services), "async_call", new=AsyncMock()) as service:
            await self.command("climate_control_center/preview")
        service.assert_not_awaited()
        result = self.connection.send_result.call_args.args[1]
        self.assertFalse(result["control_enabled"])
        self.assertIsNotNone(datetime.fromisoformat(result["captured_at"]).tzinfo)
        self.assertEqual(result["inputs"]["input_boolean.occupied"]["state"], "on")
        self.assertEqual(result["inputs"]["input_number.target"]["state"], "21")
        self.assertEqual(result["inputs"]["climate.room"]["attributes"], {
            "temperature": 18, "current_temperature": 19, "hvac_action": "off",
        })
        self.assertEqual(
            result["inputs"]["climate.room"]["last_changed"],
            self.hass.states.get("climate.room").last_changed.isoformat(),
        )
        self.assertIsNone(result["inputs"]["sensor.outdoor_missing"])
        self.assertIn(
            {"entity_id": "climate.room", "operation": "set_hvac_mode", "value": "heat"},
            result["actions"],
        )
        self.assertTrue(result["limitations"])

    async def test_notification_categories_save_and_reject_stale_or_invalid_changes(self):
        await self.command("climate_control_center/configuration")
        self.assertEqual(self.connection.send_result.call_args.args[1]["notifications"]["categories"], ["outside_review"])
        await self.command(
            "climate_control_center/notifications/save", revision=0,
            targets=["notify.phone"], categories=["radiator_recovery", "ac_unavailable"],
        )
        self.assertEqual(self.connection.send_result.call_args.args[1]["categories"], ["radiator_recovery", "ac_unavailable"])
        await self.command(
            "climate_control_center/notifications/save", revision=1, targets=["notify.phone"],
        )
        self.assertEqual(self.connection.send_result.call_args.args[1]["categories"], ["radiator_recovery", "ac_unavailable"])
        await self.command(
            "climate_control_center/notifications/save", revision=2,
            targets=["notify.phone"], categories=["unknown"],
        )
        self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_selection")
        await self.command(
            "climate_control_center/notifications/save", revision=0,
            targets=["notify.phone"], categories=[],
        )
        self.assertEqual(self.connection.send_error.call_args.args[1], "conflict")

    async def test_ac_unavailable_notification_uses_saved_configuration(self):
        runtime = self.hass.data["climate_control_center"]
        await self.command(
            "climate_control_center/configuration/save", revision=0,
            configuration={
                "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
                "rooms": [{
                    "name": "Office", "ac": "climate.office",
                    "ac_target": "input_number.ac", "sensor": "sensor.office",
                }],
            },
        )
        self.connection.send_error.assert_not_called()
        self.assertEqual(self.connection.send_result.call_args.args[1]["revision"], 1)
        await self.command(
            "climate_control_center/notifications/save", revision=0,
            targets=["notify.mobile_app_phone"], categories=["ac_unavailable"],
        )
        self.connection.send_error.assert_not_called()
        calls = []
        self.hass.services.async_register("notify", "mobile_app_phone", lambda call: calls.append(dict(call.data)))
        self.hass.states.async_set("climate.office", "unavailable")
        unavailable_at = self.hass.states.get("climate.office").last_changed
        await runtime.notifier.async_check(unavailable_at + timedelta(minutes=5, seconds=1))
        self.assertEqual(len(calls), 1)
        self.assertIn("climate.office", calls[0]["message"])
        self.assertFalse(runtime.controller.enabled)

    async def test_preview_uses_running_sensor_for_boiler_without_device_calls(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "boiler": "climate.boiler",
            "rooms": [{
                "name": "Room", "radiator": "climate.room",
                "heat_target": "input_number.target", "running": "sensor.running",
            }],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.hass.states.async_set("climate.boiler", "heat")
        for value in ("idle", "unavailable"):
            with self.subTest(value=value):
                self.hass.states.async_set("sensor.running", value)
                with patch.object(type(self.hass.services), "async_call", new=AsyncMock()) as service:
                    await self.command("climate_control_center/preview")
                service.assert_not_awaited()
                result = self.connection.send_result.call_args.args[1]
                self.assertEqual(result["inputs"]["sensor.running"]["state"], value)
                self.assertIn(
                    {"entity_id": "climate.boiler", "operation": "set_hvac_mode", "value": "off"},
                    result["actions"],
                )
                self.assertEqual(
                    any("sensor.running" in issue and "assumed idle" in issue for issue in result["issues"]),
                    value == "unavailable",
                )

    async def test_preview_history_deduplicates_and_survives_reload(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18})
        await self.command("climate_control_center/preview")
        first = self.connection.send_result.call_args.args[1]["action_history"]
        self.assertTrue(first)
        self.assertTrue(all(entry["mode"] == "simulation" and entry["status"] == "proposed" for entry in first))
        await self.command("climate_control_center/preview")
        self.assertEqual(self.connection.send_result.call_args.args[1]["action_history"], first)
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        runtime = self.hass.data["climate_control_center"]
        self.assertEqual(runtime.action_history.snapshot(datetime.now(timezone.utc)), first)

    async def test_history_retains_only_recent_entries_and_is_bounded(self):
        from custom_components.climate_control_center.action_history import _MAX_ENTRIES
        from custom_components.climate_control_center.planner import Action

        history = self.hass.data["climate_control_center"].action_history
        now = datetime.now(timezone.utc)
        history.record_simulation([Action("climate.old", "set_hvac_mode", "heat")], now - timedelta(hours=25))
        self.assertEqual(history.snapshot(now), [])
        actions = [Action(f"climate.room_{index}", "set_hvac_mode", "heat") for index in range(_MAX_ENTRIES + 1)]
        history.record_simulation(actions, now - timedelta(hours=1))
        entries = history.snapshot(now)
        self.assertEqual(len(entries), _MAX_ENTRIES)
        self.assertNotIn("climate.old", [entry["entity_id"] for entry in entries])
        self.assertEqual(entries[0]["entity_id"], f"climate.room_{_MAX_ENTRIES}")

    async def test_older_observation_does_not_remove_later_history(self):
        history = self.hass.data["climate_control_center"].action_history
        now = datetime.now(timezone.utc)
        history.record_away_decision("input_boolean.occupied", True, now - timedelta(seconds=1))
        history.record_state_change("climate.room", "Equipment mode", "heat", "off", now - timedelta(seconds=2))
        entries = history.snapshot(now)
        self.assertEqual({entry["mode"] for entry in entries}, {"control", "state"})

    async def test_history_observes_occupancy_schedules_and_equipment_without_preview(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "ac_schedule": "schedule.ac", "boiler": "climate.boiler",
            "rooms": [{
                "name": "Room", "radiator": "climate.room", "heat_target": "input_number.target",
                "running": "sensor.running", "ac": "climate.ac",
                "ac_target": "input_number.ac", "sensor": "sensor.temperature",
            }],
        }
        for entity, state, attributes in (
            ("input_boolean.occupied", "on", {}),
            ("schedule.heat", "on", {}),
            ("schedule.ac", "on", {}),
            ("climate.room", "heat", {"hvac_action": "heating", "temperature": 21}),
            ("climate.ac", "cool", {}),
            ("climate.boiler", "heat", {"hvac_action": "heating"}),
            ("sensor.running", "heat", {}),
        ):
            self.hass.states.async_set(entity, state, attributes)
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "off")
        self.hass.states.async_set("schedule.heat", "off")
        self.hass.states.async_set("schedule.ac", "off")
        self.hass.states.async_set("climate.room", "off", {"hvac_action": "off", "temperature": 21})
        self.hass.states.async_set("climate.ac", "off")
        self.hass.states.async_set("climate.boiler", "off", {"hvac_action": "off"})
        self.hass.states.async_set("sensor.running", "idle")
        self.hass.states.async_set("climate.room", "off", {"hvac_action": "off", "temperature": 22})
        await self.hass.async_block_till_done()
        with patch.object(type(self.hass.services), "async_call", new=AsyncMock()) as service:
            await self.command("climate_control_center/action_history")
        service.assert_not_awaited()
        entries = self.connection.send_result.call_args.args[1]["action_history"]
        observed = {(e["entity_id"], e["operation"], e["value"]) for e in entries}
        self.assertEqual(observed, {
            ("input_boolean.occupied", "Occupancy", "on -> off"),
            ("schedule.heat", "Heating schedule", "on -> off"),
            ("schedule.ac", "AC schedule", "on -> off"),
            ("climate.room", "Equipment mode", "heat -> off"),
            ("climate.room", "Equipment activity", "heating -> off"),
            ("climate.ac", "Equipment mode", "cool -> off"),
            ("climate.boiler", "Equipment mode", "heat -> off"),
            ("climate.boiler", "Equipment activity", "heating -> off"),
            ("sensor.running", "Radiator activity", "heat -> idle"),
        })
        self.assertTrue(all(e["mode"] == "state" and e["status"] == "changed" for e in entries))
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        await self.command("climate_control_center/action_history")
        self.assertEqual(self.connection.send_result.call_args.args[1]["action_history"], entries)
        self.hass.states.async_set("input_boolean.occupied", "on")
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/action_history")
        self.assertEqual(self.connection.send_result.call_args.args[1]["action_history"][0]["value"], "off -> on")

    async def test_history_storage_error_is_visible_and_can_retry(self):
        from custom_components.climate_control_center.planner import Action

        history = self.hass.data["climate_control_center"].action_history
        with (
            patch.object(history._store, "async_save", new=AsyncMock(side_effect=OSError("disk unavailable"))),
            self.assertLogs("custom_components.climate_control_center.action_history", level="ERROR"),
        ):
            history.record_simulation([Action("climate.room", "set_hvac_mode", "heat")], datetime.now(timezone.utc))
            await history.async_flush()
        self.assertIn("disk unavailable", history.error)
        await history.async_flush()
        self.assertIsNone(history.error)

    async def test_preview_reports_history_storage_failure(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18})
        history = self.hass.data["climate_control_center"].action_history
        with (
            patch.object(history._store, "async_save", new=AsyncMock(side_effect=OSError("disk unavailable"))),
            self.assertLogs("custom_components.climate_control_center.action_history", level="ERROR"),
        ):
            await self.command("climate_control_center/preview")
        self.assertIn("disk unavailable", self.connection.send_result.call_args.args[1]["action_history_error"])

    async def test_simulation_history_repeats_hourly_and_when_a_proposal_returns(self):
        from custom_components.climate_control_center.planner import Action

        history = self.hass.data["climate_control_center"].action_history
        now = datetime.now(timezone.utc)
        action = Action("climate.room", "set_hvac_mode", "heat")
        history.record_simulation([action], now - timedelta(minutes=61))
        history.record_simulation([action], now - timedelta(minutes=1))
        history.record_simulation([action], now)
        self.assertEqual(len(history.snapshot(now)), 2)
        history.record_simulation([], now)
        history.record_simulation([action], now)
        self.assertEqual(len(history.snapshot(now)), 3)

    async def test_manual_action_preserves_permissions_and_works_in_simulation(self):
        context = Context(user_id="user")
        permission = Mock(return_value=True)
        self.connection.user = SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=permission))
        self.connection.context.return_value = context
        self.connection.async_handle_exception.side_effect = lambda *args: self.response.set()
        calls = []

        @callback
        def capture(call):
            calls.append(call)

        self.hass.services.async_register("number", "set_value", capture)
        await self.command(
            "climate_control_center/manual_action",
            entity_id="number.target", operation="set_value", value=22.5,
        )
        self.assertEqual(self.connection.send_result.call_args.args[1], {"completed": True})
        self.assertEqual(calls[0].data["value"], 22.5)
        self.assertEqual(calls[0].context.user_id, "user")
        permission.assert_called_with("number.target", "control")

        self.hass.services.async_register("timer", "start", capture)
        await self.command(
            "climate_control_center/manual_action",
            entity_id="timer.boost", operation="start", value=None,
        )
        self.assertEqual(calls[1].service, "start")

        permission.return_value = False
        await self.command(
            "climate_control_center/manual_action",
            entity_id="number.target", operation="set_value", value=23,
        )
        self.assertIsInstance(self.connection.async_handle_exception.call_args.args[1], Unauthorized)
        self.assertEqual(len(calls), 2)

    async def test_timed_override_requires_control_of_ac_and_override_helper(self):
        runtime = self.hass.data["climate_control_center"]
        async with runtime.lock:
            await runtime.configuration.async_save({
                "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
                "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.target",
                           "sensor": "sensor.room", "override": "input_boolean.override"}],
            }, 0)
        permission = Mock(side_effect=lambda entity, _policy: entity != "input_boolean.override")
        self.connection.user = SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=permission))
        self.connection.context.return_value = Context(user_id="user")
        self.connection.async_handle_exception.side_effect = lambda *args: self.response.set()
        with patch.object(runtime.controller, "async_set_manual_override_end", new=AsyncMock(return_value="2026-12-25T06:00:00+00:00")) as set_end:
            await self.command("climate_control_center/manual_override_end", entity_id="climate.ac", time="06:00")
            self.assertIsInstance(self.connection.async_handle_exception.call_args.args[1], Unauthorized)
            set_end.assert_not_awaited()
            permission.side_effect = None
            permission.return_value = True
            await self.command("climate_control_center/manual_override_end", entity_id="climate.ac", time="06:00")
            set_end.assert_awaited_once_with("climate.ac", "06:00", expected_helper="input_boolean.override")
            self.assertEqual(self.connection.send_result.call_args.args[1]["until"], "2026-12-25T06:00:00+00:00")

    async def test_manual_action_rejects_unsupported_and_invalid_requests(self):
        self.connection.user = SimpleNamespace(
            is_admin=False, permissions=SimpleNamespace(check_entity=Mock(return_value=True))
        )
        self.connection.context.return_value = Context(user_id="user")
        for entity_id, operation, value in (
            ("climate.room", "set_hvac_mode", "heat"),
            ("timer.boost", "start", 10),
            ("input_number.target", "set_value", float("nan")),
        ):
            with self.subTest(entity_id=entity_id, operation=operation):
                await self.command(
                    "climate_control_center/manual_action",
                    entity_id=entity_id, operation=operation, value=value,
                )
                self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_action")

    async def test_manual_action_is_serialized_by_active_controller(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        runtime = self.hass.data["climate_control_center"]
        legacy = ("automation.heat", "automation.ac", "automation.boiler")
        for entity_id in legacy:
            self.hass.states.async_set(entity_id, "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})

        @callback
        def set_temperature(call):
            state = self.hass.states.get(call.data["entity_id"])
            self.hass.states.async_set(
                state.entity_id, state.state,
                {**state.attributes, "temperature": call.data["temperature"]}, context=call.context,
            )

        self.hass.services.async_register("climate", "set_temperature", set_temperature)
        await self.hass.async_block_till_done()
        await runtime.controller.async_activate(legacy)
        await self.hass.async_block_till_done()
        user_context = Context(user_id="user")
        self.connection.user = SimpleNamespace(
            is_admin=False, permissions=SimpleNamespace(check_entity=Mock(return_value=True))
        )
        self.connection.context.return_value = user_context
        calls = []

        @callback
        def capture(call):
            calls.append(call)
            self.hass.states.async_set(call.data["entity_id"], str(call.data["value"]), context=call.context)

        self.hass.services.async_register("input_number", "set_value", capture)
        await self.command(
            "climate_control_center/manual_action",
            entity_id="input_number.target", operation="set_value", value=22,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.connection.send_result.call_args.args[1], {"completed": True})
        self.assertEqual(calls[0].context.user_id, "user")
        self.assertEqual(calls[0].context.parent_id, user_context.id)
        self.assertFalse(any("external control command" in issue for issue in runtime.controller.issues))
        await self.command(
            "climate_control_center/manual_action",
            entity_id="input_number.other", operation="set_value", value=22,
        )
        self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_action")
        self.assertEqual(len(calls), 1)

    async def test_admin_sees_interrupted_handover_status(self):
        runtime = self.hass.data["climate_control_center"]
        await runtime.handover.async_arm(
            ("automation.heat", "automation.ac", "automation.boiler"), 1
        )
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        await self.command("climate_control_center/configuration")
        status = self.connection.send_result.call_args.args[1]["control_status"]
        self.assertFalse(status["enabled"])
        self.assertTrue(status["recovery_required"])
        await self.command("climate_control_center/configuration/save", revision=0, configuration={})
        self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_configuration")
        await self.command("climate_control_center/preview")
        self.assertTrue(self.connection.send_result.call_args.args[1]["control_status"]["recovery_required"])

    async def test_non_admin_is_denied_before_the_handler_runs(self):
        self.connection.user = SimpleNamespace(is_admin=False)
        for name in (
            "climate_control_center/configuration",
            "climate_control_center/configuration/save",
            "climate_control_center/automation_selection/save",
            "climate_control_center/preview",
            "climate_control_center/action_history",
            "climate_control_center/exclusion/set",
            "climate_control_center/exclusion/clear",
            "climate_control_center/control/pause",
            "climate_control_center/control/takeover",
            "climate_control_center/control/stop",
            "climate_control_center/control/resume",
            "climate_control_center/control/review_command",
            "climate_control_center/control/resolve_target",
            "climate_control_center/control/recovery_snapshot",
        ):
            handler, _ = self.hass.data["websocket_api"][name]
            with self.subTest(name=name), self.assertRaises(Unauthorized):
                handler(self.hass, self.connection, {"id": 1, "type": name})

    async def test_target_resolution_requires_confirmation_and_preserves_review_snapshot(self):
        controller = self.hass.data["climate_control_center"].controller
        pending = {"value": 17, "at": "2026-12-22T19:00:00+00:00", "source": "climate.room"}
        args = {
            "entity_id": "input_number.target", "expected": pending,
            "reported": 21, "resolution": "retry",
        }
        with patch.object(controller, "async_resume_after_target_review", new=AsyncMock()) as review:
            await self.command("climate_control_center/control/resolve_target", confirmed=False, **args)
            self.assertEqual(self.connection.send_error.call_args.args[1], "confirmation_required")
            review.assert_not_awaited()
            await self.command("climate_control_center/control/resolve_target", confirmed=True, **args)
            review.assert_awaited_once_with(
                expected={"input_number.target": pending}, resolution="retry", reported=21,
            )
            self.assertIn("control_status", self.connection.send_result.call_args.args[1])

    async def test_automation_selection_is_saved_without_operating_devices(self):
        self.hass.states.async_set("automation.heat", "on")
        await self.command("climate_control_center/configuration")
        self.assertEqual(self.connection.send_result.call_args.args[1]["automation_selection"], {
            "revision": 0, "automations": [],
        })
        with patch.object(type(self.hass.services), "async_call", new=AsyncMock()) as service:
            await self.command(
                "climate_control_center/automation_selection/save",
                revision=0, automations=["automation.heat"],
            )
            self.assertEqual(self.connection.send_result.call_args.args[1], {
                "revision": 1, "automations": ["automation.heat"],
            })
            service.assert_not_awaited()
        await self.command("climate_control_center/configuration")
        self.assertEqual(self.connection.send_result.call_args.args[1]["automation_selection"]["automations"], ["automation.heat"])
        await self.command("climate_control_center/automation_selection/save", revision=0, automations=[])
        self.assertEqual(self.connection.send_error.call_args.args[1], "conflict")
        await self.command("climate_control_center/automation_selection/save", revision=1, automations=["climate.room"])
        self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_selection")
        self.assertEqual(self.hass.states.get("automation.heat").state, "on")

    async def test_dashboard_configuration_is_filtered_by_entity_read_permission(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "boiler": "climate.boiler",
            "rooms": [
                {"name": "Visible", "radiator": "climate.room", "heat_target": "input_number.target"},
                {"name": "Hidden", "radiator": "climate.hidden", "heat_target": "input_number.hidden"},
            ],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        allowed = {"climate.room", "input_number.target", "schedule.heat"}
        permission = Mock(side_effect=lambda entity, policy: entity in allowed and policy == "read")
        self.connection.user = SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=permission))
        await self.command("climate_control_center/dashboard_configuration")
        result = self.connection.send_result.call_args.args[1]
        self.assertTrue(result["configured"])
        self.assertEqual(result["configuration"]["rooms"], [
            {"name": "Visible", "radiator": "climate.room", "heat_target": "input_number.target"}
        ])
        self.assertEqual(result["configuration"]["boiler"], "")
        self.assertEqual(result["configuration"]["occupancy"], "")
        self.assertEqual(result["configuration"]["heating_schedule"], "schedule.heat")

    async def test_dashboard_flags_outstanding_review_for_administrators_only(self):
        config = {"occupancy": "input_boolean.occupied", "rooms": []}
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        fake = SimpleNamespace(
            enabled=True, manual_modes={}, external_review_required=False,
            pending_targets={"input_number.room": {}}, pending_modes={},
        )
        permission = Mock(return_value=True)
        with patch.object(self.hass.data["climate_control_center"], "controller", fake):
            for is_admin, expected in ((True, True), (False, False)):
                self.connection.user = SimpleNamespace(is_admin=is_admin, permissions=SimpleNamespace(check_entity=permission))
                await self.command("climate_control_center/dashboard_configuration")
                self.assertIs(self.connection.send_result.call_args.args[1]["review_required"], expected)

    async def test_dashboard_returns_start_settings_only_for_readable_ac(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{
                "name": name, "ac": f"climate.{name}", "ac_target": f"input_number.{name}",
                "sensor": "sensor.room", "fan_mode": "auto",
                "swing_mode": "vertical", "swing_horizontal_mode": "left",
            } for name in ("visible", "hidden")],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        allowed = {"climate.visible", "input_number.visible", "sensor.room"}
        permission = Mock(side_effect=lambda entity, policy: entity in allowed and policy == "read")
        self.connection.user = SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=permission))
        await self.command("climate_control_center/dashboard_configuration")
        rooms = self.connection.send_result.call_args.args[1]["configuration"]["rooms"]
        self.assertEqual(rooms, [config["rooms"][0]])
        self.assertFalse(any(call.args[0] in ("auto", "vertical", "left") for call in permission.call_args_list))

    async def test_dashboard_control_flags_are_live_and_permission_filtered(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [
                {"name": name, "radiator": f"climate.{name}", "heat_target": f"input_number.{name}"}
                for name in ("visible", "hidden")
            ],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        permission = Mock(side_effect=lambda entity, policy: entity == "climate.visible" and policy == "read")
        self.connection.user = SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=permission))
        runtime = self.hass.data["climate_control_center"]
        controller = SimpleNamespace(enabled=True, manual_modes={"climate.visible": {}, "climate.hidden": {}})
        exclusions = {"climate.visible": {"resume_at": None}, "climate.hidden": {"resume_at": None}}
        with (
            patch.object(runtime, "controller", controller),
            patch.object(runtime.exclusions, "async_load", new=AsyncMock(return_value=exclusions)),
        ):
            await self.command("climate_control_center/dashboard_configuration")
            self.assertEqual(self.connection.send_result.call_args.args[1]["control_overrides"], {
                "climate.visible": {"paused": True, "manual": True},
            })
            controller.enabled = False
            await self.command("climate_control_center/dashboard_configuration")
            self.assertEqual(self.connection.send_result.call_args.args[1]["control_overrides"], {
                "climate.visible": {"paused": False, "manual": False},
            })

    async def test_dashboard_does_not_claim_known_control_when_a_control_helper_is_unreadable(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{
                "name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                "sensor": "sensor.room", "override": "input_boolean.override",
            }],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        permission = Mock(side_effect=lambda entity, policy: entity != "input_boolean.override" and policy == "read")
        self.connection.user = SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=permission))
        await self.command("climate_control_center/dashboard_configuration")
        result = self.connection.send_result.call_args.args[1]
        self.assertEqual(result["configuration"]["rooms"][0]["ac"], "climate.ac")
        self.assertEqual(result["control_overrides"], {})

    async def test_active_configuration_save_updates_dashboard_and_handover_revision(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        await self.hass.async_block_till_done()
        runtime = self.hass.data["climate_control_center"]
        await runtime.controller.async_activate(())
        await self.hass.async_block_till_done()
        config["rooms"][0]["name"] = "Updated"
        await self.command("climate_control_center/configuration/save", revision=1, configuration=config)
        self.assertEqual(self.connection.send_result.call_args.args[1]["revision"], 2)
        self.assertTrue(self.connection.send_result.call_args.args[1]["control_enabled"])
        self.assertEqual((await runtime.handover.async_snapshot())["revision"], 2)
        await self.command("climate_control_center/dashboard_configuration")
        self.assertEqual(self.connection.send_result.call_args.args[1]["configuration"]["rooms"][0]["name"], "Updated")

    async def test_discovery_reports_evidence_and_rejects_stale_candidate_list(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set(
            "automation.original", "on", {"friendly_name": "Climate - Heating - Radiator Control"}
        )
        self.hass.states.async_set("automation.reference", "on", {"friendly_name": "Possible conflict"})
        self.hass.states.async_set("automation.other", "on", {"friendly_name": "Other"})
        with patch(
            "custom_components.climate_control_center.websocket.automation.automations_with_entity",
            side_effect=lambda _hass, entity: ["automation.reference"] if entity == "climate.room" else [],
        ):
            await self.command("climate_control_center/configuration")
            found = {item["entity_id"]: item for item in self.connection.send_result.call_args.args[1]["automations"]}
            self.assertTrue(found["automation.original"]["name_match"])
            self.assertEqual(found["automation.reference"]["devices"], ["climate.room"])
            self.assertFalse(found["automation.other"]["candidate"])
            await self.command(
                "climate_control_center/control/takeover", revision=1, confirmed=True,
                automations=["automation.original"], reviewed=[found["automation.original"]],
            )
        self.assertEqual(self.connection.send_error.call_args.args[1], "handover_rejected")
        self.assertIn("discovery changed", self.connection.send_error.call_args.args[2])
        self.assertEqual(self.hass.states.get("automation.original").state, "on")

    async def test_new_install_can_take_control_without_legacy_automations(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        await self.hass.async_block_till_done()
        self.connection.context.return_value = Context(user_id="admin")
        await self.command(
            "climate_control_center/control/takeover", revision=1, confirmed=True, automations=[], reviewed=[],
        )
        self.assertTrue(self.connection.send_result.call_args.args[1]["control_status"]["enabled"])
        runtime = self.hass.data["climate_control_center"]
        self.assertEqual((await runtime.handover.async_snapshot())["legacy"], [])
        await runtime.controller.async_deactivate(preserve_handover=True)
        await runtime.controller.async_resume_handover_after_review()
        self.assertTrue(runtime.controller.enabled)

    async def test_automation_review_is_rechecked_before_any_disable(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.hass.states.async_set(
            "automation.old", "on", {"friendly_name": "Climate - Heating - Radiator Control"}
        )
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/configuration")
        reviewed = self.connection.send_result.call_args.args[1]["automations"]
        runtime = self.hass.data["climate_control_center"]
        entered, release = asyncio.Event(), asyncio.Event()
        original_arm = runtime.handover.async_arm
        calls = []

        async def delayed_arm(*args, **kwargs):
            await original_arm(*args, **kwargs)
            entered.set()
            await release.wait()

        self.hass.services.async_register("automation", "turn_off", lambda call: calls.append(call))
        self.connection.context.return_value = Context(user_id="admin")
        with patch.object(runtime.handover, "async_arm", side_effect=delayed_arm):
            takeover = asyncio.create_task(self.command(
                "climate_control_center/control/takeover", revision=1, confirmed=True,
                automations=["automation.old"], reviewed=reviewed,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            self.hass.states.async_set("automation.old", "on", {"friendly_name": "Changed automation"})
            release.set()
            await takeover
        self.assertIn("discovery changed", self.connection.send_error.call_args.args[2])
        self.assertEqual(calls, [])
        self.assertTrue((await runtime.handover.async_snapshot())["migration_pending"])
        self.assertFalse(runtime.controller.enabled)

    async def test_partial_migration_remains_recorded_and_cannot_resume_after_reload(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.hass.states.async_set("automation.old", "on")
        self.hass.states.async_set("automation.second", "on")
        self.hass.services.async_register(
            "automation", "turn_off", lambda _call: self.hass.states.async_set("automation.old", "off")
        )
        self.hass.services.async_register(
            "automation", "turn_on", lambda call: [
                self.hass.states.async_set(entity_id, "on") for entity_id in call.data["entity_id"]
            ]
        )
        await self.hass.async_block_till_done()
        self.connection.context.return_value = Context(user_id="admin")
        await self.command("climate_control_center/configuration")
        reviewed = self.connection.send_result.call_args.args[1]["automations"]
        await self.command(
            "climate_control_center/control/takeover", revision=1, confirmed=True,
            automations=["automation.old", "automation.second"], reviewed=reviewed,
        )
        self.assertEqual(self.connection.send_error.call_args.args[1], "handover_rejected")
        runtime = self.hass.data["climate_control_center"]
        self.assertTrue((await runtime.handover.async_snapshot())["migration_pending"])
        self.assertEqual(self.hass.states.get("automation.old").state, "off")
        self.assertEqual(self.hass.states.get("automation.second").state, "on")
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        self.hass.states.async_set("automation.old", "off")
        self.hass.states.async_set("automation.second", "off")
        await self.command("climate_control_center/control/resume", confirmed=True)
        self.assertIn("Interrupted automation migration", self.connection.send_error.call_args.args[2])
        self.assertFalse(self.hass.data["climate_control_center"].controller.enabled)
        await self.command("climate_control_center/control/stop", confirmed=True, restore_automations=True)
        self.assertFalse(self.connection.send_result.call_args.args[1]["control_status"]["recovery_required"])
        self.assertEqual(self.hass.states.get("automation.old").state, "on")
        self.assertEqual(self.hass.states.get("automation.second").state, "on")

    async def test_live_schedule_pause_preserves_current_state_until_resumed(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        runtime = self.hass.data["climate_control_center"]
        legacy = ("automation.heat", "automation.ac", "automation.boiler")
        for entity_id in legacy:
            self.hass.states.async_set(entity_id, "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
        )}
        calls = []

        @callback
        def mode_service(call):
            calls.append(call)
            self.hass.states.async_set(
                call.data["entity_id"], call.data["hvac_mode"],
                {"temperature": 21, "hvac_action": "off"}, context=call.context,
            )

        @callback
        def schedule_service(_call):
            return {"schedule.heat": schedule}

        self.hass.services.async_register("climate", "set_hvac_mode", mode_service)
        self.hass.services.async_register(
            "schedule", "get_schedule", schedule_service, supports_response=SupportsResponse.ONLY
        )
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/control/pause", entity_id="climate.room", paused=True, revision=1)
        self.assertEqual(self.connection.send_error.call_args.args[1], "invalid_pause")
        await runtime.controller.async_activate(legacy)
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/control/pause", entity_id="climate.room", paused=True, revision=0)
        self.assertEqual(self.connection.send_error.call_args.args[1], "conflict")
        await self.command("climate_control_center/control/pause", entity_id="climate.room", paused=True, revision=1)
        self.assertIsNotNone(self.connection.send_result.call_args.args[1]["exclusion"])
        self.hass.states.async_set("schedule.heat", "off")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual(calls, [])
        await self.command("climate_control_center/control/pause", entity_id="climate.room", paused=False, revision=1)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(len(calls), 1)

    async def test_admin_takeover_restores_original_automation_states_on_stop(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        runtime = self.hass.data["climate_control_center"]
        legacy = ("automation.heat", "automation.ac", "automation.boiler")
        for entity_id in legacy:
            self.hass.states.async_set(entity_id, "on")
        self.hass.states.async_set(legacy[1], "off")
        self.hass.states.async_set("automation.unselected", "on")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21, "hvac_action": "heating"})
        await self.hass.async_block_till_done()
        calls = []

        @callback
        def stop_automations(call):
            calls.append(call)
            for entity_id in call.data["entity_id"]:
                self.hass.states.async_set(entity_id, "off")

        @callback
        def start_automations(call):
            self.assertFalse(runtime.controller.enabled)
            calls.append(call)
            for entity_id in call.data["entity_id"]:
                self.hass.states.async_set(entity_id, "on")

        self.hass.services.async_register("automation", "turn_off", stop_automations)
        self.hass.services.async_register("automation", "turn_on", start_automations)
        self.connection.context.return_value = Context(user_id="admin")
        await self.command("climate_control_center/configuration")
        reviewed = self.connection.send_result.call_args.args[1]["automations"]
        args = dict(automations=list(legacy), reviewed=reviewed, revision=1)
        await self.command("climate_control_center/control/takeover", **args, confirmed=False)
        self.assertEqual(self.connection.send_error.call_args.args[1], "confirmation_required")
        await self.command("climate_control_center/control/takeover", **{**args, "revision": 0}, confirmed=True)
        self.assertEqual(self.connection.send_error.call_args.args[1], "handover_rejected")
        self.assertEqual(calls, [])
        await self.command("climate_control_center/control/takeover", **args, confirmed=True)
        self.assertTrue(self.connection.send_result.call_args.args[1]["control_status"]["enabled"])
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].data["stop_actions"])
        self.assertEqual((await runtime.handover.async_snapshot())["original_automation_states"], {
            legacy[0]: "on", legacy[1]: "off", legacy[2]: "on",
        })
        await self.hass.async_block_till_done()

        @callback
        def outside_command(_call):
            return None

        self.hass.services.async_register("climate", "manual_test", outside_command)
        await self.hass.services.async_call(
            "climate", "manual_test", {"entity_id": "climate.room"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/configuration")
        status = self.connection.send_result.call_args.args[1]["control_status"]
        self.assertTrue(status["external_review_required"])
        self.assertEqual(status["external_commands"][-1]["service"], "climate.manual_test")
        self.assertEqual(status["external_commands"][-1]["targets"], "entity_id: climate.room")
        await self.command("climate_control_center/control/review_command", confirmed=False)
        self.assertEqual(self.connection.send_error.call_args.args[1], "confirmation_required")
        self.assertTrue(runtime.controller.external_review_required)
        await self.command("climate_control_center/control/review_command", confirmed=True)
        self.assertFalse(self.connection.send_result.call_args.args[1]["control_status"]["external_review_required"])

        @callback
        def set_target(call):
            pass

        self.hass.services.async_register("input_number", "set_value", set_target)
        await self.hass.services.async_call(
            "input_number", "set_value", {"entity_id": "input_number.target", "value": 21}, blocking=True,
        )
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/configuration")
        status = self.connection.send_result.call_args.args[1]["control_status"]
        self.assertFalse(status["external_review_required"])
        self.assertEqual(status["pending_targets"]["input_number.target"]["value"], 21)
        await self.command("climate_control_center/control/review_command", confirmed=True)
        self.assertEqual(self.connection.send_result.call_args.args[1]["control_status"]["pending_targets"], {})

        @callback
        def set_mode(call):
            pass

        self.hass.services.async_register("climate", "set_hvac_mode", set_mode)
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": "climate.room", "hvac_mode": "heat"}, blocking=True,
        )
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/configuration")
        status = self.connection.send_result.call_args.args[1]["control_status"]
        self.assertEqual(status["pending_modes"]["climate.room"]["mode"], "heat")
        await self.command("climate_control_center/control/review_command", confirmed=True)
        self.assertEqual(self.connection.send_result.call_args.args[1]["control_status"]["pending_modes"], {})

        await self.command("climate_control_center/control/stop", confirmed=False)
        self.assertEqual(self.connection.send_error.call_args.args[1], "confirmation_required")
        self.assertTrue(runtime.controller.enabled)
        await self.command("climate_control_center/control/stop", confirmed=True, restore_automations=True)
        self.assertFalse(self.connection.send_result.call_args.args[1]["control_status"]["enabled"])
        self.assertEqual(self.connection.send_result.call_args.args[1]["manual_automations"], [])
        self.assertEqual(await runtime.handover.async_snapshot(), {"active": False})
        self.assertEqual(self.hass.states.get("climate.room").state, "heat")
        self.assertEqual([self.hass.states.get(entity_id).state for entity_id in legacy], ["on", "off", "on"])
        self.assertEqual(self.hass.states.get("automation.unselected").state, "on")
        self.assertEqual(set(calls[-1].data["entity_id"]), {legacy[0], legacy[2]})

    async def test_recovery_release_requires_confirmation_and_forwards_review_snapshot(self):
        runtime = self.hass.data["climate_control_center"]
        values = {
            "entity_id": "climate.room", "expected_state": "off",
            "expected_updated": "2027-01-01T15:10:32+00:00",
        }
        with patch.object(runtime.controller, "async_release_recovery_after_review", new=AsyncMock()) as release:
            await self.command("climate_control_center/control/release_recovery", confirmed=False, **values)
            self.assertEqual(self.connection.send_error.call_args.args[1], "confirmation_required")
            release.assert_not_awaited()
            await self.command("climate_control_center/control/release_recovery", confirmed=True, **values)
            release.assert_awaited_once_with(*values.values())
            self.assertFalse(self.connection.send_result.call_args.args[1]["control_status"]["enabled"])

    async def test_recorded_interrupted_recovery_requires_review_before_resume(self):
        runtime = self.hass.data["climate_control_center"]
        legacy = ("automation.heat", "automation.ac", "automation.boiler")
        await runtime.handover.async_arm(legacy, 0)
        await runtime.handover.async_mark_recovery("climate.room")
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        runtime = self.hass.data["climate_control_center"]
        await self.command("climate_control_center/configuration")
        self.assertEqual(self.connection.send_result.call_args.args[1]["handover"]["pending_recovery"], "climate.room")
        await self.command("climate_control_center/control/resume", confirmed=True)
        self.assertEqual(self.connection.send_error.call_args.args[1], "handover_rejected")
        self.assertIn("interrupted radiator recovery", self.connection.send_error.call_args.args[2])
        self.assertFalse(runtime.controller.enabled)
        await self.command("climate_control_center/control/recovery_snapshot", entity_id="climate.room")
        self.assertIn("unavailable", self.connection.send_error.call_args.args[2])
        self.hass.states.async_set("climate.room", "off", {"temperature": 7})
        state = self.hass.states.get("climate.room")
        await self.command("climate_control_center/control/recovery_snapshot", entity_id=state.entity_id)
        review = self.connection.send_result.call_args.args[1]
        self.assertEqual(review, {
            "entity_id": state.entity_id, "state": state.state,
            "last_updated": state.last_updated.isoformat(), "temperature": 7,
        })
        self.hass.states.async_set("climate.room", "off", {"temperature": 8})
        await self.command(
            "climate_control_center/control/release_recovery", confirmed=True,
            entity_id=state.entity_id, expected_state=review["state"],
            expected_updated=review["last_updated"],
        )
        self.assertIn("state changed", self.connection.send_error.call_args.args[2])
        self.assertEqual((await runtime.handover.async_snapshot())["pending_recovery"], state.entity_id)
        await self.command("climate_control_center/control/recovery_snapshot", entity_id=state.entity_id)
        review = self.connection.send_result.call_args.args[1]
        await self.command(
            "climate_control_center/control/release_recovery", confirmed=True,
            entity_id=state.entity_id, expected_state=review["state"],
            expected_updated=review["last_updated"],
        )
        self.assertFalse(self.connection.send_result.call_args.args[1]["control_status"]["enabled"])
        self.assertNotIn("pending_recovery", await runtime.handover.async_snapshot())
        await self.command("climate_control_center/control/stop", confirmed=True, restore_automations=True)
        self.assertEqual(await runtime.handover.async_snapshot(), {"active": False})
        self.assertEqual(self.connection.send_result.call_args.args[1]["manual_automations"], list(legacy))

    async def test_older_card_stop_does_not_restore_automations_without_consent(self):
        runtime = self.hass.data["climate_control_center"]
        self.hass.states.async_set("automation.heat", "off")
        await runtime.handover.async_arm(
            ("automation.heat",), 0, original_automation_states={"automation.heat": "on"}
        )
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        with patch.object(type(self.hass.services), "async_call", new=AsyncMock()) as service:
            await self.command("climate_control_center/control/stop", confirmed=True)
            service.assert_not_awaited()
        self.assertEqual(self.hass.states.get("automation.heat").state, "off")
        self.assertEqual(await self.hass.data["climate_control_center"].handover.async_snapshot(), {"active": False})

    async def test_failed_restoration_is_recorded_and_can_be_retried_after_reload(self):
        runtime = self.hass.data["climate_control_center"]
        legacy = ("automation.previously_on", "automation.previously_off")
        self.hass.states.async_set(legacy[0], "off")
        self.hass.states.async_set(legacy[1], "on")
        await runtime.handover.async_arm(
            legacy, 0, original_automation_states={legacy[0]: "on", legacy[1]: "off"}
        )
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        calls = []

        @callback
        def turn_off(call):
            calls.append(("off", list(call.data["entity_id"])))
            for entity_id in call.data["entity_id"]:
                self.hass.states.async_set(entity_id, "off")

        @callback
        def turn_on_fails(call):
            calls.append(("failed_on", list(call.data["entity_id"])))

        self.hass.services.async_register("automation", "turn_off", turn_off)
        self.hass.services.async_register("automation", "turn_on", turn_on_fails)
        await self.command("climate_control_center/control/stop", confirmed=True, restore_automations=True)
        self.assertIn("restoration was not confirmed", self.connection.send_error.call_args.args[2])
        runtime = self.hass.data["climate_control_center"]
        self.assertTrue(runtime.controller.recovery_required)
        self.assertTrue((await runtime.handover.async_snapshot())["restoration_pending"])
        self.assertEqual(calls, [("off", [legacy[1]]), ("failed_on", [legacy[0]])])
        await self.command("climate_control_center/control/stop", confirmed=True)
        self.assertIn("restoration requires review", self.connection.send_error.call_args.args[2])
        self.assertTrue((await runtime.handover.async_snapshot())["restoration_pending"])

        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        await self.command("climate_control_center/control/resume", confirmed=True)
        self.assertIn("restoration requires review", self.connection.send_error.call_args.args[2])
        self.assertFalse(self.hass.data["climate_control_center"].controller.enabled)

        @callback
        def turn_on(call):
            calls.append(("on", list(call.data["entity_id"])))
            for entity_id in call.data["entity_id"]:
                self.hass.states.async_set(entity_id, "on")

        self.hass.services.async_register("automation", "turn_on", turn_on)
        await self.command("climate_control_center/control/stop", confirmed=True, restore_automations=True)
        self.assertEqual(self.connection.send_result.call_args.args[1]["manual_automations"], [])
        self.assertEqual([self.hass.states.get(entity_id).state for entity_id in legacy], ["on", "off"])
        self.assertEqual(calls[-1], ("on", [legacy[0]]))

    async def test_restore_does_not_enable_automations_if_disabling_fails(self):
        runtime = self.hass.data["climate_control_center"]
        self.hass.states.async_set("automation.originally_on", "off")
        self.hass.states.async_set("automation.originally_off", "on")
        await runtime.handover.async_arm(
            ("automation.originally_on", "automation.originally_off"), 0,
            original_automation_states={"automation.originally_on": "on", "automation.originally_off": "off"},
        )
        await async_unload_entry(self.hass, Mock())
        await async_setup_entry(self.hass, Mock())
        calls = []
        self.hass.services.async_register("automation", "turn_off", lambda call: calls.append(call.service))
        self.hass.services.async_register("automation", "turn_on", lambda call: calls.append(call.service))
        await self.command("climate_control_center/control/stop", confirmed=True, restore_automations=True)
        self.assertIn("restoration was not confirmed", self.connection.send_error.call_args.args[2])
        self.assertEqual(calls, ["turn_off"])
        self.assertTrue((await self.hass.data["climate_control_center"].handover.async_snapshot())["restoration_pending"])

    async def test_pending_takeover_can_be_cancelled_before_any_equipment_action(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        runtime = self.hass.data["climate_control_center"]
        legacy = ("automation.heat", "automation.ac", "automation.boiler")
        for entity_id in legacy:
            self.hass.states.async_set(entity_id, "off")
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18})
        await self.hass.async_block_till_done()
        entered = asyncio.Event()
        release = asyncio.Event()
        original_arm = runtime.handover.async_arm

        async def delayed_arm(automations, revision):
            entered.set()
            await release.wait()
            await original_arm(automations, revision)

        with patch.object(runtime.handover, "async_arm", side_effect=delayed_arm):
            activation = asyncio.create_task(runtime.controller.async_activate(legacy))
            await asyncio.wait_for(entered.wait(), 2)
            await self.command("climate_control_center/configuration")
            self.assertTrue(self.connection.send_result.call_args.args[1]["control_status"]["starting"])
            stop = asyncio.create_task(self.command("climate_control_center/control/stop", confirmed=True))
            await asyncio.sleep(0)
            release.set()
            with self.assertRaisesRegex(RuntimeError, "activation was cancelled"):
                await activation
            await stop
        self.assertFalse(runtime.controller.enabled)
        self.assertEqual(self.hass.states.get("climate.room").state, "off")
        self.assertEqual(await runtime.handover.async_snapshot(), {"active": False})

    async def test_exclusions_change_only_the_preview_and_can_be_reversed(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18})
        days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        schedule = {day: [] for day in days}
        schedule["monday"] = [{"from": "17:00", "to": "21:00"}]
        now = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)
        requests = []

        @callback
        def get_schedule(call):
            requests.append(call.data["entity_id"])
            return {"schedule.heat": schedule}

        self.hass.services.async_register(
            "schedule", "get_schedule", get_schedule, supports_response=SupportsResponse.ONLY
        )
        with patch("custom_components.climate_control_center.websocket.dt_util.utcnow", return_value=now):
            await self.command(
                "climate_control_center/exclusion/set",
                entity_id="climate.room", excluded=True, revision=1,
            )
            result = self.connection.send_result.call_args.args[1]
            self.assertFalse(result["control_enabled"])
            self.assertEqual(result["exclusion"]["resume_at"], "2026-12-14T17:00:00+00:00")
            await self.command("climate_control_center/preview")
            result = self.connection.send_result.call_args.args[1]
            self.assertIn("climate.room", result["exclusions"])
            self.assertFalse(any(action["entity_id"] == "climate.room" for action in result["actions"]))
            await self.command(
                "climate_control_center/exclusion/set",
                entity_id="climate.room", excluded=False, revision=1,
            )
            await self.command("climate_control_center/preview")
            result = self.connection.send_result.call_args.args[1]
            self.assertEqual(result["exclusions"], {})
            self.assertTrue(any(action["entity_id"] == "climate.room" for action in result["actions"]))
            self.assertEqual(requests, ["schedule.heat", "schedule.heat"])

    async def test_unload_removes_access_to_configuration(self):
        await async_unload_entry(self.hass, Mock())
        self.assertNotIn("climate_control_center", self.hass.data)

    async def test_clear_all_simulated_pauses_is_revision_checked_and_never_controls_devices(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [
                {"name": "One", "radiator": "climate.one", "heat_target": "input_number.one"},
                {"name": "Two", "radiator": "climate.two", "heat_target": "input_number.two"},
            ],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("schedule.heat", "on")
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in (
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
        )}

        @callback
        def get_schedule(_call):
            return {"schedule.heat": schedule}

        self.hass.services.async_register(
            "schedule", "get_schedule", get_schedule, supports_response=SupportsResponse.ONLY
        )
        with patch.object(type(self.hass.services), "async_call", wraps=self.hass.services.async_call) as calls:
            for entity_id in ("climate.one", "climate.two"):
                await self.command(
                    "climate_control_center/exclusion/set",
                    entity_id=entity_id, excluded=True, revision=1,
                )
            await self.command("climate_control_center/exclusion/clear", revision=0)
            self.assertEqual(self.connection.send_error.call_args.args[1], "conflict")
            runtime = self.hass.data["climate_control_center"]
            self.assertEqual(len(await runtime.exclusions.async_load()), 2)
            with patch.object(type(runtime.controller), "enabled", new_callable=PropertyMock, return_value=True):
                await self.command("climate_control_center/exclusion/clear", revision=1)
                self.assertEqual(self.connection.send_error.call_args.args[1], "controller_active")
                await self.command(
                    "climate_control_center/exclusion/set",
                    entity_id="climate.one", excluded=False, revision=1,
                )
                self.assertEqual(self.connection.send_error.call_args.args[1], "controller_active")
            self.assertEqual(len(await runtime.exclusions.async_load()), 2)
            await self.command("climate_control_center/exclusion/clear", revision=1)
            self.assertEqual(self.connection.send_result.call_args.args[1]["exclusions"], {})
            self.assertEqual(await runtime.exclusions.async_load(), {})
            self.assertTrue(all(call.args[0] == "schedule" for call in calls.await_args_list))

    async def test_configuration_and_state_updates_never_start_device_control(self):
        calls = []

        @callback
        def capture(call):
            calls.append(call)

        self.hass.services.async_register("climate", "set_hvac_mode", capture)
        self.hass.services.async_register("climate", "set_temperature", capture)
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 18})
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/preview")
        await self.hass.async_block_till_done()
        self.assertEqual(calls, [])

    async def test_manual_ac_events_and_rapid_schedule_changes_are_tracked_in_order(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{"name": "Room", "ac": "climate.ac",
                       "ac_target": "input_number.ac", "sensor": "sensor.room",
                       "override": "input_boolean.override"}],
        }
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("climate.ac", "off")
        self.hass.states.async_set("input_boolean.override", "on")
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        await self.hass.async_block_till_done()
        self.hass.states.async_set("climate.ac", "heat", context=Context(user_id="user"))
        await self.hass.async_block_till_done()
        state = self.hass.data["climate_control_center"].control_state
        self.assertIn("climate.ac", (await state.async_snapshot())["manual_ac"])
        self.hass.states.async_set("schedule.ac", "off")
        self.hass.states.async_set("schedule.ac", "on")
        await self.hass.async_block_till_done()
        self.assertNotIn("climate.ac", (await state.async_snapshot())["manual_ac"])
        self.hass.states.async_set("climate.ac", "cool", context=Context(user_id="user"))
        await self.hass.async_block_till_done()
        self.assertIn("climate.ac", (await state.async_snapshot())["manual_ac"])
        self.hass.states.async_set("input_boolean.override", "off")
        await self.hass.async_block_till_done()
        self.assertNotIn("climate.ac", (await state.async_snapshot())["manual_ac"])

    async def test_excluded_boost_end_persists_across_restart_and_manual_report_clears_it(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room",
                       "heat_target": "input_number.target", "heat_boost": "timer.boost"}],
        }
        days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        schedule = {day: [{"from": "00:00", "to": "23:59"}] for day in days}

        @callback
        def get_schedule(_call):
            return {"schedule.heat": schedule}

        self.hass.services.async_register(
            "schedule", "get_schedule", get_schedule, supports_response=SupportsResponse.ONLY
        )
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("timer.boost", "active")
        self.hass.states.async_set("climate.room", "heat")
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        await self.hass.async_block_till_done()
        await self.command(
            "climate_control_center/exclusion/set", entity_id="climate.room", excluded=True, revision=1
        )
        self.assertIsNotNone(self.connection.send_result.call_args.args[1]["exclusion"])
        await self.hass.async_block_till_done()

        await async_unload_entry(self.hass, Mock())
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        await async_setup(self.hass, {})
        self.hass.services.async_register(
            "schedule", "get_schedule", get_schedule, supports_response=SupportsResponse.ONLY
        )
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("timer.boost", "idle")
        self.hass.states.async_set("climate.room", "heat")
        await async_setup_entry(self.hass, Mock())
        await self.hass.async_block_till_done()
        runtime = self.hass.data["climate_control_center"]
        record = (await runtime.control_state.async_snapshot())["boosts"]["climate.room"]
        self.assertIsNotNone(record["pending"])
        self.assertIsNone(record["review"])
        await self.command("climate_control_center/preview")
        self.assertIn(
            {"entity_id": "climate.room", "operation": "set_hvac_mode", "value": "off"},
            self.connection.send_result.call_args.args[1]["actions"],
        )
        self.hass.states.async_set("climate.room", "heat", context=Context(user_id="user"))
        await self.hass.async_block_till_done()
        record = (await runtime.control_state.async_snapshot())["boosts"]["climate.room"]
        self.assertIsNone(record["pending"])
        await self.command("climate_control_center/preview")
        self.assertFalse(any(
            action["entity_id"] == "climate.room"
            for action in self.connection.send_result.call_args.args[1]["actions"]
        ))

    async def test_preview_respects_manual_ac_change_until_schedule_ends(self):
        writes = []

        @callback
        def capture(call):
            writes.append(call)

        self.hass.services.async_register("climate", "set_hvac_mode", capture)
        self.hass.services.async_register("climate", "set_temperature", capture)
        self.hass.services.async_register("input_boolean", "turn_on", capture)
        self.hass.services.async_register("input_boolean", "turn_off", capture)
        self.hass.services.async_register("input_select", "select_option", capture)
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{"name": "Room", "ac": "climate.ac",
                       "ac_target": "input_number.ac", "sensor": "sensor.room"}],
        }
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.ac", "on")
        self.hass.states.async_set("input_number.ac", "22")
        self.hass.states.async_set("sensor.room", "19")
        self.hass.states.async_set("climate.ac", "off", {"temperature": 18})
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        await self.hass.async_block_till_done()
        self.hass.states.async_set("climate.ac", "cool", {"temperature": 18}, context=Context(user_id="user"))
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/preview")
        self.assertFalse(any(
            action["entity_id"] == "climate.ac"
            for action in self.connection.send_result.call_args.args[1]["actions"]
        ))
        self.hass.states.async_set("schedule.ac", "off")
        self.hass.states.async_set("schedule.ac", "on")
        await self.hass.async_block_till_done()
        await self.command("climate_control_center/preview")
        self.assertIn(
            {"entity_id": "climate.ac", "operation": "set_hvac_mode", "value": "cool"},
            self.connection.send_result.call_args.args[1]["actions"],
        )
        self.assertEqual(writes, [])

    async def test_multisplit_helper_mode_is_recorded_and_survives_reload(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room", "ac_system": "split"}],
        }
        self.hass.states.async_set("input_select.mode", "idle")
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        await self.hass.async_block_till_done()
        self.hass.states.async_set("input_select.mode", "heat")
        await self.hass.async_block_till_done()
        await async_unload_entry(self.hass, Mock())
        self.hass.states.async_remove("input_select.mode")
        await async_setup_entry(self.hass, Mock())
        await self.hass.async_block_till_done()
        state = await self.hass.data["climate_control_center"].control_state.async_snapshot()
        self.assertEqual(state["latches"]["split"], {
            "mode": "heat", "members": ["climate.ac"], "source": "input_select.mode",
        })

    async def test_preview_reports_transition_storage_failure(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room",
                       "heat_target": "input_number.target", "heat_boost": "timer.boost"}],
        }
        self.hass.states.async_set("timer.boost", "idle")
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        await self.hass.async_block_till_done()
        runtime = self.hass.data["climate_control_center"]
        with (
            patch.object(runtime.control_state._store, "async_save", new=AsyncMock(side_effect=RuntimeError("disk failure"))),
            self.assertLogs("custom_components.climate_control_center.transition_monitor", level="ERROR"),
        ):
            self.hass.states.async_set("timer.boost", "active")
            await self.hass.async_block_till_done()
        await self.command("climate_control_center/preview")
        self.assertEqual(self.connection.send_error.call_args.args[1], "tracking_error")
        with self.assertRaisesRegex(RuntimeError, "transition tracking failed"):
            await async_unload_entry(self.hass, Mock())

    async def test_preview_reports_cancelled_transition_worker(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room",
                       "heat_target": "input_number.target", "heat_boost": "timer.boost"}],
        }
        self.hass.states.async_set("timer.boost", "idle")
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        await self.hass.async_block_till_done()
        runtime = self.hass.data["climate_control_center"]
        entered = asyncio.Event()

        async def stalled_save(_data):
            entered.set()
            await asyncio.Event().wait()

        with (
            patch.object(runtime.control_state._store, "async_save", new=stalled_save),
            self.assertLogs("custom_components.climate_control_center.transition_monitor", level="ERROR"),
        ):
            self.hass.states.async_set("timer.boost", "active")
            await asyncio.wait_for(entered.wait(), 2)
            task = runtime.transition_monitor._task
            self.assertIsNotNone(task)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
        await self.command("climate_control_center/preview")
        self.assertEqual(self.connection.send_error.call_args.args[1], "tracking_error")
        with self.assertRaisesRegex(RuntimeError, "transition tracking failed"):
            await async_unload_entry(self.hass, Mock())

    async def test_restart_reconciles_missed_period_without_device_calls(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        schedule = {day: [] for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}
        schedule["monday"] = [{"from": "17:00", "to": "21:00"}]
        self.hass.states.async_set("schedule.heat", "off")
        runtime = self.hass.data["climate_control_center"]
        await runtime.exclusions.async_load()
        await runtime.exclusions.async_exclude(
            "climate.room", "schedule.heat", schedule, timezone_name=self.hass.config.time_zone,
            now=datetime(2026, 12, 14, 7, tzinfo=timezone.utc),
        )
        await async_unload_entry(self.hass, Mock())
        now = datetime(2026, 12, 14, 18, tzinfo=timezone.utc)
        with (
            patch("custom_components.climate_control_center.websocket.dt_util.utcnow", return_value=now),
            patch.object(type(self.hass.services), "async_call", new=AsyncMock(return_value={"schedule.heat": schedule})) as service,
        ):
            await async_setup_entry(self.hass, Mock())
            await self.hass.async_block_till_done()
            self.assertEqual(await self.hass.data["climate_control_center"].exclusions.async_load(), {})
            self.assertTrue(service.await_count)
            self.assertTrue(all(call.args[:2] == ("schedule", "get_schedule") for call in service.await_args_list))

    async def test_observed_clock_change_resumes_only_matching_simulated_schedule(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        self.hass.config.time_zone = "Europe/London"
        schedule = {day: [] for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}
        schedule["sunday"] = [{"from": "01:30", "to": "03:30"}]
        created = datetime(2026, 10, 25, 0, tzinfo=timezone.utc)
        runtime = self.hass.data["climate_control_center"]
        await runtime.exclusions.async_load()
        await runtime.exclusions.async_exclude(
            "climate.room", "schedule.heat", schedule,
            timezone_name="Europe/London", now=created,
        )
        self.hass.states.async_set("schedule.heat", "on")
        start = created + timedelta(minutes=30)
        with (
            patch("custom_components.climate_control_center.websocket.dt_util.utcnow", return_value=start),
            patch.object(type(self.hass.services), "async_call", new=AsyncMock(return_value={"schedule.heat": schedule})) as service,
        ):
            self.hass.bus.async_fire(EVENT_STATE_CHANGED, {
                "entity_id": "schedule.heat",
                "old_state": State("schedule.heat", "off", last_changed=created),
                "new_state": State("schedule.heat", "on", last_changed=start),
            })
            await self.hass.async_block_till_done()
            self.assertEqual(await runtime.exclusions.async_load(), {})
            self.assertTrue(service.await_count)
            self.assertTrue(all(call.args[:2] == ("schedule", "get_schedule") for call in service.await_args_list))

    async def test_periodic_reconciliation_and_unload(self):
        config = {
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        }
        await self.command("climate_control_center/configuration/save", revision=0, configuration=config)
        schedule = {day: [] for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}
        schedule["monday"] = [{"from": "17:00", "to": "21:00"}]
        self.hass.states.async_set("schedule.heat", "off")
        runtime = self.hass.data["climate_control_center"]
        await runtime.exclusions.async_load()
        created = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)
        await runtime.exclusions.async_exclude(
            "climate.room", "schedule.heat", schedule,
            timezone_name=self.hass.config.time_zone, now=created,
        )
        await async_unload_entry(self.hass, Mock())
        unsubscribe = Mock()
        with (
            patch("custom_components.climate_control_center.websocket.dt_util.utcnow", return_value=created) as clock,
            patch("custom_components.climate_control_center.exclusion_monitor.async_track_time_interval", return_value=unsubscribe) as interval,
            patch.object(type(self.hass.services), "async_call", new=AsyncMock(return_value={"schedule.heat": schedule})) as service,
        ):
            await async_setup_entry(self.hass, Mock())
            await self.hass.async_block_till_done()
            runtime = self.hass.data["climate_control_center"]
            self.assertIn("climate.room", await runtime.exclusions.async_load())
            self.assertEqual(interval.call_args.args[2], timedelta(minutes=1))
            clock.return_value = created + timedelta(hours=11)
            interval.call_args.args[1](clock.return_value)
            await self.hass.async_block_till_done()
            self.assertEqual(await runtime.exclusions.async_load(), {})
            self.assertTrue(all(call.args[:2] == ("schedule", "get_schedule") for call in service.await_args_list))
            await async_unload_entry(self.hass, Mock())
            unsubscribe.assert_called_once()

    async def test_home_assistant_discovers_manifest_and_config_flow(self):
        source = Path(__file__).resolve().parents[1] / "custom_components" / "climate_control_center"
        destination = Path(self.temp.name) / "custom_components" / "climate_control_center"
        await asyncio.to_thread(
            shutil.copytree, source, destination, ignore=shutil.ignore_patterns("__pycache__")
        )
        loader.async_setup(self.hass)
        integration = await loader.async_get_integration(self.hass, "climate_control_center")
        self.assertTrue(integration.config_flow)
        flow_module = await integration.async_get_platform("config_flow")
        self.assertTrue(hasattr(flow_module, "ClimateControlCenterConfigFlow"))


if __name__ == "__main__":
    unittest.main()
