"""Persist schedule exclusions without operating climate devices."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from homeassistant.core import CoreState, HomeAssistant, valid_entity_id
from homeassistant.helpers.storage import Store

from .schedule_periods import (
    AmbiguousSchedulePeriod,
    is_observed_period_start,
    next_period_start,
    schedule_signature,
)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")
    return value.astimezone(timezone.utc)


def _entity_id(value: str, domain: str) -> None:
    if not isinstance(value, str) or not valid_entity_id(value) or not value.startswith(f"{domain}."):
        raise ValueError(f"Expected a valid {domain} entity ID")


def _zone(value: str) -> ZoneInfo:
    if not isinstance(value, str) or not value:
        raise ValueError("Invalid exclusion timezone")
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError as err:
        raise ValueError(f"Unknown exclusion timezone: {value}") from err


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Invalid exclusion timestamp")
    return _utc(datetime.fromisoformat(value))


class ExclusionStore:
    """Track temporary exclusions and retain uncertain cases for review."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.exclusions", atomic_writes=True
        )
        self._lock = asyncio.Lock()
        self._records: dict[str, dict[str, Any]] | None = None

    async def async_load(self) -> dict[str, dict[str, Any]]:
        """Load persisted records; invalid data must not enable equipment."""
        async with self._lock:
            self._records = None
            data = await self._store.async_load()
            if data is None:
                records: dict[str, dict[str, Any]] = {}
            elif not isinstance(data, dict) or set(data) != {"exclusions"} or not isinstance(data["exclusions"], dict):
                raise ValueError("Invalid stored schedule exclusions")
            else:
                records = data["exclusions"]
                for entity_id, record in records.items():
                    _entity_id(entity_id, "climate")
                    if not isinstance(record, dict) or set(record) != {
                        "schedule", "created_at", "resume_at", "timezone", "signature", "reason"
                    }:
                        raise ValueError("Invalid stored schedule exclusion")
                    _entity_id(record["schedule"], "schedule")
                    created = _timestamp(record["created_at"])
                    resume = record["resume_at"]
                    if resume is not None and _timestamp(resume) <= created:
                        raise ValueError("Exclusion resume time must follow its creation")
                    _zone(record["timezone"])
                    if (
                        not isinstance(record["signature"], str)
                        or len(record["signature"]) != 64
                        or any(char not in "0123456789abcdef" for char in record["signature"])
                    ):
                        raise ValueError("Invalid exclusion schedule signature")
                    if record["reason"] not in (None, "no_period", "clock_change"):
                        raise ValueError("Invalid exclusion reason")
                    if (resume is None) != (record["reason"] is not None):
                        raise ValueError("Invalid exclusion resume status")
            self._records = deepcopy(records)
            return deepcopy(records)

    async def _save(self, records: dict[str, dict[str, Any]]) -> None:
        if self._hass.state is CoreState.stopping:
            raise RuntimeError("Cannot save exclusions while Home Assistant is stopping")
        self._records = None
        data = {"exclusions": records}
        await self._store.async_save(data)
        if self._hass.state is CoreState.stopping or await self._store.async_load() != data:
            raise RuntimeError("Schedule exclusions were not persisted")
        self._records = deepcopy(records)

    def _loaded(self) -> dict[str, dict[str, Any]]:
        if self._records is None:
            raise RuntimeError("Schedule exclusions must be loaded first")
        return deepcopy(self._records)

    async def async_exclude(
        self,
        entity_id: str,
        schedule_id: str,
        schedule: Mapping[str, Any],
        *,
        timezone_name: str,
        now: datetime,
        agile_start: Callable[[datetime], datetime | None] | None = None,
    ) -> dict[str, Any]:
        """Exclude an entity until its next predictable period."""
        _entity_id(entity_id, "climate")
        _entity_id(schedule_id, "schedule")
        now = _utc(now)
        zone = _zone(timezone_name)
        signature = schedule_signature(schedule)
        reason = None
        try:
            next_start = (
                agile_start(now) if agile_start
                else next_period_start(schedule, after=now, local_timezone=zone)
            )
        except AmbiguousSchedulePeriod:
            next_start = None
            reason = "clock_change"
        if next_start is None and reason is None:
            reason = "no_period"
        record = {
            "schedule": schedule_id,
            "created_at": now.isoformat(),
            "resume_at": next_start.isoformat() if next_start else None,
            "timezone": timezone_name,
            "signature": signature,
            "reason": reason,
        }
        async with self._lock:
            records = self._loaded()
            records[entity_id] = record
            await self._save(records)
        return deepcopy(record)

    async def async_include(self, entity_id: str) -> None:
        """Remove an exclusion when the user explicitly resumes control."""
        _entity_id(entity_id, "climate")
        async with self._lock:
            records = self._loaded()
            if entity_id in records:
                del records[entity_id]
                await self._save(records)

    async def async_clear(self) -> None:
        """Clear all exclusions in one persisted update."""
        async with self._lock:
            if self._loaded():
                await self._save({})

    async def async_reconcile(
        self,
        schedules: Mapping[str, Mapping[str, Any]],
        *,
        device_schedules: Mapping[str, str],
        timezone_name: str,
        now: datetime,
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """Resume expired records only when their original schedule is unchanged."""
        now = _utc(now)
        issues: list[str] = []
        async with self._lock:
            records = self._loaded()
            changed = False
            for entity_id, record in list(records.items()):
                if device_schedules.get(entity_id) != record["schedule"]:
                    issues.append(f"{entity_id}: configured device or schedule changed; review exclusion")
                    continue
                schedule = schedules.get(record["schedule"])
                if schedule is None:
                    issues.append(f"{entity_id}: schedule unavailable; exclusion remains active")
                    continue
                if record["timezone"] != timezone_name or schedule_signature(schedule) != record["signature"]:
                    issues.append(f"{entity_id}: schedule or timezone changed; review exclusion")
                    continue
                if record["resume_at"] is None:
                    issues.append(f"{entity_id}: exclusion has no predictable resume time ({record['reason']})")
                elif now >= _timestamp(record["resume_at"]):
                    del records[entity_id]
                    changed = True
            if changed:
                await self._save(records)
            return deepcopy(records), issues

    async def async_resume(
        self, schedule_id: str, signature: str, *, occurred_at: datetime,
        devices: frozenset[str], timezone_name: str,
    ) -> list[str]:
        """Resume unchanged pauses when a replacement schedule starts a period."""
        occurred_at = _utc(occurred_at)
        async with self._lock:
            records = self._loaded()
            resumed = [
                entity_id for entity_id, record in records.items()
                if record["schedule"] == schedule_id and entity_id in devices
                and occurred_at > _timestamp(record["created_at"])
                and record["timezone"] == timezone_name
                and record["signature"] == signature
            ]
            if resumed:
                for entity_id in resumed:
                    del records[entity_id]
                await self._save(records)
            return resumed

    async def async_observe_period_start(
        self, schedule_id: str, schedule: Mapping[str, Any], *,
        occurred_at: datetime, device_schedules: Mapping[str, str], timezone_name: str,
    ) -> list[str]:
        """Resume only after an observed, verified period start."""
        _entity_id(schedule_id, "schedule")
        occurred_at = _utc(occurred_at)
        zone = _zone(timezone_name)
        signature = schedule_signature(schedule)
        if not is_observed_period_start(schedule, occurred_at=occurred_at, local_timezone=zone):
            return []
        async with self._lock:
            records = self._loaded()
            resumed = [
                entity_id for entity_id, record in records.items()
                if record["schedule"] == schedule_id
                and device_schedules.get(entity_id) == schedule_id
                and occurred_at > _timestamp(record["created_at"])
                and record["timezone"] == timezone_name
                and record["signature"] == signature
            ]
            if resumed:
                for entity_id in resumed:
                    del records[entity_id]
                await self._save(records)
            return resumed
