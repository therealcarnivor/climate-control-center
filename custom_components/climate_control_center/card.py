"""Register the bundled dashboard card with Home Assistant's frontend."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig  # type: ignore[attr-defined]
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILE = "climate-control-center.js"
CARD_URL = f"/{DOMAIN}/{CARD_FILE}"
CARD_PATH = Path(__file__).parent / "frontend" / CARD_FILE
_DATA_KEY = f"{DOMAIN}_card_registered"


def _card_digest() -> str:
    """Return a short fingerprint to invalidate the browser's cached card."""
    return hashlib.sha256(CARD_PATH.read_bytes()).hexdigest()[:8]


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and load it into the frontend once per HA instance."""
    if hass.data.get(_DATA_KEY):
        return
    if "frontend" not in hass.config.components or getattr(hass, "http", None) is None:
        _LOGGER.debug("No frontend or web server, not registering the dashboard card")
        return

    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_PATH), cache_headers=False)]
    )
    integration = await async_get_integration(hass, DOMAIN)
    digest = await hass.async_add_executor_job(_card_digest)
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}-{digest}")
    hass.data[_DATA_KEY] = True
