import asyncio
from datetime import timedelta
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.core import HomeAssistant

from custom_components.climate_control_center import notifications
from custom_components.climate_control_center.controller import Controller
from custom_components.climate_control_center.notifications import (
    NotificationStore,
    ReviewNotifier,
    available_targets,
)
from custom_components.climate_control_center.storage import ConfigurationConflict, ConfigurationStore, HandoverStore


class ReviewNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        await self.hass.async_start()
        self.calls = []

        async def record(call):
            self.calls.append((call.service, dict(call.data)))

        self.hass.services.async_register("notify", "mobile_app_phone", record)
        self.hass.services.async_register("notify", "send_message", record)
        self.hass.states.async_set("notify.tablet", "unknown", {"friendly_name": "Tablet"})
        self.store = NotificationStore(self.hass)
        self.controller = Mock(spec=Controller)
        self.controller.enabled = True
        self.controller.external_review_required = False
        self.controller.pending_targets = {}
        self.controller.pending_modes = {}
        self.controller.recovery_holds = []
        self.controller.recovery_required = False
        self.controller.starting = False
        self.handover = Mock(spec=HandoverStore)
        self.handover.async_snapshot = AsyncMock(return_value={"active": False})
        self.configuration = Mock(spec=ConfigurationStore)
        self.configuration.async_load = AsyncMock(return_value={"configuration": {"rooms": []}})
        self.notifier = ReviewNotifier(self.hass, self.store, self.controller, self.handover, self.configuration)

    async def asyncTearDown(self):
        await self.hass.async_stop()
        self.temp.cleanup()

    async def check(self, required, times=1):
        self.controller.external_review_required = required
        for _ in range(times):
            await self.notifier.async_check()

    async def test_alerts_once_for_each_persisting_review(self):
        await self.store.async_save(["notify.mobile_app_phone", "notify.tablet", "notify.gone"], 0)
        await self.check(True)
        await self.check(False)
        await self.check(True)
        self.assertEqual(self.calls, [])
        await self.check(True, times=3)
        self.assertEqual([service for service, _data in self.calls], ["mobile_app_phone", "send_message"])
        self.assertEqual(self.calls[1][1]["entity_id"], "notify.tablet")
        await self.check(False)
        await self.check(True, times=2)
        self.assertEqual(len(self.calls), 4)

    async def test_nothing_is_sent_during_the_startup_delay(self):
        await self.store.async_save(["notify.mobile_app_phone"], 0)
        self.controller.external_review_required = True
        with (
            patch.object(notifications, "START_DELAY", timedelta(seconds=0.3)),
            patch.object(notifications, "CHECK_INTERVAL", timedelta(seconds=0.05)),
        ):
            self.notifier.async_start()
            self.addCleanup(self.notifier.async_stop)
            await asyncio.sleep(0.15)
            self.assertEqual(self.calls, [])
            await asyncio.sleep(0.5)
        self.notifier.async_stop()
        self.assertEqual(len(self.calls), 1)

    async def test_devices_are_listed_and_saved_with_revision_checks(self):
        self.assertEqual(
            [item["id"] for item in available_targets(self.hass)],
            ["notify.mobile_app_phone", "notify.tablet"],
        )
        with self.assertRaises(ValueError):
            await self.store.async_save(["switch.boiler"], 0)
        await self.store.async_save(["notify.tablet"], 0)
        with self.assertRaises(ConfigurationConflict):
            await self.store.async_save([], 0)
        self.assertEqual((await self.store.async_load())["targets"], ["notify.tablet"])

    async def test_legacy_settings_preserve_targets_and_outside_alert_default(self):
        await self.store._store.async_save({"revision": 3, "targets": ["notify.mobile_app_phone"]})
        saved = await self.store.async_load()
        self.assertEqual(saved["categories"], ["outside_review"])
        updated = await self.store.async_save(saved["targets"], 3, ["radiator_recovery"])
        self.assertEqual(updated["targets"], ["notify.mobile_app_phone"])
        self.assertEqual((await self.store.async_load())["categories"], ["radiator_recovery"])
        with self.assertRaises(ValueError):
            await self.store.async_save(updated["targets"], 4, ["unknown"])

    async def test_radiator_and_outside_categories_alert_independently(self):
        await self.store.async_save(
            ["notify.mobile_app_phone"], 0, ["outside_review", "radiator_recovery"],
        )
        self.controller.external_review_required = True
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 1)
        self.controller.recovery_holds = ["climate.room"]
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 2)
        self.assertIn("climate.room", self.calls[-1][1]["message"])
        self.assertIn("Setup", self.calls[-1][1]["message"])
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 2)
        self.controller.recovery_holds = []
        await self.notifier.async_check()
        self.controller.recovery_holds = ["climate.room"]
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 3)

    async def test_disabled_category_and_stopped_recorded_recovery(self):
        await self.store.async_save(["notify.mobile_app_phone"], 0)
        self.controller.enabled = False
        self.controller.recovery_required = True
        self.handover.async_snapshot.return_value = {"active": True, "pending_recovery": "climate.room"}
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(self.calls, [])
        await self.store.async_save(["notify.mobile_app_phone"], 1, ["radiator_recovery"])
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 1)
        self.assertIn("climate.room", self.calls[0][1]["message"])

    async def test_adding_a_device_after_review_begins_still_alerts(self):
        self.controller.external_review_required = True
        await self.notifier.async_check()
        await self.notifier.async_check()
        await self.store.async_save(["notify.mobile_app_phone"], 0)
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 1)

    async def test_disabling_outside_review_does_not_disable_radiator_alerts(self):
        await self.store.async_save(["notify.mobile_app_phone"], 0, ["radiator_recovery"])
        self.controller.external_review_required = True
        self.controller.recovery_holds = ["climate.room"]
        await self.notifier.async_check()
        await self.notifier.async_check()
        self.assertEqual(len(self.calls), 1)
        self.assertIn("climate.room", self.calls[0][1]["message"])

    async def test_ac_unavailable_alert_requires_more_than_five_minutes_and_rearms(self):
        await self.store.async_save(["notify.mobile_app_phone"], 0, ["ac_unavailable"])
        self.configuration.async_load.return_value = {"configuration": {"rooms": [
            {"ac": "climate.ac"}, {"ac": "climate.ac"}, {"ac": "climate.missing"},
        ]}}
        self.controller.enabled = False
        self.hass.states.async_set("climate.ac", "unavailable")
        start = self.hass.states.get("climate.ac").last_changed
        await self.notifier.async_check(start + timedelta(minutes=5))
        self.assertEqual(self.calls, [])
        await self.notifier.async_check(start + timedelta(minutes=5, microseconds=1))
        self.assertEqual(len(self.calls), 1)
        self.assertIn("climate.ac", self.calls[0][1]["message"])
        await self.notifier.async_check(start + timedelta(minutes=6))
        self.assertEqual(len(self.calls), 1)
        self.hass.states.async_set("climate.ac", "off")
        await self.notifier.async_check()
        self.hass.states.async_set("climate.ac", "unavailable")
        start = self.hass.states.get("climate.ac").last_changed
        await self.notifier.async_check(start + timedelta(minutes=5, seconds=1))
        self.assertEqual(len(self.calls), 2)

    async def test_ac_category_disabled_and_unknown_states_are_not_alerted(self):
        await self.store.async_save(["notify.mobile_app_phone"], 0, ["outside_review"])
        self.configuration.async_load.return_value = {"configuration": {"rooms": [{"ac": "climate.ac"}]}}
        self.hass.states.async_set("climate.ac", "unavailable")
        await self.notifier.async_check(self.hass.states.get("climate.ac").last_changed + timedelta(minutes=6))
        self.assertEqual(self.calls, [])
        await self.store.async_save(["notify.mobile_app_phone"], 1, ["ac_unavailable"])
        self.hass.states.async_set("climate.ac", "unknown")
        await self.notifier.async_check(self.hass.states.get("climate.ac").last_changed + timedelta(minutes=6))
        self.assertEqual(self.calls, [])

    async def test_invalid_configuration_does_not_repeat_an_existing_ac_alert(self):
        await self.store.async_save(["notify.mobile_app_phone"], 0, ["ac_unavailable"])
        self.configuration.async_load.return_value = {"configuration": {"rooms": [{"ac": "climate.ac"}]}}
        self.hass.states.async_set("climate.ac", "unavailable")
        now = self.hass.states.get("climate.ac").last_changed + timedelta(minutes=6)
        await self.notifier.async_check(now)
        self.configuration.async_load.side_effect = ValueError("Invalid configuration")
        with self.assertLogs("custom_components.climate_control_center.notifications", level="ERROR"):
            await self.notifier.async_check(now)
        self.configuration.async_load.side_effect = None
        await self.notifier.async_check(now)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
