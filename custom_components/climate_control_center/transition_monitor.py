"""Observe control transitions for simulation without operating equipment."""

import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime
import logging
from typing import Any, TYPE_CHECKING

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import (
    Context, Event, EventStateChangedData, EventStateReportedData, HomeAssistant, State, callback,
)
from homeassistant.helpers.event import async_track_state_report_event
from homeassistant.util import dt as dt_util

from .transitions import ended_boosts, manual_ac_change

if TYPE_CHECKING:
    from .runtime import RuntimeData

_LOGGER = logging.getLogger(__name__)


class TransitionMonitor:
    """Serialize observed state changes and persist them for the preview."""

    def __init__(
        self, hass: HomeAssistant, runtime: "RuntimeData", snapshot: dict[str, Any]
    ) -> None:
        self._hass = hass
        self._runtime = runtime
        self._configuration: dict[str, Any] = {}
        self._revision = -1
        self._configured_at = dt_util.utcnow()
        self._schedule_state: str | None = None
        self._heat_schedule_state: str | None = None
        self._window_states: dict[str, State | None] = {}
        self._device_states: dict[str, State | None] = {}
        self._boost_states: dict[str, str] = {}
        self._history_kinds: dict[str, str] = {}
        self._history_devices: set[str] = set()
        self._queue: deque[tuple[int, str, Any]] = deque()
        self._task: asyncio.Task[None] | None = None
        self._failure: BaseException | None = None
        self.issues: list[str] = []
        self._unsubscribe_reported = None
        self._unsubscribe = hass.bus.async_listen(EVENT_STATE_CHANGED, self._state_changed)
        self.update_configuration(snapshot)

    @callback
    def update_configuration(self, snapshot: dict[str, Any]) -> None:
        """Replace the observed configuration after a successful save."""
        self._configuration = deepcopy(snapshot["configuration"])
        self._revision = snapshot["revision"]
        self._configured_at = dt_util.utcnow()
        if self._runtime.agile:
            self._runtime.agile.update_configuration(self._configuration)
        if self._unsubscribe_reported is not None:
            self._unsubscribe_reported()
        devices = [
            room[device] for room in self._configuration["rooms"]
            for device in ("radiator", "ac") if room.get(device)
        ]
        self._history_devices = set(devices)
        if self._configuration.get("boiler"):
            self._history_devices.add(self._configuration["boiler"])
        self._history_kinds = {device: "Equipment mode" for device in self._history_devices}
        self._history_kinds.update({
            room["running"]: "Radiator activity"
            for room in self._configuration["rooms"] if room.get("running")
        })
        self._history_kinds.update({
            self._configuration[key]: label
            for key, label in (
                ("occupancy", "Occupancy"), ("heating_schedule", "Heating schedule"),
                ("ac_schedule", "AC schedule"),
            ) if self._configuration.get(key)
        })
        self._unsubscribe_reported = async_track_state_report_event(
            self._hass, devices, self._state_reported
        )
        self.refresh()

    @callback
    def refresh(self) -> None:
        """Capture a timer baseline at configuration or exclusion changes."""
        now = dt_util.utcnow()
        observations = []
        for room in self._configuration["rooms"]:
            for device, boost in (("radiator", "heat_boost"), ("ac", "ac_boost")):
                if room.get(device) and room.get(boost):
                    state = self._hass.states.get(room[boost])
                    if state is not None and state.state in ("active", "paused", "idle"):
                        observations.append((room[device], room[boost], state.state, now))
        schedule_id = self._configuration.get("ac_schedule")
        schedule = self._hass.states.get(schedule_id) if schedule_id else None
        if schedule_id and self._runtime.agile:
            schedule = self._runtime.agile.effective(schedule_id, schedule)
        schedule_state = schedule.state if schedule else None
        heat_id = self._configuration.get("heating_schedule")
        heat_schedule = self._hass.states.get(heat_id) if heat_id else None
        heat_schedule_state = heat_schedule.state if heat_schedule else None
        windows = {
            room["window"]: self._hass.states.get(room["window"])
            for room in self._configuration["rooms"] if room.get("window")
        }
        devices = {
            room[device]: self._hass.states.get(room[device])
            for room in self._configuration["rooms"]
            for device in ("radiator", "ac")
            if room.get(device) and (device == "ac" or room.get("window"))
        }
        latches = []
        for system in self._configuration["systems"]:
            helper_id = system.get("mode_helper")
            helper = self._hass.states.get(helper_id) if helper_id else None
            members = [
                room["ac"] for room in self._configuration["rooms"]
                if room.get("ac") and room.get("ac_system") == system["id"]
            ]
            if helper and helper.state in ("idle", "heat", "cool") and members:
                latches.append((system["id"], members, helper.state, helper_id))
        self._enqueue("baseline", (
            deepcopy(self._configuration), observations, schedule_state,
            heat_schedule_state, windows, devices, now, latches,
        ))

    @callback
    def set_ac_schedule_state(self, state: str | None) -> None:
        """Adopt a replacement schedule state without observing a transition."""
        self._enqueue("schedule", state)

    @callback
    def observe_schedule(self, event: Event[EventStateChangedData]) -> None:
        self._observe_state(event)

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        if self._runtime.agile and self._runtime.agile.owns(event.data["entity_id"]):
            return
        self._observe_state(event)

    @callback
    def _observe_state(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if new is None or new.last_updated < self._configured_at:
            return
        entity_id = event.data["entity_id"]
        rooms = self._configuration["rooms"]
        old = event.data["old_state"]
        if old is not None and (kind := self._history_kinds.get(entity_id)):
            if old.state != new.state:
                self._runtime.action_history.record_state_change(
                    entity_id, kind, old.state, new.state, new.last_updated,
                )
            if entity_id in self._history_devices:
                before, after = old.attributes.get("hvac_action"), new.attributes.get("hvac_action")
                if before != after:
                    self._runtime.action_history.record_state_change(
                        entity_id, "Equipment activity", str(before or "not reported"),
                        str(after or "not reported"), new.last_updated,
                    )
        relevant = any(
            entity_id in (room.get("heat_boost"), room.get("ac_boost"), room.get("override"), room.get("window"))
            or (room.get("window") and entity_id in (room.get("radiator"), room.get("ac")))
            or entity_id == room.get("ac")
            or (
                new.context.user_id is not None
                and entity_id in (room.get("radiator"), room.get("ac"))
            )
            for room in rooms
        ) or entity_id in (
            self._configuration.get("ac_schedule"), self._configuration.get("heating_schedule")
        ) or any(
            system.get("mode_helper") == entity_id for system in self._configuration["systems"]
        )
        if relevant:
            self._enqueue("event", event)

    @callback
    def _state_reported(self, event: Event[EventStateReportedData]) -> None:
        if (
            event.context.user_id is not None and event.time_fired >= self._configured_at
            and not self._ac_setting_context(event.context)
        ):
            self._enqueue("reported", (event.data["entity_id"], event.time_fired))

    def _ac_setting_context(self, context: Context) -> bool:
        controller = self._runtime.controller
        return controller is not None and controller.owns_ac_setting_context(context)

    @callback
    def _enqueue(self, kind: str, payload: Any) -> None:
        if self._failure is not None:
            return
        self._queue.append((self._revision, kind, payload))
        if self._task is None:
            self._task = self._hass.async_create_task(self._run())
            self._task.add_done_callback(self._finished)

    @callback
    def _finished(self, task: asyncio.Task[None]) -> None:
        if self._task is not task:
            return
        self._task = None
        if task.cancelled():
            self._failure = RuntimeError("Simulated transition tracking was cancelled")
            self._queue.clear()
            _LOGGER.error("%s", self._failure)
            return
        if (error := task.exception()) is not None:
            self._failure = error
            self._queue.clear()
            _LOGGER.error("Simulated transition tracking failed", exc_info=error)
        elif self._queue:
            self._task = self._hass.async_create_task(self._run())
            self._task.add_done_callback(self._finished)

    async def _run(self) -> None:
        while self._queue:
            revision, kind, payload = self._queue.popleft()
            async with self._runtime.lock:
                if revision != self._revision:
                    if kind == "baseline":
                        await self._runtime.control_state.async_reconcile_configuration(payload[0])
                    elif not self.issues:
                        self.issues.append("Configuration changed while an event was pending; review the preview")
                    continue
                exclusions = await self._runtime.exclusions.async_load()
                if kind == "baseline":
                    configuration, observations, schedule_state, heat_schedule_state, windows, devices, now, latches = payload
                    await self._runtime.control_state.async_reconcile_configuration(configuration)
                    self._schedule_state = schedule_state
                    self._heat_schedule_state = heat_schedule_state
                    self._window_states = windows
                    self._device_states = devices
                    self._boost_states = {device: state for device, _, state, _ in observations}
                    for device, timer, state, at in observations:
                        await self._observe(device, timer, state, at, exclusions)
                    for key, members, mode, source in latches:
                        await self._runtime.control_state.async_set_latch(key, members, mode, source=source)
                    for room in configuration["rooms"]:
                        await self._observe_window_room(room, now, baseline=True)
                    for key in {
                        room.get("ac_system") or room["ac"]
                        for room in configuration["rooms"] if room.get("ac")
                    }:
                        await self._observe_multisplit(key)
                    if schedule_state == "off":
                        await self._clear_manual(configuration, exclusions, now)
                elif kind == "schedule":
                    self._schedule_state = payload
                elif kind == "reported":
                    entity_id, occurred_at = payload
                    await self._runtime.control_state.async_record_manual_change(
                        entity_id, occurred_at=occurred_at, is_ac=False,
                    )
                else:
                    await self._event(payload, exclusions)

    async def _observe(
        self, device: str, timer: str, state: str, at: datetime,
        exclusions: dict[str, dict[str, Any]], *, observed_end: bool = False,
    ) -> None:
        record = exclusions.get(device)
        excluded_at = datetime.fromisoformat(record["created_at"]) if record else None
        await self._runtime.control_state.async_observe_boost(
            device, timer, state, observed_at=at, excluded_at=excluded_at,
            observed_end=observed_end,
        )

    async def _clear_manual(
        self, configuration: dict[str, Any], exclusions: dict[str, dict[str, Any]], at: datetime
    ) -> None:
        for room in configuration["rooms"]:
            entity_id = room.get("ac")
            record = exclusions.get(entity_id) if entity_id else None
            excluded = record is not None and datetime.fromisoformat(record["created_at"]) <= at
            if entity_id and (not excluded or self._boost_states.get(entity_id) == "active"):
                await self._runtime.control_state.async_clear_manual_ac(entity_id, observed_at=at)

    async def _observe_window_room(
        self, room: dict[str, Any], at: datetime, *, baseline: bool = False,
    ) -> None:
        sensor_id = room.get("window")
        window = self._window_states.get(sensor_id)
        if window is None or window.state not in ("on", "off"):
            return
        for device, schedule, schedule_state in (
            ("radiator", self._configuration.get("heating_schedule"), self._heat_schedule_state),
            ("ac", self._configuration.get("ac_schedule"), self._schedule_state),
        ):
            if room.get(device) and schedule:
                device_state = self._device_states.get(room[device])
                await self._runtime.control_state.async_observe_window(
                    room[device], sensor_id, schedule, window.state,
                    at=at, changed_at=window.last_changed,
                    schedule_state=schedule_state if schedule_state in ("on", "off") else None,
                    device_on=device_state is not None
                    and device_state.state in ("heat", "cool", "heat_cool", "auto", "dry", "fan_only"),
                    baseline=baseline,
                )

    async def _observe_multisplit(self, key: str) -> None:
        members = {
            room["ac"]: (
                self._device_states[room["ac"]].state
                if self._device_states.get(room["ac"]) is not None else None
            )
            for room in self._configuration["rooms"]
            if room.get("ac") and (room.get("ac_system") or room["ac"]) == key
        }
        if members:
            await self._runtime.control_state.async_observe_multisplit(key, members)

    async def _event(
        self, event: Event[EventStateChangedData], exclusions: dict[str, dict[str, Any]]
    ) -> None:
        new = event.data["new_state"]
        if new is None:
            return
        entity_id = event.data["entity_id"]
        configuration = self._configuration
        ended = ended_boosts(configuration, event)
        manual_ac = manual_ac_change(configuration, event)
        if new.state in ("idle", "heat", "cool"):
            for system in configuration["systems"]:
                if system.get("mode_helper") == entity_id:
                    members = [
                        room["ac"] for room in configuration["rooms"]
                        if room.get("ac") and room.get("ac_system") == system["id"]
                    ]
                    if members:
                        await self._runtime.control_state.async_set_latch(
                            system["id"], members, new.state, source=entity_id,
                        )
        if entity_id == configuration.get("ac_schedule"):
            self._schedule_state = new.state
        if entity_id == configuration.get("heating_schedule"):
            self._heat_schedule_state = new.state
        if any(room.get("window") == entity_id for room in configuration["rooms"]):
            self._window_states[entity_id] = new
        if entity_id in self._device_states:
            self._device_states[entity_id] = new
        for room in configuration["rooms"]:
            if room.get("ac") == entity_id:
                await self._observe_multisplit(room.get("ac_system") or entity_id)
                break
        for room in configuration["rooms"]:
            if (
                entity_id == room.get("window")
                or entity_id in (configuration.get("heating_schedule"), configuration.get("ac_schedule"))
                or room.get("window") and entity_id in (room.get("radiator"), room.get("ac"))
            ):
                old = event.data["old_state"]
                await self._observe_window_room(
                    room, new.last_updated,
                    baseline=entity_id == room.get("window")
                    and (old is None or old.state not in ("on", "off")),
                )
            for device, boost in (("radiator", "heat_boost"), ("ac", "ac_boost")):
                if room.get(device) and room.get(boost) == entity_id:
                    self._boost_states[room[device]] = new.state
                    if new.state in ("active", "paused", "idle"):
                        await self._observe(
                            room[device], entity_id, new.state, new.last_updated, exclusions,
                            observed_end=room[device] in ended,
                        )
            if (
                entity_id in (room.get("radiator"), room.get("ac"))
                and new.context.user_id is not None
                and not self._ac_setting_context(new.context)
            ):
                record = exclusions.get(entity_id)
                excluded = record is not None and datetime.fromisoformat(record["created_at"]) <= new.last_updated
                keep_manual = manual_ac == entity_id and not (
                    self._schedule_state == "off"
                    and (not excluded or self._boost_states.get(entity_id) == "active")
                )
                await self._runtime.control_state.async_record_manual_change(
                    entity_id, occurred_at=new.last_updated, is_ac=keep_manual,
                )
            if room.get("ac") and room.get("override") == entity_id and new.state == "off":
                await self._runtime.control_state.async_clear_manual_ac(
                    room["ac"], observed_at=new.last_updated,
                )
        if entity_id == configuration.get("ac_schedule") and new.state == "off":
            await self._clear_manual(configuration, exclusions, new.last_updated)

    async def async_flush(self) -> None:
        """Wait for queued observations or report a tracking failure."""
        while (task := self._task) is not None:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.cancelled():
                    raise RuntimeError("Simulated transition tracking was cancelled") from None
                raise
            except Exception as err:
                raise RuntimeError("Simulated transition tracking failed; check logs and reload the integration") from err
            finally:
                if task.done():
                    self._finished(task)
        if self._failure is not None:
            raise RuntimeError("Simulated transition tracking failed") from self._failure

    async def async_stop(self) -> None:
        """Stop receiving events and persist queued observations."""
        self._unsubscribe()
        if self._unsubscribe_reported is not None:
            self._unsubscribe_reported()
        await self.async_flush()
