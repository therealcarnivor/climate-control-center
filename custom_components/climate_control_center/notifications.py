"""Alert the chosen notification devices about selected climate events."""

import asyncio
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import CoreState, HomeAssistant, callback, valid_entity_id
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .storage import ConfigurationConflict

if TYPE_CHECKING:
    from .controller import Controller
    from .storage import ConfigurationStore, HandoverStore

_LOGGER = logging.getLogger(__name__)

# A review must survive two checks, so outside changes that confirm themselves stay quiet.
CHECK_INTERVAL = timedelta(seconds=30)
# With the second check one interval later, the first alert is about 90 seconds after startup.
START_DELAY = timedelta(seconds=60)
TITLE = "Climate Control Center"
MESSAGE = "An outside command is waiting for review. Open the climate dashboard and press Review."
OUTSIDE_REVIEW = "outside_review"
RADIATOR_RECOVERY = "radiator_recovery"
AC_UNAVAILABLE = "ac_unavailable"
AC_UNAVAILABLE_DELAY = timedelta(minutes=5)
NOTIFICATION_CATEGORIES = frozenset((OUTSIDE_REVIEW, RADIATOR_RECOVERY, AC_UNAVAILABLE))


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
            not isinstance(data, dict) or set(data) not in (
                {"revision", "targets"}, {"revision", "targets", "categories"},
            )
            or type(data["revision"]) is not int or data["revision"] < 0
            or not isinstance(data["targets"], list)
            or not all(
                isinstance(item, str) and valid_entity_id(item) and item.startswith("notify.")
                for item in data["targets"]
            )
            or len(set(data["targets"])) != len(data["targets"])
        ):
            raise ValueError("Invalid notification devices")
        categories = data.get("categories", [OUTSIDE_REVIEW])
        if (
            not isinstance(categories, list)
            or not all(isinstance(item, str) and item in NOTIFICATION_CATEGORIES for item in categories)
            or len(set(categories)) != len(categories)
        ):
            raise ValueError("Invalid notification categories")
        return {
            "revision": data["revision"], "targets": list(data["targets"]),
            "categories": list(categories),
        }

    async def _load(self) -> dict[str, Any]:
        data = await self._store.async_load()
        return self._validate(data if data is not None else {"revision": 0, "targets": []})

    async def async_load(self) -> dict[str, Any]:
        """Return the chosen devices."""
        async with self._lock:
            return await self._load()

    async def async_save(
        self, targets: list[str], revision: int, categories: list[str] | None = None,
    ) -> dict[str, Any]:
        """Save notification preferences, rejecting stale edits."""
        async with self._lock:
            current = await self._load()
            if type(revision) is not int or revision != current["revision"]:
                raise ConfigurationConflict("Notification devices changed; reopen setup")
            if self._hass.state is CoreState.stopping:
                raise RuntimeError("Cannot save notification devices while Home Assistant is stopping")
            result = self._validate({
                "revision": revision + 1, "targets": targets,
                "categories": current["categories"] if categories is None else categories,
            })
            await self._store.async_save(result)
            if self._hass.state is CoreState.stopping or await self._store.async_load() != result:
                raise RuntimeError("Notification devices were not persisted")
            return result


class ReviewNotifier:
    """Send alerts for selected outstanding reviews and AC availability."""

    def __init__(
        self, hass: HomeAssistant, store: NotificationStore, controller: "Controller",
        handover: "HandoverStore", configuration: "ConfigurationStore",
    ) -> None:
        self._hass = hass
        self._store = store
        self._controller = controller
        self._handover = handover
        self._configuration = configuration
        self._checks: dict[tuple[str, ...], int] = {}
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
        """Alert once per outstanding review or prolonged AC unavailability."""
        try:
            settings = await self._store.async_load()
        except ValueError:
            _LOGGER.exception("Could not read the notification devices")
            return
        if not settings["targets"]:
            self._checks.clear()
            return
        reviews: dict[tuple[str, ...], str] = {}
        if OUTSIDE_REVIEW in settings["categories"] and review_required(self._controller):
            reviews[(OUTSIDE_REVIEW, "")] = MESSAGE
        if RADIATOR_RECOVERY in settings["categories"]:
            holds = set(self._controller.recovery_holds)
            if self._controller.recovery_required and not self._controller.starting and not self._controller.enabled:
                record = await self._handover.async_snapshot()
                if record["active"] and record.get("pending_recovery"):
                    holds.add(record["pending_recovery"])
            for entity_id in sorted(holds):
                reviews[(RADIATOR_RECOVERY, entity_id)] = (
                    f"{entity_id}: radiator recovery was interrupted. "
                    "Check the equipment in Setup > Control before releasing the hold."
                )
        ac_configuration_failed = False
        if AC_UNAVAILABLE in settings["categories"]:
            try:
                configuration = (await self._configuration.async_load())["configuration"]
            except ValueError:
                _LOGGER.exception("Could not read the configuration for AC availability alerts")
                ac_configuration_failed = True
            else:
                now = _now or dt_util.utcnow()
                ac_ids = {room["ac"] for room in configuration["rooms"] if room.get("ac")}
                for entity_id in sorted(ac_ids):
                    state = self._hass.states.get(entity_id)
                    if state is not None and state.state == "unavailable" and now - state.last_changed > AC_UNAVAILABLE_DELAY:
                        reviews[(AC_UNAVAILABLE, entity_id, state.last_changed.isoformat())] = (
                            f"{entity_id}: AC has been unavailable for over 5 minutes. "
                            "Check the unit and its Home Assistant integration."
                        )
        checks = {key: min(self._checks.get(key, 0) + 1, 3) for key in reviews}
        if ac_configuration_failed:
            checks.update({key: value for key, value in self._checks.items() if key[0] == AC_UNAVAILABLE})
        self._checks = checks
        messages = [
            message for key, message in reviews.items()
            if self._checks[key] == (1 if key[0] == AC_UNAVAILABLE else 2)
        ]
        for message in messages:
            for target in settings["targets"]:
                await self._async_send(target, message)

    async def _async_send(self, target: str, message: str) -> None:
        service = target.removeprefix("notify.")
        data = {"title": TITLE, "message": message}
        if not self._hass.services.has_service("notify", service):
            if self._hass.states.get(target) is None:
                _LOGGER.warning("Notification device %s is unavailable", target)
                return
            service, data = "send_message", {**data, "entity_id": target}
        try:
            await self._hass.services.async_call("notify", service, data, blocking=True)
        except Exception:
            _LOGGER.exception("Could not send a review alert to %s", target)
