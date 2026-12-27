"""Tests for persisted climate configuration."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.core import HomeAssistant

from custom_components.climate_control_center.storage import (
    AutomationSelectionStore,
    ConfigurationConflict,
    ConfigurationStore,
    HandoverStore,
)


class ConfigurationStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.store = ConfigurationStore(self.hass)

    async def asyncTearDown(self):
        await self.hass.async_stop()
        self.temp.cleanup()

    async def test_persistence_copy_isolation_and_stale_edits(self):
        initial = await self.store.async_load()
        saved = await self.store.async_save(
            {"occupancy": "input_boolean.occupied"}, initial["revision"]
        )
        saved["configuration"]["rooms"].append({"name": "unvalidated"})
        reloaded = await ConfigurationStore(self.hass).async_load()
        self.assertEqual(reloaded["revision"], 1)
        self.assertEqual(reloaded["configuration"]["rooms"], [])
        with self.assertRaises(ConfigurationConflict):
            await self.store.async_save({}, 0)
        self.assertEqual(await ConfigurationStore(self.hass).async_load(), reloaded)
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.assertEqual(await ConfigurationStore(self.hass).async_load(), reloaded)

    async def test_concurrent_edits_have_only_one_winner(self):
        await self.store.async_load()
        results = await asyncio.gather(
            self.store.async_save({"occupancy": "input_boolean.one"}, 0),
            self.store.async_save({"occupancy": "input_boolean.two"}, 0),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(item, ConfigurationConflict) for item in results), 1)
        self.assertEqual((await ConfigurationStore(self.hass).async_load())["revision"], 1)

    async def test_unsuccessful_write_is_reported_and_requires_reload(self):
        await self.store.async_load()
        with patch.object(self.store._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await self.store.async_save({}, 0)
        with self.assertRaisesRegex(RuntimeError, "loaded before saving"):
            await self.store.async_save({}, 0)
        self.assertEqual((await self.store.async_load())["revision"], 0)

    async def test_invalid_reload_cannot_leave_previous_configuration_writable(self):
        await self.store.async_load()
        await self.store._store.async_save({"revision": 1, "configuration": {"unknown": True}})
        with self.assertRaises(ValueError):
            await self.store.async_load()
        with self.assertRaisesRegex(RuntimeError, "loaded before saving"):
            await self.store.async_save({}, 0)

    async def test_automation_choices_persist_and_reject_stale_or_invalid_edits(self):
        selection = AutomationSelectionStore(self.hass)
        self.assertEqual(await selection.async_load(), {"revision": 0, "automations": []})
        saved = await selection.async_save(["automation.heat"], 0)
        self.assertEqual(saved, {"revision": 1, "automations": ["automation.heat"]})
        with self.assertRaises(ConfigurationConflict):
            await selection.async_save([], 0)
        with self.assertRaisesRegex(ValueError, "Invalid saved automation selection"):
            await selection.async_save(["climate.room"], 1)
        with self.assertRaisesRegex(ValueError, "Invalid saved automation selection"):
            await selection.async_save(["automation.heat", "automation.heat"], 1)
        await self.hass.async_stop()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.assertEqual(await AutomationSelectionStore(self.hass).async_load(), saved)

    async def test_automation_choice_write_failure_is_reported(self):
        selection = AutomationSelectionStore(self.hass)
        with patch.object(selection._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await selection.async_save(["automation.heat"], 0)
        self.assertEqual((await selection.async_load())["automations"], [])

    async def test_handover_persists_and_rejects_invalid_records(self):
        handover = HandoverStore(self.hass)
        self.assertEqual(await handover.async_load(), {"active": False})
        legacy = ("automation.heat", "automation.ac", "automation.boiler")
        await handover.async_arm(legacy, 3)
        expected = {"active": True, "legacy": list(legacy), "revision": 3}
        self.assertEqual(await HandoverStore(self.hass).async_load(), expected)
        settings = {"climate.ac": {"fan_mode": "low", "swing_mode": "vertical"}}
        await handover.async_set_ac_settings(settings)
        self.assertEqual(await HandoverStore(self.hass).async_load(), {**expected, "ac_settings": settings})
        with self.assertRaisesRegex(ValueError, "Invalid stored AC settings"):
            HandoverStore._validate({**expected, "ac_settings": {"climate.ac": {"unknown": "value"}}})
        with self.assertRaisesRegex(ValueError, "requires review"):
            await handover.async_arm(legacy, 3)
        await handover.async_disarm()
        inactive = {"active": False, "ac_settings": settings}
        self.assertEqual(await HandoverStore(self.hass).async_load(), inactive)
        await handover.async_arm(legacy, 3)
        self.assertEqual(
            await HandoverStore(self.hass).async_load(),
            {**expected, "ac_settings": settings},
        )
        await handover.async_disarm()
        await handover._store.async_save({"active": True, "legacy": ["automation.heat", "automation.heat"], "revision": 3})
        with self.assertRaisesRegex(ValueError, "Invalid stored handover"):
            await handover.async_load()
        with self.assertRaisesRegex(RuntimeError, "must be loaded"):
            await handover.async_disarm()

    def test_handover_validates_next_day_off_hold(self):
        manual = {
            "mode": "off",
            "schedule": "schedule.heat",
            "at": "2026-12-18T12:00:00+00:00",
            "boot": "0" * 32,
            "resume_after": "2026-12-19",
            "resume_timezone": "UTC",
        }
        record = {
            "active": True,
            "legacy": ["automation.heat"],
            "revision": 0,
            "manual_modes": {"climate.radiator": manual},
        }
        self.assertEqual(HandoverStore._validate(record)["manual_modes"]["climate.radiator"], manual)
        for invalid in (
            {**manual, "resume_after": "tomorrow"},
            {**manual, "resume_after": "2026-12-18"},
            {**manual, "resume_timezone": "not/a-time-zone"},
            {**manual, "mode": "heat"},
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Invalid outside mode"):
                HandoverStore._validate({
                    **record, "manual_modes": {"climate.radiator": invalid},
                })

    async def test_handover_validates_recorded_automation_states(self):
        handover = HandoverStore(self.hass)
        await handover.async_load()
        with self.assertRaisesRegex(ValueError, "original automation states"):
            await handover.async_arm(
                ("automation.heat",), 1, original_automation_states={"automation.other": "on"}
            )
        await handover.async_load()
        await handover.async_arm(
            ("automation.heat",), 1, original_automation_states={"automation.heat": "on"}
        )
        await handover.async_mark_restoration()
        restored = await HandoverStore(self.hass).async_load()
        self.assertEqual(restored["original_automation_states"], {"automation.heat": "on"})
        self.assertTrue(restored["restoration_pending"])

    async def test_handover_write_failure_requires_reload(self):
        handover = HandoverStore(self.hass)
        await handover.async_load()
        with patch.object(handover._store, "async_save", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "not persisted"):
                await handover.async_arm(("automation.heat", "automation.ac", "automation.boiler"), 1)
        with self.assertRaisesRegex(RuntimeError, "must be loaded"):
            await handover.async_snapshot()
        self.assertEqual(await handover.async_load(), {"active": False})

    async def test_missing_or_corrupt_handover_is_not_treated_as_new_install(self):
        handover = HandoverStore(self.hass)
        path = Path(handover._store.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("invalid", encoding="utf-8")
        with (
            patch("homeassistant.helpers.issue_registry.async_create_issue"),
            patch("homeassistant.helpers.storage.dt_util.utcnow", return_value=Mock(isoformat=lambda: "test")),
            self.assertLogs("homeassistant.helpers.storage", level="ERROR"),
            self.assertLogs("homeassistant.util.json", level="ERROR"),
        ):
            with self.assertRaisesRegex(ValueError, "missing or corrupt"):
                await handover.async_load()
        self.assertFalse(path.exists())
        with self.assertRaisesRegex(ValueError, "missing or corrupt"):
            await HandoverStore(self.hass).async_load()


if __name__ == "__main__":
    unittest.main()
