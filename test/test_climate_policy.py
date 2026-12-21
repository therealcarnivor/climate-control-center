"""Tests for decisions migrated from the existing climate automations."""

import unittest

from custom_components.climate_control_center.policy import (
    ACDemand,
    ac_unit_needed,
    boiler_requested,
    calculate_ac_mode,
    effective_ac_mode,
    radiator_allowed,
    radiator_recovery_needed,
)


class ClimatePolicyTests(unittest.TestCase):
    def test_ac_mode_uses_heat_priority_cooling_lock_and_valid_eligible_units(self):
        heat = ACDemand(19.0, 20.0, True)
        cool = ACDemand(23.0, 20.0, True)
        self.assertEqual(calculate_ac_mode([heat, cool], outdoor_temperature=25), "heat")
        self.assertEqual(calculate_ac_mode([cool], outdoor_temperature=20), "cool")
        self.assertEqual(calculate_ac_mode([cool], outdoor_temperature=19.9), "idle")
        self.assertEqual(
            calculate_ac_mode(
                [ACDemand(18, 20, False), ACDemand(None, 20, True)],
                outdoor_temperature=25,
            ),
            "idle",
        )
        self.assertEqual(
            calculate_ac_mode([ACDemand(19.5, 20, True)], outdoor_temperature=25),
            "idle",
        )

    def test_ac_mode_latch_only_applies_during_scheduled_operation(self):
        self.assertEqual(effective_ac_mode("cool", latched="heat", scheduled=True), "heat")
        self.assertEqual(effective_ac_mode("cool", latched="heat", scheduled=False), "cool")
        self.assertEqual(effective_ac_mode("cool", latched="unknown", scheduled=True), "cool")

    def test_ac_scheduled_and_boost_thresholds(self):
        unit = ACDemand(20, 20, True)
        self.assertTrue(ac_unit_needed(unit, mode="heat", scheduled=True))
        self.assertFalse(ac_unit_needed(unit, mode="heat", scheduled=False))
        self.assertTrue(ac_unit_needed(ACDemand(19.6, 20, True), mode="heat", scheduled=False))
        self.assertFalse(ac_unit_needed(ACDemand(21, 20, True), mode="cool", scheduled=False))
        self.assertTrue(ac_unit_needed(ACDemand(21.1, 20, True), mode="cool", scheduled=False))
        self.assertFalse(ac_unit_needed(ACDemand(19, 20, False), mode="heat", scheduled=True))
        self.assertFalse(ac_unit_needed(ACDemand(float("nan"), 20, True), mode="heat", scheduled=True))

    def test_radiator_assistance_and_boost_preserve_existing_boundaries(self):
        kwargs = dict(
            scheduled=True,
            boosted=False,
            occupied=True,
            ac_mode="heat",
            ac_available=True,
            target=22.0,
        )
        self.assertTrue(radiator_allowed(**kwargs, temperature=20.0))
        self.assertFalse(radiator_allowed(**kwargs, temperature=19.9))
        self.assertTrue(radiator_allowed(**kwargs, temperature=18.0))
        self.assertTrue(radiator_allowed(**{**kwargs, "boosted": True}, temperature=19.0))
        self.assertTrue(radiator_allowed(**{**kwargs, "ac_available": False}, temperature=19.0))
        self.assertFalse(
            radiator_allowed(**{**kwargs, "scheduled": False}, temperature=18.0)
        )

    def test_boiler_keeps_existing_gate_and_accepts_excluded_manual_demand(self):
        self.assertFalse(
            boiler_requested(scheduled=False, any_boosted=False, radiator_demand=True, excluded_radiator_demand=False)
        )
        self.assertTrue(
            boiler_requested(scheduled=True, any_boosted=False, radiator_demand=True, excluded_radiator_demand=False)
        )
        self.assertTrue(
            boiler_requested(scheduled=False, any_boosted=False, radiator_demand=True, excluded_radiator_demand=True)
        )
        self.assertFalse(
            boiler_requested(scheduled=True, any_boosted=True, radiator_demand=False, excluded_radiator_demand=False)
        )

    def test_radiator_recovery_requires_both_ten_minute_cooldowns(self):
        state = dict(
            room_allowed=True,
            allowed=True,
            mode="heat",
            running_state="idle",
            temperature=18.0,
            target=20.0,
            idle_seconds=600,
            mode_seconds=600,
        )
        self.assertTrue(radiator_recovery_needed(**state))
        for field, value in (
            ("idle_seconds", 599),
            ("mode_seconds", 599),
            ("temperature", 18.1),
            ("temperature", None),
            ("running_state", "heating"),
            ("allowed", False),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(radiator_recovery_needed(**{**state, field: value}))


if __name__ == "__main__":
    unittest.main()
