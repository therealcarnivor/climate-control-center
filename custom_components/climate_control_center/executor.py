"""Guarded execution primitives for the future climate controller.

The controller enables this executor only after a successful handover.
"""

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from enum import StrEnum
from math import isfinite
from typing import Any

from homeassistant.const import ATTR_DOMAIN, EVENT_CALL_SERVICE, UnitOfTemperature
from homeassistant.core import Context, Event, HomeAssistant, State, callback, valid_entity_id
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_state_report_event,
)

from .configuration import AC_START_SETTINGS
from .planner import Action


class ExecutionResult(StrEnum):
    """Outcome of an attempted action."""

    COMPLETED = "completed"
    DISABLED = "disabled"
    STALE = "stale"
    RECOVERY_INTERRUPTED = "recovery_interrupted"


def service_for_action(action: Action) -> tuple[str, str, dict[str, Any]]:
    """Translate only supported, well-formed controller actions."""
    entity_id = action.entity_id
    if not valid_entity_id(entity_id):
        raise ValueError(f"Invalid action entity ID: {entity_id}")
    domain = entity_id.split(".", 1)[0]
    data: dict[str, Any] = {"entity_id": entity_id}
    service = action.operation
    if action.operation == "multisplit_conflict_off" and domain == "climate":
        if action.value not in ("heat", "cool"):
            raise ValueError("Invalid multisplit conflict mode")
        service = "set_hvac_mode"
        data["hvac_mode"] = "off"
    elif action.operation == "set_hvac_mode" and domain == "climate":
        if action.value not in ("heat", "cool", "off"):
            raise ValueError("Invalid HVAC mode")
        data["hvac_mode"] = action.value
    elif action.operation == "set_temperature" and domain == "climate":
        if (
            isinstance(action.value, bool)
            or not isinstance(action.value, (int, float))
            or not isfinite(action.value)
        ):
            raise ValueError("Invalid temperature")
        data["temperature"] = action.value
    elif domain == "climate" and action.operation in {
        f"set_{setting}" for setting in AC_START_SETTINGS
    }:
        if not isinstance(action.value, str) or not action.value.strip():
            raise ValueError("Invalid AC setting")
        data[action.operation.removeprefix("set_")] = action.value
    elif action.operation == "select_option" and domain == "input_select":
        if action.value not in ("heat", "cool", "idle"):
            raise ValueError("Invalid multisplit mode")
        data["option"] = action.value
    elif action.operation in ("turn_on", "turn_off") and domain == "input_boolean":
        if action.value is not None:
            raise ValueError(f"Unexpected value for {action.operation}")
    elif action.operation == "set_value" and domain in ("input_number", "number"):
        if (
            isinstance(action.value, bool)
            or not isinstance(action.value, (int, float))
            or not isfinite(action.value)
        ):
            raise ValueError("Invalid helper value")
        data["value"] = action.value
    elif action.operation in ("start", "cancel") and domain == "timer":
        if action.value is not None:
            raise ValueError(f"Unexpected value for {action.operation}")
    else:
        raise ValueError(f"Unsupported action {action.operation} for {entity_id}")
    return domain, service, data


async def _recovery_delay() -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3
    while (remaining := deadline - loop.time()) > 0:
        await asyncio.sleep(remaining)


def is_frost_target(state: State) -> bool:
    """Recognize the 7-degree Celsius target some radiators report while off."""
    return (
        state.attributes.get("temperature_unit") == UnitOfTemperature.CELSIUS
        and state.attributes.get("temperature") == 7
    )


class ActionExecutor:
    """Guard actions and serialize each AC unit behind a disabled interlock.

    The caller must re-evaluate the current configuration, exclusions, manual
    activity and equipment state in ``authorized`` for every proposed action.
    """

    def __init__(
        self, hass: HomeAssistant, record_action: Callable[[Action, str], None] | None = None
    ) -> None:
        self._hass = hass
        self._record_action = record_action
        self._enabled = False
        self._generation = 0
        self._lock = asyncio.Lock()
        self._recovering: str | None = None
        self._contexts: deque[str] = deque(maxlen=256)
        self._ac_entities: frozenset[str] = frozenset()
        self._last_ac_call: dict[str, float] = {}
        self._ac_locks: dict[str, asyncio.Lock] = {}
        self._ac_inflight = 0
        self._ac_idle = asyncio.Event()
        self._ac_idle.set()

    @callback
    def set_ac_entities(self, entities: frozenset[str]) -> None:
        """Identify AC devices needing a per-unit command interval."""
        self._ac_entities = entities

    async def _wait_for_ac(self, action: Action) -> None:
        last = self._last_ac_call.get(action.entity_id)
        if action.entity_id not in self._ac_entities or last is None:
            return
        loop = asyncio.get_running_loop()
        while (remaining := last + 1.0 - loop.time()) > 0:
            await asyncio.sleep(remaining)

    @callback
    def owns_context(self, context: Context) -> bool:
        """Identify state updates carrying a recent executor service context."""
        return context.id in self._contexts

    @callback
    def is_recovery_off_target_report(self, event: Event) -> bool:
        """Identify a 7-degree frost-target report while recovery has the radiator off."""
        if event.data.get("entity_id") != self._recovering or event.context.user_id is not None:
            return False
        previous = event.data.get("old_state")
        state = event.data.get("new_state")
        if previous is None or state is None or previous.state != "off" or state.state != "off":
            return False
        before = dict(previous.attributes)
        after = dict(state.attributes)
        old_target = before.pop("temperature", None)
        new_target = after.pop("temperature", None)
        return (
            type(old_target) in (int, float) and isfinite(old_target)
            and type(new_target) in (int, float) and isfinite(new_target)
            and old_target != new_target and is_frost_target(state) and before == after
        )

    def _context(self, parent: Context | None = None) -> Context:
        context = Context(
            parent_id=parent.id if parent else None,
            user_id=parent.user_id if parent else None,
        )
        self._contexts.append(context.id)
        return context

    @callback
    def enable(self) -> None:
        """Enable execution only after the caller has completed handover."""
        self._generation += 1
        self._enabled = True

    @callback
    def disable(self) -> None:
        """Prevent subsequent service calls and interrupt delayed recovery."""
        self._generation += 1
        self._enabled = False

    @asynccontextmanager
    async def async_exclusive(self) -> AsyncIterator[None]:
        """Wait for an in-flight action and prevent new actions during an update."""
        async with self._lock:
            await self._ac_idle.wait()
            yield

    async def async_call_exclusive(
        self, action: Action, *, authorized: Callable[[], bool] | None = None,
    ) -> None:
        """Call an action while the caller holds the exclusive update lock."""
        if not self._lock.locked() or not self._enabled:
            raise RuntimeError("An enabled exclusive executor is required")
        service_for_action(action)
        generation = self._generation
        await self._wait_for_ac(action)
        if not self._enabled or generation != self._generation:
            raise RuntimeError("Executor changed while waiting for an AC command")
        if authorized is not None and not authorized():
            raise ValueError("Control changed before the reviewed action; check equipment again")
        await self._call(action, self._context())

    async def async_execute(
        self, action: Action, authorized: Callable[[Action], bool], *,
        context: Context | None = None,
    ) -> ExecutionResult:
        """Execute one currently authorized action, or report why it was skipped."""
        if action.operation == "recover_radiator":
            if context is not None:
                raise ValueError("Radiator recovery cannot be requested manually")
            if not valid_entity_id(action.entity_id) or not action.entity_id.startswith("climate.") or action.value is not None:
                raise ValueError("Invalid radiator recovery action")
        else:
            service_for_action(action)
        generation = self._generation
        if action.entity_id in self._ac_entities:
            if action.operation == "recover_radiator":
                raise ValueError("AC units cannot use radiator recovery")
            return await self._execute_ac(action, authorized, generation, context)
        async with self._lock:
            if not self._enabled or generation != self._generation:
                return ExecutionResult.DISABLED
            if not authorized(action):
                return ExecutionResult.STALE
            if not self._enabled or generation != self._generation:
                return ExecutionResult.DISABLED
            if action.operation == "recover_radiator":
                state = self._hass.states.get(action.entity_id)
                if state is None or state.state != "heat":
                    return ExecutionResult.STALE
                return await self._recover(action, authorized, generation)
            await self._call(action, self._context(context))
            return ExecutionResult.COMPLETED

    async def _execute_ac(
        self, action: Action, authorized: Callable[[Action], bool],
        generation: int, context: Context | None,
    ) -> ExecutionResult:
        lock = self._ac_locks.setdefault(action.entity_id, asyncio.Lock())
        async with lock:
            if not self._enabled or generation != self._generation:
                return ExecutionResult.DISABLED
            while True:
                await self._wait_for_ac(action)
                async with self._lock:
                    if not self._enabled or generation != self._generation:
                        return ExecutionResult.DISABLED
                    # An exclusive call may have used this unit during the wait.
                    if self._last_ac_call.get(action.entity_id, float("-inf")) + 1.0 > self._hass.loop.time():
                        continue
                    if not authorized(action):
                        return ExecutionResult.STALE
                    if not self._enabled or generation != self._generation:
                        return ExecutionResult.DISABLED
                    self._ac_inflight += 1
                    self._ac_idle.clear()
                    break
            try:
                await self._call(action, self._context(context))
                return ExecutionResult.COMPLETED
            finally:
                self._ac_inflight -= 1
                if not self._ac_inflight:
                    self._ac_idle.set()

    async def _call(self, action: Action, context: Context) -> None:
        domain, service, data = service_for_action(action)
        if self._record_action:
            self._record_action(action, "attempted")
        try:
            await self._hass.services.async_call(
                domain, service, data, blocking=True, context=context
            )
        except Exception:
            if self._record_action:
                self._record_action(action, "failed")
            raise
        finally:
            if action.entity_id in self._ac_entities:
                self._last_ac_call[action.entity_id] = asyncio.get_running_loop().time()

    async def _recover(
        self, action: Action, authorized: Callable[[Action], bool], generation: int
    ) -> ExecutionResult:
        off_context = self._context()
        interrupted = False

        @callback
        def changed(event: Event) -> None:
            nonlocal interrupted
            if event.context.id != off_context.id and not self.is_recovery_off_target_report(event):
                interrupted = True

        @callback
        def service_called(event: Event) -> None:
            nonlocal interrupted
            if (
                event.context.id != off_context.id
                and event.data.get(ATTR_DOMAIN) in ("climate", "homeassistant")
            ):
                interrupted = True

        unsubscribe_changed = async_track_state_change_event(
            self._hass, action.entity_id, changed
        )
        unsubscribe_reported = async_track_state_report_event(
            self._hass, action.entity_id, changed
        )
        unsubscribe_service = self._hass.bus.async_listen(EVENT_CALL_SERVICE, service_called)
        self._recovering = action.entity_id
        try:
            await self._call(Action(action.entity_id, "set_hvac_mode", "off"), off_context)
            await _recovery_delay()
            state = self._hass.states.get(action.entity_id)
            restore = Action(action.entity_id, "set_hvac_mode", "heat")
            if (
                interrupted or not self._enabled or generation != self._generation
                or state is None or state.state != "off" or not authorized(restore)
            ):
                return ExecutionResult.RECOVERY_INTERRUPTED
            if not self._enabled or generation != self._generation:
                return ExecutionResult.RECOVERY_INTERRUPTED
            await self._call(restore, self._context())
            return ExecutionResult.COMPLETED
        finally:
            self._recovering = None
            unsubscribe_changed()
            unsubscribe_reported()
            unsubscribe_service()
