"""Bounded history of preview proposals and controller service calls."""

import asyncio
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta
import logging
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .planner import Action

_LOGGER = logging.getLogger(__name__)
_MAX_ENTRIES = 2000
_RETENTION = timedelta(hours=24)
_SIMULATION_REPEAT = timedelta(hours=1)


class ActionHistory:
    """Keep recent history independently of equipment control."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.action_history", atomic_writes=True
        )
        self._entries: list[dict[str, Any]] = []
        self._simulated: dict[Action, datetime] = {}
        self._dirty = False
        self._task: asyncio.Task[None] | None = None
        self._writable = True
        self.error: str | None = None

    async def async_load(self) -> None:
        """Load history without preventing control if the history is damaged."""
        try:
            path = Path(self._store.path)
            existing = await self._hass.async_add_executor_job(
                lambda: path.exists() or any(path.parent.glob(f"{path.name}.corrupt.*"))
            )
            data = await self._store.async_load()
            if data is None and existing:
                raise ValueError("Stored action history is missing or corrupt")
            if data is not None:
                if not isinstance(data, dict) or set(data) != {"entries"} or not isinstance(data["entries"], list):
                    raise ValueError("Invalid stored action history")
                for entry in data["entries"]:
                    if (
                        not isinstance(entry, dict)
                        or set(entry) != {"at", "mode", "status", "entity_id", "operation", "value"}
                        or not isinstance(entry["at"], str)
                        or dt_util.parse_datetime(entry["at"]) is None
                        or dt_util.parse_datetime(entry["at"]).tzinfo is None
                        or (entry["mode"], entry["status"]) not in (
                            ("simulation", "proposed"), ("live", "attempted"), ("live", "failed"),
                            ("external", "review"), ("external", "requested"), ("external", "observed"),
                            ("state", "changed"),
                            ("control", "decision"),
                        )
                        or not isinstance(entry["entity_id"], str)
                        or not isinstance(entry["operation"], str)
                        or not isinstance(entry["value"], (str, int, float, type(None)))
                    ):
                        raise ValueError("Invalid stored action history entry")
                self._entries = data["entries"][-_MAX_ENTRIES:]
            self._prune(dt_util.utcnow())
        except Exception as err:
            self._writable = False
            self.error = f"Action history could not be loaded: {err}"
            _LOGGER.exception("Action history could not be loaded")

    def _prune(self, now: datetime) -> None:
        cutoff = now - _RETENTION
        self._entries = [
            entry for entry in self._entries
            if (at := dt_util.parse_datetime(entry["at"])) is not None
            and cutoff <= at <= now
        ][-_MAX_ENTRIES:]

    def _append(self, mode: str, status: str, actions: list[Action], now: datetime) -> None:
        if not self._writable or not actions:
            return
        self._prune(dt_util.utcnow())
        self._entries.extend({
            "at": now.isoformat(), "mode": mode, "status": status, **asdict(action),
        } for action in actions)
        self._entries = self._entries[-_MAX_ENTRIES:]
        self._dirty = True
        self._start_write()

    def record_simulation(self, actions: list[Action], now: datetime) -> None:
        """Record new proposals and periodically summarize unchanged ones."""
        proposed = set(actions)
        fresh = {
            action for action in proposed
            if action not in self._simulated
            or now < self._simulated[action]
            or now - self._simulated[action] >= _SIMULATION_REPEAT
        }
        self._append("simulation", "proposed", [action for action in actions if action in fresh], now)
        self._simulated = {
            action: now if action in fresh else self._simulated[action] for action in proposed
        }

    def reset_simulation(self) -> None:
        """Start a new proposal sequence after live control."""
        self._simulated = {}

    def record_live(self, action: Action, status: str) -> None:
        """Record an attempted service call or its failure, not equipment state."""
        self._append("live", status, [action], dt_util.utcnow())

    def record_external(self, service: str, targets: str, at: datetime) -> None:
        """Record the service and targets that prompted a safety review."""
        self._append("external", "review", [Action(targets, service)], at)

    def record_external_target(self, entity_id: str, value: float, at: datetime) -> None:
        """Record a requested target without claiming that the service finished."""
        self._append("external", "requested", [Action(entity_id, "set_value", value)], at)

    def record_external_mode(self, entity_id: str, mode: str, at: datetime) -> None:
        """Record a requested mode without claiming that the service finished."""
        self._append("external", "requested", [Action(entity_id, "set_hvac_mode", mode)], at)

    def record_external_observed(self, action: Action, at: datetime) -> None:
        """Record acceptance based on a report, not service completion."""
        self._append("external", "observed", [action], at)

    def record_state_change(
        self, entity_id: str, kind: str, before: str, after: str, at: datetime
    ) -> None:
        """Record a reported state transition without attributing its cause."""
        self._append("state", "changed", [Action(entity_id, kind, f"{before} -> {after}")], at)

    def record_away_decision(self, entity_id: str, active: bool, at: datetime) -> None:
        """Record the controller's away-shutdown decision, not equipment response."""
        self._append("control", "decision", [Action(
            entity_id, "Away shutdown", "active" if active else "cleared",
        )], at)

    def snapshot(self, now: datetime) -> list[dict[str, Any]]:
        """Return at most 24 hours of recent entries, newest first."""
        self._prune(now)
        return deepcopy(list(reversed(self._entries)))

    def _start_write(self) -> None:
        if self._task is not None and self._task.done():
            self._task = None
        if self._task is None and self._dirty and self._writable:
            self._task = self._hass.async_create_task(self._write())

    async def _write(self) -> None:
        try:
            while self._dirty:
                self._dirty = False
                data = {"entries": deepcopy(self._entries)}
                await self._store.async_save(data)
                if await self._store.async_load() != data:
                    raise RuntimeError("Action history was not persisted")
                self.error = None
        except Exception as err:
            self._dirty = True
            self.error = f"Action history could not be saved: {err}"
            _LOGGER.exception("Action history could not be saved")
        finally:
            self._task = None

    async def async_flush(self) -> None:
        """Wait for pending writes without changing controller behavior."""
        self._start_write()
        if self._task is not None:
            await asyncio.shield(self._task)
