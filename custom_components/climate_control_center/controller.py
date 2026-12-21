"""Inactive-by-default event-driven equipment controller."""

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime, timedelta
import logging
from math import isfinite
from typing import Any, TYPE_CHECKING, TypeVar
from uuid import uuid4

from homeassistant.const import (
    ATTR_DOMAIN, ATTR_SERVICE, ATTR_SERVICE_DATA, EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_STARTED, EVENT_STATE_CHANGED,
)
from homeassistant.core import (
    Context, CoreState, Event, EventStateChangedData, EventStateReportedData,
    HomeAssistant, State, callback, valid_entity_id,
)
from homeassistant.helpers.event import (
    async_track_point_in_utc_time, async_track_state_report_event, async_track_time_interval,
)
from homeassistant.helpers.group import expand_entity_ids
from homeassistant.util import dt as dt_util

from .configuration import configured_entities, validate_configuration
from .executor import ActionExecutor, ExecutionResult, service_for_action
from .planner import (
    Action, Plan, away_shutdown_active, build_plan, observed_boost_ends, observed_windows,
)
from .storage import ConfigurationConflict

if TYPE_CHECKING:
    from .runtime import RuntimeData

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")
_RETRY_SECONDS = 5.0


class _ControlChangedDuringReview(ValueError):
    """A concurrent change invalidated a review snapshot."""


def _validate_configuration(configuration: dict[str, Any]) -> None:
    if not configuration["rooms"]:
        raise ValueError("Configure at least one area before enabling control")
    helpers = {system["id"]: system.get("mode_helper") for system in configuration["systems"]}
    for room in configuration["rooms"]:
        if room.get("ac") and not helpers.get(room.get("ac_system")):
            raise ValueError(f"{room['ac']}: a multisplit mode helper is required for control")


def _validate_legacy(legacy: tuple[str, ...]) -> None:
    if (
        any(
            not isinstance(entity_id, str) or not valid_entity_id(entity_id)
            or not entity_id.startswith("automation.")
            for entity_id in legacy
        )
        or len(set(legacy)) != len(legacy)
    ):
        raise ValueError("Legacy automations must be distinct automation entity IDs")


async def _finish_recorded_change(
    finish: Callable[[], Awaitable[None]], require_review: Callable[[], Awaitable[None]],
) -> None:
    """Keep an interrupted journal finalization marked for review."""
    task = asyncio.ensure_future(finish())
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        await require_review()
        raise


class Controller:
    """Re-evaluate and serialize equipment actions after explicit handover."""

    def __init__(
        self, hass: HomeAssistant, runtime: "RuntimeData", *, recovery_required: bool = False
    ) -> None:
        self._hass = hass
        self._boot_id = hass.data.setdefault("climate_control_center.boot_id", uuid4().hex)
        self._runtime = runtime
        self._executor = ActionExecutor(hass, runtime.action_history.record_live)
        self._lifecycle = asyncio.Lock()
        self._enabled = False
        self._starting = False
        self._generation = 0
        self._dirty = False
        self._task: asyncio.Task[None] | None = None
        self._unsubscribers: list[Any] = []
        self._legacy: tuple[str, ...] = ()
        self._relevant: set[str] = set()
        self._target_dependencies: dict[str, set[str]] = {}
        self._device_targets: dict[str, str] = {}
        self._device_schedules: dict[str, tuple[str, str]] = {}
        self._mode_dependencies: dict[str, set[str]] = {}
        self._pending_targets: dict[str, dict[str, Any]] = {}
        self._target_version = 0
        self._target_task: asyncio.Task[None] | None = None
        self._pending_modes: dict[str, dict[str, str]] = {}
        self._manual_modes: dict[str, dict[str, str]] = {}
        self._mode_version = 0
        self._mode_task: asyncio.Task[None] | None = None
        self._auto_targets: dict[str, dict[str, Any]] = {}
        self._auto_modes: dict[str, dict[str, str]] = {}
        self._observed: dict[tuple[str, str], dict[str, Any]] = {}
        self._observed_retried: set[tuple[str, str]] = set()
        self._observed_task: asyncio.Task[None] | None = None
        self._observed_errors: dict[tuple[str, str], str] = {}
        self._unsubscribe_reported: Callable[[], None] | None = None
        self._windows: set[str] = set()
        self._window_timers: dict[str, tuple[object, Callable[[], None], datetime]] = {}
        self._occupancy: str | None = None
        self._occupancy_timer: tuple[object, Callable[[], None], datetime] | None = None
        self._away_active = False
        self._sent: dict[Action, float] = {}
        self._retry: asyncio.TimerHandle | None = None
        self._recovery_holds: set[str] = set()
        self._external_call_review = False
        self._external_commands: list[dict[str, str]] = []
        self._last_external_event: tuple[str, str, str, str] | None = None
        self._recovery_required = recovery_required
        self._owns_handover = False
        self._auto_recovery_allowed = False
        self._auto_recovery_ready = False
        self._auto_recovery_dirty = False
        self._auto_recovery_unsubscribers: list[Callable[[], None]] = []
        self._auto_recovery_task: asyncio.Task[None] | None = None
        self.issues: list[str] = []
        self.last_error: str | None = None

    @property
    def enabled(self) -> bool:
        """Return whether equipment control is active."""
        return self._enabled

    @property
    def recovery_required(self) -> bool:
        """Return whether a previous or uncertain handover needs review."""
        return self._recovery_required

    @property
    def starting(self) -> bool:
        """Return whether an administrator-initiated takeover is in progress."""
        return self._starting

    @property
    def external_review_required(self) -> bool:
        """Return whether an outside or interrupted command needs review."""
        return self._external_call_review

    @property
    def external_commands(self) -> list[dict[str, str]]:
        """Return recent service calls observed during the current review."""
        return [dict(command) for command in self._external_commands] if self._external_call_review else []

    @property
    def recovery_holds(self) -> list[str]:
        """Return devices with an interrupted recovery."""
        return sorted(self._recovery_holds)

    @property
    def pending_targets(self) -> dict[str, dict[str, Any]]:
        """Return outside target changes awaiting a report or review."""
        return deepcopy(self._pending_targets)

    @property
    def pending_modes(self) -> dict[str, dict[str, str]]:
        """Return outside mode changes awaiting a report or review."""
        return deepcopy(self._pending_modes)

    @property
    def manual_modes(self) -> dict[str, dict[str, str]]:
        """Return accepted manual modes for preview."""
        return deepcopy(self._manual_modes)

    def _legacy_disabled(self) -> bool:
        return all(
            (state := self._hass.states.get(entity_id)) is not None and state.state == "off"
            for entity_id in self._legacy
        )

    async def async_activate(
        self, legacy_automations: tuple[str, ...], *,
        expected_revision: int | None = None, clear_simulations: bool = False,
        disable_legacy: bool = False, context: Context | None = None,
        before_disable: Callable[[], None] | None = None,
    ) -> None:
        """Record a handover and optionally stop explicitly confirmed automations."""
        async with self._lifecycle:
            if self._enabled:
                raise ValueError("Climate control is already active")
            if self._recovery_required:
                raise ValueError("An earlier handover requires review")
            _validate_legacy(legacy_automations)
            self._legacy = legacy_automations
            generation = self._generation
            self._relevant = set()
            unsubscribe = self._hass.bus.async_listen(EVENT_CALL_SERVICE, self._handover_service_called)
            self._starting = True
            try:
                if disable_legacy and self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                    if self._runtime.transition_monitor.issues:
                        raise ValueError("Resolve transition tracking issues before enabling control")
                async with self._runtime.lock:
                    snapshot = await self._runtime.configuration.async_load()
                    if disable_legacy:
                        _validate_configuration(snapshot["configuration"])
                        observations = await self._runtime.control_state.async_snapshot()
                        states = {state.entity_id: state for state in self._hass.states.async_all()}
                        plan = self._plan(snapshot["configuration"], {}, observations, states)
                        if plan.issues:
                            raise ValueError("Resolve preview issues before enabling control: " + "; ".join(plan.issues))
                if expected_revision is not None and snapshot["revision"] != expected_revision:
                    raise ValueError("Climate configuration changed; reload before handover")
                _validate_configuration(snapshot["configuration"])
                self._relevant = configured_entities(snapshot["configuration"]) | set(self._legacy)
                original_states = None
                if disable_legacy:
                    original_states = {}
                    for entity_id in legacy_automations:
                        state = self._hass.states.get(entity_id)
                        if state is None or state.state not in ("on", "off"):
                            raise ValueError("A confirmed automation is missing or unavailable")
                        original_states[entity_id] = state.state
                if generation != self._generation:
                    raise RuntimeError("Climate control activation was cancelled")
                try:
                    if disable_legacy:
                        await self._runtime.handover.async_arm(
                            legacy_automations, snapshot["revision"], migration_pending=True,
                            original_automation_states=original_states,
                        )
                    else:
                        await self._runtime.handover.async_arm(legacy_automations, snapshot["revision"])
                except asyncio.CancelledError:
                    self._recovery_required = True
                    raise
                except Exception:
                    self._recovery_required = True
                    raise
                self._owns_handover = True
                try:
                    if generation != self._generation:
                        raise RuntimeError("Climate control activation was cancelled")
                    if before_disable:
                        before_disable()
                    if original_states is not None and any(
                        (state := self._hass.states.get(entity_id)) is None or state.state != value
                        for entity_id, value in original_states.items()
                    ):
                        raise ValueError("An automation changed during handover; review its state")
                    if disable_legacy and legacy_automations:
                        await self._hass.services.async_call(
                            "automation", "turn_off",
                            {"entity_id": list(legacy_automations), "stop_actions": True},
                            blocking=True, context=context,
                        )
                    if disable_legacy:
                        if not self._legacy_disabled():
                            raise ValueError("Confirmed automations did not all stop")
                    await self._activate(
                        legacy_automations, snapshot["revision"], clear_simulations=clear_simulations,
                        migrating=disable_legacy,
                    )
                except asyncio.CancelledError:
                    self._recovery_required = True
                    raise
                except Exception:
                    if self._enabled:
                        self._halt("Climate control activation failed")
                    if disable_legacy:
                        self._recovery_required = True
                        raise
                    try:
                        await self._runtime.handover.async_disarm()
                    except asyncio.CancelledError:
                        self._recovery_required = True
                        raise
                    except Exception:
                        self._recovery_required = True
                        _LOGGER.exception("Failed to clear an unsuccessful climate handover")
                        raise
                    self._owns_handover = False
                    raise
            finally:
                self._starting = False
                unsubscribe()

    async def _activate(
        self, legacy_automations: tuple[str, ...], revision: int, *,
        clear_simulations: bool = False, recovering: bool = False, migrating: bool = False,
    ) -> None:
        if self._enabled:
            raise ValueError("Climate control is already active")
        if self._external_call_review:
            raise ValueError("An external control command requires review before enabling control")
        generation = self._generation
        _validate_legacy(legacy_automations)
        if self._runtime.transition_monitor:
            await self._runtime.transition_monitor.async_flush()
            if self._runtime.transition_monitor.issues:
                raise ValueError("Resolve transition tracking issues before enabling control")
        async with self._runtime.lock:
            snapshot = await self._runtime.configuration.async_load()
            if snapshot["revision"] != revision:
                raise ValueError("Climate configuration changed during handover")
            configuration = snapshot["configuration"]
            _validate_configuration(configuration)
            exclusions = await self._runtime.exclusions.async_load()
            if exclusions and not recovering and not clear_simulations:
                raise ValueError("Clear simulated pauses before activating control")
            self._legacy = tuple(legacy_automations)
            if not self._legacy_disabled():
                raise ValueError("Confirmed automations must be present and disabled")
            observations = await self._runtime.control_state.async_snapshot()
            handover = await self._runtime.handover.async_snapshot()
            manual_modes = deepcopy(handover.get("manual_modes", {}))
            pending_modes = deepcopy(handover.get("pending_modes", {}))
            for entity_id, manual in list(manual_modes.items()):
                schedule = self._hass.states.get(manual["schedule"])
                if (
                    manual.get("boot") != self._boot_id
                    or schedule is None or schedule.state not in ("on", "off")
                    or schedule.last_changed >= datetime.fromisoformat(manual["at"])
                ):
                    pending_modes.setdefault(entity_id, {
                        key: manual[key] for key in ("mode", "schedule", "at")
                    })
                    del manual_modes[entity_id]
            if manual_modes != handover.get("manual_modes", {}) or pending_modes != handover.get("pending_modes", {}):
                await self._runtime.handover.async_set_mode_state(pending_modes, manual_modes)
            states = {state.entity_id: state for state in self._hass.states.async_all()}
            plan = self._plan(
                configuration, exclusions if recovering else {}, observations, states,
                manual_modes,
            )
            if plan.issues:
                raise ValueError("Resolve preview issues before enabling control: " + "; ".join(plan.issues))
            if generation != self._generation:
                raise RuntimeError("Climate control activation was cancelled")
            if not self._legacy_disabled():
                raise ValueError("Confirmed automations must be present and disabled")
            if self._external_call_review:
                raise ValueError("An external control command requires review before enabling control")
            if exclusions and not recovering:
                await self._runtime.exclusions.async_clear()
                if self._runtime.transition_monitor:
                    self._runtime.transition_monitor.refresh()
                observations = await self._runtime.control_state.async_snapshot()
                states = {state.entity_id: state for state in self._hass.states.async_all()}
                plan = self._plan(configuration, {}, observations, states)
                if plan.issues:
                    raise ValueError("Resolve preview issues before enabling control: " + "; ".join(plan.issues))
            if generation != self._generation:
                raise RuntimeError("Climate control activation was cancelled")
            if not self._legacy_disabled():
                raise ValueError("Confirmed automations must be present and disabled")
            if self._external_call_review:
                raise ValueError("An external control command requires review before enabling control")
            if migrating:
                await _finish_recorded_change(
                    self._runtime.handover.async_finish_migration,
                    self._runtime.handover.async_mark_migration_review,
                )
                if generation != self._generation or not self._legacy_disabled() or self._external_call_review:
                    await self._runtime.handover.async_mark_migration_review()
                    raise ValueError("Control changed during migration; review the equipment")
            self._relevant = configured_entities(configuration) | set(self._legacy)
            self._set_target_dependencies(configuration)
            self._pending_targets = deepcopy(handover.get("pending_targets", {}))
            self._pending_modes = pending_modes
            self._manual_modes = manual_modes
            self._windows = {room["window"] for room in configuration["rooms"] if room.get("window")}
            self._recovery_holds.clear()
            self._sent.clear()
            self._away_active = False
            self.last_error = None
            self._stop_auto_recovery()
            self._unsubscribers = [
                self._hass.bus.async_listen(EVENT_STATE_CHANGED, self._state_changed),
                self._hass.bus.async_listen(EVENT_CALL_SERVICE, self._service_called),
                async_track_time_interval(self._hass, self._interval, timedelta(minutes=5)),
            ]
            self._executor.enable()
            self._enabled = True
            self._track_reports()
            self._runtime.action_history.reset_simulation()
            self._track_windows(configuration, observations)
            self._track_occupancy(self._hass.states.get(self._occupancy) if self._occupancy else None)
            self.request_evaluation()

    @callback
    def start_auto_recovery(self, configuration: dict[str, Any], legacy: tuple[str, ...]) -> None:
        """Watch startup inputs and retry a previously recorded handover."""
        if not self._recovery_required or self._auto_recovery_allowed:
            raise ValueError("Automatic recovery is not available")
        _validate_legacy(legacy)
        self._legacy = tuple(legacy)
        self._relevant = configured_entities(configuration) | set(legacy)
        self._auto_recovery_allowed = True
        self._auto_recovery_unsubscribers = [
            self._hass.bus.async_listen(EVENT_STATE_CHANGED, self._auto_recovery_state_changed),
            self._hass.bus.async_listen(EVENT_CALL_SERVICE, self._service_called),
            self._hass.bus.async_listen(EVENT_HOMEASSISTANT_STARTED, self._auto_recovery_started),
            async_track_time_interval(self._hass, self._auto_recovery_interval, timedelta(minutes=1)),
        ]

    @callback
    def _auto_recovery_started(self, _event: Event) -> None:
        self._auto_recovery_ready = True
        self._queue_auto_recovery()

    @callback
    def _auto_recovery_state_changed(self, event: Event[EventStateChangedData]) -> None:
        if event.data["entity_id"] in self._relevant:
            self._queue_auto_recovery()

    @callback
    def _auto_recovery_interval(self, _now: datetime) -> None:
        self._queue_auto_recovery()

    @callback
    def _queue_auto_recovery(self) -> None:
        if not self._auto_recovery_allowed or not self._auto_recovery_ready:
            return
        if self._auto_recovery_task is not None:
            self._auto_recovery_dirty = True
            return
        self._auto_recovery_dirty = False
        self._auto_recovery_task = self._hass.async_create_task(self._auto_recover())
        self._auto_recovery_task.add_done_callback(self._auto_recovery_finished)

    @callback
    def _auto_recovery_finished(self, task: asyncio.Task[None]) -> None:
        if self._auto_recovery_task is task:
            self._auto_recovery_task = None
        if task.cancelled():
            return
        if (error := task.exception()) is not None:
            self.last_error = f"Automatic recovery failed: {error}"
            _LOGGER.error("Automatic climate recovery failed", exc_info=error)
        if self._auto_recovery_dirty:
            self._queue_auto_recovery()

    async def _auto_recover(self) -> None:
        try:
            await self._resume_handover(automatic=True)
        except ValueError as err:
            if not self._auto_recovery_allowed:
                return
            message = f"Automatic recovery waiting: {err}"
            if self.last_error != message:
                _LOGGER.warning("%s", message)
            self.last_error = message
        except RuntimeError:
            if self._auto_recovery_allowed:
                raise

    @callback
    def _stop_auto_recovery(self) -> None:
        self._auto_recovery_allowed = False
        self._auto_recovery_ready = False
        self._auto_recovery_dirty = False
        for unsubscribe in self._auto_recovery_unsubscribers:
            unsubscribe()
        self._auto_recovery_unsubscribers.clear()

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        if entity_id not in self._relevant:
            return
        if entity_id in self._legacy and not self._legacy_disabled():
            self._halt("An original automation is enabled or unavailable; control stopped")
            return
        if entity_id in self._windows:
            self._track_window(entity_id, event.data["new_state"])
        if entity_id == self._occupancy:
            self._track_occupancy(event.data["new_state"])
        state = event.data["new_state"]
        previous = event.data["old_state"]
        for device, mode in list(self._manual_modes.items()):
            if mode["schedule"] != entity_id:
                continue
            known = (
                state is not None and state.state in ("on", "off")
                and previous is not None and previous.state in ("on", "off")
            )
            if known and state.state == previous.state:
                continue
            if known and state.last_changed < datetime.fromisoformat(mode["at"]):
                continue
            if not known:
                self._pending_modes.setdefault(device, {key: mode[key] for key in ("mode", "schedule", "at")})
            del self._manual_modes[device]
            self._mode_version += 1
            self._queue_mode_save()
        self.request_evaluation(invalidate=not self._executor.owns_context(event.context))
        self._observe_outside_state(entity_id, state, event.time_fired, event.context)

    @callback
    def _state_reported(self, event: Event[EventStateReportedData]) -> None:
        self._observe_outside_state(
            event.data["entity_id"], event.data["new_state"], event.data["last_reported"], event.context,
        )

    @callback
    def _track_reports(self) -> None:
        if self._unsubscribe_reported is not None:
            self._unsubscribe_reported()
            self._unsubscribe_reported = None
        entities = sorted(set(self._device_targets) | set(self._target_dependencies))
        if self._enabled and entities:
            self._unsubscribe_reported = async_track_state_report_event(self._hass, entities, self._state_reported)

    @callback
    def _observe_outside_state(
        self, entity_id: str, state: State | None, at: datetime, context: Context,
    ) -> None:
        if not self._enabled or state is None or self._executor.owns_context(context):
            return
        mode = self._pending_modes.get(entity_id)
        if mode and self._auto_modes.get(entity_id) == mode and at >= datetime.fromisoformat(mode["at"]):
            requested = mode["mode"]
            if state.state == requested or requested == "on" and state.state in ("heat", "cool"):
                key = ("mode", entity_id)
                self._observed_retried.discard(key)
                self._observed[key] = deepcopy(mode)
        for helper, target in self._pending_targets.items():
            if (
                self._auto_targets.get(helper) != target
                or entity_id != target.get("source", helper)
                or at < datetime.fromisoformat(target["at"])
                or state.state in ("unknown", "unavailable")
            ):
                continue
            value = state.attributes.get("temperature") if "source" in target else state.state
            try:
                actual = float(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if isfinite(actual) and abs(actual - target["value"]) <= 0.000001:
                key = ("target", helper)
                self._observed_retried.discard(key)
                self._observed[key] = deepcopy(target)
        self._start_observed()

    @callback
    def _start_observed(self) -> None:
        if self._enabled and not self._external_call_review and self._observed and self._observed_task is None:
            self._observed_task = self._hass.async_create_task(self._accept_observed())
            self._observed_task.add_done_callback(self._observed_finished)

    @callback
    def _observed_finished(self, task: asyncio.Task[None]) -> None:
        if self._observed_task is task:
            self._observed_task = None
        if task.cancelled():
            self._halt("Outside command acceptance was interrupted; review control")
        elif (error := task.exception()) is not None:
            _LOGGER.error("Outside command acceptance failed", exc_info=error)
            self._halt("Outside command acceptance failed; review control")
        else:
            self._start_observed()

    async def _accept_observed(self) -> None:
        while self._enabled and not self._external_call_review and self._observed:
            key = next(iter(self._observed))
            pending = self._observed.pop(key)
            kind, entity_id = key
            eligible = self._auto_modes if kind == "mode" else self._auto_targets
            current = self._pending_modes if kind == "mode" else self._pending_targets
            if eligible.get(entity_id) != pending or current.get(entity_id) != pending:
                continue
            try:
                if kind == "mode":
                    await self.async_resume_after_mode_review(expected={entity_id: pending})
                    action = (
                        Action(entity_id, "turn_on") if pending["mode"] == "on"
                        else Action(entity_id, "set_hvac_mode", pending["mode"])
                    )
                else:
                    await self.async_resume_after_target_review(expected={entity_id: pending})
                    action = Action(pending.get("source", entity_id), "set_temperature" if "source" in pending else "set_value", pending["value"])
            except ValueError as err:
                latest = self._pending_modes if kind == "mode" else self._pending_targets
                if self._enabled and latest.get(entity_id) == pending:
                    if self._external_call_review:
                        self._observed.setdefault(key, pending)
                        break
                    if isinstance(err, _ControlChangedDuringReview) and key not in self._observed_retried:
                        self._observed_retried.add(key)
                        self._observed.setdefault(key, pending)
                        continue
                    self._observed_errors[key] = f"{entity_id}: automatic acceptance is waiting: {err}"
                    _LOGGER.warning("%s", self._observed_errors[key])
                    self.request_evaluation(invalidate=False)
                continue
            if eligible.get(entity_id) == pending:
                eligible.pop(entity_id, None)
            self._observed_errors.pop(key, None)
            self._observed_retried.discard(key)
            try:
                self._runtime.action_history.record_external_observed(action, dt_util.utcnow())
            except Exception:
                _LOGGER.exception("Could not record an observed outside change")

    @callback
    def _track_window(
        self, entity_id: str, state: State | None, opened_at: datetime | None = None,
    ) -> None:
        deadline = (
            min(state.last_changed, opened_at or state.last_changed) + timedelta(minutes=5)
            if state is not None and state.state == "on" else None
        )
        previous = self._window_timers.get(entity_id)
        if previous is not None and previous[2] == deadline:
            return
        if previous is not None:
            previous[1]()
            del self._window_timers[entity_id]
        if deadline is None or deadline <= dt_util.utcnow():
            return
        token = object()

        @callback
        def due(_now: datetime) -> None:
            current = self._window_timers.get(entity_id)
            if current is None or current[0] is not token:
                return
            del self._window_timers[entity_id]
            self.request_evaluation()

        unsubscribe = async_track_point_in_utc_time(self._hass, due, deadline)
        self._window_timers[entity_id] = (token, unsubscribe, deadline)

    @callback
    def _track_windows(self, configuration: dict[str, Any], observations: dict[str, Any]) -> None:
        _, opened = observed_windows(observations)
        for entity_id in self._windows:
            recorded = [
                opened[device] for room in configuration["rooms"]
                if room.get("window") == entity_id
                for device in (room.get("radiator"), room.get("ac")) if device in opened
            ]
            self._track_window(
                entity_id, self._hass.states.get(entity_id), min(recorded) if recorded else None,
            )

    @callback
    def _clear_window_timers(self) -> None:
        for _, unsubscribe, _ in self._window_timers.values():
            unsubscribe()
        self._window_timers.clear()

    @callback
    def _track_occupancy(self, state: State | None) -> None:
        deadline = (
            state.last_changed + timedelta(minutes=5)
            if state is not None and state.state == "off" else None
        )
        if self._occupancy_timer is not None and self._occupancy_timer[2] == deadline:
            return
        self._clear_occupancy_timer()
        if deadline is None or deadline <= dt_util.utcnow():
            return
        token = object()

        @callback
        def due(_now: datetime) -> None:
            if self._occupancy_timer is None or self._occupancy_timer[0] is not token:
                return
            self._occupancy_timer = None
            self.request_evaluation()

        self._occupancy_timer = (
            token, async_track_point_in_utc_time(self._hass, due, deadline), deadline,
        )

    @callback
    def _clear_occupancy_timer(self) -> None:
        if self._occupancy_timer is not None:
            self._occupancy_timer[1]()
            self._occupancy_timer = None

    @callback
    def _set_target_dependencies(self, configuration: dict[str, Any]) -> None:
        occupancy = configuration.get("occupancy")
        if occupancy != self._occupancy:
            self._clear_occupancy_timer()
            self._occupancy = occupancy
        dependencies: dict[str, set[str]] = {}
        device_targets: dict[str, str] = {}
        device_schedules: dict[str, tuple[str, str]] = {}
        mode_dependencies: dict[str, set[str]] = {}
        rooms = configuration["rooms"]
        systems = {system["id"]: system for system in configuration["systems"]}
        for room in rooms:
            for device, target in (("radiator", "heat_target"), ("ac", "ac_target")):
                if not room.get(device) or not room.get(target):
                    continue
                device_targets[room[device]] = room[target]
                schedule = configuration.get("heating_schedule" if device == "radiator" else "ac_schedule")
                if schedule:
                    device_schedules[room[device]] = (schedule, device)
                affected = dependencies.setdefault(room[target], set())
                affected.update((room[target], room[device]))
                if device == "ac" and room.get("ac_system"):
                    system = room["ac_system"]
                    affected.update(
                        item[field] for item in rooms if item.get("ac_system") == system
                        for field in ("ac", "radiator", "override", "ac_target") if item.get(field)
                    )
                    helper = systems.get(system, {}).get("mode_helper")
                    if helper:
                        affected.add(helper)
                mode_dependencies[room[device]] = affected.copy()
        self._target_dependencies = dependencies
        self._device_targets = device_targets
        self._device_schedules = device_schedules
        self._mode_dependencies = mode_dependencies
        if self._enabled:
            self._track_reports()

    def _target_blocked(self, entity_id: str) -> bool:
        return any(
            entity_id in self._target_dependencies.get(helper, set())
            for helper in self._pending_targets
        )

    def target_action_held(
        self, action: Action, configuration: dict[str, Any],
        observations: dict[str, Any], states: dict[str, State],
    ) -> bool:
        """Hold dependent actions, except conflict, window and away shutdowns."""
        if (
            action.operation == "set_hvac_mode" and action.value == "off"
            and away_shutdown_active(configuration, states, dt_util.utcnow())
        ):
            return False
        mode_blocked = any(
            action.entity_id in self._mode_dependencies.get(entity_id, set())
            for entity_id in self._pending_modes
        )
        if not mode_blocked and (
            not self._target_blocked(action.entity_id) or action.operation == "multisplit_conflict_off"
        ):
            return False
        if action.operation == "multisplit_conflict_off" or (
            action.operation == "set_hvac_mode" and action.value == "off"
        ):
            _, opened = observed_windows(observations)
            for room in configuration["rooms"]:
                if action.entity_id not in (room.get("radiator"), room.get("ac")):
                    continue
                window = states.get(room.get("window"))
                if window is not None and window.state == "on":
                    since = min(window.last_changed, opened.get(action.entity_id, window.last_changed))
                    if (dt_util.utcnow() - since).total_seconds() >= 300:
                        return False
        return True

    @callback
    def _queue_target_save(self) -> None:
        if self._target_task is not None and self._target_task.done():
            self._target_task = None
        if self._target_task is None:
            self._target_task = self._hass.async_create_task(self._save_pending_targets())
            self._target_task.add_done_callback(self._target_save_finished)

    async def _save_pending_targets(self) -> None:
        while True:
            version = self._target_version
            await self._runtime.handover.async_set_pending_targets(deepcopy(self._pending_targets))
            if version == self._target_version:
                return

    @callback
    def _target_save_finished(self, task: asyncio.Task[None]) -> None:
        if self._target_task is task:
            self._target_task = None
        if task.cancelled():
            self._halt("Outside target tracking was interrupted; review control")
        elif (error := task.exception()) is not None:
            _LOGGER.error("Outside target tracking failed", exc_info=error)
            self._halt("Outside target tracking failed; review control")

    async def _flush_pending_targets(self) -> None:
        while (task := self._target_task) is not None:
            await asyncio.shield(task)
            if self._target_task is task:
                self._target_task = None

    @callback
    def _queue_mode_save(self) -> None:
        if self._mode_task is not None and self._mode_task.done():
            self._mode_task = None
        if self._mode_task is None:
            self._mode_task = self._hass.async_create_task(self._save_mode_state())
            self._mode_task.add_done_callback(self._mode_save_finished)

    async def _save_mode_state(self) -> None:
        while True:
            version = self._mode_version
            await self._runtime.handover.async_set_mode_state(
                deepcopy(self._pending_modes), deepcopy(self._manual_modes),
            )
            if version == self._mode_version:
                return

    @callback
    def _mode_save_finished(self, task: asyncio.Task[None]) -> None:
        if self._mode_task is task:
            self._mode_task = None
        if task.cancelled():
            self._halt("Outside mode tracking was interrupted; review control")
        elif (error := task.exception()) is not None:
            _LOGGER.error("Outside mode tracking failed", exc_info=error)
            self._halt("Outside mode tracking failed; review control")

    async def _flush_pending_modes(self) -> None:
        while (task := self._mode_task) is not None:
            await asyncio.shield(task)
            if self._mode_task is task:
                self._mode_task = None

    @callback
    def _capture_climate_request(self, event: Event, data: dict[str, Any], targets: list[str] | tuple[str, ...]) -> bool:
        """Track supported explicit climate requests without guessing target identity."""
        if not self._enabled or not targets or len(set(targets)) != len(targets):
            return False
        service = event.data.get(ATTR_SERVICE)
        mode = None
        value = None
        if service == "set_hvac_mode" and set(data) == {"entity_id", "hvac_mode"}:
            mode = data["hvac_mode"]
        elif service in ("turn_on", "turn_off") and set(data) == {"entity_id"}:
            mode = "on" if service == "turn_on" else "off"
        elif service == "set_temperature" and set(data) in (
            {"entity_id", "temperature"}, {"entity_id", "temperature", "hvac_mode"},
        ):
            try:
                value = float(data["temperature"]) if type(data["temperature"]) in (int, float, str) else float("nan")
            except (ValueError, OverflowError):
                return False
            if not isfinite(value):
                return False
            if "hvac_mode" in data:
                mode = data["hvac_mode"]
                if not isinstance(mode, str):
                    return False
        else:
            return False
        if mode is not None:
            if not isinstance(mode, str) or any(source not in self._device_schedules for source in targets):
                return False
            for source in targets:
                schedule, device = self._device_schedules[source]
                allowed = ("off", "heat") if device == "radiator" else ("off", "heat", "cool")
                if service == "turn_on":
                    allowed += ("on",)
                state = self._hass.states.get(schedule)
                if mode not in allowed or state is None or state.state not in ("on", "off"):
                    return False
        elif value is None:
            return False
        if value is not None:
            if any(source not in self._device_targets for source in targets):
                return False
            helpers = [self._device_targets[source] for source in targets]
            if len(set(helpers)) != len(helpers):
                return False
        for source in targets:
            if mode is not None:
                schedule, _device = self._device_schedules[source]
                self._pending_modes[source] = {
                    "mode": mode, "schedule": schedule, "at": event.time_fired.isoformat(),
                }
                self._auto_modes[source] = deepcopy(self._pending_modes[source])
                self._observed_errors.pop(("mode", source), None)
            if value is not None:
                helper = self._device_targets[source]
                self._pending_targets[helper] = {
                    "value": value, "at": event.time_fired.isoformat(), "source": source,
                }
                self._auto_targets[helper] = deepcopy(self._pending_targets[helper])
                self._observed_errors.pop(("target", helper), None)
        if mode is not None:
            self._mode_version += 1
            self._queue_mode_save()
        if value is not None:
            self._target_version += 1
            self._queue_target_save()
        self.request_evaluation()
        try:
            for source in targets:
                if mode is not None:
                    self._runtime.action_history.record_external_mode(source, mode, event.time_fired)
                if value is not None:
                    self._runtime.action_history.record_external_target(source, value, event.time_fired)
        except Exception:
            _LOGGER.exception("Could not record an outside climate request")
        return True

    @callback
    def _service_called(self, event: Event) -> None:
        domain = event.data.get(ATTR_DOMAIN)
        if domain == "automation" and self._automation_command_relevant(event):
            self._record_external_command(event)
            self.request_evaluation()
            self._queue_auto_recovery()
            return
        if (
            self._executor.owns_context(event.context)
            or domain not in (
                "climate", "homeassistant", "timer", "schedule",
                "input_boolean", "input_number", "input_select", "number",
            )
            or (domain == "schedule" and event.data.get(ATTR_SERVICE) == "get_schedule")
        ):
            return
        data = event.data.get(ATTR_SERVICE_DATA)
        if isinstance(data, dict):
            target = data.get("entity_id")
            targets = [target] if isinstance(target, str) else target
            complex_target = any(key in data for key in ("device_id", "area_id", "floor_id", "label_id"))
            if not complex_target and isinstance(targets, (list, tuple)) and all(isinstance(item, str) for item in targets):
                if self._explicitly_unrelated(targets):
                    return
                if (
                    domain == "input_boolean" and event.data.get(ATTR_SERVICE) in ("turn_on", "turn_off", "toggle")
                    and set(data) == {"entity_id"} and targets and set(targets) == {self._occupancy}
                ):
                    return
                if domain == "climate" and self._capture_climate_request(event, data, targets):
                    return
                if (
                    self._enabled and domain in ("input_number", "number")
                    and event.data.get(ATTR_SERVICE) == "set_value" and targets
                    and all(item.startswith(f"{domain}.") and item in self._target_dependencies for item in targets)
                ):
                    try:
                        value = float(data["value"]) if type(data.get("value")) in (int, float, str) else float("nan")
                    except (KeyError, ValueError, OverflowError):
                        value = float("nan")
                    if isfinite(value):
                        for item in targets:
                            self._pending_targets[item] = {"value": value, "at": event.time_fired.isoformat()}
                            self._auto_targets[item] = deepcopy(self._pending_targets[item])
                            self._observed_errors.pop(("target", item), None)
                        self._target_version += 1
                        self._queue_target_save()
                        self.request_evaluation()
                        try:
                            for item in targets:
                                self._runtime.action_history.record_external_target(item, value, event.time_fired)
                        except Exception:
                            _LOGGER.exception("Could not record an outside target change")
                        return
        # A state event can precede completion of the service that caused it.
        self._record_external_command(event)
        self.request_evaluation()
        self._queue_auto_recovery()

    def _explicitly_unrelated(self, targets: list[str] | tuple[str, ...]) -> bool:
        """Ignore explicit targets only when they cannot match configured entities."""
        if not self._relevant or not targets or not all(valid_entity_id(item) for item in targets):
            return False
        try:
            expanded = expand_entity_ids(self._hass, targets, include_groups=True)
        except RecursionError:
            _LOGGER.warning("Could not resolve cyclic group targets; outside command requires review")
            return False
        for entity_id in expanded:
            if entity_id.startswith("group."):
                state = self._hass.states.get(entity_id)
                if state is None or not isinstance(state.attributes.get("entity_id"), (list, tuple)):
                    return False
        return not bool(set(expanded) & self._relevant)

    @callback
    def _record_external_command(self, event: Event) -> None:
        """Pause first, then retain only service and target metadata."""
        if not self._external_call_review:
            self._external_commands.clear()
        self._external_call_review = True
        domain, service = event.data.get(ATTR_DOMAIN), event.data.get(ATTR_SERVICE)
        name = f"{domain}.{service}" if isinstance(domain, str) and isinstance(service, str) else "Unknown service"
        data = event.data.get(ATTR_SERVICE_DATA)
        targets = []
        if isinstance(data, dict):
            for key in ("entity_id", "device_id", "area_id", "floor_id", "label_id"):
                value = data.get(key)
                values = [value] if isinstance(value, str) else value
                if isinstance(values, (list, tuple)):
                    targets.extend(f"{key}: {item[:200]}" for item in values if isinstance(item, str))
        target = "; ".join(targets)[:1000] or "Target not supplied"
        at = event.time_fired.isoformat()
        event_key = (event.context.id, at, name, target)
        if event_key == self._last_external_event:
            return
        self._last_external_event = event_key
        command = {"at": at, "service": name, "targets": target}
        self._external_commands = (self._external_commands + [command])[-20:]
        try:
            self._runtime.action_history.record_external(name, target, event.time_fired)
        except Exception:
            _LOGGER.exception("Could not record an outside command requiring review")

    def _automation_command_relevant(self, event: Event) -> bool:
        if (
            not self._legacy or self._executor.owns_context(event.context)
            or event.data.get(ATTR_SERVICE) not in ("turn_on", "toggle", "trigger", "reload")
        ):
            return False
        data = event.data.get(ATTR_SERVICE_DATA)
        if not isinstance(data, dict) or any(
            key in data for key in ("device_id", "area_id", "floor_id", "label_id")
        ):
            return True
        target = data.get("entity_id")
        targets = [target] if isinstance(target, str) else target
        return (
            not isinstance(targets, (list, tuple)) or not targets
            or not all(isinstance(item, str) for item in targets)
            or bool(set(targets) & set(self._legacy))
        )

    @callback
    def _handover_service_called(self, event: Event) -> None:
        """Conservatively watch commands while the controller is starting."""
        data = event.data.get(ATTR_SERVICE_DATA)
        if isinstance(data, dict) and not any(
            key in data for key in ("device_id", "area_id", "floor_id", "label_id")
        ):
            target = data.get("entity_id")
            targets = [target] if isinstance(target, str) else target
            if isinstance(targets, (list, tuple)) and all(isinstance(item, str) for item in targets):
                if self._explicitly_unrelated(targets):
                    return
        if (
            event.data.get(ATTR_DOMAIN) == "automation" and self._automation_command_relevant(event)
        ) or (
            not self._executor.owns_context(event.context) and event.data.get(ATTR_DOMAIN) in (
                "climate", "homeassistant", "timer", "schedule",
                "input_boolean", "input_number", "input_select", "number",
            )
            and not (
                event.data.get(ATTR_DOMAIN) == "schedule"
                and event.data.get(ATTR_SERVICE) == "get_schedule"
            )
        ):
            self._record_external_command(event)

    @callback
    def _interval(self, _now: datetime) -> None:
        self.request_evaluation()

    @callback
    def request_evaluation(self, *, invalidate: bool = True) -> None:
        """Queue a fresh evaluation and invalidate stale actions when needed."""
        if not self._enabled:
            return
        if invalidate:
            self._generation += 1
        self._dirty = True
        if self._task is None:
            self._task = self._hass.async_create_task(self._run())
            self._task.add_done_callback(self._finished)

    @callback
    def _finished(self, task: asyncio.Task[None]) -> None:
        if self._task is not task:
            return
        self._task = None
        if task.cancelled():
            self._halt("Climate controller task was cancelled")
        elif (error := task.exception()) is not None:
            self._halt(f"Climate controller failed: {error}")
            _LOGGER.error("Climate controller failed", exc_info=error)
        elif self._dirty and self._enabled:
            self._task = self._hass.async_create_task(self._run())
            self._task.add_done_callback(self._finished)

    @callback
    def _halt(self, reason: str) -> None:
        self._executor.disable()
        self._enabled = False
        self._dirty = False
        self._auto_targets.clear()
        self._auto_modes.clear()
        self._observed.clear()
        self._observed_retried.clear()
        self._observed_errors.clear()
        self._generation += 1
        if self._owns_handover:
            self._recovery_required = True
        self.last_error = reason
        _LOGGER.error("%s", reason)
        for unsubscribe in self._unsubscribers:
            unsubscribe()
        self._unsubscribers.clear()
        if self._unsubscribe_reported is not None:
            self._unsubscribe_reported()
            self._unsubscribe_reported = None
        self._clear_window_timers()
        self._clear_occupancy_timer()
        if self._retry:
            self._retry.cancel()
            self._retry = None

    async def async_deactivate(
        self, *, preserve_handover: bool = False, mark_restoration: bool = False
    ) -> None:
        """Stop future actions and wait for an in-flight call to finish."""
        self._stop_auto_recovery()
        self._executor.disable()
        self._enabled = False
        self._generation += 1
        self._dirty = False
        if (task := self._observed_task) is not None:
            await asyncio.shield(task)
        self._auto_targets.clear()
        self._auto_modes.clear()
        self._observed.clear()
        self._observed_retried.clear()
        self._observed_errors.clear()
        async with self._lifecycle:
            await self._flush_pending_targets()
            await self._flush_pending_modes()
            if not preserve_handover and (self._owns_handover or self._recovery_required):
                record = await self._runtime.handover.async_load()
                if record.get("restoration_pending"):
                    self._recovery_required = True
                    raise ValueError("Automation restoration requires review and retry")
            if mark_restoration and (self._owns_handover or self._recovery_required):
                self._recovery_required = True
                record = await self._runtime.handover.async_load()
                if record["active"]:
                    await self._runtime.handover.async_mark_restoration()
            for unsubscribe in self._unsubscribers:
                unsubscribe()
            self._unsubscribers.clear()
            if self._unsubscribe_reported is not None:
                self._unsubscribe_reported()
                self._unsubscribe_reported = None
            self._clear_window_timers()
            self._clear_occupancy_timer()
            if self._retry:
                self._retry.cancel()
                self._retry = None
            if (task := self._task) is not None:
                try:
                    await asyncio.shield(task)
                finally:
                    if task.done():
                        self._finished(task)
            if self._owns_handover and (
                preserve_handover or self._hass.state not in (CoreState.starting, CoreState.running)
            ):
                self._recovery_required = True
                self._owns_handover = False
            elif self._owns_handover:
                try:
                    await self._runtime.handover.async_load()
                    await self._runtime.handover.async_disarm()
                except asyncio.CancelledError:
                    self._recovery_required = True
                    raise
                except Exception:
                    self._recovery_required = True
                    raise
                self._owns_handover = False
                self._recovery_required = False
                self._recovery_holds.clear()

    async def async_stop_and_restore(self, context: Context | None = None) -> list[str]:
        """Stop the controller, then restore recorded automation states."""
        await self.async_deactivate(preserve_handover=True, mark_restoration=True)
        async with self._lifecycle:
            record = await self._runtime.handover.async_load()
            if not record["active"]:
                self._recovery_required = False
                return []
            if not record.get("restoration_pending"):
                raise ValueError("Automation restoration was not recorded; review the handover")
            original = record.get("original_automation_states")
            if original is None:
                manual = record["legacy"]
            else:
                manual = []
                for entity_id in original:
                    state = self._hass.states.get(entity_id)
                    if state is None or state.state not in ("on", "off"):
                        raise ValueError("A recorded automation is missing or unavailable; restore it and retry")
                for target, service in (("off", "turn_off"), ("on", "turn_on")):
                    if target == "on" and any(
                        (state := self._hass.states.get(entity_id)) is None or state.state != "off"
                        for entity_id, value in original.items() if value == "off"
                    ):
                        raise ValueError("Automation restoration was not confirmed; review and retry")
                    entities = []
                    for entity_id, value in original.items():
                        if value != target:
                            continue
                        state = self._hass.states.get(entity_id)
                        if state is None or state.state not in ("on", "off"):
                            raise ValueError("A recorded automation is missing or unavailable; restore it and retry")
                        if state.state != target:
                            entities.append(entity_id)
                    if entities:
                        data: dict[str, Any] = {"entity_id": entities}
                        if target == "off":
                            data["stop_actions"] = True
                        await self._hass.services.async_call(
                            "automation", service, data, blocking=True, context=context
                        )
                    if any(
                        (state := self._hass.states.get(entity_id)) is None or state.state != target
                        for entity_id, value in original.items() if value == target
                    ):
                        raise ValueError("Automation restoration was not confirmed; review and retry")
                if any(
                    (state := self._hass.states.get(entity_id)) is None or state.state != value
                    for entity_id, value in original.items()
                ):
                    raise ValueError("Automation restoration was not confirmed; review and retry")
            await self._runtime.handover.async_disarm()
            self._owns_handover = False
            self._recovery_required = False
            self._external_call_review = False
            self._external_commands.clear()
            self._recovery_holds.clear()
            return manual

    async def async_abandon_handover_after_review(self) -> None:
        """Record a rollback after the operator has reviewed the stopped equipment.

        It does not enable the original automations or operate any equipment.
        """
        async with self._lifecycle:
            if self._enabled or self._task is not None or self._owns_handover:
                raise ValueError("Stop climate control before reviewing the handover")
            if not self._recovery_required:
                raise ValueError("There is no handover requiring review")
            self._stop_auto_recovery()
            record = await self._runtime.handover.async_load()
            if record["active"]:
                if record.get("restoration_pending"):
                    raise ValueError("Automation restoration requires review and retry")
                await self._runtime.handover.async_disarm()
            self._external_call_review = False
            self._external_commands.clear()
            self._recovery_holds.clear()
            self._recovery_required = False

    async def async_resume_handover_after_review(self) -> None:
        """Resume a recorded handover after an operator reviews the equipment."""
        await self._resume_handover(automatic=False)

    async def _resume_handover(self, *, automatic: bool) -> None:
        async with self._lifecycle:
            if automatic and not self._auto_recovery_allowed:
                raise ValueError("Automatic recovery was stopped")
            if self._enabled or self._task is not None or self._owns_handover:
                raise ValueError("Stop climate control before reviewing the handover")
            if not self._recovery_required:
                raise ValueError("There is no handover requiring review")
            generation = self._generation
            if automatic and self._external_call_review:
                raise ValueError("An external control command requires review")
            previous_external_review = self._external_call_review
            if not automatic:
                self._external_call_review = False
            unsubscribe = self._hass.bus.async_listen(EVENT_CALL_SERVICE, self._handover_service_called)
            try:
                record = await self._runtime.handover.async_load()
                if not record["active"]:
                    raise ValueError("No active handover was recorded; review rollback instead")
                if record.get("pending_recovery"):
                    raise ValueError(
                        f"{record['pending_recovery']}: interrupted radiator recovery requires review"
                    )
                if record.get("migration_pending"):
                    raise ValueError("Interrupted automation migration requires rollback and review")
                if record.get("restoration_pending"):
                    raise ValueError("Interrupted automation restoration requires review and retry")
                if record.get("configuration_pending"):
                    raise ValueError("Interrupted configuration change requires rollback and review")
                if generation != self._generation:
                    raise RuntimeError("Climate control recovery was cancelled")
                await self._activate(tuple(record["legacy"]), record["revision"], recovering=True)
            except asyncio.CancelledError:
                self._external_call_review |= previous_external_review
                raise
            except Exception:
                self._external_call_review |= previous_external_review
                if self._enabled:
                    self._halt("Climate control recovery failed")
                raise
            finally:
                unsubscribe()
            self._owns_handover = True
            self._recovery_required = False

    async def async_resume_after_external_review(self) -> None:
        """Resume after an operator confirms external commands have finished."""
        async with self._lifecycle:
            if not self._enabled or not self._external_call_review:
                raise ValueError("There is no active external-command pause to review")
            generation = self._generation
            if self._runtime.transition_monitor:
                await self._runtime.transition_monitor.async_flush()
                if self._runtime.transition_monitor.issues:
                    raise ValueError("Resolve transition tracking issues before resuming control")
            if (
                not self._enabled or generation != self._generation
                or not self._legacy_disabled()
            ):
                raise ValueError("Control changed during review; check the equipment and try again")
            self._external_call_review = False
            self._external_commands.clear()
            self.request_evaluation()
            self._start_observed()

    async def async_resume_after_target_review(
        self, *, expected: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Release selected target holds after review or a matching report."""
        async with self._lifecycle:
            if not self._enabled or not self._pending_targets or self._external_call_review:
                raise ValueError("There are no target changes ready for review")
            self.request_evaluation()
            async with self._executor.async_exclusive():
                await self._flush_pending_targets()
                generation = self._generation
                version = self._target_version
                selected = deepcopy(self._pending_targets if expected is None else expected)
                if not selected or any(self._pending_targets.get(entity_id) != pending for entity_id, pending in selected.items()):
                    raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
                for entity_id, pending in selected.items():
                    if source := pending.get("source"):
                        if self._device_targets.get(source) != entity_id:
                            raise ValueError(f"{source}: target configuration changed; review control")
                        state = self._hass.states.get(source)
                        try:
                            actual = (
                                float(state.attributes.get("temperature"))
                                if state is not None and state.state not in ("unknown", "unavailable")
                                else float("nan")
                            )
                        except (TypeError, ValueError):
                            actual = float("nan")
                        if not isfinite(actual) or abs(actual - pending["value"]) > 0.000001:
                            raise ValueError(f"{source}: requested target is not confirmed")
                        continue
                    state = self._hass.states.get(entity_id)
                    try:
                        actual = float(state.state) if state is not None else float("nan")
                    except ValueError:
                        actual = float("nan")
                    if not isfinite(actual) or abs(actual - pending["value"]) > 0.000001:
                        raise ValueError(f"{entity_id}: requested target is not confirmed")
                for entity_id, pending in selected.items():
                    if "source" not in pending:
                        continue
                    if (
                        not self._enabled or not self._legacy_disabled()
                        or generation != self._generation or version != self._target_version
                        or self._external_call_review
                    ):
                        raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
                    try:
                        await self._executor.async_call_exclusive(Action(entity_id, "set_value", pending["value"]))
                    except Exception as err:
                        _LOGGER.exception("Could not synchronize an outside climate target")
                        raise ValueError(f"{entity_id}: target helper could not be updated") from err
                    state = self._hass.states.get(entity_id)
                    try:
                        actual = float(state.state) if state is not None else float("nan")
                    except ValueError:
                        actual = float("nan")
                    if not isfinite(actual) or abs(actual - pending["value"]) > 0.000001:
                        raise ValueError(f"{entity_id}: synchronized target is not confirmed")
                try:
                    remaining = {
                        entity_id: pending for entity_id, pending in self._pending_targets.items()
                        if entity_id not in selected
                    }
                    await self._runtime.handover.async_set_pending_targets(remaining)
                except asyncio.CancelledError:
                    self._halt("Target review was interrupted; review control")
                    raise
                except Exception:
                    self._halt("Target review could not be saved; review control")
                    raise
                if (
                    not self._enabled or not self._legacy_disabled()
                    or generation != self._generation or version != self._target_version
                    or self._external_call_review
                ):
                    self._queue_target_save()
                    await self._flush_pending_targets()
                    raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
                self._pending_targets = remaining
                self._target_version += 1
                for entity_id, pending in selected.items():
                    if self._auto_targets.get(entity_id) == pending:
                        self._auto_targets.pop(entity_id, None)
                    self._observed.pop(("target", entity_id), None)
                    self._observed_errors.pop(("target", entity_id), None)
                self.request_evaluation()

    async def async_resume_after_mode_review(
        self, *, expected: dict[str, dict[str, str]] | None = None,
    ) -> None:
        """Accept selected mode requests and retain them until a schedule boundary."""
        async with self._lifecycle:
            if not self._enabled or not self._pending_modes or self._external_call_review:
                raise ValueError("There are no mode changes ready for review")
            self.request_evaluation()
            async with self._executor.async_exclusive():
                await self._flush_pending_modes()
                if self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                    if self._runtime.transition_monitor.issues:
                        raise ValueError("Resolve transition tracking issues before resuming control")
                generation = self._generation
                version = self._mode_version
                manual = deepcopy(self._manual_modes)
                selected = deepcopy(self._pending_modes if expected is None else expected)
                if not selected or any(self._pending_modes.get(entity_id) != pending for entity_id, pending in selected.items()):
                    raise _ControlChangedDuringReview("Control changed during mode review; check equipment again")
                for entity_id, pending in selected.items():
                    configured = self._device_schedules.get(entity_id)
                    if configured is None or configured[0] != pending["schedule"]:
                        raise ValueError(f"{entity_id}: schedule configuration changed; review control")
                    state = self._hass.states.get(entity_id)
                    schedule = self._hass.states.get(pending["schedule"])
                    if state is None or state.state not in ("off", "heat", "cool"):
                        raise ValueError(f"{entity_id}: requested mode is not confirmed")
                    if configured[1] == "radiator" and state.state == "cool":
                        raise ValueError(f"{entity_id}: requested mode is not supported")
                    if pending["mode"] == "on":
                        matches = state.state in ("heat", "cool")
                    else:
                        matches = state.state == pending["mode"]
                    if not matches:
                        raise ValueError(f"{entity_id}: requested mode is not confirmed")
                    if schedule is None or schedule.state not in ("on", "off"):
                        raise ValueError(f"{pending['schedule']}: schedule state is unavailable")
                    if schedule.last_changed < datetime.fromisoformat(pending["at"]):
                        manual[entity_id] = {**pending, "mode": state.state, "boot": self._boot_id}
                    else:
                        manual.pop(entity_id, None)
                try:
                    remaining = {
                        entity_id: pending for entity_id, pending in self._pending_modes.items()
                        if entity_id not in selected
                    }
                    await self._runtime.handover.async_set_mode_state(remaining, manual)
                except asyncio.CancelledError:
                    self._halt("Mode review was interrupted; review control")
                    raise
                except Exception:
                    self._halt("Mode review could not be saved; review control")
                    raise
                if (
                    not self._enabled or not self._legacy_disabled()
                    or generation != self._generation or version != self._mode_version
                    or self._external_call_review
                ):
                    self._queue_mode_save()
                    await self._flush_pending_modes()
                    raise _ControlChangedDuringReview("Control changed during mode review; check equipment again")
                self._manual_modes = manual
                self._pending_modes = remaining
                self._mode_version += 1
                for entity_id, pending in selected.items():
                    if self._auto_modes.get(entity_id) == pending:
                        self._auto_modes.pop(entity_id, None)
                    self._observed.pop(("mode", entity_id), None)
                    self._observed_errors.pop(("mode", entity_id), None)
                self.request_evaluation()

    async def async_review_before_activation(self) -> None:
        """Acknowledge an interrupted command after an operator checks equipment."""
        async with self._lifecycle:
            if self._enabled or self._recovery_required or not self._external_call_review:
                raise ValueError("There is no inactive command requiring review")
            self._external_call_review = False
            unsubscribe = self._hass.bus.async_listen(EVENT_CALL_SERVICE, self._handover_service_called)
            try:
                if self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                    if self._runtime.transition_monitor.issues:
                        raise ValueError("Resolve transition tracking issues before continuing")
                if self._external_call_review:
                    raise ValueError("A new command occurred during review; check equipment again")
                self.last_error = None
                self._external_commands.clear()
            except asyncio.CancelledError:
                self._external_call_review = True
                raise
            except Exception:
                self._external_call_review = True
                raise
            finally:
                unsubscribe()

    async def async_change_live_pauses(self, change: Callable[[], Awaitable[_T]]) -> _T:
        """Serialize a pause update against equipment and manual actions."""
        async with self._lifecycle:
            if not self._enabled or not self._legacy_disabled():
                raise ValueError("Climate control is not active")
            self.request_evaluation()
            async with self._executor.async_exclusive():
                async with self._runtime.lock:
                    if not self._enabled or not self._legacy_disabled():
                        raise ValueError("Climate control changed before updating the pause")
                    try:
                        return await change()
                    finally:
                        self.request_evaluation()

    async def async_save_configuration(self, configuration: Any, revision: int) -> dict[str, Any]:
        """Safely apply a revision-checked configuration, including while active."""
        configuration = validate_configuration(configuration)
        async with self._lifecycle:
            if self._recovery_required:
                raise ValueError("Review the previous handover before changing configuration")
            if not self._enabled:
                async with self._runtime.lock:
                    await self._runtime.configuration.async_load()
                    result = await self._runtime.configuration.async_save(configuration, revision)
                    if self._runtime.transition_monitor:
                        self._runtime.transition_monitor.update_configuration(result)
                    return result
            if self._pending_targets:
                raise ValueError("Review outside target changes before changing configuration")
            if self._pending_modes:
                raise ValueError("Review outside mode changes before changing configuration")
            bindings = {
                room[device]: configuration.get(schedule)
                for room in configuration["rooms"]
                for device, schedule in (("radiator", "heating_schedule"), ("ac", "ac_schedule"))
                if room.get(device)
            }
            if any(bindings.get(device) != manual["schedule"] for device, manual in self._manual_modes.items()):
                raise ValueError("Stop control before removing a device or schedule with a manual mode")
            _validate_configuration(configuration)
            previous_relevant = self._relevant
            self._relevant = previous_relevant | configured_entities(configuration)
            try:
                return await self._async_save_live_configuration(configuration, revision)
            except asyncio.CancelledError:
                if self._enabled:
                    self._relevant = previous_relevant
                raise
            except Exception:
                if self._enabled:
                    self._relevant = previous_relevant
                raise

    async def _async_save_live_configuration(self, configuration: dict[str, Any], revision: int) -> dict[str, Any]:
        """Commit a live edit while the lifecycle lock is held."""
        self.request_evaluation()
        generation = self._generation
        async with self._executor.async_exclusive():
            if self._runtime.transition_monitor:
                await self._runtime.transition_monitor.async_flush()
                if self._runtime.transition_monitor.issues:
                    raise ValueError("Resolve transition tracking issues before changing configuration")
            async with self._runtime.lock:
                snapshot = await self._runtime.configuration.async_load()
                if snapshot["revision"] != revision:
                    raise ConfigurationConflict("Climate configuration changed; reload before saving")
                if not self._enabled or not self._legacy_disabled() or generation != self._generation:
                    raise ValueError("Control changed during configuration; review and try again")
                exclusions = await self._runtime.exclusions.async_load()
                observations = await self._runtime.control_state.async_snapshot()
                states = {state.entity_id: state for state in self._hass.states.async_all()}
                plan = self._plan(configuration, exclusions, observations, states, self._manual_modes)
                if plan.issues:
                    raise ValueError("Resolve configuration issues before saving: " + "; ".join(plan.issues))
                if not self._enabled or generation != self._generation or self._external_call_review:
                    raise ValueError("Control changed during configuration; review and try again")
                try:
                    await self._runtime.handover.async_mark_configuration(revision)
                    result = await self._runtime.configuration.async_save(configuration, revision)
                    if self._runtime.transition_monitor:
                        self._runtime.transition_monitor.update_configuration(result)
                    self._relevant = configured_entities(configuration) | set(self._legacy)
                    self._set_target_dependencies(configuration)
                    self._windows = {room["window"] for room in configuration["rooms"] if room.get("window")}
                    self._clear_window_timers()
                    self._track_windows(configuration, observations)
                    self._track_occupancy(states.get(self._occupancy) if self._occupancy else None)
                    self._sent.clear()
                except asyncio.CancelledError:
                    self._halt("Configuration update was interrupted; review the handover")
                    raise
                except Exception:
                    self._halt("Configuration update was interrupted; review the handover")
                    raise
            try:
                if self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                    if self._runtime.transition_monitor.issues:
                        raise ValueError("Transition tracking requires review")
                if not self._enabled or generation != self._generation or self._external_call_review:
                    raise ValueError("Control changed during configuration; review the equipment")
                await _finish_recorded_change(
                    lambda: self._runtime.handover.async_finish_configuration(result["revision"]),
                    lambda: self._runtime.handover.async_mark_configuration(result["revision"]),
                )
                if not self._enabled or generation != self._generation or self._external_call_review:
                    await self._runtime.handover.async_mark_configuration(result["revision"])
                    raise ValueError("Control changed during configuration; review the equipment")
            except asyncio.CancelledError:
                self._halt("Configuration update was interrupted; review the handover")
                raise
            except Exception:
                self._halt("Configuration update was interrupted; review the handover")
                raise
            self.request_evaluation()
            return result

    async def async_manual_action(self, action: Action, context: Context) -> None:
        """Serialize a card target or boost command with controller actions."""
        if context.user_id is None:
            raise ValueError("A user context is required for manual control")
        domain, service, data = service_for_action(action)
        if action.operation not in ("set_value", "start", "cancel"):
            raise ValueError("Unsupported manual action")
        async with self._lifecycle:
            if not self._enabled:
                try:
                    await self._hass.services.async_call(
                        domain, service, data, blocking=True, context=context
                    )
                except asyncio.CancelledError:
                    self._external_call_review = True
                    self.last_error = "A manual command was interrupted; review before enabling control"
                    raise
                except Exception:
                    self._external_call_review = True
                    self.last_error = "A manual command failed; review before enabling control"
                    raise
                return
            if not self._legacy_disabled():
                raise ValueError("Climate control changed before the manual action")
            if self._target_blocked(action.entity_id):
                raise ValueError("Review the pending outside target change first")
            async with self._runtime.lock:
                snapshot = await self._runtime.configuration.async_load()
                rooms = snapshot["configuration"]["rooms"]
                if action.operation == "set_value":
                    permitted = {
                        room[field] for room in rooms for field in ("heat_target", "ac_target")
                        if room.get(field)
                    }
                elif action.operation in ("start", "cancel"):
                    permitted = {
                        room[field] for room in rooms for field in ("heat_boost", "ac_boost")
                        if room.get(field)
                    }
                else:
                    raise ValueError("Unsupported manual action")
                if action.entity_id not in permitted:
                    raise ValueError("Manual action targets an unconfigured helper")
            if not self._enabled or not self._legacy_disabled():
                raise ValueError("Climate control changed before the manual action")
            self.request_evaluation()
            generation = self._generation

            def authorized(_action: Action) -> bool:
                return (
                    self._enabled and generation == self._generation
                    and self._legacy_disabled()
                )

            try:
                result = await self._executor.async_execute(action, authorized, context=context)
            except asyncio.CancelledError:
                self._external_call_review = True
                self.request_evaluation()
                raise
            except Exception:
                self._external_call_review = True
                self.request_evaluation()
                _LOGGER.exception("Manual climate action failed for %s", action.entity_id)
                raise
            if result is not ExecutionResult.COMPLETED:
                raise ValueError("Climate control changed before the manual action")
            self.request_evaluation()

    @staticmethod
    def _plan(
        configuration: dict[str, Any], exclusions: dict[str, Any],
        observations: dict[str, Any], states: dict[str, State],
        manual_modes: dict[str, dict[str, str]] | None = None,
    ) -> Plan:
        holds, opened = observed_windows(observations)
        return build_plan(
            configuration, states, now=dt_util.utcnow(), excluded=frozenset(exclusions),
            boost_ended=observed_boost_ends(configuration, observations, exclusions, states),
            manual_overrides=frozenset(observations["manual_ac"]),
            window_resume_holds=holds, window_opened=opened,
            ac_owners=observations["ac_owners"],
            manual_modes=manual_modes,
        )

    async def _run(self) -> None:
        while self._dirty and self._enabled:
            self._dirty = False
            await self._evaluate()

    async def _evaluate(self) -> None:
        generation = self._generation
        await self._flush_pending_targets()
        await self._flush_pending_modes()
        if self._runtime.transition_monitor:
            await self._runtime.transition_monitor.async_flush()
            if self._runtime.transition_monitor.issues:
                self._halt("Transition tracking requires review; control stopped")
                return
        async with self._runtime.lock:
            if generation != self._generation or not self._enabled:
                return
            snapshot = await self._runtime.configuration.async_load()
            configuration = snapshot["configuration"]
            _validate_configuration(configuration)
            exclusions = await self._runtime.exclusions.async_load()
            observations = await self._runtime.control_state.async_snapshot()
            states = {state.entity_id: state for state in self._hass.states.async_all()}
            for entity_id in observed_boost_ends(configuration, observations, exclusions, states):
                state = states.get(entity_id)
                if state is not None and state.state == "off":
                    pending = observations["boosts"][entity_id]["pending"]
                    await self._runtime.control_state.async_acknowledge_boost(entity_id, pending["id"])
            observations = await self._runtime.control_state.async_snapshot()
            if generation != self._generation or not self._enabled:
                return
            self._track_windows(configuration, observations)
        if not self._enabled or not self._legacy_disabled():
            if self._enabled:
                self._halt("An original automation is enabled or unavailable; control stopped")
            return
        if self._external_call_review:
            self.issues = [
                "An external control command requires review; equipment control is paused"
            ] + [
                f"{entity_id}: recovery was interrupted; review before resuming"
                for entity_id in sorted(self._recovery_holds)
            ]
            return
        occupancy_state = states.get(self._occupancy) if self._occupancy else None
        if occupancy_state is not None and occupancy_state.state in ("on", "off"):
            away = away_shutdown_active(configuration, states, dt_util.utcnow())
            if away != self._away_active:
                self._runtime.action_history.record_away_decision(occupancy_state.entity_id, away, dt_util.utcnow())
                self._away_active = away
        plan = self._plan(configuration, exclusions, observations, states, self._manual_modes)
        planned = set(plan.actions)
        self._sent = {action: at for action, at in self._sent.items() if action in planned}
        self.issues = list(plan.issues) + [
            f"{entity_id}: outside target change awaiting a matching report or review; affected equipment is held"
            for entity_id in sorted(self._pending_targets)
        ] + [
            f"{entity_id}: outside mode change awaiting a matching report or review; affected equipment is held"
            for entity_id in sorted(self._pending_modes)
        ] + list(self._observed_errors.values()) + [
            f"{entity_id}: recovery was interrupted; review before resuming"
            for entity_id in sorted(self._recovery_holds)
        ]
        if not self._recovery_holds:
            self.last_error = None

        def authorized(action: Action) -> bool:
            if (
                not self._enabled or generation != self._generation
                or not self._legacy_disabled() or self._external_call_review
                or action.entity_id in self._recovery_holds
            ):
                return False
            latest = {state.entity_id: state for state in self._hass.states.async_all()}
            if self.target_action_held(action, configuration, observations, latest):
                return False
            return action in self._plan(configuration, exclusions, observations, latest, self._manual_modes).actions

        for action in plan.actions:
            if not self._enabled or generation != self._generation:
                break
            if action.entity_id in self._recovery_holds:
                continue
            if self.target_action_held(action, configuration, observations, states):
                continue
            delay = _RETRY_SECONDS - (self._hass.loop.time() - self._sent.get(action, float("-inf")))
            if delay > 0:
                self._schedule_retry(delay)
                continue
            recovery = action.operation == "recover_radiator"
            if recovery and self._recovery_holds:
                continue
            if recovery:
                await self._runtime.handover.async_mark_recovery(action.entity_id)
            try:
                result = await self._executor.async_execute(action, authorized)
            except Exception as err:
                self.last_error = f"{action.entity_id}: {action.operation} failed: {err}"
                _LOGGER.exception("Climate action failed for %s", action.entity_id)
                if recovery:
                    self._recovery_holds.add(action.entity_id)
                self._dirty = False
                return
            if recovery and result is not ExecutionResult.RECOVERY_INTERRUPTED:
                await self._runtime.handover.async_clear_recovery(action.entity_id)
            if result is ExecutionResult.COMPLETED:
                self._sent[action] = self._hass.loop.time()
            elif result is ExecutionResult.RECOVERY_INTERRUPTED:
                self._recovery_holds.add(action.entity_id)
                self.last_error = f"{action.entity_id}: recovery was interrupted; review before resuming"
                _LOGGER.warning("%s", self.last_error)
        self._sent = {
            action: at for action, at in self._sent.items()
            if self._hass.loop.time() - at < timedelta(minutes=5).total_seconds()
        }

    @callback
    def _schedule_retry(self, delay: float) -> None:
        if self._retry is None:
            self._retry = self._hass.loop.call_later(delay, self._retry_due)

    @callback
    def _retry_due(self) -> None:
        self._retry = None
        self.request_evaluation()
