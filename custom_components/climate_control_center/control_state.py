"""Durable transition state for the future equipment controller."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import re
from typing import Any, Mapping
from uuid import uuid4

from homeassistant.core import CoreState, HomeAssistant, valid_entity_id
from homeassistant.helpers.storage import Store


def _entity(value: Any, domain: str) -> str:
    if not isinstance(value, str) or not valid_entity_id(value) or not value.startswith(f"{domain}."):
        raise ValueError(f"Expected a valid {domain} entity ID")
    return value


def _time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Invalid transition timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Transition timestamps must include a timezone")
    return parsed.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Transition timestamps must include a timezone")
    return value.astimezone(timezone.utc).isoformat()


def _validate(data: Any) -> dict[str, Any]:
    if isinstance(data, dict) and set(data) == {"boosts", "manual_ac", "latches"}:
        data = {**data, "windows": {}}
    if isinstance(data, dict) and set(data) == {"boosts", "manual_ac", "latches", "windows"}:
        data = {**data, "ac_owners": {}}
    if not isinstance(data, dict) or set(data) != {"boosts", "manual_ac", "latches", "windows", "ac_owners"}:
        raise ValueError("Invalid stored controller state")
    if any(not isinstance(data[key], dict) for key in data):
        raise ValueError("Invalid stored controller state")
    for entity_id, record in data["boosts"].items():
        _entity(entity_id, "climate")
        if not isinstance(record, dict) or set(record) != {"timer", "state", "observed_at", "pending", "review"}:
            raise ValueError("Invalid stored boost state")
        _entity(record["timer"], "timer")
        if record["state"] not in ("active", "paused", "idle"):
            raise ValueError("Invalid stored boost state")
        _time(record["observed_at"])
        pending = record["pending"]
        if pending is not None:
            if not isinstance(pending, dict) or set(pending) != {"id", "excluded_at", "ended_at"}:
                raise ValueError("Invalid pending boost end")
            if not isinstance(pending["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", pending["id"]):
                raise ValueError("Invalid pending boost end ID")
            if (
                record["state"] != "idle"
                or not _time(pending["excluded_at"]) <= _time(pending["ended_at"]) <= _time(record["observed_at"])
            ):
                raise ValueError("Boost end predates the exclusion")
        review = record["review"]
        if review is not None:
            if not isinstance(review, dict) or set(review) != {"excluded_at", "observed_at"}:
                raise ValueError("Invalid boost review")
            if (
                record["state"] != "idle" or pending is not None
                or not _time(review["excluded_at"]) <= _time(review["observed_at"]) <= _time(record["observed_at"])
            ):
                raise ValueError("Invalid boost review")
    for entity_id, timestamp in data["manual_ac"].items():
        _entity(entity_id, "climate")
        _time(timestamp)
    for entity_id, window in data["windows"].items():
        _entity(entity_id, "climate")
        if not isinstance(window, dict) or set(window) != {
            "sensor", "schedule", "state", "opened_at", "observed_at", "resume_hold",
        }:
            raise ValueError("Invalid stored window state")
        _entity(window["sensor"], "binary_sensor")
        _entity(window["schedule"], "schedule")
        if window["state"] not in ("on", "off") or type(window["resume_hold"]) is not bool:
            raise ValueError("Invalid stored window state")
        observed_at = _time(window["observed_at"])
        if window["state"] == "on":
            if window["opened_at"] is None or _time(window["opened_at"]) > observed_at:
                raise ValueError("Invalid window opening time")
        elif window["opened_at"] is not None:
            raise ValueError("Invalid window opening time")
    for key, owner in data["ac_owners"].items():
        if not isinstance(key, str) or not key or not isinstance(owner, dict) or set(owner) != {
            "members", "mode", "leader",
        }:
            raise ValueError("Invalid multisplit ownership")
        members = owner["members"]
        if not isinstance(members, list) or not members or len(members) != len(set(members)):
            raise ValueError("Invalid multisplit ownership")
        for member in members:
            _entity(member, "climate")
        if owner["mode"] not in ("heat", "cool", "unknown") or (
            owner["mode"] == "unknown" and owner["leader"] is not None
            or owner["mode"] != "unknown" and owner["leader"] not in members
        ):
            raise ValueError("Invalid multisplit ownership")
    for key, latch in data["latches"].items():
        if not isinstance(key, str) or not key or not isinstance(latch, dict) or set(latch) != {"members", "mode", "source"}:
            raise ValueError("Invalid stored multisplit latch")
        if latch["mode"] not in ("heat", "cool", "idle") or not isinstance(latch["members"], list):
            raise ValueError("Invalid stored multisplit latch")
        members = latch["members"]
        if not members:
            raise ValueError("Invalid stored multisplit members")
        for member in members:
            _entity(member, "climate")
        if len(members) != len(set(members)):
            raise ValueError("Invalid stored multisplit members")
        if latch["source"] is not None:
            _entity(latch["source"], "input_select")
    return deepcopy(data)


class ControlStateStore:
    """Persist inputs that cannot be reconstructed from current states alone."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.control_state", atomic_writes=True
        )
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] | None = None

    async def async_load(self) -> dict[str, Any]:
        """Reload and validate state; a failed reload disables later updates."""
        async with self._lock:
            self._data = None
            data = await self._store.async_load()
            self._data = _validate(data if data is not None else {
                "boosts": {}, "manual_ac": {}, "latches": {}, "windows": {}, "ac_owners": {},
            })
            return deepcopy(self._data)

    def _loaded(self) -> dict[str, Any]:
        if self._data is None:
            raise RuntimeError("Controller state must be loaded first")
        return deepcopy(self._data)

    async def _save(self, data: dict[str, Any]) -> None:
        data = _validate(data)
        if self._hass.state is CoreState.stopping:
            raise RuntimeError("Cannot save controller state while Home Assistant is stopping")
        self._data = None
        await self._store.async_save(data)
        if self._hass.state is CoreState.stopping or await self._store.async_load() != data:
            raise RuntimeError("Controller state was not persisted")
        self._data = data

    async def async_snapshot(self) -> dict[str, Any]:
        """Return a detached copy of the last successfully persisted state."""
        async with self._lock:
            return self._loaded()

    async def async_observe_boost(
        self, entity_id: str, timer_id: str, state: str, *, observed_at: datetime,
        excluded_at: datetime | None, observed_end: bool = False,
    ) -> bool:
        """Record a timer observation; return whether restart inference is uncertain."""
        _entity(entity_id, "climate")
        _entity(timer_id, "timer")
        if state not in ("active", "paused", "idle") or (observed_end and state != "idle"):
            raise ValueError("Invalid boost observation")
        at = _timestamp(observed_at)
        exclusion = _timestamp(excluded_at) if excluded_at is not None else None
        async with self._lock:
            data = self._loaded()
            previous = data["boosts"].get(entity_id)
            if previous and previous["timer"] == timer_id and _time(previous["observed_at"]) >= _time(at):
                return False
            if previous and previous["timer"] != timer_id:
                previous = None
            pending = previous["pending"] if previous else None
            review = previous["review"] if previous else None
            if pending and (pending["excluded_at"] != exclusion or state != "idle"):
                pending = None
            if review and (review["excluded_at"] != exclusion or state != "idle"):
                review = None
            was_running = previous is not None and previous["state"] in ("active", "paused")
            eligible = exclusion is not None and _time(exclusion) < _time(at)
            inferred = state == "idle" and was_running and not observed_end
            uncertain = bool(
                inferred and eligible and _time(exclusion) >= _time(previous["observed_at"])
                or observed_end and exclusion is not None and _time(exclusion) == _time(at)
            )
            if eligible and state == "idle" and (observed_end or (inferred and not uncertain)):
                pending = {"id": uuid4().hex, "excluded_at": exclusion, "ended_at": at}
                review = None
            elif uncertain:
                review = {"excluded_at": exclusion, "observed_at": at}
            data["boosts"][entity_id] = {
                "timer": timer_id, "state": state, "observed_at": at,
                "pending": pending, "review": review,
            }
            await self._save(data)
            return uncertain

    async def async_acknowledge_boost(self, entity_id: str, pending_id: str) -> bool:
        """Acknowledge only the exact pending end that was handled."""
        _entity(entity_id, "climate")
        async with self._lock:
            data = self._loaded()
            record = data["boosts"].get(entity_id)
            if not record or not record["pending"] or record["pending"]["id"] != pending_id:
                return False
            record["pending"] = None
            await self._save(data)
            return True

    async def async_record_manual_change(
        self, entity_id: str, *, occurred_at: datetime, is_ac: bool
    ) -> None:
        """Record an AC change and discard older pending boost-end decisions."""
        _entity(entity_id, "climate")
        at = _timestamp(occurred_at)
        async with self._lock:
            data = self._loaded()
            previous = data["manual_ac"].get(entity_id)
            changed = False
            if is_ac and (previous is None or _time(at) > _time(previous)):
                data["manual_ac"][entity_id] = at
                changed = True
            boost = data["boosts"].get(entity_id)
            if boost:
                for field, timestamp in (("pending", "ended_at"), ("review", "observed_at")):
                    if boost[field] and _time(boost[field][timestamp]) <= _time(at):
                        boost[field] = None
                        changed = True
            if changed:
                await self._save(data)

    async def async_observe_multisplit(self, key: str, members: Mapping[str, str | None]) -> None:
        """Track an occupied multisplit's first known mode until all units stop."""
        if not isinstance(key, str) or not key or not members:
            raise ValueError("Invalid multisplit observation")
        for entity_id in members:
            _entity(entity_id, "climate")
        async with self._lock:
            data = self._loaded()
            previous = data["ac_owners"].get(key)
            member_ids = sorted(members)
            if previous and previous["members"] != member_ids:
                previous = None
            active = sorted(entity for entity, state in members.items() if state in ("heat", "cool"))
            uncertain = any(state not in ("off", "heat", "cool") for state in members.values())
            if not active and not uncertain:
                if key in data["ac_owners"]:
                    del data["ac_owners"][key]
                    await self._save(data)
                return
            mode = previous["mode"] if previous else "unknown"
            leader = previous["leader"] if previous else None
            if mode != "unknown" and len(active) == 1 and active[0] == leader and not uncertain:
                mode = members[leader]
            elif mode == "unknown" and active and not uncertain:
                modes = {members[entity] for entity in active}
                if len(modes) == 1:
                    mode = modes.pop()
                    leader = active[0]
            record = {"members": member_ids, "mode": mode, "leader": leader}
            if data["ac_owners"].get(key) != record:
                data["ac_owners"][key] = record
                await self._save(data)

    async def async_observe_window(
        self, entity_id: str, sensor_id: str, schedule_id: str, state: str, *,
        at: datetime, changed_at: datetime, schedule_state: str | None,
        device_on: bool = False, baseline: bool = False,
    ) -> None:
        """Track openings and inhibit an unscheduled restart after window protection."""
        _entity(entity_id, "climate")
        _entity(sensor_id, "binary_sensor")
        _entity(schedule_id, "schedule")
        if state not in ("on", "off") or schedule_state not in ("on", "off", None):
            raise ValueError("Invalid window observation")
        observed = _timestamp(at)
        changed = _timestamp(changed_at)
        if _time(changed) > _time(observed):
            raise ValueError("Window change follows observation")
        async with self._lock:
            data = self._loaded()
            previous = data["windows"].get(entity_id)
            if previous and (
                previous["sensor"] != sensor_id or previous["schedule"] != schedule_id
            ):
                previous = None
            if previous and _time(previous["observed_at"]) > _time(observed):
                return
            hold = previous["resume_hold"] if previous else False
            opened_at = None
            if state == "on":
                opened_at = changed
                if previous and previous["state"] == "on":
                    opened_at = min(opened_at, previous["opened_at"], key=_time)
            elif previous and previous["state"] == "on":
                hold |= baseline or (_time(changed) - _time(previous["opened_at"])).total_seconds() >= 300
            if state == "off" and schedule_state == "on" and device_on:
                hold = False
            record = {
                "sensor": sensor_id, "schedule": schedule_id, "state": state,
                "opened_at": opened_at, "observed_at": observed, "resume_hold": hold,
            }
            if data["windows"].get(entity_id) != record:
                data["windows"][entity_id] = record
                await self._save(data)

    async def async_clear_manual_ac(self, entity_id: str, *, observed_at: datetime) -> bool:
        """Clear an override only if no newer user change has occurred."""
        _entity(entity_id, "climate")
        at = _timestamp(observed_at)
        async with self._lock:
            data = self._loaded()
            previous = data["manual_ac"].get(entity_id)
            if previous is None or _time(previous) >= _time(at):
                return False
            del data["manual_ac"][entity_id]
            await self._save(data)
            return True

    async def async_set_latch(
        self, key: str, members: list[str], mode: str, *, source: str | None = None
    ) -> None:
        """Persist a multisplit latch bound to its exact member set."""
        if not isinstance(key, str) or not key or mode not in ("idle", "heat", "cool"):
            raise ValueError("Invalid multisplit latch")
        if not members:
            raise ValueError("Invalid multisplit members")
        for member in members:
            _entity(member, "climate")
        if len(members) != len(set(members)):
            raise ValueError("Invalid multisplit members")
        if source is not None:
            _entity(source, "input_select")
        async with self._lock:
            data = self._loaded()
            latch = {"members": sorted(members), "mode": mode, "source": source}
            if data["latches"].get(key) != latch:
                data["latches"][key] = latch
                await self._save(data)

    async def async_latches(self, groups: Mapping[str, list[str]]) -> dict[str, str]:
        """Return only latches whose group membership is unchanged."""
        async with self._lock:
            data = self._loaded()
            return {
                key: latch["mode"] for key, members in groups.items()
                if (latch := data["latches"].get(key)) is not None
                and latch["members"] == sorted(members)
                and latch["source"] is None
            }

    async def async_reconcile_configuration(self, configuration: Mapping[str, Any]) -> None:
        """Drop observations belonging to removed or reassigned devices."""
        timers: dict[str, str] = {}
        ac_devices: set[str] = set()
        groups: dict[str, list[str]] = {}
        helpers = {system["id"]: system.get("mode_helper") for system in configuration["systems"]}
        windows: dict[str, tuple[str, str]] = {}
        for room in configuration["rooms"]:
            for device, boost in (("radiator", "heat_boost"), ("ac", "ac_boost")):
                if room.get(device) and room.get(boost):
                    timers[room[device]] = room[boost]
                schedule = configuration.get("heating_schedule" if device == "radiator" else "ac_schedule")
                if room.get(device) and room.get("window") and schedule:
                    windows[room[device]] = (room["window"], schedule)
            if room.get("ac"):
                entity_id = room["ac"]
                ac_devices.add(entity_id)
                key = room.get("ac_system") or entity_id
                groups.setdefault(key, []).append(entity_id)
        async with self._lock:
            data = self._loaded()
            boosts = {
                entity_id: record for entity_id, record in data["boosts"].items()
                if timers.get(entity_id) == record["timer"]
            }
            manual = {
                entity_id: timestamp for entity_id, timestamp in data["manual_ac"].items()
                if entity_id in ac_devices
            }
            latches = {
                key: latch for key, latch in data["latches"].items()
                if key in groups and latch["members"] == sorted(groups[key])
                and latch["source"] == helpers.get(key)
            }
            window_states = {
                entity_id: record for entity_id, record in data["windows"].items()
                if windows.get(entity_id) == (record["sensor"], record["schedule"])
            }
            owners = {
                key: owner for key, owner in data["ac_owners"].items()
                if key in groups and owner["members"] == sorted(groups[key])
            }
            if (boosts != data["boosts"] or manual != data["manual_ac"]
                    or latches != data["latches"] or window_states != data["windows"]
                    or owners != data["ac_owners"]):
                await self._save({
                    "boosts": boosts, "manual_ac": manual, "latches": latches,
                    "windows": window_states, "ac_owners": owners,
                })
