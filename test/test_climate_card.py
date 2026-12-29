"""Tests for registering the bundled dashboard card."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from custom_components.climate_control_center.card import (
    CARD_URL,
    _DATA_KEY,
    async_register_card,
)


class CardRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_registers_and_loads_card_once(self):
        hass = SimpleNamespace(
            config=SimpleNamespace(components={"frontend"}),
            data={},
            http=SimpleNamespace(async_register_static_paths=AsyncMock()),
            async_add_executor_job=AsyncMock(return_value="digest"),
        )
        integration = SimpleNamespace(version="0.0.1")

        with (
            patch(
                "custom_components.climate_control_center.card.async_get_integration",
                AsyncMock(return_value=integration),
            ),
            patch(
                "custom_components.climate_control_center.card.add_extra_js_url"
            ) as add_extra_js_url,
        ):
            await async_register_card(hass)
            await async_register_card(hass)

        hass.http.async_register_static_paths.assert_awaited_once()
        add_extra_js_url.assert_called_once_with(
            hass, f"{CARD_URL}?v=0.0.1-digest"
        )
        self.assertTrue(hass.data[_DATA_KEY])

    async def test_skips_headless_home_assistant(self):
        hass = SimpleNamespace(
            config=SimpleNamespace(components=set()),
            data={},
            http=None,
        )

        await async_register_card(hass)

        self.assertNotIn(_DATA_KEY, hass.data)
