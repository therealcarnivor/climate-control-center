"""Simulate controller decisions without operating climate devices."""

import unittest
from datetime import datetime, timedelta, timezone

from homeassistant.core import State

from custom_components.climate_control_center.configuration import validate_configuration
from custom_components.climate_control_center.planner import Action, build_plan


NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)


def state(entity_id, value, attributes=None, age=0):
    return State(entity_id, value, attributes, last_changed=NOW - timedelta(seconds=age))


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.configuration = validate_configuration({
            "occupancy": "input_boolean.occupied",
            "heating_schedule": "schedule.heat",
            "ac_schedule": "schedule.ac",
            "outdoor": "sensor.outside",
            "boiler": "climate.boiler",
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.mode"}],
            "rooms": [{
                "name": "Room", "radiator": "climate.radiator",
                "heat_target": "input_number.heat", "heat_boost": "timer.heat",
                "running": "sensor.running", "ac": "climate.ac",
                "ac_target": "input_number.ac", "ac_boost": "timer.ac",
                "sensor": "sensor.room", "override": "input_boolean.override",
                "window": "binary_sensor.window", "ac_system": "split",
            }],
        })
        self.states = {}
        self.put("input_boolean.occupied", "on")
        self.put("schedule.heat", "on")
        self.put("schedule.ac", "on")
        self.put("sensor.outside", "22")
        self.put("input_select.mode", "idle")
        self.put("input_boolean.override", "off")
        self.put("binary_sensor.window", "off")
        self.put("timer.heat", "idle")
        self.put("timer.ac", "idle")
        self.put("sensor.room", "19")
        self.put("sensor.running", "idle")
        self.put("input_number.heat", "21")
        self.put("input_number.ac", "22")
        self.put("climate.radiator", "off", {"temperature": 18, "hvac_action": "idle"})
        self.put("climate.ac", "off", {"temperature": 18})
        self.put("climate.boiler", "off")

    def put(self, entity_id, value, attributes=None, age=0):
        self.states[entity_id] = state(entity_id, value, attributes, age)

    def plan(self, **kwargs):
        return build_plan(self.configuration, self.states, now=NOW, **kwargs)

    def test_ac_settings_apply_before_start_and_not_during_running_or_mode_changes(self):
        self.configuration["rooms"][0].update({
            "fan_mode": "auto", "swing_mode": "vertical", "swing_horizontal_mode": "left",
        })
        attributes = {
            "temperature": 22, "fan_mode": "low", "fan_modes": ["low", "auto"],
            "swing_mode": "off", "swing_modes": ["off", "vertical"],
            "swing_horizontal_mode": "off", "swing_horizontal_modes": ["off", "left"],
        }
        expected = [
            Action("climate.ac", "set_fan_mode", "auto"),
            Action("climate.ac", "set_swing_mode", "vertical"),
            Action("climate.ac", "set_swing_horizontal_mode", "left"),
        ]
        self.put("climate.ac", "off", attributes)
        actions = [action for action in self.plan().actions if action.entity_id == "climate.ac"]
        self.assertEqual(actions[:3], expected)
        self.assertEqual(actions[3], Action("climate.ac", "set_hvac_mode", "heat"))
        for mode in ("heat", "cool"):
            self.put("climate.ac", mode, attributes)
            self.assertFalse(any(action in self.plan().actions for action in expected))
        self.put("climate.ac", "off", {**attributes, "fan_mode": "auto"})
        self.assertNotIn(expected[0], self.plan().actions)
        self.assertIn(expected[1], self.plan().actions)
        self.assertFalse(any(action in self.plan(excluded=frozenset({"climate.ac"})).actions for action in expected))

    def test_unsupported_ac_setting_blocks_start_but_not_safety_shutdown(self):
        self.configuration["rooms"][0]["fan_mode"] = "missing"
        plan = self.plan()
        self.assertTrue(any("fan_mode" in issue and "not supported" in issue for issue in plan.issues))
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "heat"), plan.actions)
        self.put("climate.ac", "heat", {"temperature": 22})
        self.put("binary_sensor.window", "on", age=360)
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), self.plan().actions)

    def test_away_shutdown_waits_five_minutes_then_overrides_manual_boost_and_pauses(self):
        self.put("schedule.heat", "on", age=600)
        self.put("schedule.ac", "on", age=600)
        self.put("timer.heat", "active")
        self.put("timer.ac", "active")
        self.put("sensor.running", "heat")
        self.put("climate.radiator", "heat", {"temperature": 21})
        self.put("climate.ac", "cool", {"temperature": 22})
        self.put("climate.boiler", "heat")
        manual = {
            "climate.radiator": {"mode": "heat", "at": (NOW - timedelta(minutes=4)).isoformat(), "schedule": "schedule.heat"},
            "climate.ac": {"mode": "cool", "at": (NOW - timedelta(minutes=4)).isoformat(), "schedule": "schedule.ac"},
        }
        exclusions = frozenset({"climate.radiator", "climate.ac"})
        self.put("input_boolean.occupied", "off", age=299)
        self.assertNotIn(Action("climate.boiler", "set_hvac_mode", "off"), self.plan(excluded=exclusions, manual_modes=manual).actions)
        self.put("input_boolean.occupied", "off", age=300)
        self.assertEqual(set(self.plan(excluded=exclusions, manual_modes=manual).actions), {
            Action("climate.radiator", "set_hvac_mode", "off"),
            Action("climate.ac", "set_hvac_mode", "off"),
            Action("climate.boiler", "set_hvac_mode", "off"),
        })
        self.put("input_boolean.occupied", "on")
        self.assertNotIn(Action("climate.boiler", "set_hvac_mode", "off"), self.plan(excluded=exclusions, manual_modes=manual).actions)

    def test_away_shutdown_reports_unavailable_equipment_and_does_not_infer_unknown_occupancy(self):
        self.put("input_boolean.occupied", "off", age=300)
        self.put("climate.radiator", "unavailable")
        del self.states["climate.ac"]
        plan = self.plan()
        self.assertTrue(any("climate.radiator is unavailable" in issue for issue in plan.issues))
        self.assertTrue(any("climate.ac is missing" in issue for issue in plan.issues))
        self.put("input_boolean.occupied", "unavailable")
        self.assertTrue(any("input_boolean.occupied is not on or off" in issue for issue in self.plan().issues))

    def test_scheduled_operation_latches_ac_and_sets_targets_without_writes(self):
        actions = self.plan().actions
        self.assertIn(Action("input_select.mode", "select_option", "heat"), actions)
        self.assertIn(Action("climate.ac", "set_hvac_mode", "heat"), actions)
        self.assertIn(Action("climate.ac", "set_temperature", 22.0), actions)
        self.assertIn(Action("climate.radiator", "set_hvac_mode", "heat"), actions)
        self.assertIn(Action("climate.radiator", "set_temperature", 21.0), actions)
        self.assertEqual(self.states["climate.ac"].state, "off")

    def test_manual_radiator_off_holds_through_same_day_schedule_boundaries(self):
        self.put("schedule.heat", "on", age=600)
        off_until_next_day = {
            "mode": "off", "at": (NOW - timedelta(minutes=5)).isoformat(),
            "resume_after": "2026-12-19", "resume_timezone": "UTC",
        }
        override = {
            "climate.radiator": {**off_until_next_day, "schedule": "schedule.heat"},
            "climate.ac": {**off_until_next_day, "schedule": "schedule.ac"},
        }
        self.assertNotIn(Action("climate.radiator", "set_hvac_mode", "heat"), self.plan(manual_modes=override).actions)
        self.put("schedule.heat", "off", age=60)
        self.put("climate.radiator", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.assertIn(Action("climate.radiator", "set_hvac_mode", "off"), self.plan(manual_modes=override).actions)
        self.put("schedule.heat", "on", age=30)
        self.put("climate.radiator", "off", {"temperature": 21, "hvac_action": "idle"})
        self.assertNotIn(Action("climate.radiator", "set_hvac_mode", "heat"), self.plan(manual_modes=override).actions)
        self.put("climate.ac", "cool", {"temperature": 22, "hvac_action": "cooling"})
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), self.plan(manual_modes=override).actions)

    def test_manual_radiator_heat_allows_boiler_demand_outside_schedule(self):
        self.put("schedule.heat", "off", age=600)
        self.put("climate.radiator", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.put("sensor.running", "heat")
        override = {"climate.radiator": {
            "mode": "heat", "at": (NOW - timedelta(minutes=5)).isoformat(),
            "schedule": "schedule.heat",
        }}
        actions = self.plan(manual_modes=override).actions
        self.assertNotIn(Action("climate.radiator", "set_hvac_mode", "off"), actions)
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "heat"), actions)

    def test_manual_ac_cool_runs_outside_schedule_without_conflicting_helper_actions(self):
        self.put("schedule.ac", "off", age=600)
        override = {"climate.ac": {
            "mode": "cool", "at": (NOW - timedelta(minutes=5)).isoformat(),
            "schedule": "schedule.ac",
        }}
        actions = self.plan(manual_modes=override).actions
        self.assertIn(Action("input_select.mode", "select_option", "cool"), actions)
        self.assertNotIn(Action("input_select.mode", "select_option", "idle"), actions)
        self.assertIn(Action("climate.ac", "set_hvac_mode", "cool"), actions)
        self.put("schedule.ac", "on", age=30)
        self.put("climate.ac", "cool", {"temperature": 22})
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "cool"), self.plan(manual_modes=override).actions)

    def test_manual_ac_does_not_start_with_an_invalid_target(self):
        self.put("schedule.ac", "off", age=600)
        self.put("input_number.ac", "unavailable")
        override = {"climate.ac": {
            "mode": "cool", "at": (NOW - timedelta(minutes=5)).isoformat(),
            "schedule": "schedule.ac",
        }}
        plan = self.plan(manual_modes=override)
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "cool"), plan.actions)
        self.assertNotIn(Action("input_select.mode", "select_option", "cool"), plan.actions)
        self.assertTrue(any("invalid target" in issue for issue in plan.issues))

    def test_manual_ac_cannot_restart_against_existing_multisplit_owner(self):
        self.configuration["rooms"].append({
            "name": "Second", "ac": "climate.second",
            "ac_target": "input_number.second", "sensor": "sensor.second", "ac_system": "split",
        })
        self.put("schedule.ac", "on", age=600)
        self.put("climate.ac", "heat", {"temperature": 22}, age=200)
        self.put("climate.second", "cool", {"temperature": 22}, age=20)
        self.put("input_number.second", "22")
        self.put("sensor.second", "20")
        override = {"climate.second": {
            "mode": "cool", "at": (NOW - timedelta(minutes=2)).isoformat(), "schedule": "schedule.ac",
        }}
        owners = {"split": {"mode": "heat", "leader": "climate.ac", "members": ["climate.ac", "climate.second"]}}
        self.assertIn(Action("climate.second", "multisplit_conflict_off", "heat"), self.plan(manual_modes=override, ac_owners=owners).actions)
        self.put("climate.second", "off", {"temperature": 22})
        plan = self.plan(manual_modes=override, ac_owners=owners)
        self.assertNotIn(Action("climate.second", "set_hvac_mode", "cool"), plan.actions)
        self.assertTrue(any("manual mode conflicts" in issue for issue in plan.issues))

    def test_window_protection_takes_priority_over_manual_modes(self):
        self.put("schedule.heat", "off", age=600)
        self.put("binary_sensor.window", "on", age=360)
        self.put("climate.radiator", "heat", {"temperature": 21})
        override = {"climate.radiator": {
            "mode": "heat", "at": (NOW - timedelta(minutes=5)).isoformat(), "schedule": "schedule.heat",
        }}
        actions = self.plan(manual_modes=override).actions
        self.assertIn(Action("climate.radiator", "set_hvac_mode", "off"), actions)
        self.assertNotIn(Action("climate.radiator", "set_hvac_mode", "heat"), actions)

    def test_active_manual_override_establishes_multisplit_mode(self):
        self.put("input_select.mode", "cool")
        self.put("input_boolean.override", "on")
        self.put("climate.ac", "heat", {"temperature": 19})
        actions = self.plan().actions
        self.assertFalse(any(action.entity_id == "climate.ac" for action in actions))
        self.assertIn(Action("input_select.mode", "select_option", "heat"), actions)

    def test_observed_manual_override_preserves_ac_without_an_override_helper(self):
        del self.configuration["rooms"][0]["override"]
        self.put("climate.ac", "heat", {"temperature": 19})
        plan = self.plan(manual_overrides=frozenset({"climate.ac"}))
        self.assertFalse(any(action.entity_id == "climate.ac" for action in plan.actions))
        self.put("schedule.ac", "off")
        plan = self.plan(manual_overrides=frozenset({"climate.ac"}))
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), plan.actions)

    def test_observed_manual_change_proposes_enabling_existing_override_helper(self):
        self.put("climate.ac", "heat", {"temperature": 19})
        plan = self.plan(manual_overrides=frozenset({"climate.ac"}))
        self.assertIn(Action("input_boolean.override", "turn_on"), plan.actions)
        self.assertFalse(any(action.entity_id == "climate.ac" for action in plan.actions))

    def test_multisplit_heat_demand_takes_priority_over_cooling(self):
        self.configuration["rooms"].append({
            "name": "Second", "ac": "climate.second",
            "ac_target": "input_number.second", "sensor": "sensor.second",
            "ac_system": "split",
        })
        self.put("climate.second", "off", {"temperature": 18})
        self.put("input_number.second", "20")
        self.put("sensor.second", "24")
        actions = self.plan().actions
        self.assertIn(Action("input_select.mode", "select_option", "heat"), actions)
        self.assertIn(Action("climate.second", "set_hvac_mode", "heat"), actions)
        self.assertNotIn(Action("climate.second", "set_hvac_mode", "cool"), actions)

    def test_first_active_unit_owns_multisplit_mode(self):
        self.configuration["rooms"].append({
            "name": "Second", "ac": "climate.second",
            "ac_target": "input_number.second", "sensor": "sensor.second",
            "ac_system": "split",
        })
        self.put("input_select.mode", "heat")
        self.put("climate.ac", "cool", {"temperature": 22}, age=120)
        self.put("climate.second", "off", {"temperature": 20})
        self.put("input_number.second", "20")
        self.put("sensor.second", "24")
        plan = self.plan()
        self.assertIn(Action("input_select.mode", "select_option", "cool"), plan.actions)
        self.assertIn(Action("climate.second", "set_hvac_mode", "cool"), plan.actions)
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "heat"), plan.actions)

    def test_later_opposite_unit_is_stopped_before_any_other_group_actions(self):
        self.configuration["rooms"].append({
            "name": "Second", "ac": "climate.second",
            "ac_target": "input_number.second", "sensor": "sensor.second",
            "ac_system": "split",
        })
        self.put("input_select.mode", "heat")
        self.put("climate.ac", "heat", {"temperature": 22}, age=120)
        self.put("climate.second", "cool", {"temperature": 20}, age=30)
        self.put("input_number.second", "20")
        self.put("sensor.second", "24")
        actions = self.plan().actions
        self.assertIn(Action("climate.second", "multisplit_conflict_off", "heat"), actions)
        self.assertFalse(any(
            action.entity_id in ("climate.ac", "input_select.mode") for action in actions
        ))

    def test_conflict_does_not_block_another_multisplit(self):
        self.configuration["systems"].append({
            "id": "other", "name": "Other", "mode_helper": "input_select.other",
        })
        self.configuration["rooms"].extend([
            {"name": "Second", "ac": "climate.second", "ac_target": "input_number.second",
             "sensor": "sensor.second", "ac_system": "split"},
            {"name": "Third", "ac": "climate.third", "ac_target": "input_number.third",
             "sensor": "sensor.third", "ac_system": "other"},
        ])
        self.put("climate.ac", "heat", age=120)
        self.put("climate.second", "cool", age=30)
        self.put("climate.third", "off")
        self.put("input_select.other", "idle")
        for name in ("second", "third"):
            self.put(f"input_number.{name}", "22")
            self.put(f"sensor.{name}", "19")
        actions = self.plan().actions
        self.assertIn(Action("climate.second", "multisplit_conflict_off", "heat"), actions)
        self.assertIn(Action("climate.third", "set_hvac_mode", "heat"), actions)

    def test_equal_conflicting_activation_times_require_review(self):
        self.configuration["rooms"].append({
            "name": "Second", "ac": "climate.second",
            "ac_target": "input_number.second", "sensor": "sensor.second",
            "ac_system": "split",
        })
        self.put("climate.ac", "heat", age=30)
        self.put("climate.second", "cool", age=30)
        self.put("input_number.second", "20")
        self.put("sensor.second", "24")
        plan = self.plan()
        self.assertTrue(any("first active" in issue for issue in plan.issues))
        self.assertFalse(any(action.entity_id in (
            "climate.ac", "climate.second", "input_select.mode"
        ) for action in plan.actions))

    def test_persisted_group_owner_prevents_later_conflict_taking_over(self):
        self.configuration["rooms"].append({
            "name": "Second", "ac": "climate.second",
            "ac_target": "input_number.second", "sensor": "sensor.second",
            "ac_system": "split",
        })
        self.put("climate.ac", "off")
        self.put("climate.second", "cool")
        self.put("input_number.second", "20")
        self.put("sensor.second", "24")
        actions = self.plan(ac_owners={
            "split": {"members": ["climate.ac", "climate.second"], "leader": "climate.ac", "mode": "heat"},
        }).actions
        self.assertIn(Action("climate.second", "multisplit_conflict_off", "heat"), actions)
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "cool"), actions)

    def test_boost_can_run_outside_schedule_and_end_exclusion(self):
        self.put("schedule.ac", "off")
        self.put("timer.ac", "active")
        self.put("climate.ac", "off", {"temperature": 18})
        plan = self.plan(excluded=frozenset({"climate.ac"}))
        self.assertIn(Action("climate.ac", "set_hvac_mode", "heat"), plan.actions)
        self.put("timer.ac", "idle")
        self.put("climate.ac", "heat")
        plan = self.plan(
            excluded=frozenset({"climate.ac"}),
            boost_ended=frozenset({"climate.ac"}),
        )
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), plan.actions)

    def test_outdoor_weather_fallback_and_cooling_lock(self):
        self.put("input_number.ac", "20")
        self.put("sensor.room", "24")
        self.put("sensor.outside", "unavailable")
        self.configuration["weather"] = "weather.test"
        self.put("weather.test", "sunny", {"temperature": 25})
        self.assertIn(Action("climate.ac", "set_hvac_mode", "cool"), self.plan().actions)
        self.put("weather.test", "unavailable")
        plan = self.plan()
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "cool"), plan.actions)
        self.assertTrue(any("safety fallback" in issue for issue in plan.issues))

    def test_window_protection_starts_after_five_minutes(self):
        self.put("climate.ac", "heat")
        self.put("climate.radiator", "heat", {"temperature": 21})
        self.put("binary_sensor.window", "on", age=299)
        self.assertNotIn(Action("climate.ac", "set_hvac_mode", "off"), self.plan().actions)
        self.assertNotIn(Action("climate.radiator", "set_hvac_mode", "off"), self.plan().actions)
        self.put("binary_sensor.window", "on", age=300)
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), self.plan().actions)
        self.assertIn(Action("climate.radiator", "set_hvac_mode", "off"), self.plan().actions)

    def test_open_window_stops_both_boosted_devices_outside_schedules(self):
        self.put("schedule.heat", "off")
        self.put("schedule.ac", "off")
        self.put("timer.heat", "active")
        self.put("timer.ac", "active")
        self.put("climate.radiator", "heat", {"temperature": 21})
        self.put("climate.ac", "heat", {"temperature": 22})
        self.put("binary_sensor.window", "on", age=300)
        actions = self.plan().actions
        self.assertIn(Action("climate.radiator", "set_hvac_mode", "off"), actions)
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), actions)
        self.assertFalse(any(action.value == "heat" and action.entity_id in (
            "climate.radiator", "climate.ac",
        ) for action in actions))
        self.put("climate.radiator", "off", {"temperature": 21})
        self.put("climate.ac", "off", {"temperature": 22})
        self.assertFalse(any(action.value == "heat" and action.entity_id in (
            "climate.radiator", "climate.ac",
        ) for action in self.plan().actions))

    def test_window_resume_hold_blocks_boost_until_schedule_is_on(self):
        self.put("schedule.heat", "off")
        self.put("schedule.ac", "off")
        self.put("timer.heat", "active")
        self.put("timer.ac", "active")
        holds = frozenset({"climate.radiator", "climate.ac"})
        actions = self.plan(window_resume_holds=holds).actions
        self.assertFalse(any(action.entity_id in holds and action.value == "heat" for action in actions))
        self.put("schedule.heat", "on")
        self.put("schedule.ac", "on")
        actions = self.plan(window_resume_holds=holds).actions
        self.assertIn(Action("climate.radiator", "set_hvac_mode", "heat"), actions)
        self.assertIn(Action("climate.ac", "set_hvac_mode", "heat"), actions)

    def test_window_protection_does_not_depend_on_sensor_or_mode_helper(self):
        self.put("climate.ac", "heat")
        self.put("binary_sensor.window", "on", age=300)
        self.put("sensor.room", "unavailable")
        self.put("input_select.mode", "unavailable")
        self.put("input_boolean.occupied", "unavailable")
        actions = self.plan().actions
        self.assertEqual(actions.count(Action("climate.ac", "set_hvac_mode", "off")), 1)

    def test_unknown_window_state_holds_devices_and_warns(self):
        self.put("binary_sensor.window", "unavailable")
        plan = self.plan()
        self.assertFalse(any(action.entity_id in ("climate.radiator", "climate.ac") for action in plan.actions))
        self.assertTrue(any("binary_sensor.window" in issue for issue in plan.issues))

    def test_exclusion_preserves_manual_radiator_and_can_request_boiler(self):
        self.put("schedule.heat", "off")
        self.put("climate.radiator", "heat", {"hvac_action": "heating"})
        self.put("sensor.running", "heating")
        actions = self.plan(excluded=frozenset({"climate.radiator"})).actions
        self.assertFalse(any(action.entity_id == "climate.radiator" for action in actions))
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "heat"), actions)

    def test_excluded_boost_end_turns_off_even_when_schedule_is_unavailable(self):
        self.put("schedule.ac", "unavailable")
        self.put("climate.ac", "heat")
        actions = self.plan(
            excluded=frozenset({"climate.ac"}),
            boost_ended=frozenset({"climate.ac"}),
        ).actions
        self.assertIn(Action("climate.ac", "set_hvac_mode", "off"), actions)

    def test_uncertain_demand_is_idle_but_does_not_command_uncertain_ac_group(self):
        self.put("climate.boiler", "heat")
        self.put("climate.radiator", "unavailable")
        self.put("sensor.running", "unavailable")
        self.put("sensor.room", "unavailable")
        plan = self.plan()
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "off"), plan.actions)
        self.assertFalse(any(action.entity_id == "climate.ac" for action in plan.actions))
        self.assertTrue(any("sensor.running" in issue and "assumed idle" in issue for issue in plan.issues))

    def test_boiler_uses_running_sensor_instead_of_stale_climate_action(self):
        self.put("climate.radiator", "heat", {"temperature": 21, "hvac_action": "heating"})
        self.put("climate.boiler", "heat")
        self.put("sensor.running", "idle")
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "off"), self.plan().actions)
        for value in ("heat", "heating"):
            with self.subTest(value=value):
                self.put("sensor.running", value)
                self.put("climate.radiator", "heat", {"temperature": 21, "hvac_action": "idle"})
                self.put("climate.boiler", "off")
                self.assertIn(Action("climate.boiler", "set_hvac_mode", "heat"), self.plan().actions)
        self.put("climate.radiator", "unavailable")
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "heat"), self.plan().actions)
        self.put("input_boolean.occupied", "unavailable")
        plan = self.plan()
        self.assertNotIn(Action("climate.boiler", "set_hvac_mode", "heat"), plan.actions)
        self.assertTrue(any("Boiler schedule or boost state is uncertain" in issue for issue in plan.issues))

    def test_unknown_running_sensor_warns_and_does_not_mask_other_demand(self):
        self.configuration["rooms"].append({"name": "Second", "radiator": "climate.second", "running": "sensor.second"})
        self.put("climate.second", "heat", {"hvac_action": "idle"})
        self.put("sensor.second", "heating")
        self.put("climate.radiator", "heat", {"hvac_action": "heating"})
        self.put("climate.boiler", "off")
        for value in ("missing", "unknown", "unavailable", "unexpected"):
            with self.subTest(value=value):
                if value == "missing":
                    self.states.pop("sensor.running", None)
                else:
                    self.put("sensor.running", value)
                plan = self.plan()
                self.assertIn(Action("climate.boiler", "set_hvac_mode", "heat"), plan.actions)
                self.assertTrue(any("sensor.running" in issue and "assumed idle" in issue for issue in plan.issues))
        self.put("sensor.second", "idle")
        self.put("climate.boiler", "heat")
        self.put("input_boolean.occupied", "unavailable")
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "off"), self.plan().actions)

    def test_unconfigured_running_sensor_uses_available_climate_action(self):
        del self.configuration["rooms"][0]["running"]
        self.put("climate.radiator", "heat", {"hvac_action": "heating"})
        self.put("climate.boiler", "off")
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "heat"), self.plan().actions)
        self.put("climate.radiator", "unavailable")
        self.put("climate.boiler", "heat")
        plan = self.plan()
        self.assertIn(Action("climate.boiler", "set_hvac_mode", "off"), plan.actions)
        self.assertTrue(any("assumed idle" in issue for issue in plan.issues))

    def test_recovery_is_a_separate_delayed_operation(self):
        self.put("input_number.heat", "22")
        self.put("climate.radiator", "heat", {"temperature": 22, "hvac_action": "idle"}, age=600)
        self.put("sensor.running", "idle", age=600)
        self.assertIn(Action("climate.radiator", "recover_radiator"), self.plan().actions)
        self.put("sensor.running", "idle", age=599)
        self.assertNotIn(Action("climate.radiator", "recover_radiator"), self.plan().actions)

    def test_excluded_ac_does_not_block_group_for_invalid_sensor(self):
        self.put("sensor.room", "unavailable")
        plan = self.plan(excluded=frozenset({"climate.ac"}))
        self.assertFalse(any("Multisplit" in issue for issue in plan.issues))
        self.assertFalse(any(action.entity_id == "climate.ac" for action in plan.actions))

    def test_exclusion_preserves_ac_manual_override_when_schedule_ends(self):
        self.put("schedule.ac", "off")
        self.put("input_boolean.override", "on")
        plan = self.plan(excluded=frozenset({"climate.ac"}))
        self.assertNotIn(Action("input_boolean.override", "turn_off"), plan.actions)


if __name__ == "__main__":
    unittest.main()
