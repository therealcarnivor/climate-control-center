"""Inactive-by-default event-driven equipment controller."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import logging
from math import isfinite
from typing import Any, TYPE_CHECKING, TypeVar
from uuid import uuid4
from zoneinfo import ZoneInfo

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

from .configuration import AC_START_SETTINGS, configured_entities, validate_configuration
from .executor import ActionExecutor, ExecutionResult, is_frost_target, service_for_action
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


def _next_override_end(selected: str, now: datetime, zone: ZoneInfo) -> datetime:
    if len(selected) != 5 or selected[2] != ":":
        raise ValueError("Use a time in HH:MM format")
    try:
        value = time.fromisoformat(selected)
    except ValueError as err:
        raise ValueError("Use a time in HH:MM format") from err
    if value.tzinfo is not None or value.second or value.microsecond or value.minute % 5:
        raise ValueError("Choose a time in five-minute increments")
    local = now.astimezone(zone)
    day = local.date() + (timedelta(days=1) if value <= local.time().replace(tzinfo=None) else timedelta())
    wall = datetime.combine(day, value)
    candidates = {
        wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        for fold in (0, 1)
        if wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == wall
    }
    if len(candidates) != 1:
        raise ValueError("That time is ambiguous or unavailable during a clock change")
    return candidates.pop()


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
        self._radiator_targets: dict[str, str] = {}
        self._ac_setting_fields: dict[str, set[str]] = {}
        self._ac_settings: dict[str, dict[str, str]] = {}
        self._pending_ac_settings: dict[str, dict[str, str]] = {}
        self._ac_setting_version = 0
        self._ac_setting_task: asyncio.Task[None] | None = None
        self._device_schedules: dict[str, tuple[str, str]] = {}
        self._mode_dependencies: dict[str, set[str]] = {}
        self._pending_targets: dict[str, dict[str, Any]] = {}
        self._target_version = 0
        self._target_task: asyncio.Task[None] | None = None
        self._pending_modes: dict[str, dict[str, str]] = {}
        self._manual_modes: dict[str, dict[str, str]] = {}
        self._mode_version = 0
        self._mode_task: asyncio.Task[None] | None = None
        self._timed_mode_timers: dict[str, Callable[[], None]] = {}
        self._auto_targets: dict[str, dict[str, Any]] = {}
        self._state_target_helpers: set[str] = set()
        self._target_report_mismatches: set[str] = set()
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
        self._ac_setting_contexts: deque[str] = deque(maxlen=256)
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

    @callback
    def _clear_timed_mode_timers(self) -> None:
        for unsubscribe in self._timed_mode_timers.values():
            unsubscribe()
        self._timed_mode_timers.clear()

    @callback
    def _track_timed_modes(self) -> None:
        self._clear_timed_mode_timers()

        @callback
        def due(_now: datetime) -> None:
            self.request_evaluation()

        for entity_id, mode in self._manual_modes.items():
            if "until" not in mode:
                continue
            deadline = datetime.fromisoformat(mode["until"])
            if deadline <= dt_util.utcnow():
                continue
            self._timed_mode_timers[entity_id] = async_track_point_in_utc_time(
                self._hass, due, deadline,
            )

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
                    self._occupancy = snapshot["configuration"].get("occupancy")
                    if disable_legacy:
                        _validate_configuration(snapshot["configuration"])
                        observations = await self._runtime.control_state.async_snapshot()
                        states = self._states()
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
            self._occupancy = configuration.get("occupancy")
            _validate_configuration(configuration)
            exclusions = await self._runtime.exclusions.async_load()
            if exclusions and not recovering and not clear_simulations:
                raise ValueError("Clear simulated pauses before activating control")
            self._legacy = tuple(legacy_automations)
            if not self._legacy_disabled():
                raise ValueError("Confirmed automations must be present and disabled")
            observations = await self._runtime.control_state.async_snapshot()
            handover = await self._runtime.handover.async_snapshot()
            self._ac_settings = deepcopy(handover.get("ac_settings", {}))
            manual_modes = deepcopy(handover.get("manual_modes", {}))
            pending_modes = deepcopy(handover.get("pending_modes", {}))
            for entity_id, manual in list(manual_modes.items()):
                schedule = self._schedule_state(manual["schedule"])
                if (
                    manual.get("boot") == self._boot_id
                    and schedule is not None and schedule.state in ("on", "off")
                    and "resume_after" in manual
                ):
                    zone = ZoneInfo(manual["resume_timezone"])
                    if manual["resume_timezone"] != self._hass.config.time_zone:
                        schedule_requires_review = True
                    elif (
                        schedule.last_changed.astimezone(zone).date()
                        >= date.fromisoformat(manual["resume_after"])
                    ):
                        if schedule.state == "on":
                            del manual_modes[entity_id]
                            continue
                        schedule_requires_review = True
                    else:
                        schedule_requires_review = False
                else:
                    schedule_requires_review = False
                if (
                    manual.get("boot") != self._boot_id
                    or schedule is None or schedule.state not in ("on", "off")
                    or schedule_requires_review
                    or (
                        "until" not in manual
                        and "resume_after" not in manual
                        and schedule.last_changed >= datetime.fromisoformat(manual["at"])
                    )
                ):
                    pending_modes.setdefault(entity_id, {
                        key: manual[key] for key in ("mode", "schedule", "at")
                    })
                    del manual_modes[entity_id]
            if manual_modes != handover.get("manual_modes", {}) or pending_modes != handover.get("pending_modes", {}):
                await self._runtime.handover.async_set_mode_state(pending_modes, manual_modes)
            states = self._states()
            plan = self._plan(
                configuration, exclusions if recovering else {}, observations, states,
                manual_modes, self._ac_settings,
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
                states = self._states()
                plan = self._plan(configuration, {}, observations, states, ac_settings=self._ac_settings)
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
            self._track_timed_modes()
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
        self._occupancy = configuration.get("occupancy")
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

    def _states(self) -> dict[str, State]:
        states = {state.entity_id: state for state in self._hass.states.async_all()}
        if self._runtime.agile:
            self._runtime.agile.apply(states)
        return states

    def _schedule_state(self, entity_id: str) -> State | None:
        state = self._hass.states.get(entity_id)
        return self._runtime.agile.effective(entity_id, state) if self._runtime.agile else state

    @callback
    def observe_schedule(self, event: Event[EventStateChangedData]) -> None:
        """Handle a transition of the Agile schedule standing in for the AC schedule."""
        if self._enabled:
            self._handle_state_changed(event)
        else:
            self._queue_auto_recovery()

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        if self._runtime.agile and self._runtime.agile.owns(event.data["entity_id"]):
            return
        self._handle_state_changed(event)

    @callback
    def _handle_state_changed(self, event: Event[EventStateChangedData]) -> None:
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
            elif "until" in mode:
                continue
            elif "resume_after" in mode:
                zone = ZoneInfo(mode["resume_timezone"])
                if mode["resume_timezone"] != self._hass.config.time_zone:
                    self._pending_modes.setdefault(
                        device, {key: mode[key] for key in ("mode", "schedule", "at")}
                    )
                elif (
                    state.state != "on"
                    or state.last_changed.astimezone(zone).date()
                    < date.fromisoformat(mode["resume_after"])
                ):
                    continue
            del self._manual_modes[device]
            self._mode_version += 1
            self._queue_mode_save()
        self._capture_radiator_state(event)
        self.request_evaluation(invalidate=not (
            self._executor.owns_context(event.context)
            or self._executor.is_recovery_off_target_report(event)
        ))
        self._observe_outside_state(entity_id, state, event.time_fired, event.context)

    @callback
    def _capture_target(
        self, helper: str, value: float, at: datetime, source: str | None = None,
    ) -> None:
        pending: dict[str, Any] = {"value": value, "at": at.isoformat()}
        if source is not None:
            pending["source"] = source
        self._pending_targets[helper] = pending
        self._auto_targets[helper] = deepcopy(pending)
        self._state_target_helpers.discard(helper)
        self._target_report_mismatches.discard(helper)
        self._observed_errors.pop(("target", helper), None)
        self._target_version += 1
        self._queue_target_save()
        self.request_evaluation()
        try:
            self._runtime.action_history.record_external_target(source or helper, value, at)
        except Exception:
            _LOGGER.exception("Could not record an outside target change")

    @callback
    def _capture_radiator_state(self, event: Event[EventStateChangedData]) -> None:
        if not self._enabled or self._executor.owns_context(event.context):
            return
        entity_id = event.data["entity_id"]
        source = entity_id if entity_id in self._radiator_targets else None
        helper = self._radiator_targets.get(entity_id, entity_id)
        if helper not in self._radiator_targets.values():
            return
        # A conflicting report must not replace an explicit, unconfirmed request.
        if helper in self._pending_targets and helper not in self._state_target_helpers:
            return
        state, previous = event.data["new_state"], event.data["old_state"]
        if (
            state is None or previous is None
            or state.state in ("off", "unknown", "unavailable")
            or previous.state in ("unknown", "unavailable")
        ):
            return
        if (
            source and previous.state == "off" and event.context.user_id is None
            and is_frost_target(state)
        ):
            return
        try:
            value = float(state.attributes.get("temperature") if source else state.state)
            before = float(previous.attributes.get("temperature") if source else previous.state)
        except (TypeError, ValueError, OverflowError):
            return
        if not isfinite(value) or not isfinite(before) or abs(value - before) <= 0.000001:
            return
        self._capture_target(helper, value, event.time_fired, source)
        self._state_target_helpers.add(helper)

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
            ):
                continue
            value = state.attributes.get("temperature") if "source" in target else state.state
            try:
                actual = float(value) if state.state not in ("unknown", "unavailable") else float("nan")
            except (TypeError, ValueError, OverflowError):
                actual = float("nan")
            if isfinite(actual) and abs(actual - target["value"]) <= 0.000001:
                self._target_report_mismatches.discard(helper)
                key = ("target", helper)
                self._observed_retried.discard(key)
                self._observed[key] = deepcopy(target)
            else:
                self._target_report_mismatches.add(helper)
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
        self._executor.set_ac_entities(frozenset(room["ac"] for room in rooms if room.get("ac")))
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
        self._radiator_targets = {
            room["radiator"]: room["heat_target"] for room in rooms
            if room.get("radiator") and room.get("heat_target")
        }
        self._ac_setting_fields = {
            room["ac"]: set(AC_START_SETTINGS)
            for room in rooms if room.get("ac")
        }
        self._state_target_helpers.intersection_update(self._radiator_targets.values())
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
    def _queue_ac_setting_save(self) -> None:
        if self._ac_setting_task is not None and self._ac_setting_task.done():
            self._ac_setting_task = None
        if self._ac_setting_task is None:
            self._ac_setting_task = self._hass.async_create_task(self._save_ac_settings())
            self._ac_setting_task.add_done_callback(self._ac_setting_save_finished)

    async def _save_ac_settings(self) -> None:
        while True:
            version = self._ac_setting_version
            pending = deepcopy(self._pending_ac_settings)
            recovery_task = None
            async with self._executor.async_exclusive():
                async with self._runtime.lock:
                    handover = await self._runtime.handover.async_snapshot()
                    if handover.get("pending_recovery"):
                        recovery_task = self._task
                        if recovery_task is None or recovery_task.done():
                            raise ValueError("A radiator recovery requires review before saving AC settings")
                    else:
                        snapshot = await self._runtime.configuration.async_load()
                        configuration = snapshot["configuration"]
                        changed = False
                        for room in configuration["rooms"]:
                            for field, value in pending.get(room.get("ac"), {}).items():
                                if room.get(field) != value:
                                    room[field] = value
                                    changed = True
                        if changed:
                            await self._runtime.handover.async_mark_configuration(snapshot["revision"])
                            result = await self._runtime.configuration.async_save(configuration, snapshot["revision"])
                            # AC start settings do not affect transition tracking or its queued events.
                            await self._runtime.handover.async_finish_configuration(result["revision"])
                        for entity_id, fields in pending.items():
                            retained = self._ac_settings.get(entity_id)
                            if retained is not None:
                                for field in fields:
                                    retained.pop(field, None)
                                if not retained:
                                    del self._ac_settings[entity_id]
                        await self._runtime.handover.async_set_ac_settings(deepcopy(self._ac_settings))
            if recovery_task is not None:
                await asyncio.shield(recovery_task)
                continue
            for entity_id, fields in pending.items():
                current = self._pending_ac_settings.get(entity_id, {})
                for field, value in fields.items():
                    if current.get(field) == value:
                        del current[field]
                if not current:
                    self._pending_ac_settings.pop(entity_id, None)
            self.request_evaluation()
            if version == self._ac_setting_version:
                return

    async def _flush_ac_settings(self) -> None:
        while (task := self._ac_setting_task) is not None:
            await asyncio.shield(task)
            if self._ac_setting_task is task:
                self._ac_setting_task = None

    @callback
    def _ac_setting_save_finished(self, task: asyncio.Task[None]) -> None:
        if self._ac_setting_task is task:
            self._ac_setting_task = None
        if task.cancelled():
            self._halt("Outside AC setting persistence was interrupted; review control")
        elif (error := task.exception()) is not None:
            _LOGGER.error("Outside AC setting persistence failed", exc_info=error)
            self._halt("Outside AC setting persistence failed; review control")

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
                device = self._device_schedules[source][1]
                allowed = ("off", "heat") if device == "radiator" else ("off", "heat", "cool")
                if service == "turn_on":
                    allowed += ("on",)
                if mode not in allowed:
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
                self._capture_target(helper, value, event.time_fired, source)
        if mode is not None:
            self._mode_version += 1
            self._queue_mode_save()
        self.request_evaluation()
        try:
            for source in targets:
                if mode is not None:
                    self._runtime.action_history.record_external_mode(source, mode, event.time_fired)
        except Exception:
            _LOGGER.exception("Could not record an outside climate request")
        return True

    @callback
    def _service_called(self, event: Event) -> None:
        domain = event.data.get(ATTR_DOMAIN)
        if self._ac_setting_command(event):
            self._capture_outside_ac_setting(event)
            return
        if self._occupancy_command(event):
            return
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
                if domain == "climate" and self._capture_climate_request(event, data, targets):
                    return
                if (
                    self._enabled and domain == "input_number"
                    and event.data.get(ATTR_SERVICE) in ("increment", "decrement")
                    and set(data) == {"entity_id"} and targets and len(set(targets)) == len(targets)
                    and all(item in self._device_targets.values() for item in targets)
                ):
                    values: dict[str, float] = {}
                    for item in targets:
                        state = self._hass.states.get(item)
                        if state is None or state.state in ("unknown", "unavailable"):
                            break
                        try:
                            current = float(state.state)
                            step = float(state.attributes["step"])
                            minimum = float(state.attributes["min"])
                            maximum = float(state.attributes["max"])
                        except (KeyError, TypeError, ValueError, OverflowError):
                            break
                        if (
                            not all(isfinite(value) for value in (current, step, minimum, maximum))
                            or step <= 0 or not minimum <= current <= maximum
                        ):
                            break
                        values[item] = (
                            min(current + step, maximum) if event.data[ATTR_SERVICE] == "increment"
                            else max(current - step, minimum)
                        )
                    else:
                        for item, value in values.items():
                            self._capture_target(item, value, event.time_fired)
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
                            self._capture_target(item, value, event.time_fired)
                        return
        # A state event can precede completion of the service that caused it.
        self._record_external_command(event)
        self.request_evaluation()
        self._queue_auto_recovery()

    def _capture_outside_ac_setting(self, event: Event) -> None:
        """Queue explicit outside AC settings for the corresponding setup fields."""
        if not self._enabled or self._executor.owns_context(event.context):
            return
        service = event.data.get(ATTR_SERVICE)
        setting = service.removeprefix("set_") if isinstance(service, str) else None
        if setting not in AC_START_SETTINGS:
            return
        data = event.data.get(ATTR_SERVICE_DATA)
        if not isinstance(data, dict) or set(data) != {"entity_id", setting}:
            return
        value = data[setting]
        if not isinstance(value, str) or not value.strip():
            return
        target = data["entity_id"]
        targets = [target] if isinstance(target, str) else target
        if not isinstance(targets, (list, tuple)) or not targets:
            return
        changed = False
        for entity_id in targets:
            if (
                not isinstance(entity_id, str)
                or setting not in self._ac_setting_fields.get(entity_id, set())
            ):
                continue
            self._pending_ac_settings.setdefault(entity_id, {})[setting] = value
            changed = True
        if changed:
            self._ac_setting_version += 1
            self.request_evaluation()
            self._queue_ac_setting_save()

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
        if self._ac_setting_command(event) or self._occupancy_command(event):
            return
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

    def _occupancy_command(self, event: Event) -> bool:
        if (
            not self._occupancy or event.data.get(ATTR_DOMAIN) != "input_boolean"
            or event.data.get(ATTR_SERVICE) not in ("turn_on", "turn_off", "toggle")
        ):
            return False
        data = event.data.get(ATTR_SERVICE_DATA)
        if not isinstance(data, dict) or set(data) != {"entity_id"}:
            return False
        target = data["entity_id"]
        targets = [target] if isinstance(target, str) else target
        return (
            isinstance(targets, (list, tuple)) and bool(targets)
            and all(isinstance(item, str) for item in targets)
            and set(targets) == {self._occupancy}
        )

    def _ac_setting_command(self, event: Event) -> bool:
        setting = (
            event.data.get(ATTR_DOMAIN) == "climate"
            and event.data.get(ATTR_SERVICE) in {
                f"set_{setting}" for setting in AC_START_SETTINGS
            }
        )
        if setting:
            self._ac_setting_contexts.append(event.context.id)
        return setting

    @callback
    def owns_ac_setting_context(self, context: Context) -> bool:
        """Identify fan/swing reports that must not establish a manual hold."""
        return context.id in self._ac_setting_contexts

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
        self._state_target_helpers.clear()
        self._target_report_mismatches.clear()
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
        self._clear_timed_mode_timers()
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
        self._state_target_helpers.clear()
        self._target_report_mismatches.clear()
        self._auto_modes.clear()
        self._observed.clear()
        self._observed_retried.clear()
        self._observed_errors.clear()
        async with self._lifecycle:
            await self._flush_pending_targets()
            await self._flush_pending_modes()
            await self._flush_ac_settings()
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
            self._clear_timed_mode_timers()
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

    async def async_resume_after_external_review(
        self, *, expected_commands: list[dict[str, str]] | None = None,
    ) -> None:
        """Resume after an operator confirms external commands have finished."""
        async with self._lifecycle:
            if not self._enabled or not self._external_call_review:
                raise ValueError("There is no active external-command pause to review")
            if expected_commands is not None and self._external_commands != expected_commands:
                raise ValueError("Outside commands changed; refresh the review")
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

    async def async_release_recovery_after_review(
        self, entity_id: str, expected_state: str, expected_updated: str,
    ) -> None:
        """Release one interrupted radiator recovery after an equipment review."""
        updated = dt_util.parse_datetime(expected_updated)
        if updated is None or updated.utcoffset() is None:
            raise ValueError("Refresh the radiator state before reviewing recovery")
        async with self._lifecycle:
            async with self._executor.async_exclusive():
                active = self._enabled
                if active and entity_id not in self._recovery_holds:
                    raise ValueError("There is no radiator recovery hold to review")
                if not active and (
                    not self._recovery_required or self._owns_handover or self._task is not None
                ):
                    raise ValueError("There is no stopped radiator recovery to review")
                if self._external_call_review:
                    raise ValueError("Review outside commands before releasing radiator recovery")
                generation = self._generation
                if self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                    if self._runtime.transition_monitor.issues:
                        raise ValueError("Resolve transition tracking issues before releasing recovery")
                state = self._hass.states.get(entity_id)
                if (
                    state is None or state.state in ("unknown", "unavailable")
                    or state.state != expected_state or state.last_updated != updated
                ):
                    raise ValueError("Radiator state changed or is unavailable; refresh the review")
                last_reported = state.last_reported
                record = await self._runtime.handover.async_snapshot()
                if (
                    not record["active"] or record.get("pending_recovery") != entity_id
                    or record.get("restoration_pending") or record.get("migration_pending")
                    or record.get("configuration_pending")
                ):
                    raise ValueError("The recorded radiator recovery changed; refresh the review")

                def unchanged() -> bool:
                    current = self._hass.states.get(entity_id)
                    return (
                        self._enabled == active and self._generation == generation
                        and not self._external_call_review
                        and (
                            active and self._legacy_disabled() and entity_id in self._recovery_holds
                            or not active and self._recovery_required and not self._owns_handover
                            and self._task is None
                        )
                        and current is not None and current.state == expected_state
                        and current.last_updated == updated and current.last_reported == last_reported
                    )

                if not unchanged():
                    raise ValueError("Control changed during review; check the equipment and try again")
                if not active:
                    self._stop_auto_recovery()

                async def restore_marker() -> None:
                    task = asyncio.create_task(self._runtime.handover.async_mark_recovery(entity_id))
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        try:
                            await task
                        except Exception:
                            self._halt("Could not preserve interrupted radiator recovery after review")
                            _LOGGER.exception("Could not preserve radiator recovery review")
                        raise
                    except Exception:
                        self._halt("Could not preserve interrupted radiator recovery after review")
                        raise

                clear_task = asyncio.create_task(self._runtime.handover.async_clear_recovery(entity_id))
                try:
                    await asyncio.shield(clear_task)
                except asyncio.CancelledError:
                    try:
                        await clear_task
                        await restore_marker()
                    except Exception:
                        self._halt("Could not preserve interrupted radiator recovery after cancelled review")
                        _LOGGER.exception("Could not preserve cancelled radiator recovery review")
                    raise
                if not unchanged():
                    await restore_marker()
                    raise ValueError("Control changed during review; check the equipment and try again")
                if active:
                    self._recovery_holds.remove(entity_id)
                    held_error = f"{entity_id}: recovery was interrupted; review before resuming"
                    if self.last_error == held_error:
                        self.last_error = None
                    self.request_evaluation()
                elif self.last_error == (
                    f"Automatic recovery waiting: {entity_id}: interrupted radiator recovery requires review"
                ):
                    self.last_error = None

    async def async_resume_after_target_review(
        self, *, expected: dict[str, dict[str, Any]] | None = None,
        resolution: str | None = None, reported: float | None = None,
    ) -> None:
        """Release selected target holds after review or a matching report."""
        if resolution is not None and (
            resolution not in ("retry", "reported") or expected is None or len(expected) != 1
            or type(reported) not in (int, float) or not isfinite(reported)
        ):
            raise ValueError("Invalid target review choice")
        async with self._lifecycle:
            if not self._enabled:
                raise ValueError("Activate the controller before resolving targets")
            if self._external_call_review:
                raise ValueError("Review outside commands before resolving targets")
            if not self._pending_targets:
                raise ValueError("There are no target changes ready for review; refresh the review")
            self.request_evaluation()
            async with self._executor.async_exclusive():
                await self._flush_pending_targets()
                generation = self._generation
                version = self._target_version
                selected = deepcopy(self._pending_targets if expected is None else expected)
                if not selected or any(self._pending_targets.get(entity_id) != pending for entity_id, pending in selected.items()):
                    raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
                chosen = {entity_id: pending["value"] for entity_id, pending in selected.items()}

                def current_target(entity_id: str, pending: dict[str, Any]) -> float:
                    source = pending.get("source")
                    state = self._hass.states.get(source or entity_id)
                    if state is None or state.state in ("unknown", "unavailable"):
                        return float("nan")
                    try:
                        return float(state.attributes.get("temperature") if source else state.state)
                    except (TypeError, ValueError, OverflowError):
                        return float("nan")

                def review_unchanged() -> bool:
                    return (
                        self._enabled and self._legacy_disabled()
                        and generation == self._generation and version == self._target_version
                        and not self._external_call_review
                        and all(self._pending_targets.get(entity_id) == pending for entity_id, pending in selected.items())
                        and (
                            resolution is None or not self._pending_modes
                            and not any(
                                self._recovery_holds & self._target_dependencies.get(entity_id, set())
                                for entity_id in selected
                            )
                        )
                    )

                if resolution is not None:
                    entity_id, pending = next(iter(selected.items()))
                    source = pending.get("source")
                    if source and self._device_targets.get(source) != entity_id:
                        raise ValueError(f"{source}: target configuration changed; review control")
                    actual = current_target(entity_id, pending)
                    if not isfinite(actual) or abs(actual - reported) > 0.000001:
                        raise ValueError(f"{source or entity_id}: reported target changed or is unavailable; refresh review")
                    if self._pending_modes:
                        raise ValueError("Review pending mode changes before resolving targets")
                    if self._recovery_holds & self._target_dependencies.get(entity_id, set()):
                        raise ValueError("Equipment is held for interrupted recovery; review it before resolving targets")
                    if not review_unchanged():
                        raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
                    if resolution == "reported":
                        chosen[entity_id] = actual
                    else:
                        action = Action(source or entity_id, "set_temperature" if source else "set_value", pending["value"])
                        try:
                            await self._executor.async_call_exclusive(
                                action, authorized=lambda: review_unchanged()
                                and abs(current_target(entity_id, pending) - reported) <= 0.000001,
                            )
                        except ValueError:
                            raise
                        except Exception as err:
                            _LOGGER.exception("Could not retry an outside target")
                            raise ValueError(f"{source or entity_id}: requested target could not be retried") from err
                        if not review_unchanged():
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
                        if not isfinite(actual) or abs(actual - chosen[entity_id]) > 0.000001:
                            # An older in-flight controller action may overwrite the
                            # already observed request before this lock is acquired.
                            overwritten_by_controller = (
                                resolution is None and expected is not None and self._auto_targets.get(entity_id) == pending
                                and entity_id not in self._target_report_mismatches
                                and state is not None and isfinite(actual)
                                and state.last_updated >= datetime.fromisoformat(pending["at"])
                                and self._executor.owns_context(state.context)
                            )
                            if not overwritten_by_controller:
                                raise ValueError(f"{source}: requested target is not confirmed")
                        continue
                    state = self._hass.states.get(entity_id)
                    try:
                        actual = float(state.state) if state is not None else float("nan")
                    except ValueError:
                        actual = float("nan")
                    if not isfinite(actual) or abs(actual - chosen[entity_id]) > 0.000001:
                        raise ValueError(f"{entity_id}: requested target is not confirmed")
                for entity_id, pending in selected.items():
                    if "source" not in pending:
                        continue
                    if (
                        not review_unchanged()
                    ):
                        raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
                    try:
                        await self._executor.async_call_exclusive(
                            Action(entity_id, "set_value", chosen[entity_id]),
                            authorized=(
                                lambda: review_unchanged()
                                and abs(current_target(entity_id, pending) - chosen[entity_id]) <= 0.000001
                            ) if resolution is not None else None,
                        )
                    except Exception as err:
                        _LOGGER.exception("Could not synchronize an outside climate target")
                        raise ValueError(f"{entity_id}: target helper could not be updated") from err
                    state = self._hass.states.get(entity_id)
                    try:
                        actual = float(state.state) if state is not None else float("nan")
                    except ValueError:
                        actual = float("nan")
                    if not isfinite(actual) or abs(actual - chosen[entity_id]) > 0.000001:
                        raise ValueError(f"{entity_id}: synchronized target is not confirmed")
                if resolution is not None and (
                    not review_unchanged() or any(
                        not isfinite(actual := current_target(entity_id, pending))
                        or abs(actual - chosen[entity_id]) > 0.000001
                        for entity_id, pending in selected.items()
                    )
                ):
                    raise _ControlChangedDuringReview("Control changed during target review; check equipment again")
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
                    self._state_target_helpers.discard(entity_id)
                    if self._auto_targets.get(entity_id) == pending:
                        self._auto_targets.pop(entity_id, None)
                    self._target_report_mismatches.discard(entity_id)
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
                    schedule = self._schedule_state(pending["schedule"])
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
                    previous = manual.get(entity_id, {})
                    retain_until = (
                        "until" in previous
                        and datetime.fromisoformat(previous["until"]) > datetime.fromisoformat(pending["at"])
                    )
                    if state.state == "off":
                        if schedule.last_changed >= datetime.fromisoformat(pending["at"]):
                            manual.pop(entity_id, None)
                        else:
                            zone = ZoneInfo(self._hass.config.time_zone)
                            resume_after = (
                                datetime.fromisoformat(pending["at"]).astimezone(zone).date()
                                + timedelta(days=1)
                            )
                            if (
                                schedule.state == "on"
                                and schedule.last_changed.astimezone(zone).date() >= resume_after
                            ):
                                manual.pop(entity_id, None)
                            else:
                                manual[entity_id] = {
                                    **pending,
                                    "mode": "off",
                                    "boot": self._boot_id,
                                    "resume_after": resume_after.isoformat(),
                                    "resume_timezone": self._hass.config.time_zone,
                                }
                    elif retain_until or schedule.last_changed < datetime.fromisoformat(pending["at"]):
                        manual[entity_id] = {**pending, "mode": state.state, "boot": self._boot_id}
                        if retain_until:
                            manual[entity_id]["until"] = previous["until"]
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
                self._track_timed_modes()
                for entity_id, pending in selected.items():
                    if self._auto_modes.get(entity_id) == pending:
                        self._auto_modes.pop(entity_id, None)
                    self._observed.pop(("mode", entity_id), None)
                    self._observed_errors.pop(("mode", entity_id), None)
                self.request_evaluation()

    async def async_review_before_activation(
        self, *, expected_commands: list[dict[str, str]] | None = None,
    ) -> None:
        """Acknowledge an interrupted command after an operator checks equipment."""
        async with self._lifecycle:
            if self._enabled or self._recovery_required or not self._external_call_review:
                raise ValueError("There is no inactive command requiring review")
            if expected_commands is not None and self._external_commands != expected_commands:
                raise ValueError("Outside commands changed; refresh the review")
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
            timed_devices = {
                device for device, manual in self._manual_modes.items() if "until" in manual
            }
            if timed_devices:
                async with self._runtime.lock:
                    old = (await self._runtime.configuration.async_load())["configuration"]
                old_helpers = {room["ac"]: room.get("override") for room in old["rooms"] if room.get("ac")}
                new_helpers = {
                    room["ac"]: room.get("override") for room in configuration["rooms"] if room.get("ac")
                }
                if any(old_helpers.get(device) != new_helpers.get(device) for device in timed_devices):
                    raise ValueError("Remove the timed override before changing its helper")
                if any(
                    new_helpers.get(device) and list(new_helpers.values()).count(new_helpers[device]) != 1
                    for device in timed_devices
                ):
                    raise ValueError("A timed override helper cannot be shared")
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
                states = self._states()
                plan = self._plan(
                    configuration, exclusions, observations, states,
                    self._manual_modes, self._ac_settings,
                )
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

    async def async_set_manual_override_end(
        self, entity_id: str, selected: str | None, *, expected_helper: str | None,
    ) -> str | None:
        """Set or cancel a one-off end time for an active AC manual override."""
        async with self._lifecycle:
            if not self._enabled or not self._legacy_disabled() or self._external_call_review:
                raise ValueError("Climate control must be active and not awaiting review")
            async with self._executor.async_exclusive():
                await self._flush_pending_modes()
                if self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                    if self._runtime.transition_monitor.issues:
                        raise ValueError("Resolve transition tracking issues first")
                async with self._runtime.lock:
                    configuration = (await self._runtime.configuration.async_load())["configuration"]
                    room = next((item for item in configuration["rooms"] if item.get("ac") == entity_id), None)
                if room is None or entity_id in self._pending_modes or self._target_blocked(entity_id):
                    raise ValueError("The AC is not available for a timed override")
                if room.get("override") != expected_helper:
                    raise ValueError("AC configuration changed; refresh and try again")
                if expected_helper and sum(
                    item.get("override") == expected_helper for item in configuration["rooms"]
                ) != 1:
                    raise ValueError("A timed override requires an unshared override helper")
                state = self._hass.states.get(entity_id)
                schedule_id = configuration.get("ac_schedule")
                schedule = self._schedule_state(schedule_id) if schedule_id else None
                helper = self._hass.states.get(room.get("override")) if room.get("override") else None
                current = self._manual_modes.get(entity_id)
                if not current and (helper is None or helper.state != "on"):
                    raise ValueError("There is no active manual override")
                if selected is None and (not current or "until" not in current):
                    raise ValueError("There is no timed override to remove")
                if state is None or state.state not in ("off", "heat", "cool"):
                    raise ValueError("The AC mode is unavailable")
                if schedule is None or schedule.state not in ("on", "off"):
                    raise ValueError("The AC schedule is unavailable")
                now = dt_util.utcnow()
                until: datetime | None = None
                if selected is not None:
                    until = _next_override_end(selected, now, ZoneInfo(self._hass.config.time_zone))
                mode = {
                    "mode": current["mode"] if current else state.state,
                    "schedule": schedule_id, "at": now.isoformat(), "boot": self._boot_id,
                }
                if current is None or current.get("behavior") == "hold":
                    mode["behavior"] = "hold"
                if until is not None:
                    mode["until"] = until.isoformat()
                version = self._mode_version
                manual = deepcopy(self._manual_modes)
                manual[entity_id] = mode
                try:
                    await self._runtime.handover.async_set_mode_state(deepcopy(self._pending_modes), manual)
                except asyncio.CancelledError:
                    self._halt("Timed override update was interrupted; review control")
                    raise
                except Exception:
                    self._halt("Timed override could not be saved; review control")
                    raise
                if not self._enabled or version != self._mode_version or self._external_call_review:
                    self._queue_mode_save()
                    raise ValueError("Control changed while saving; review the equipment")
                self._manual_modes = manual
                self._mode_version += 1
                self._track_timed_modes()
                self.request_evaluation()
                return until.isoformat() if until else None

    async def _expire_timed_modes(self) -> None:
        due = {
            entity_id: deepcopy(mode) for entity_id, mode in self._manual_modes.items()
            if "until" in mode and datetime.fromisoformat(mode["until"]) <= dt_util.utcnow()
        }
        if not due or self._external_call_review:
            return
        async with self._executor.async_exclusive():
            if self._runtime.transition_monitor:
                await self._runtime.transition_monitor.async_flush()
                if self._runtime.transition_monitor.issues:
                    raise ValueError("Transition tracking requires review")
            async with self._runtime.lock:
                configuration = (await self._runtime.configuration.async_load())["configuration"]
            for entity_id, mode in due.items():
                if not self._enabled or self._external_call_review:
                    return
                if self._manual_modes.get(entity_id) != mode or entity_id in self._pending_modes or self._target_blocked(entity_id):
                    continue
                room = next((item for item in configuration["rooms"] if item.get("ac") == entity_id), None)
                if room is None or configuration.get("ac_schedule") != mode["schedule"]:
                    raise ValueError(f"{entity_id}: timed override configuration changed")
                schedule = self._schedule_state(mode["schedule"])
                if schedule is None or schedule.state not in ("on", "off"):
                    raise ValueError(f"{mode['schedule']}: schedule unavailable at override expiry")
                version = self._mode_version
                observed_at = dt_util.utcnow()
                helper_id = room.get("override")
                if helper_id and sum(
                    item.get("override") == helper_id for item in configuration["rooms"]
                ) != 1:
                    raise ValueError(f"{helper_id}: override helper is shared")
                helper = self._hass.states.get(helper_id) if helper_id else None
                if helper_id and (helper is None or helper.state not in ("on", "off")):
                    raise ValueError(f"{helper_id}: override is unavailable")
                if helper is not None and helper.state == "on":
                    await self._executor.async_call_exclusive(
                        Action(helper_id, "turn_off"),
                        authorized=lambda: (
                            self._manual_modes.get(entity_id) == mode
                            and entity_id not in self._pending_modes and not self._external_call_review
                        ),
                    )
                    helper = self._hass.states.get(helper_id)
                    if helper is None or helper.state != "off":
                        raise ValueError(f"{helper_id}: override did not turn off")
                if self._runtime.transition_monitor:
                    await self._runtime.transition_monitor.async_flush()
                await self._runtime.control_state.async_clear_manual_ac(entity_id, observed_at=observed_at)
                if (
                    not self._enabled or self._external_call_review or version != self._mode_version
                    or entity_id in self._pending_modes
                ):
                    raise ValueError(f"{entity_id}: control changed during override expiry")
                manual = deepcopy(self._manual_modes)
                del manual[entity_id]
                await self._runtime.handover.async_set_mode_state(deepcopy(self._pending_modes), manual)
                if not self._enabled or version != self._mode_version or self._external_call_review:
                    self._queue_mode_save()
                    raise ValueError(f"{entity_id}: control changed while saving override expiry")
                self._manual_modes = manual
                self._mode_version += 1
            self._track_timed_modes()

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
        ac_settings: dict[str, dict[str, str]] | None = None,
    ) -> Plan:
        holds, opened = observed_windows(observations)
        effective_configuration = deepcopy(configuration)
        for room in effective_configuration["rooms"]:
            if not room.get("ac"):
                continue
            for setting, value in (ac_settings or {}).get(room["ac"], {}).items():
                if setting in AC_START_SETTINGS and not room.get(setting):
                    room[setting] = value
        return build_plan(
            effective_configuration, states, now=dt_util.utcnow(), excluded=frozenset(exclusions),
            boost_ended=observed_boost_ends(effective_configuration, observations, exclusions, states),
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
        await self._expire_timed_modes()
        async with self._runtime.lock:
            if generation != self._generation or not self._enabled:
                return
            snapshot = await self._runtime.configuration.async_load()
            configuration = snapshot["configuration"]
            _validate_configuration(configuration)
            exclusions = await self._runtime.exclusions.async_load()
            observations = await self._runtime.control_state.async_snapshot()
            states = self._states()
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
        plan = self._plan(
            configuration, exclusions, observations, states,
            self._manual_modes, self._ac_settings,
        )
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
            latest = self._states()
            if self.target_action_held(action, configuration, observations, latest):
                return False
            return action in self._plan(
                configuration, exclusions, observations, latest,
                self._manual_modes, self._ac_settings,
            ).actions

        async def execute(action: Action) -> bool:
            if not self._enabled or generation != self._generation:
                return False
            if action.entity_id in self._recovery_holds:
                return True
            if self.target_action_held(action, configuration, observations, states):
                return True
            delay = _RETRY_SECONDS - (self._hass.loop.time() - self._sent.get(action, float("-inf")))
            if delay > 0:
                self._schedule_retry(delay)
                return True
            recovery = action.operation == "recover_radiator"
            if recovery and self._recovery_holds:
                return True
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
                return False
            if recovery and result is not ExecutionResult.RECOVERY_INTERRUPTED:
                await self._runtime.handover.async_clear_recovery(action.entity_id)
            if result is ExecutionResult.COMPLETED:
                self._sent[action] = self._hass.loop.time()
            elif result is ExecutionResult.RECOVERY_INTERRUPTED:
                self._recovery_holds.add(action.entity_id)
                self.last_error = f"{action.entity_id}: recovery was interrupted; review before resuming"
                _LOGGER.warning("%s", self.last_error)
            return True

        async def execute_unit(actions: list[Action]) -> bool:
            for action in actions:
                if not await execute(action):
                    return False
            return True

        ac_entities = {room["ac"] for room in configuration["rooms"] if room.get("ac")}
        index = 0
        while index < len(plan.actions):
            action = plan.actions[index]
            if action.entity_id not in ac_entities:
                if not await execute(action):
                    return
                index += 1
                continue
            units: dict[str, list[Action]] = {}
            while index < len(plan.actions) and plan.actions[index].entity_id in ac_entities:
                action = plan.actions[index]
                units.setdefault(action.entity_id, []).append(action)
                index += 1
            if not all(await asyncio.gather(*(execute_unit(actions) for actions in units.values()))):
                return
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
