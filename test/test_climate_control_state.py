"""Verify durable controller transition state without device writes."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.climate_control_center.control_state import ControlStateStore


NOW = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)


class ControlStateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.store = ControlStateStore(self.hass)
        await self.store.async_load()

    async def asyncTearDown(self):
        await self.hass.async_stop()
        self.temp.cleanup()

    async def observe(self, state, *, at=NOW, excluded=NOW, ended=False, timer="timer.boost"):
        return await self.store.async_observe_boost(
            "climate.room", timer, state, observed_at=at,
            excluded_at=excluded, observed_end=ended,
        )

    async def test_observed_boost_end_persists_and_only_matching_acknowledgement_clears(self):
        await self.observe("active")
        await self.observe("paused", at=NOW + timedelta(minutes=1))
        self.assertIsNone((await self.store.async_snapshot())["boosts"]["climate.room"]["pending"])
        await self.observe("idle", at=NOW + timedelta(minutes=2), ended=True)
        snapshot = await ControlStateStore(self.hass).async_load()
        pending = snapshot["boosts"]["climate.room"]["pending"]
        self.assertEqual(pending["excluded_at"], NOW.isoformat())
        self.assertFalse(await self.store.async_acknowledge_boost("climate.room", "old-event"))
        self.assertTrue(await self.store.async_acknowledge_boost("climate.room", pending["id"]))
        self.assertIsNone((await ControlStateStore(self.hass).async_load())["boosts"]["climate.room"]["pending"])

    async def test_restart_infers_only_when_exclusion_predates_last_active_observation(self):
        await self.observe("active", at=NOW + timedelta(minutes=1))
        self.store = ControlStateStore(self.hass)
        await self.store.async_load()
        self.assertFalse(await self.observe("idle", at=NOW + timedelta(hours=1)))
        self.assertIsNotNone((await self.store.async_snapshot())["boosts"]["climate.room"]["pending"])

    async def test_restart_ambiguous_end_is_persisted_for_review_not_execution(self):
        await self.observe("active", excluded=None)
        self.store = ControlStateStore(self.hass)
        await self.store.async_load()
        exclusion = NOW + timedelta(minutes=5)
        self.assertTrue(await self.observe("idle", at=NOW + timedelta(hours=1), excluded=exclusion))
        record = (await ControlStateStore(self.hass).async_load())["boosts"]["climate.room"]
        self.assertIsNone(record["pending"])
        self.assertEqual(record["review"]["excluded_at"], exclusion.isoformat())
        await self.observe("idle", at=NOW + timedelta(hours=2), excluded=exclusion)
        self.assertIsNotNone((await self.store.async_snapshot())["boosts"]["climate.room"]["review"])
        await self.observe("active", at=NOW + timedelta(hours=3), excluded=exclusion)
        self.assertIsNone((await self.store.async_snapshot())["boosts"]["climate.room"]["review"])

    async def test_equal_timestamp_boost_end_requires_review(self):
        self.assertTrue(await self.observe("idle", at=NOW, excluded=NOW, ended=True))
        record = (await self.store.async_snapshot())["boosts"]["climate.room"]
        self.assertIsNone(record["pending"])
        self.assertIsNotNone(record["review"])

    async def test_boost_end_before_exclusion_does_not_create_pending_action(self):
        exclusion = NOW + timedelta(minutes=2)
        await self.observe("idle", at=NOW + timedelta(minutes=1), excluded=exclusion, ended=True)
        record = (await self.store.async_snapshot())["boosts"]["climate.room"]
        self.assertIsNone(record["pending"])
        self.assertIsNone(record["review"])

    async def test_stale_events_changed_exclusion_and_restarted_boost_cannot_replay_end(self):
        await self.observe("idle", at=NOW + timedelta(minutes=1), ended=True)
        old = (await self.store.async_snapshot())["boosts"]["climate.room"]["pending"]["id"]
        await self.observe("active", at=NOW + timedelta(minutes=2))
        await self.observe("idle", at=NOW + timedelta(minutes=3), ended=True)
        self.assertFalse(await self.store.async_acknowledge_boost("climate.room", old))
        await self.observe("active", at=NOW + timedelta(minutes=2))
        self.assertEqual((await self.store.async_snapshot())["boosts"]["climate.room"]["state"], "idle")
        await self.observe("idle", at=NOW + timedelta(minutes=4), excluded=NOW + timedelta(minutes=4))
        self.assertIsNone((await self.store.async_snapshot())["boosts"]["climate.room"]["pending"])
        await self.observe("idle", at=NOW + timedelta(minutes=5), timer="timer.new")
        self.assertIsNone((await self.store.async_snapshot())["boosts"]["climate.room"]["pending"])

    async def test_manual_changes_and_latches_survive_restart_with_safe_identity_checks(self):
        await self.store.async_record_manual_change("climate.ac", occurred_at=NOW, is_ac=True)
        await self.store.async_record_manual_change("climate.ac", occurred_at=NOW + timedelta(minutes=1), is_ac=True)
        self.assertFalse(await self.store.async_clear_manual_ac("climate.ac", observed_at=NOW))
        await self.store.async_set_latch("split", ["climate.b", "climate.a"], "heat")
        restored = ControlStateStore(self.hass)
        snapshot = await restored.async_load()
        self.assertEqual(snapshot["manual_ac"]["climate.ac"], (NOW + timedelta(minutes=1)).isoformat())
        self.assertEqual(await restored.async_latches({"split": ["climate.a", "climate.b"]}), {"split": "heat"})
        self.assertEqual(await restored.async_latches({"split": ["climate.a"]}), {})
        self.assertTrue(await restored.async_clear_manual_ac("climate.ac", observed_at=NOW + timedelta(minutes=2)))

    async def test_window_resume_hold_survives_restart_until_schedule_is_on(self):
        async def observe(store, state, at, schedule, *, baseline=False, device_on=False):
            await store.async_observe_window(
                "climate.room", "binary_sensor.window", "schedule.heat",
                state, at=at, changed_at=at, schedule_state=schedule,
                baseline=baseline, device_on=device_on,
            )

        await observe(self.store, "on", NOW, "off")
        await observe(self.store, "off", NOW + timedelta(minutes=5), "off")
        restored = ControlStateStore(self.hass)
        snapshot = await restored.async_load()
        self.assertTrue(snapshot["windows"]["climate.room"]["resume_hold"])
        await observe(restored, "off", NOW + timedelta(minutes=6), "on")
        self.assertTrue((await restored.async_snapshot())["windows"]["climate.room"]["resume_hold"])
        await observe(restored, "off", NOW + timedelta(minutes=7), "on", device_on=True)
        self.assertFalse((await restored.async_snapshot())["windows"]["climate.room"]["resume_hold"])

    async def test_window_closed_while_offline_is_conservatively_held(self):
        await self.store.async_observe_window(
            "climate.room", "binary_sensor.window", "schedule.heat",
            "on", at=NOW, changed_at=NOW, schedule_state="off", baseline=True,
        )
        restored = ControlStateStore(self.hass)
        await restored.async_load()
        await restored.async_observe_window(
            "climate.room", "binary_sensor.window", "schedule.heat",
            "off", at=NOW + timedelta(hours=1), changed_at=NOW + timedelta(minutes=1),
            schedule_state="off", baseline=True,
        )
        self.assertTrue((await restored.async_snapshot())["windows"]["climate.room"]["resume_hold"])

    async def test_brief_window_opening_does_not_create_resume_hold(self):
        for state, at in (("on", NOW), ("off", NOW + timedelta(seconds=299))):
            await self.store.async_observe_window(
                "climate.room", "binary_sensor.window", "schedule.heat",
                state, at=at, changed_at=at, schedule_state="off",
            )
        self.assertFalse((await self.store.async_snapshot())["windows"]["climate.room"]["resume_hold"])

    async def test_opening_time_survives_restart_and_later_state_restore(self):
        await self.store.async_observe_window(
            "climate.room", "binary_sensor.window", "schedule.heat",
            "on", at=NOW, changed_at=NOW, schedule_state="off",
        )
        restored = ControlStateStore(self.hass)
        await restored.async_load()
        await restored.async_observe_window(
            "climate.room", "binary_sensor.window", "schedule.heat",
            "on", at=NOW + timedelta(minutes=3), changed_at=NOW + timedelta(minutes=3),
            schedule_state="off", baseline=True,
        )
        self.assertEqual(
            (await restored.async_snapshot())["windows"]["climate.room"]["opened_at"],
            NOW.isoformat(),
        )

    async def test_multisplit_owner_survives_reload_and_conflicting_later_unit(self):
        members = {"climate.first": "heat", "climate.second": "off"}
        await self.store.async_observe_multisplit("split", members)
        members["climate.second"] = "cool"
        await self.store.async_observe_multisplit("split", members)
        restored = ControlStateStore(self.hass)
        self.assertEqual((await restored.async_load())["ac_owners"]["split"]["mode"], "heat")
        members["climate.first"] = "off"
        await restored.async_observe_multisplit("split", members)
        self.assertEqual((await restored.async_snapshot())["ac_owners"]["split"]["mode"], "heat")
        members["climate.second"] = "off"
        await restored.async_observe_multisplit("split", members)
        self.assertNotIn("split", (await restored.async_snapshot())["ac_owners"])

    async def test_unknown_initial_multisplit_conflict_is_not_guessed(self):
        await self.store.async_observe_multisplit(
            "split", {"climate.first": "heat", "climate.second": "cool"}
        )
        self.assertEqual((await self.store.async_snapshot())["ac_owners"]["split"]["mode"], "unknown")

    async def test_legacy_state_loads_without_window_records(self):
        await self.store._store.async_save({"boosts": {}, "manual_ac": {}, "latches": {}})
        restored = ControlStateStore(self.hass)
        self.assertEqual((await restored.async_load())["windows"], {})

    async def test_later_manual_change_cancels_pending_boost_end(self):
        await self.observe("idle", at=NOW + timedelta(minutes=1), ended=True)
        await self.store.async_record_manual_change(
            "climate.room", occurred_at=NOW + timedelta(minutes=2), is_ac=False
        )
        snapshot = await self.store.async_snapshot()
        self.assertIsNone(snapshot["boosts"]["climate.room"]["pending"])
        self.assertEqual(snapshot["manual_ac"], {})

    async def test_reconfiguration_discards_reassigned_timer_and_multisplit(self):
        await self.observe("active")
        await self.store.async_record_manual_change("climate.ac", occurred_at=NOW, is_ac=True)
        await self.store.async_set_latch("split", ["climate.ac"], "cool")
        await self.store.async_reconcile_configuration({
            "systems": [{"id": "split", "name": "Split"}],
            "rooms": [{"radiator": "climate.room", "heat_boost": "timer.changed",
                       "ac": "climate.other", "ac_system": "split"}],
        })
        self.assertEqual(await self.store.async_snapshot(), {
            "boosts": {}, "manual_ac": {}, "latches": {}, "windows": {}, "ac_owners": {},
        })

    async def test_replacing_mode_helper_discards_old_observed_mode(self):
        await self.store.async_set_latch(
            "split", ["climate.ac"], "heat", source="input_select.old"
        )
        await self.store.async_reconcile_configuration({
            "systems": [{"id": "split", "name": "Split", "mode_helper": "input_select.new"}],
            "rooms": [{"ac": "climate.ac", "ac_system": "split"}],
        })
        self.assertEqual((await self.store.async_snapshot())["latches"], {})

    async def test_failed_write_and_invalid_reload_cannot_leave_state_writable(self):
        with patch.object(self.store._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await self.observe("active")
        with self.assertRaisesRegex(RuntimeError, "loaded first"):
            await self.observe("active")
        await self.store.async_load()
        await self.store._store.async_save({"boosts": {}, "manual_ac": {"climate.ac": "bad"}, "latches": {}})
        with self.assertRaises(ValueError):
            await self.store.async_load()
        with self.assertRaisesRegex(RuntimeError, "loaded first"):
            await self.store.async_snapshot()


if __name__ == "__main__":
    unittest.main()
