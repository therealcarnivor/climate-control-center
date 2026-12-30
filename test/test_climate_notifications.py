import tempfile
import unittest
from types import SimpleNamespace

from homeassistant.core import HomeAssistant

from custom_components.climate_control_center.notifications import (
    NotificationStore,
    ReviewNotifier,
    available_targets,
)
from custom_components.climate_control_center.storage import ConfigurationConflict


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
        self.controller = SimpleNamespace(
            enabled=True, external_review_required=False, pending_targets={}, pending_modes={},
        )
        self.notifier = ReviewNotifier(self.hass, self.store, self.controller)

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


if __name__ == "__main__":
    unittest.main()
