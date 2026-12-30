"""Validation for the shared climate control configuration."""

from math import isfinite
import re
from typing import Any

from .agile_schedule import check_window_conflicts, validate_windows


_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_GLOBAL_ENTITIES = {
    "occupancy": ("input_boolean",),
    "heating_schedule": ("schedule",),
    "ac_schedule": ("schedule",),
    "boiler": ("climate",),
    "outdoor": ("sensor",),
    "weather": ("weather",),
}
_ROOM_ENTITIES = {
    "radiator": ("climate",),
    "heat_target": ("input_number", "number"),
    "heat_boost": ("timer",),
    "running": ("sensor",),
    "ac": ("climate",),
    "ac_target": ("input_number", "number"),
    "ac_boost": ("timer",),
    "sensor": ("sensor",),
    "override": ("input_boolean",),
    "window": ("binary_sensor",),
}
AC_START_SETTINGS = ("fan_mode", "swing_mode", "swing_horizontal_mode")


def _entity(value: Any, domains: tuple[str, ...], field: str) -> str:
    if not isinstance(value, str) or not _ENTITY_ID.fullmatch(value):
        raise ValueError(f"{field} must be a valid entity ID")
    if value.split(".", 1)[0] not in domains:
        raise ValueError(f"{field} must use one of: {', '.join(domains)}")
    return value


def configured_entities(configuration: dict[str, Any]) -> set[str]:
    """Return all entity IDs used by a validated configuration."""
    result = {configuration[key] for key in _GLOBAL_ENTITIES if configuration.get(key)}
    for room in configuration["rooms"]:
        result.update(room[key] for key in _ROOM_ENTITIES if room.get(key))
    result.update(system["mode_helper"] for system in configuration["systems"] if system.get("mode_helper"))
    return result


def validate_configuration(value: Any) -> dict[str, Any]:
    """Validate and normalize dashboard configuration without touching devices."""
    if not isinstance(value, dict):
        raise ValueError("Configuration must be an object")
    allowed = {*_GLOBAL_ENTITIES, "rooms", "systems", "agile"}
    extra = set(value) - allowed
    if extra:
        raise ValueError(f"Unknown configuration fields: {', '.join(sorted(extra))}")
    result: dict[str, Any] = {}
    for key, domains in _GLOBAL_ENTITIES.items():
        if value.get(key) not in (None, ""):
            result[key] = _entity(value[key], domains, key)

    systems = value.get("systems", [])
    if not isinstance(systems, list):
        raise ValueError("systems must be a list")
    result["systems"] = []
    system_ids: set[str] = set()
    helpers: set[str] = set()
    for index, system in enumerate(systems):
        if not isinstance(system, dict) or set(system) - {"id", "name", "mode_helper"}:
            raise ValueError(f"systems[{index}] has invalid fields")
        system_id, name = system.get("id"), system.get("name")
        if not isinstance(system_id, str) or not re.fullmatch(r"[a-z0-9_]+", system_id):
            raise ValueError(f"systems[{index}].id must contain lowercase letters, digits or underscores")
        if system_id in system_ids:
            raise ValueError(f"Duplicate multisplit ID: {system_id}")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"systems[{index}].name is required")
        system_ids.add(system_id)
        item = {"id": system_id, "name": name.strip()}
        if system.get("mode_helper") not in (None, ""):
            helper = _entity(system["mode_helper"], ("input_select",), f"systems[{index}].mode_helper")
            if helper in helpers:
                raise ValueError(f"Multisplit mode helper is used more than once: {helper}")
            helpers.add(helper)
            item["mode_helper"] = helper
        result["systems"].append(item)

    rooms = value.get("rooms", [])
    if not isinstance(rooms, list):
        raise ValueError("rooms must be a list")
    result["rooms"] = []
    devices: set[str] = set()
    for index, room in enumerate(rooms):
        if not isinstance(room, dict) or set(room) - {*_ROOM_ENTITIES, *AC_START_SETTINGS, "name", "area_id", "ac_system"}:
            raise ValueError(f"rooms[{index}] has invalid fields")
        name = room.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"rooms[{index}].name is required")
        item = {"name": name.strip()}
        for key, domains in _ROOM_ENTITIES.items():
            if room.get(key) not in (None, ""):
                item[key] = _entity(room[key], domains, f"rooms[{index}].{key}")
        if not item.get("radiator") and not item.get("ac"):
            raise ValueError(f"rooms[{index}] must have a radiator or AC unit")
        for device_key, target_key in (("radiator", "heat_target"), ("ac", "ac_target")):
            if item.get(device_key) and not item.get(target_key):
                raise ValueError(f"rooms[{index}].{target_key} is required")
            if not item.get(device_key) and item.get(target_key):
                raise ValueError(f"rooms[{index}].{target_key} requires {device_key}")
            if device := item.get(device_key):
                if device in devices or device == result.get("boiler"):
                    raise ValueError(f"Climate device is used more than once: {device}")
                devices.add(device)
        if item.get("ac") and not item.get("sensor"):
            raise ValueError(f"rooms[{index}].sensor is required for AC")
        for field in ("heat_boost", "running"):
            if item.get(field) and not item.get("radiator"):
                raise ValueError(f"rooms[{index}].{field} requires a radiator")
        for field in ("ac_boost", "override"):
            if item.get(field) and not item.get("ac"):
                raise ValueError(f"rooms[{index}].{field} requires AC")
        for field in AC_START_SETTINGS:
            setting = room.get(field)
            if setting in (None, ""):
                continue
            if not isinstance(setting, str) or not setting.strip():
                raise ValueError(f"rooms[{index}].{field} must be a nonempty string")
            if not item.get("ac"):
                raise ValueError(f"rooms[{index}].{field} requires AC")
            item[field] = setting
        if room.get("area_id") not in (None, ""):
            if not isinstance(room["area_id"], str):
                raise ValueError(f"rooms[{index}].area_id must be a string")
            item["area_id"] = room["area_id"]
        if room.get("ac_system") not in (None, ""):
            if not isinstance(room["ac_system"], str) or not item.get("ac") or room["ac_system"] not in system_ids:
                raise ValueError(f"rooms[{index}].ac_system must identify an existing multisplit")
            item["ac_system"] = room["ac_system"]
        result["rooms"].append(item)

    if rooms and not result.get("occupancy"):
        raise ValueError("occupancy is required when areas are configured")
    if any(room.get("radiator") for room in result["rooms"]) and not result.get("heating_schedule"):
        raise ValueError("heating_schedule is required for radiators")
    if any(room.get("ac") for room in result["rooms"]) and not result.get("ac_schedule"):
        raise ValueError("ac_schedule is required for AC units")
    if (agile := _agile(value.get("agile"), result)) is not None:
        result["agile"] = agile
    return result


_AGILE_ENTITIES = {
    "schedule": ("schedule",),
    "current_rates": ("event",),
    "next_rates": ("event",),
}


def _agile(value: Any, configuration: dict[str, Any]) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {
        *_AGILE_ENTITIES, "max_price", "must_have", "must_not_have", "show_comparison",
    }:
        raise ValueError("agile has invalid fields")
    if all(value.get(key) in (None, "", []) for key in value):
        return None
    result: dict[str, Any] = {
        key: _entity(value.get(key), domains, f"agile.{key}")
        for key, domains in _AGILE_ENTITIES.items()
    }
    price = value.get("max_price")
    if type(price) not in (int, float) or not isfinite(price) or not -100 <= price <= 1000:
        raise ValueError("agile.max_price must be a number of pence per kWh")
    result["max_price"] = price
    for field in ("must_have", "must_not_have"):
        result[field] = validate_windows(value.get(field, []), f"agile.{field}")
    check_window_conflicts(result["must_have"], result["must_not_have"])
    show_comparison = value.get("show_comparison", False)
    if type(show_comparison) is not bool:
        raise ValueError("agile.show_comparison must be true or false")
    if show_comparison:
        result["show_comparison"] = True
    if not configuration.get("ac_schedule"):
        raise ValueError("ac_schedule is required for Agile mode fallback")
    if result["schedule"] in (configuration.get("ac_schedule"), configuration.get("heating_schedule")):
        raise ValueError("agile.schedule must be a separate schedule helper")
    if result["current_rates"] == result["next_rates"]:
        raise ValueError("agile current and next day rate entities must differ")
    return result
