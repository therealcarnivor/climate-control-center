"""Test guarded device service execution using a Home Assistant core."""

import asyncio
import tempfile
import unittest
from unittest.mock import patch

from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.util import dt as dt_util

from custom_components.climate_control_center.configuration import validate_configuration
from custom_components.climate_control_center.executor import (
    ActionExecutor,
    ExecutionResult,
    _recovery_delay,
)
from custom_components.climate_control_center.planner import Action, build_plan


class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.executor = ActionExecutor(self.hass)
        self.calls = []
        self.hass.states.async_set("climate.room", "heat", {"temperature": 21})

        @callback
        def mode_service(call):
            self.calls.append(call)
            self.hass.states.async_set(
                call.data["entity_id"], call.data["hvac_mode"],
                {"temperature": 21}, context=call.context,
            )

        self.hass.services.async_register("climate", "set_hvac_mode", mode_service)

    async def asyncTearDown(self):
        self.executor.disable()
        await self.hass.async_stop()
        self.temp.cleanup()

    async def test_disabled_and_stale_actions_never_call_services(self):
        action = Action("climate.room", "set_hvac_mode", "off")
        self.assertEqual(await self.executor.async_execute(action, lambda _: True), ExecutionResult.DISABLED)
        self.executor.enable()
        self.assertEqual(await self.executor.async_execute(action, lambda _: False), ExecutionResult.STALE)
        self.assertEqual(self.calls, [])
        self.assertEqual(await self.executor.async_execute(action, lambda _: True), ExecutionResult.COMPLETED)
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.calls[0].context.user_id)
        self.assertEqual(self.calls[0].data["hvac_mode"], "off")

    async def test_invalid_actions_are_rejected_without_calls(self):
        self.executor.enable()
        for action in (
            Action("switch.room", "set_hvac_mode", "heat"),
            Action("climate.room", "set_hvac_mode", "auto"),
            Action("climate.room", "set_temperature", float("nan")),
            Action("climate.room", "set_temperature", True),
            Action("input_boolean.override", "turn_off", "off"),
            Action("climate.room", "delete"),
            Action("climate.room", "set_fan_mode", True),
            Action("climate.room", "set_swing_mode", ""),
            Action("switch.room", "set_swing_horizontal_mode", "left"),
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                await self.executor.async_execute(action, lambda _: True)
        self.assertEqual(self.calls, [])

    async def test_ac_commands_are_paced_per_unit_and_different_units_run_in_parallel(self):
        self.executor.set_ac_entities(frozenset({"climate.first", "climate.second"}))
        self.executor.enable()
        calls = []
        both_started = asyncio.Event()
        started = set()

        async def service(call):
            entity_id = call.data["entity_id"]
            calls.append((entity_id, call.service, dict(call.data), self.hass.loop.time()))
            started.add(entity_id)
            if len(started) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), 2)

        for operation in ("set_fan_mode", "set_swing_mode", "set_swing_horizontal_mode"):
            self.hass.services.async_register("climate", operation, service)

        async def sequence(entity_id):
            for operation, value in (("set_fan_mode", "auto"), ("set_swing_mode", "vertical"),
                                     ("set_swing_horizontal_mode", "left")):
                self.assertEqual(
                    await self.executor.async_execute(Action(entity_id, operation, value), lambda _: True),
                    ExecutionResult.COMPLETED,
                )

        await asyncio.gather(sequence("climate.first"), sequence("climate.second"))
        for entity_id in started:
            unit_calls = [call for call in calls if call[0] == entity_id]
            self.assertEqual([call[1] for call in unit_calls],
                             ["set_fan_mode", "set_swing_mode", "set_swing_horizontal_mode"])
            for previous, current in zip(unit_calls, unit_calls[1:]):
                self.assertGreaterEqual(current[3] - previous[3], 1)
            self.assertEqual(unit_calls[0][2], {"entity_id": entity_id, "fan_mode": "auto"})
            self.assertEqual(unit_calls[1][2], {"entity_id": entity_id, "swing_mode": "vertical"})
            self.assertEqual(unit_calls[2][2], {"entity_id": entity_id, "swing_horizontal_mode": "left"})

    async def test_ac_wait_rechecks_authorization_and_disable(self):
        self.executor.set_ac_entities(frozenset({"climate.room"}))
        self.executor.enable()
        action = Action("climate.room", "set_hvac_mode", "off")
        await self.executor.async_execute(action, lambda _: True)
        allowed = True
        pending = asyncio.create_task(self.executor.async_execute(action, lambda _: allowed))
        await asyncio.sleep(0)
        allowed = False
        self.assertEqual(await pending, ExecutionResult.STALE)
        await self.executor.async_execute(action, lambda _: True)
        pending = asyncio.create_task(self.executor.async_execute(action, lambda _: True))
        await asyncio.sleep(0)
        self.executor.disable()
        self.assertEqual(await pending, ExecutionResult.DISABLED)
        self.assertEqual(len(self.calls), 2)

    async def test_exclusive_update_waits_for_parallel_ac_calls(self):
        self.executor.set_ac_entities(frozenset({"climate.room"}))
        self.executor.enable()
        started, finish = asyncio.Event(), asyncio.Event()

        async def service(_call):
            started.set()
            await finish.wait()

        self.hass.services.async_register("climate", "set_hvac_mode", service)
        pending = asyncio.create_task(self.executor.async_execute(
            Action("climate.room", "set_hvac_mode", "heat"), lambda _: True,
        ))
        await started.wait()
        entered = asyncio.Event()

        async def exclusive():
            async with self.executor.async_exclusive():
                entered.set()

        update = asyncio.create_task(exclusive())
        await asyncio.sleep(0)
        self.assertFalse(entered.is_set())
        finish.set()
        await asyncio.gather(pending, update)
        self.assertTrue(entered.is_set())

    async def test_exclusive_review_rechecks_authorization_after_ac_wait(self):
        self.executor.enable()
        entered, release = asyncio.Event(), asyncio.Event()

        async def wait(_action):
            entered.set()
            await release.wait()

        allowed = True
        async def review():
            async with self.executor.async_exclusive():
                await self.executor.async_call_exclusive(
                    Action("climate.room", "set_hvac_mode", "off"), authorized=lambda: allowed,
                )

        with patch.object(self.executor, "_wait_for_ac", side_effect=wait):
            pending = asyncio.create_task(review())
            await entered.wait()
            allowed = False
            release.set()
            with self.assertRaisesRegex(ValueError, "Control changed"):
                await pending
        self.assertEqual(self.calls, [])

    async def test_history_records_only_attempted_service_calls_and_failures(self):
        recorded = []
        executor = ActionExecutor(self.hass, lambda action, status: recorded.append((action, status)))
        action = Action("climate.room", "set_hvac_mode", "off")
        executor.enable()
        await executor.async_execute(action, lambda _: False)
        self.assertEqual(recorded, [])
        await executor.async_execute(action, lambda _: True)
        self.assertEqual(recorded, [(action, "attempted")])

        @callback
        def broken(_call):
            raise RuntimeError("service failed")

        self.hass.services.async_register("climate", "set_hvac_mode", broken)
        with self.assertRaisesRegex(RuntimeError, "service failed"):
            await executor.async_execute(action, lambda _: True)
        self.assertEqual(recorded[-2:], [(action, "attempted"), (action, "failed")])

    async def test_multisplit_conflict_is_recorded_and_only_sends_off(self):
        recorded = []
        executor = ActionExecutor(self.hass, lambda action, status: recorded.append((action, status)))
        executor.enable()
        action = Action("climate.room", "multisplit_conflict_off", "cool")
        self.assertEqual(await executor.async_execute(action, lambda _: True), ExecutionResult.COMPLETED)
        self.assertEqual(self.calls[-1].data["hvac_mode"], "off")
        self.assertEqual(recorded, [(action, "attempted")])

    async def test_supported_helper_and_temperature_services(self):
        self.executor.enable()

        @callback
        def capture(call):
            self.calls.append(call)

        self.hass.services.async_register("climate", "set_temperature", capture)
        self.hass.services.async_register("input_select", "select_option", capture)
        self.hass.services.async_register("input_boolean", "turn_off", capture)
        self.hass.services.async_register("input_boolean", "turn_on", capture)
        actions = (
            Action("climate.room", "set_temperature", 21.5),
            Action("input_select.mode", "select_option", "heat"),
            Action("input_boolean.override", "turn_off"),
            Action("input_boolean.override", "turn_on"),
        )
        for action in actions:
            self.assertEqual(
                await self.executor.async_execute(action, lambda _: True),
                ExecutionResult.COMPLETED,
            )
        self.assertEqual(
            [dict(call.data) for call in self.calls],
            [
                {"entity_id": "climate.room", "temperature": 21.5},
                {"entity_id": "input_select.mode", "option": "heat"},
                {"entity_id": "input_boolean.override"},
                {"entity_id": "input_boolean.override"},
            ],
        )

    async def test_guard_rechecks_real_plan_after_exclusion_or_schedule_change(self):
        config = validate_configuration({
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room", "heat_target": "input_number.target"}],
        })
        self.hass.states.async_set("input_boolean.occupied", "on")
        self.hass.states.async_set("schedule.heat", "on")
        self.hass.states.async_set("input_number.target", "21")
        self.hass.states.async_set("climate.room", "off", {"temperature": 21})
        excluded = set()

        def authorized(action):
            states = {state.entity_id: state for state in self.hass.states.async_all()}
            return action in build_plan(
                config, states, now=dt_util.utcnow(), excluded=frozenset(excluded)
            ).actions

        action = Action("climate.room", "set_hvac_mode", "heat")
        self.assertTrue(authorized(action))
        self.executor.enable()
        excluded.add("climate.room")
        self.assertEqual(await self.executor.async_execute(action, authorized), ExecutionResult.STALE)
        excluded.clear()
        self.hass.states.async_set("schedule.heat", "off")
        self.assertEqual(await self.executor.async_execute(action, authorized), ExecutionResult.STALE)
        self.assertEqual(self.calls, [])

    async def test_interlock_changed_during_authorization_blocks_action(self):
        self.executor.enable()

        def disable_during_check(_action):
            self.executor.disable()
            return True

        self.assertEqual(
            await self.executor.async_execute(
                Action("climate.room", "set_hvac_mode", "off"), disable_during_check
            ),
            ExecutionResult.DISABLED,
        )
        self.assertEqual(self.calls, [])

    async def test_recovery_does_not_turn_off_a_radiator_not_heating(self):
        self.executor.enable()
        self.hass.states.async_set("climate.room", "off")
        self.assertEqual(
            await self.executor.async_execute(
                Action("climate.room", "recover_radiator"), lambda _: True
            ),
            ExecutionResult.STALE,
        )
        self.assertEqual(self.calls, [])

    async def test_recovery_rechecks_plan_before_restoring_heat(self):
        self.executor.enable()
        recovery = Action("climate.room", "recover_radiator")
        decisions = []

        def authorized(action):
            decisions.append(action)
            return True

        async def delay():
            await self.hass.async_block_till_done()

        with patch("custom_components.climate_control_center.executor._recovery_delay", delay):
            result = await self.executor.async_execute(recovery, authorized)
        self.assertEqual(result, ExecutionResult.COMPLETED)
        self.assertEqual([call.data["hvac_mode"] for call in self.calls], ["off", "heat"])
        self.assertEqual(decisions, [recovery, Action("climate.room", "set_hvac_mode", "heat")])

    async def test_recovery_delay_waits_three_seconds(self):
        loop = asyncio.get_running_loop()
        start = loop.time()
        await _recovery_delay()
        self.assertGreaterEqual(loop.time() - start, 3.0)

    async def test_recovery_stops_when_new_plan_disallows_heat(self):
        self.executor.enable()

        async def delay():
            await self.hass.async_block_till_done()

        with patch("custom_components.climate_control_center.executor._recovery_delay", delay):
            result = await self.executor.async_execute(
                Action("climate.room", "recover_radiator"),
                lambda action: action.operation == "recover_radiator",
            )
        self.assertEqual(result, ExecutionResult.RECOVERY_INTERRUPTED)
        self.assertEqual([call.data["hvac_mode"] for call in self.calls], ["off"])

    async def test_manual_same_state_report_interrupts_recovery(self):
        self.executor.enable()

        async def delay():
            await self.hass.async_block_till_done()
            self.hass.states.async_set(
                "climate.room", "off", {"temperature": 21},
                context=Context(user_id="user"),
            )
            await self.hass.async_block_till_done()

        with patch("custom_components.climate_control_center.executor._recovery_delay", delay):
            result = await self.executor.async_execute(
                Action("climate.room", "recover_radiator"), lambda _: True
            )
        self.assertEqual(result, ExecutionResult.RECOVERY_INTERRUPTED)
        self.assertEqual([call.data["hvac_mode"] for call in self.calls], ["off"])

    async def test_other_off_state_changes_interrupt_recovery(self):
        for attributes, context in (
            ({"temperature": 7, "temperature_unit": "\u00b0C"}, Context(user_id="user")),
            ({"temperature": 8, "temperature_unit": "\u00b0C"}, Context()),
            ({"temperature": 7, "temperature_unit": "\u00b0C", "hvac_action": "heating"}, Context()),
            ({"temperature": 7, "temperature_unit": "\u00b0F"}, Context()),
        ):
            with self.subTest(attributes=attributes, user=context.user_id):
                self.hass.states.async_set(
                    "climate.room", "heat", {"temperature": 21, "temperature_unit": "\u00b0C"},
                )
                self.calls.clear()
                self.executor.enable()

                @callback
                def mode_service(call):
                    self.calls.append(call)
                    self.hass.states.async_set(
                        call.data["entity_id"], call.data["hvac_mode"],
                        {"temperature": 21, "temperature_unit": "\u00b0C"}, context=call.context,
                    )

                self.hass.services.async_register("climate", "set_hvac_mode", mode_service)

                async def delay():
                    await self.hass.async_block_till_done()
                    self.hass.states.async_set("climate.room", "off", attributes, context=context)
                    await self.hass.async_block_till_done()

                with patch("custom_components.climate_control_center.executor._recovery_delay", delay):
                    result = await self.executor.async_execute(
                        Action("climate.room", "recover_radiator"), lambda _: True
                    )
                self.assertEqual(result, ExecutionResult.RECOVERY_INTERRUPTED)
                self.assertEqual([call.data["hvac_mode"] for call in self.calls], ["off"])

    async def test_manual_service_without_state_report_interrupts_recovery(self):
        self.executor.enable()

        @callback
        def mode_service(call):
            self.calls.append(call)
            if call.context.user_id is None:
                self.hass.states.async_set(
                    "climate.room", call.data["hvac_mode"],
                    {"temperature": 21}, context=call.context,
                )

        self.hass.services.async_register("climate", "set_hvac_mode", mode_service)

        async def delay():
            await self.hass.async_block_till_done()
            await self.hass.services.async_call(
                "climate", "set_hvac_mode",
                {"entity_id": "climate.room", "hvac_mode": "off"},
                blocking=True, context=Context(user_id="user"),
            )
            await self.hass.async_block_till_done()

        with patch("custom_components.climate_control_center.executor._recovery_delay", delay):
            result = await self.executor.async_execute(
                Action("climate.room", "recover_radiator"), lambda _: True
            )
        self.assertEqual(result, ExecutionResult.RECOVERY_INTERRUPTED)
        self.assertEqual([call.data["hvac_mode"] for call in self.calls], ["off", "off"])

    async def test_disable_and_reenable_during_recovery_never_restores_heat(self):
        self.executor.enable()

        async def delay():
            await self.hass.async_block_till_done()
            self.executor.disable()
            self.executor.enable()

        with patch("custom_components.climate_control_center.executor._recovery_delay", delay):
            result = await self.executor.async_execute(
                Action("climate.room", "recover_radiator"), lambda _: True
            )
        self.assertEqual(result, ExecutionResult.RECOVERY_INTERRUPTED)
        self.assertEqual([call.data["hvac_mode"] for call in self.calls], ["off"])

    async def test_disable_and_reenable_cancels_waiting_actions(self):
        self.executor.enable()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_service(call):
            self.calls.append(call)
            entered.set()
            await release.wait()

        self.hass.services.async_register("climate", "set_hvac_mode", slow_service)
        first = asyncio.create_task(self.executor.async_execute(
            Action("climate.room", "set_hvac_mode", "off"), lambda _: True
        ))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(self.executor.async_execute(
            Action("climate.room", "set_hvac_mode", "heat"), lambda _: True
        ))
        await asyncio.sleep(0)
        self.executor.disable()
        self.executor.enable()
        release.set()
        self.assertEqual(await first, ExecutionResult.COMPLETED)
        self.assertEqual(await second, ExecutionResult.DISABLED)
        self.assertEqual(len(self.calls), 1)

    async def test_service_error_propagates_and_does_not_restore(self):
        self.executor.enable()

        async def broken_service(_call):
            raise RuntimeError("device unavailable")

        self.hass.services.async_register("climate", "set_hvac_mode", broken_service)
        with self.assertRaisesRegex(RuntimeError, "device unavailable"):
            await self.executor.async_execute(
                Action("climate.room", "recover_radiator"), lambda _: True
            )
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
