"""Persistent, validated configuration for the future controller."""

import asyncio
from copy import deepcopy
from datetime import date
from math import isfinite
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from homeassistant.core import CoreState, HomeAssistant, valid_entity_id
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .configuration import AC_START_SETTINGS, validate_configuration


class ConfigurationConflict(ValueError):
    """The configuration was changed since it was read."""


class ConfigurationStore:
    """Keep configuration updates serialized and reject stale edits."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.configuration", atomic_writes=True
        )
        self._lock = asyncio.Lock()
        self._snapshot: dict[str, Any] | None = None

    async def async_load(self) -> dict[str, Any]:
        """Load and validate persisted settings; never operate equipment."""
        async with self._lock:
            self._snapshot = None
            data = await self._store.async_load()
            if data is None:
                snapshot = {"revision": 0, "configuration": validate_configuration({})}
            else:
                if (
                    not isinstance(data, dict)
                    or set(data) != {"revision", "configuration"}
                    or type(data["revision"]) is not int
                    or data["revision"] < 1
                ):
                    raise ValueError("Invalid stored climate configuration")
                snapshot = {
                    "revision": data["revision"],
                    "configuration": validate_configuration(data["configuration"]),
                }
            self._snapshot = snapshot
            return deepcopy(snapshot)

    async def async_save(self, configuration: Any, revision: int) -> dict[str, Any]:
        """Save a validated edit only if its revision is current."""
        async with self._lock:
            if self._snapshot is None:
                raise RuntimeError("Climate configuration must be loaded before saving")
            if type(revision) is not int or revision != self._snapshot["revision"]:
                raise ConfigurationConflict("Climate configuration changed; reload before saving")
            if self._hass.state is CoreState.stopping:
                raise RuntimeError("Cannot save climate configuration while Home Assistant is stopping")
            snapshot = {
                "revision": revision + 1,
                "configuration": validate_configuration(configuration),
            }
            self._snapshot = None
            await self._store.async_save(snapshot)
            # Store logs some write failures instead of raising them.
            if (
                self._hass.state is CoreState.stopping
                or await self._store.async_load() != snapshot
            ):
                raise RuntimeError("Climate configuration was not persisted")
            self._snapshot = snapshot
            return deepcopy(snapshot)


class AutomationSelectionStore:
    """Persist explicitly selected handover automations independently of control."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.automation_selection", atomic_writes=True
        )
        self._lock = asyncio.Lock()

    @staticmethod
    def _validate(data: Any) -> dict[str, Any]:
        if (
            not isinstance(data, dict) or set(data) != {"revision", "automations"}
            or type(data["revision"]) is not int or data["revision"] < 0
            or not isinstance(data["automations"], list)
            or not all(
                isinstance(item, str) and valid_entity_id(item) and item.startswith("automation.")
                for item in data["automations"]
            )
            or len(set(data["automations"])) != len(data["automations"])
        ):
            raise ValueError("Invalid saved automation selection")
        return deepcopy(data)

    async def _load(self) -> dict[str, Any]:
        path = Path(self._store.path)
        existing = await self._hass.async_add_executor_job(
            lambda: path.exists() or any(path.parent.glob(f"{path.name}.corrupt.*"))
        )
        data = await self._store.async_load()
        if data is None and existing:
            raise ValueError("Saved automation selection is missing or corrupt; restore it before continuing")
        return self._validate(data if data is not None else {"revision": 0, "automations": []})

    async def async_load(self) -> dict[str, Any]:
        """Return the saved choices without changing automations."""
        async with self._lock:
            return await self._load()

    async def async_save(self, automations: list[str], revision: int) -> dict[str, Any]:
        """Save explicitly selected automations, rejecting stale edits."""
        async with self._lock:
            current = await self._load()
            if type(revision) is not int or revision != current["revision"]:
                raise ConfigurationConflict("Automation selection changed; reopen setup")
            if self._hass.state is CoreState.stopping:
                raise RuntimeError("Cannot save automation selection while Home Assistant is stopping")
            result = self._validate({"revision": revision + 1, "automations": automations})
            await self._store.async_save(result)
            if self._hass.state is CoreState.stopping or await self._store.async_load() != result:
                raise RuntimeError("Automation selection was not persisted")
            return deepcopy(result)


class HandoverStore:
    """Persist whether an equipment handover may need recovery."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.handover", atomic_writes=True
        )
        self._lock = asyncio.Lock()
        self._record: dict[str, Any] | None = None

    @staticmethod
    def _validate_ac_settings(settings: Any) -> None:
        if not isinstance(settings, dict) or not settings:
            raise ValueError("Invalid stored AC settings")
        for entity_id, values in settings.items():
            if (
                not isinstance(entity_id, str) or not valid_entity_id(entity_id)
                or not entity_id.startswith("climate.")
                or not isinstance(values, dict) or not values
                or set(values) - set(AC_START_SETTINGS)
                or any(not isinstance(value, str) or not value.strip() for value in values.values())
            ):
                raise ValueError("Invalid stored AC settings")

    @staticmethod
    def _validate(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict) or type(data.get("active")) is not bool:
            raise ValueError("Invalid stored handover state")
        if "ac_settings" in data:
            HandoverStore._validate_ac_settings(data["ac_settings"])
        if not data["active"]:
            if set(data) - {"active", "ac_settings"}:
                raise ValueError("Invalid stored handover state")
        else:
            required = {"active", "revision", "legacy"}
            if not required <= set(data) or set(data) - required - {
                "pending_recovery", "migration_pending", "configuration_pending",
                "original_automation_states", "restoration_pending", "pending_targets",
                "pending_modes", "manual_modes", "ac_settings",
            }:
                raise ValueError("Invalid stored handover state")
            legacy = data["legacy"]
            if (
                type(data["revision"]) is not int or data["revision"] < 0
                or not isinstance(legacy, list)
                or not all(
                    isinstance(item, str) and valid_entity_id(item)
                    and item.startswith("automation.") for item in legacy
                )
                or len(set(legacy)) != len(legacy)
            ):
                raise ValueError("Invalid stored handover state")
            if "original_automation_states" in data and (
                not isinstance(data["original_automation_states"], dict)
                or set(data["original_automation_states"]) != set(legacy)
                or any(state not in ("on", "off") for state in data["original_automation_states"].values())
            ):
                raise ValueError("Invalid original automation states")
            if "restoration_pending" in data and data["restoration_pending"] is not True:
                raise ValueError("Invalid pending automation restoration")
            if "migration_pending" in data and data["migration_pending"] is not True:
                raise ValueError("Invalid pending automation migration")
            if "configuration_pending" in data and (
                type(data["configuration_pending"]) is not int
                or data["configuration_pending"] != data["revision"] + 1
            ):
                raise ValueError("Invalid pending configuration change")
            if "pending_recovery" in data and (
                not isinstance(data["pending_recovery"], str)
                or not valid_entity_id(data["pending_recovery"])
                or not data["pending_recovery"].startswith("climate.")
            ):
                raise ValueError("Invalid pending radiator recovery")
            if "pending_targets" in data:
                pending = data["pending_targets"]
                if not isinstance(pending, dict) or not pending:
                    raise ValueError("Invalid pending target changes")
                for entity_id, target in pending.items():
                    if (
                        not isinstance(entity_id, str) or not valid_entity_id(entity_id)
                        or not entity_id.startswith(("input_number.", "number."))
                        or not isinstance(target, dict) or set(target) not in (
                            {"value", "at"}, {"value", "at", "source"},
                        )
                        or type(target["value"]) not in (int, float) or not isfinite(target["value"])
                        or not isinstance(target["at"], str)
                        or (at := dt_util.parse_datetime(target["at"])) is None
                        or at.tzinfo is None
                        or ("source" in target and (
                            not isinstance(target["source"], str)
                            or not valid_entity_id(target["source"])
                            or not target["source"].startswith("climate.")
                        ))
                    ):
                        raise ValueError("Invalid pending target change")
            for key in ("pending_modes", "manual_modes"):
                if key not in data:
                    continue
                modes = data[key]
                if not isinstance(modes, dict) or not modes:
                    raise ValueError("Invalid outside mode changes")
                for entity_id, mode in modes.items():
                    if (
                        not isinstance(entity_id, str) or not valid_entity_id(entity_id)
                        or not entity_id.startswith("climate.")
                        or not isinstance(mode, dict) or set(mode) not in (
                            (
                                {"mode", "schedule", "at"}, {"mode", "schedule", "at", "boot"},
                                {"mode", "schedule", "at", "boot", "until"},
                                {"mode", "schedule", "at", "boot", "behavior"},
                                {"mode", "schedule", "at", "boot", "until", "behavior"},
                                {"mode", "schedule", "at", "boot", "resume_after", "resume_timezone"},
                            )
                            if key == "manual_modes" else ({"mode", "schedule", "at"},)
                        )
                        or mode["mode"] not in (("off", "heat", "cool", "on") if key == "pending_modes" else ("off", "heat", "cool"))
                        or not isinstance(mode["schedule"], str)
                        or not valid_entity_id(mode["schedule"]) or not mode["schedule"].startswith("schedule.")
                        or not isinstance(mode["at"], str)
                        or (at := dt_util.parse_datetime(mode["at"])) is None or at.tzinfo is None
                        or ("boot" in mode and (
                            not isinstance(mode["boot"], str) or len(mode["boot"]) != 32
                            or any(char not in "0123456789abcdef" for char in mode["boot"])
                        ))
                        or ("until" in mode and (
                            not isinstance(mode["until"], str)
                            or (until := dt_util.parse_datetime(mode["until"])) is None
                            or until.tzinfo is None or until <= at
                        ))
                        or ("behavior" in mode and mode["behavior"] != "hold")
                    ):
                        raise ValueError("Invalid outside mode change")
                    if key == "manual_modes" and "resume_after" in mode:
                        if (
                            mode["mode"] != "off"
                            or not isinstance(mode["resume_after"], str)
                            or not isinstance(mode["resume_timezone"], str)
                        ):
                            raise ValueError("Invalid outside mode change")
                        try:
                            if date.fromisoformat(mode["resume_after"]).isoformat() != mode["resume_after"]:
                                raise ValueError("Invalid outside mode change")
                            zone = ZoneInfo(mode["resume_timezone"])
                            if date.fromisoformat(mode["resume_after"]) <= at.astimezone(zone).date():
                                raise ValueError("Invalid outside mode change")
                        except (ValueError, ZoneInfoNotFoundError) as err:
                            raise ValueError("Invalid outside mode change") from err
        return deepcopy(data)

    async def async_load(self) -> dict[str, Any]:
        """Load a handover record without enabling equipment control."""
        async with self._lock:
            self._record = None
            path = Path(self._store.path)
            existing = await self._hass.async_add_executor_job(
                lambda: path.exists() or any(path.parent.glob(f"{path.name}.corrupt.*"))
            )
            data = await self._store.async_load()
            if data is None and existing:
                raise ValueError("Stored handover state is missing or corrupt; restore it before continuing")
            self._record = self._validate(data if data is not None else {"active": False})
            return deepcopy(self._record)

    async def async_snapshot(self) -> dict[str, Any]:
        """Return the last verified handover record."""
        async with self._lock:
            if self._record is None:
                raise RuntimeError("Handover state must be loaded first")
            return deepcopy(self._record)

    async def _save(self, record: dict[str, Any]) -> None:
        record = self._validate(record)
        if self._record is None:
            raise RuntimeError("Handover state must be loaded first")
        if self._hass.state not in (CoreState.starting, CoreState.running):
            raise RuntimeError("Cannot save handover state while Home Assistant is stopping")
        self._record = None
        await self._store.async_save(record)
        if (
            self._hass.state not in (CoreState.starting, CoreState.running)
            or await self._store.async_load() != record
        ):
            raise RuntimeError("Handover state was not persisted")
        self._record = record

    async def async_arm(
        self, legacy: tuple[str, ...], revision: int, *, migration_pending: bool = False,
        original_automation_states: dict[str, str] | None = None,
    ) -> None:
        """Record the handover before enabling equipment control."""
        async with self._lock:
            if self._record is None:
                raise RuntimeError("Handover state must be loaded first")
            if self._record["active"]:
                raise ValueError("An earlier handover requires review")
            record = {"active": True, "legacy": list(legacy), "revision": revision}
            if self._record.get("ac_settings"):
                record["ac_settings"] = deepcopy(self._record["ac_settings"])
            if migration_pending:
                record["migration_pending"] = True
            if original_automation_states is not None:
                record["original_automation_states"] = original_automation_states
            await self._save(record)

    async def async_mark_restoration(self) -> None:
        """Prevent automatic control recovery while restoring automations."""
        async with self._lock:
            if self._record is None or not self._record["active"]:
                raise ValueError("An active handover is required")
            if not self._record.get("restoration_pending"):
                await self._save({**self._record, "restoration_pending": True})

    async def async_set_pending_targets(self, targets: dict[str, dict[str, Any]]) -> None:
        """Persist unresolved outside target changes before other equipment actions."""
        async with self._lock:
            if self._record is None or not self._record["active"]:
                raise RuntimeError("An active handover is required")
            record = {key: value for key, value in self._record.items() if key != "pending_targets"}
            if targets:
                record["pending_targets"] = deepcopy(targets)
            if record != self._record:
                await self._save(record)

    async def async_set_ac_settings(self, settings: dict[str, dict[str, str]]) -> None:
        """Persist outside AC settings retained for setup fields left unchanged."""
        async with self._lock:
            if self._record is None or not self._record["active"]:
                raise RuntimeError("An active handover is required")
            record = {key: value for key, value in self._record.items() if key != "ac_settings"}
            if settings:
                record["ac_settings"] = deepcopy(settings)
            if record != self._record:
                await self._save(record)

    async def async_set_mode_state(
        self, pending: dict[str, dict[str, str]], manual: dict[str, dict[str, str]],
    ) -> None:
        """Persist pending requests and confirmed manual modes together."""
        async with self._lock:
            if self._record is None or not self._record["active"]:
                raise RuntimeError("An active handover is required")
            record = {
                key: value for key, value in self._record.items()
                if key not in ("pending_modes", "manual_modes")
            }
            if pending:
                record["pending_modes"] = deepcopy(pending)
            if manual:
                record["manual_modes"] = deepcopy(manual)
            if record != self._record:
                await self._save(record)

    async def async_finish_migration(self) -> None:
        """Record that confirmed automations have stopped."""
        async with self._lock:
            if self._record is None or not self._record.get("migration_pending"):
                raise ValueError("No automation migration is pending")
            await self._save({key: value for key, value in self._record.items() if key != "migration_pending"})

    async def async_mark_migration_review(self) -> None:
        """Require review if conditions changed while completing migration."""
        async with self._lock:
            if self._record is None or not self._record["active"]:
                raise ValueError("An active handover is required")
            await self._save({**self._record, "migration_pending": True})

    async def async_mark_configuration(self, previous: int) -> None:
        """Record an intended active configuration change before saving it."""
        async with self._lock:
            if (
                self._record is None or not self._record["active"]
                or self._record["revision"] != previous
                or self._record.get("migration_pending") or self._record.get("pending_recovery")
                or self._record.get("configuration_pending")
            ):
                raise ValueError("The recorded handover cannot be updated")
            await self._save({**self._record, "configuration_pending": previous + 1})

    async def async_finish_configuration(self, revision: int) -> None:
        """Complete a verified configuration change."""
        async with self._lock:
            if self._record is None or self._record.get("configuration_pending") != revision:
                raise ValueError("The recorded configuration change no longer matches")
            record = {key: value for key, value in self._record.items() if key != "configuration_pending"}
            await self._save({**record, "revision": revision})

    async def async_disarm(self) -> None:
        """Record that this controller has fully stopped."""
        async with self._lock:
            record = {"active": False}
            if self._record and self._record.get("ac_settings"):
                record["ac_settings"] = deepcopy(self._record["ac_settings"])
            await self._save(record)

    async def async_mark_recovery(self, entity_id: str) -> None:
        """Record a radiator recovery before its first equipment action."""
        async with self._lock:
            if self._record is None or not self._record["active"]:
                raise RuntimeError("An active handover is required")
            if "pending_recovery" in self._record:
                raise ValueError("A radiator recovery already requires review")
            await self._save({**self._record, "pending_recovery": entity_id})

    async def async_clear_recovery(self, entity_id: str) -> None:
        """Clear a verified or completed radiator recovery."""
        async with self._lock:
            if self._record is None or self._record.get("pending_recovery") != entity_id:
                raise ValueError("The recorded radiator recovery changed")
            record = {key: value for key, value in self._record.items() if key != "pending_recovery"}
            await self._save(record)
