"""Validation of shared equipment and multisplit configuration."""

import unittest

from custom_components.climate_control_center.configuration import validate_configuration


class ConfigurationTests(unittest.TestCase):
    def test_ac_start_settings_are_optional_strings_and_require_ac(self):
        config = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{"name": "Room", "ac": "climate.ac", "ac_target": "input_number.ac",
                       "sensor": "sensor.room", "fan_mode": "auto",
                       "swing_mode": "vertical", "swing_horizontal_mode": "left"}],
        }
        self.assertEqual(validate_configuration(config)["rooms"][0], config["rooms"][0])
        for value in (True, [], 2, "   "):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "fan_mode"):
                validate_configuration({**config, "rooms": [{**config["rooms"][0], "fan_mode": value}]})
        with self.assertRaisesRegex(ValueError, "fan_mode requires AC"):
            validate_configuration({
                "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
                "rooms": [{"name": "Room", "radiator": "climate.room",
                           "heat_target": "input_number.heat", "fan_mode": "auto"}],
            })

    def test_valid_configuration_retains_explicit_entities_and_grouping(self):
        config = validate_configuration({
            "occupancy": "input_boolean.occupied",
            "heating_schedule": "schedule.heat",
            "ac_schedule": "schedule.ac",
            "boiler": "climate.boiler",
            "systems": [{"id": "upstairs", "name": "Upstairs", "mode_helper": "input_select.upstairs"}],
            "rooms": [{
                "name": "Bedroom", "radiator": "climate.radiator",
                "heat_target": "input_number.heat", "ac": "climate.ac",
                "ac_target": "input_number.ac", "sensor": "sensor.room",
                "ac_system": "upstairs",
            }],
        })
        self.assertEqual(config["rooms"][0]["ac_system"], "upstairs")
        self.assertEqual(config["systems"][0]["mode_helper"], "input_select.upstairs")

    def test_missing_dependencies_and_duplicate_devices_are_rejected(self):
        base = {
            "occupancy": "input_boolean.occupied",
            "heating_schedule": "schedule.heat",
            "rooms": [{"name": "One", "radiator": "climate.heat", "heat_target": "input_number.heat"}],
        }
        invalid = [
            {**base, "heating_schedule": "input_boolean.not_a_schedule"},
            {**base, "rooms": [{"name": "One", "radiator": "climate.heat"}]},
            {**base, "rooms": base["rooms"] * 2},
            {**base, "boiler": "climate.heat"},
            {**base, "unknown": True},
        ]
        for configuration in invalid:
            with self.subTest(configuration=configuration):
                with self.assertRaises(ValueError):
                    validate_configuration(configuration)

    def test_ac_requires_a_sensor_and_known_multisplit(self):
        base = {
            "occupancy": "input_boolean.occupied", "ac_schedule": "schedule.ac",
            "rooms": [{"name": "One", "ac": "climate.ac", "ac_target": "input_number.ac"}],
        }
        with self.assertRaisesRegex(ValueError, "sensor"):
            validate_configuration(base)
        base["rooms"][0]["sensor"] = "sensor.room"
        base["rooms"][0]["ac_system"] = "missing"
        with self.assertRaisesRegex(ValueError, "ac_system"):
            validate_configuration(base)

    def test_window_sensor_is_allowed_in_radiator_only_room(self):
        config = validate_configuration({
            "occupancy": "input_boolean.occupied", "heating_schedule": "schedule.heat",
            "rooms": [{"name": "Room", "radiator": "climate.room",
                       "heat_target": "input_number.target", "window": "binary_sensor.window"}],
        })
        self.assertEqual(config["rooms"][0]["window"], "binary_sensor.window")


if __name__ == "__main__":
    unittest.main()
