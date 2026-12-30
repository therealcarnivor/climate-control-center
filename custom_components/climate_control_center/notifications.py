"""Alert the chosen notification devices when a review is waiting."""

import asyncio
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import CoreState, HomeAssistant, callback, valid_entity_id
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from .storage import ConfigurationConflict

if TYPE_CHECKING:
    from .controller import Controller

_LOGGER = logging.getLogger(__name__)

# A review must survive two checks, so outside changes that confirm themselves stay quiet.
CHECK_INTERVAL = timedelta(seconds=30)
# With the second check one interval later, the first alert is about 90 seconds after startup.
START_DELAY = timedelta(seconds=60)
TITLE = "Climate Control Center"
MESSAGE = "An outside command is waiting for review. Open the climate dashboard and press Review."


def review_required(controller: "Controller | None") -> bool:
    """Return whether an outside command is waiting for an administrator."""
    return bool(controller and (
        controller.external_review_required
        or (controller.enabled and (controller.pending_targets or controller.pending_modes))
    ))


def available_targets(hass: HomeAssistant) -> list[dict[str, str]]:
    """List notify actions and notify entities that can receive an alert."""
    targets = {}
    for state in hass.states.async_all("notify"):
        targets[state.entity_id] = state.name
    for service in hass.services.async_services().get("notify", {}):
        if service != "send_message":
            targets[f"notify.{service}"] = service.removeprefix("mobile_app_").replace("_", " ").title()
    return [
        {"id": target, "name": name}
        for target, name in sorted(targets.items(), key=lambda item: (item[1].casefold(), item[0]))
    ]


class NotificationStore:
    """Persist the chosen notification devices independently of control."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.notifications", atomic_writes=True
        )
        self._lock = asyncio.Lock()

    @staticmethod
    def _validate(data: Any) -> dict[str, Any]:
        if (
            not isinstance(data, dict) or set(data) != {"revision", "targets"}
            or type(data["revision"]) is not int or data["revision"] < 0
            or not isinstance(data["targets"], list)
            or not all(
                isinstance(item, str) and valid_entity_id(item) and item.startswith("notify.")
                for item in data["targets"]
            )
            or len(set(data["targets"])) != len(data["targets"])
        ):
            raise ValueError("Invalid notification devices")
        return {"revision": data["revision"], "targets": list(data["targets"])}

    async def _load(self) -> dict[str, Any]:
        data = await self._store.async_load()
        return self._validate(data if data is not None else {"revision": 0, "targets": []})

    async def async_load(self) -> dict[str, Any]:
        """Return the chosen devices."""
        async with self._lock:
            return await self._load()

    async def async_save(self, targets: list[str], revision: int) -> dict[str, Any]:
        """Save the chosen devices, rejecting stale edits."""
        async with self._lock:
            current = await self._load()
            if type(revision) is not int or revision != current["revision"]:
                raise ConfigurationConflict("Notification devices changed; reopen setup")
            if self._hass.state is CoreState.stopping:
                raise RuntimeError("Cannot save notification devices while Home Assistant is stopping")
            result = self._validate({"revision": revision + 1, "targets": targets})
            await self._store.async_save(result)
            if self._hass.state is CoreState.stopping or await self._store.async_load() != result:
                raise RuntimeError("Notification devices were not persisted")
            return result


class ReviewNotifier:
    """Send one alert each time a review becomes outstanding."""

    def __init__(self, hass: HomeAssistant, store: NotificationStore, controller: "Controller") -> None:
        self._hass = hass
        self._store = store
        self._controller = controller
        self._checks = 0
        self._cancel_started = None
        self._unsubscribe = None

    @callback
    def async_start(self) -> None:
        """Ignore startup noise while entities load, then check regularly."""
        self._cancel_started = async_at_started(self._hass, self._async_wait)

    @callback
    def _async_wait(self, _hass: HomeAssistant) -> None:
        self._unsubscribe = async_call_later(self._hass, START_DELAY, self._async_begin)

    async def _async_begin(self, _now: datetime) -> None:
        self._unsubscribe = async_track_time_interval(self._hass, self.async_check, CHECK_INTERVAL)
        await self.async_check()

    @callback
    def async_stop(self) -> None:
        if self._cancel_started:
            self._cancel_started()
            self._cancel_started = None
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None

    async def async_check(self, _now: datetime | None = None) -> None:
        """Alert once a review has persisted; stay quiet until it clears."""
        if not review_required(self._controller):
            self._checks = 0
            return
        self._checks += 1
        if self._checks != 2:
            return
        try:
            targets = (await self._store.async_load())["targets"]
        except ValueError:
            _LOGGER.exception("Could not read the notification devices")
            return
        for target in targets:
            await self._async_send(target)

    async def _async_send(self, target: str) -> None:
        service = target.removeprefix("notify.")
        data = {"title": TITLE, "message": MESSAGE}
        if not self._hass.services.has_service("notify", service):
            if self._hass.states.get(target) is None:
                _LOGGER.warning("Notification device %s is unavailable", target)
                return
            service, data = "send_message", {**data, "entity_id": target}
        try:
            await self._hass.services.async_call("notify", service, data, blocking=True)
        except Exception:
            _LOGGER.exception("Could not send a review alert to %s", target)
