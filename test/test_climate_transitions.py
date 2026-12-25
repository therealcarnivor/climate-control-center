"""Test classification of actual Home Assistant state-change events."""

import unittest

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context, Event, State

from custom_components.climate_control_center.transitions import ended_boosts, manual_ac_change


CONFIG = {
    "rooms": [
        {
            "radiator": "climate.radiator",
            "heat_boost": "timer.heat",
            "ac": "climate.ac",
            "ac_boost": "timer.ac",
        },
        {"radiator": "climate.second", "heat_boost": "timer.heat"},
    ]
}


def event(entity_id, old, new, *, user_id=None):
    context = Context(user_id=user_id)
    return Event(EVENT_STATE_CHANGED, {
        "entity_id": entity_id,
        "old_state": State(entity_id, old) if old is not None else None,
        "new_state": State(entity_id, new, context=context) if new is not None else None,
    }, context=context)


class TransitionTests(unittest.TestCase):
    def test_ac_target_and_activity_updates_do_not_establish_manual_override(self):
        for attributes in ({"temperature": 19.5}, {"temperature": 21, "hvac_action": "idle"}):
            change = event("climate.ac", "heat", "heat", user_id="user")
            change.data["old_state"] = State("climate.ac", "heat", {"temperature": 21})
            change.data["new_state"] = State(
                "climate.ac", "heat", attributes, context=change.context,
            )
            self.assertIsNone(manual_ac_change(CONFIG, change))
        combined = event("climate.ac", "heat", "cool", user_id="user")
        combined.data["old_state"] = State("climate.ac", "heat", {"temperature": 21})
        combined.data["new_state"] = State(
            "climate.ac", "cool", {"temperature": 19.5}, context=combined.context,
        )
        self.assertEqual(manual_ac_change(CONFIG, combined), "climate.ac")

    def test_manual_ac_change_requires_configured_unit_and_user_context(self):
        self.assertEqual(
            manual_ac_change(CONFIG, event("climate.ac", "off", "heat", user_id="user")),
            "climate.ac",
        )
        self.assertIsNone(manual_ac_change(CONFIG, event("climate.ac", "off", "heat")))
        self.assertIsNone(manual_ac_change(CONFIG, event("climate.radiator", "off", "heat", user_id="user")))
        self.assertIsNone(manual_ac_change(CONFIG, event("climate.ac", "heat", None, user_id="user")))
        mismatched = event("climate.ac", "off", "heat")
        mismatched.context = Context(user_id="user")
        self.assertIsNone(manual_ac_change(CONFIG, mismatched))

    def test_finished_or_cancelled_boosts_map_only_to_configured_devices(self):
        self.assertEqual(
            ended_boosts(CONFIG, event("timer.heat", "active", "idle")),
            frozenset({"climate.radiator", "climate.second"}),
        )
        self.assertEqual(
            ended_boosts(CONFIG, event("timer.ac", "paused", "idle")),
            frozenset({"climate.ac"}),
        )
        for old, new in (("active", "paused"), ("unavailable", "idle"), (None, "idle"), ("idle", "active")):
            with self.subTest(old=old, new=new):
                self.assertEqual(ended_boosts(CONFIG, event("timer.ac", old, new)), frozenset())


if __name__ == "__main__":
    unittest.main()
