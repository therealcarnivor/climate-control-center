"""Build control actions from Home Assistant states without executing them."""

from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite
from typing import Any, Mapping

from homeassistant.core import State

from .configuration import AC_START_SETTINGS
from .policy import (
    ACDemand,
    ac_unit_needed,
    boiler_requested,
    calculate_ac_mode,
    effective_ac_mode,
    radiator_allowed,
    radiator_recovery_needed,
)


@dataclass(frozen=True, slots=True)
class Action:
    """One proposed action, or a recovery requiring a delayed operation."""

    entity_id: str
    operation: str
    value: str | float | None = None


@dataclass(slots=True)
class Plan:
    """Proposed actions and conditions that need operator attention."""

    actions: list[Action] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    latches: dict[str, str] = field(default_factory=dict)


def observed_boost_ends(
    configuration: Mapping[str, Any], observations: Mapping[str, Any],
    exclusions: Mapping[str, Any], states: Mapping[str, State],
) -> frozenset[str]:
    """Return pending ends still bound to their timer and exclusion."""
    timers = {
        room[device]: room[boost]
        for room in configuration["rooms"]
        for device, boost in (("radiator", "heat_boost"), ("ac", "ac_boost"))
        if room.get(device) and room.get(boost)
    }
    return frozenset(
        entity_id for entity_id, boost in observations["boosts"].items()
        if entity_id in exclusions
        and boost["timer"] == timers.get(entity_id)
        and boost["state"] == "idle"
        and boost["pending"]
        and boost["pending"]["excluded_at"] == exclusions[entity_id]["created_at"]
        and boost["timer"] in states
        and states[boost["timer"]].state == "idle"
    )


def observed_windows(observations: Mapping[str, Any]) -> tuple[frozenset[str], dict[str, datetime]]:
    """Return persisted resume holds and opening times."""
    windows = observations["windows"]
    return (
        frozenset(entity for entity, record in windows.items() if record["resume_hold"]),
        {
            entity: datetime.fromisoformat(record["opened_at"])
            for entity, record in windows.items() if record["state"] == "on"
        },
    )


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _state(states: Mapping[str, State], entity_id: str | None) -> State | None:
    return states.get(entity_id) if entity_id else None


def _available(state: State | None) -> bool:
    return state is not None and state.state not in ("unknown", "unavailable")


def _boolean_state(
    states: Mapping[str, State], entity_id: str | None, plan: Plan
) -> bool | None:
    state = _state(states, entity_id)
    if state is None or state.state not in ("on", "off"):
        plan.issues.append(f"{entity_id or 'Required entity'} is not on or off")
        return None
    return state.state == "on"


def _timer_active(
    states: Mapping[str, State], entity_id: str | None, plan: Plan
) -> bool | None:
    if not entity_id:
        return False
    state = _state(states, entity_id)
    if state is None or state.state not in ("active", "idle", "paused"):
        plan.issues.append(f"{entity_id} has an unknown timer state")
        return None
    return state.state == "active"


def _mode_action(plan: Plan, entity: State | None, desired: str) -> None:
    if not _available(entity):
        if entity is not None:
            plan.issues.append(f"{entity.entity_id} is unavailable")
        return
    assert entity is not None
    if entity.state != desired:
        plan.actions.append(Action(entity.entity_id, "set_hvac_mode", desired))


def _temperature_action(plan: Plan, entity: State, target: float) -> None:
    if _number(entity.attributes.get("temperature")) != target:
        plan.actions.append(Action(entity.entity_id, "set_temperature", target))


def _ac_start_settings(plan: Plan, entity: State, room: Mapping[str, Any]) -> bool:
    if entity.state != "off":
        return True
    actions = []
    for setting in AC_START_SETTINGS:
        value = room.get(setting)
        if value is None:
            continue
        supported = entity.attributes.get(f"{setting}s")
        if not isinstance(supported, (list, tuple)) or value not in supported:
            plan.issues.append(f"{entity.entity_id}: {setting} {value!r} is not supported")
            return False
        if entity.attributes.get(setting) != value:
            actions.append(Action(entity.entity_id, f"set_{setting}", value))
    # Apply before the off-to-running command so fresh-plan authorization keeps
    # these actions startup-only, even when the mode report arrives immediately.
    plan.actions.extend(actions)
    return True


def away_shutdown_active(
    configuration: Mapping[str, Any], states: Mapping[str, State], now: datetime
) -> bool:
    """Return whether occupancy has continuously been off for five minutes."""
    occupancy = _state(states, configuration.get("occupancy"))
    return bool(
        occupancy is not None and occupancy.state == "off"
        and (now - occupancy.last_changed).total_seconds() >= 300
    )


def build_plan(
    configuration: Mapping[str, Any],
    states: Mapping[str, State],
    *,
    now: datetime,
    excluded: frozenset[str] = frozenset(),
    boost_ended: frozenset[str] = frozenset(),
    manual_overrides: frozenset[str] = frozenset(),
    latches: Mapping[str, str] | None = None,
    window_resume_holds: frozenset[str] = frozenset(),
    window_opened: Mapping[str, datetime] | None = None,
    ac_owners: Mapping[str, Mapping[str, Any]] | None = None,
    manual_modes: Mapping[str, Mapping[str, str]] | None = None,
) -> Plan:
    """Evaluate validated configuration against one consistent state snapshot.

    Exclusion transitions and latch changes must be persisted by the caller.
    No action is performed by this function.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    latches = latches or {}
    plan = Plan()
    rooms = configuration["rooms"]
    radiator_rooms = [room for room in rooms if room.get("radiator")]
    ac_rooms = [room for room in rooms if room.get("ac")]
    if not rooms:
        return plan

    if away_shutdown_active(configuration, states, now):
        for entity_id in [
            room[device] for room in rooms
            for device in ("radiator", "ac") if room.get(device)
        ] + ([configuration["boiler"]] if configuration.get("boiler") else []):
            entity = _state(states, entity_id)
            if entity is None:
                plan.issues.append(f"{entity_id} is missing; away shutdown could not be confirmed")
            else:
                _mode_action(plan, entity, "off")
        return plan

    active_manual: dict[str, str] = {}
    for room in rooms:
        for field, schedule_field in (("radiator", "heating_schedule"), ("ac", "ac_schedule")):
            entity_id = room.get(field)
            manual = (manual_modes or {}).get(entity_id)
            if not manual or manual["schedule"] != configuration.get(schedule_field):
                continue
            schedule = _state(states, manual["schedule"])
            if schedule is None or schedule.state not in ("on", "off"):
                plan.issues.append(f"{entity_id}: manual mode schedule is unavailable")
                continue
            if (
                "until" in manual or "resume_after" in manual
                or schedule.last_changed < datetime.fromisoformat(manual["at"])
            ):
                active_manual[entity_id] = "hold" if manual.get("behavior") == "hold" else manual["mode"]

    occupied = _boolean_state(states, configuration.get("occupancy"), plan)
    if occupied is False:
        occupied = True
    heat_schedule = (
        _boolean_state(states, configuration.get("heating_schedule"), plan)
        if radiator_rooms else None
    )
    ac_schedule = (
        _boolean_state(states, configuration.get("ac_schedule"), plan)
        if ac_rooms else None
    )
    heat_boosts = {
        room["radiator"]: _timer_active(states, room.get("heat_boost"), plan)
        for room in radiator_rooms
    }
    for room in radiator_rooms:
        running_id = room.get("running")
        if running_id:
            running = _state(states, running_id)
            if running is None or running.state not in ("heat", "heating", "idle", "off"):
                plan.issues.append(
                    f"{running_id}: running state unavailable or unknown; "
                    "radiator demand assumed idle and recovery unavailable"
                )
    ac_boosts = {
        room["ac"]: _timer_active(states, room.get("ac_boost"), plan)
        for room in ac_rooms
    }
    for entity_id, boost in {**heat_boosts, **ac_boosts}.items():
        if entity_id in excluded and entity_id in boost_ended and boost is False:
            _mode_action(plan, _state(states, entity_id), "off")

    window_blocked: set[str] = set()
    window_uncertain: set[str] = set()
    window_opened = window_opened or {}
    for room in rooms:
        window_id = room.get("window")
        if not window_id:
            continue
        window = _state(states, window_id)
        devices = [
            (room[device], boosts[room[device]])
            for device, boosts in (("radiator", heat_boosts), ("ac", ac_boosts))
            if room.get(device)
        ]
        if window is None or window.state not in ("on", "off"):
            plan.issues.append(f"{window_id} has an unknown window state")
            window_uncertain.update(entity for entity, _ in devices)
            continue
        for entity_id, boost in devices:
            if entity_id in excluded and boost is not True:
                continue
            opened = min(window.last_changed, window_opened.get(entity_id, window.last_changed))
            if window.state == "on" and (now - opened).total_seconds() >= 300:
                window_blocked.add(entity_id)
                action = Action(entity_id, "set_hvac_mode", "off")
                if action not in plan.actions:
                    _mode_action(plan, _state(states, entity_id), "off")

    groups: dict[str, list[dict[str, Any]]] = {}
    group_config = {item["id"]: item for item in configuration["systems"]}
    for room in ac_rooms:
        key = room.get("ac_system") or room["ac"]
        groups.setdefault(key, []).append(room)

    group_modes: dict[str, str] = {}
    blocked_groups: set[str] = set()
    for key, group in groups.items():
        members = [_state(states, room["ac"]) for room in group]
        if any(member is None or member.state not in ("off", "heat", "cool") for member in members):
            plan.issues.append(f"Multisplit {key}: unit state unavailable; mode cannot be determined")
            blocked_groups.add(key)
            continue
        active = [member for member in members if member is not None and member.state in ("heat", "cool")]
        if not active:
            continue
        owner = (ac_owners or {}).get(key)
        if owner is not None:
            mode = owner["mode"]
            if mode == "unknown":
                plan.issues.append(f"Multisplit {key}: first active unit cannot be determined; review its mode")
                blocked_groups.add(key)
                continue
        else:
            oldest = min(member.last_changed for member in active)
            first_modes = {member.state for member in active if member.last_changed == oldest}
            if len(first_modes) != 1:
                plan.issues.append(f"Multisplit {key}: first active unit cannot be determined; review its mode")
                blocked_groups.add(key)
                continue
            mode = first_modes.pop()
        group_modes[key] = mode
        conflicting = [member for member in active if member.state != mode]
        if conflicting:
            blocked_groups.add(key)
            for member in conflicting:
                if member.entity_id in excluded and ac_boosts[member.entity_id] is not True:
                    plan.issues.append(f"{member.entity_id}: paused unit conflicts with multisplit {key} {mode}")
                    continue
                plan.actions = [
                    action for action in plan.actions
                    if action != Action(member.entity_id, "set_hvac_mode", "off")
                ]
                plan.actions.append(Action(member.entity_id, "multisplit_conflict_off", mode))

    if ac_rooms and occupied is not None and ac_schedule is not None:
        outdoor = _state(states, configuration.get("outdoor"))
        weather = _state(states, configuration.get("weather"))
        outdoor_temp = _number(outdoor.state) if _available(outdoor) else None
        if outdoor_temp is None and _available(weather):
            assert weather is not None
            outdoor_temp = _number(weather.attributes.get("temperature"))
        if outdoor_temp is None:
            outdoor_temp = 15.0
            plan.issues.append("Outdoor temperature unavailable; using cooling safety fallback")
        normal_active = occupied and ac_schedule
        for key, group in groups.items():
            if key in blocked_groups:
                continue
            if ac_schedule:
                for room in group:
                    entity_id = room["ac"]
                    override = _state(states, room.get("override"))
                    if (
                        entity_id in manual_overrides
                        and not (entity_id in excluded and ac_boosts[entity_id] is not True)
                        and override is not None and override.state == "off"
                    ):
                        plan.actions.append(Action(override.entity_id, "turn_on"))
            helper_id = group_config.get(key, {}).get("mode_helper")
            helper = _state(states, helper_id)
            if helper_id and (not _available(helper) or helper.state not in ("heat", "cool", "idle")):
                plan.issues.append(f"{helper_id} has an invalid multisplit mode")
                continue
            latched = helper.state if helper is not None else latches.get(key, "idle")
            if not ac_schedule:
                manual_on = any(active_manual.get(room["ac"]) in ("heat", "cool") for room in group)
                if helper is not None and helper.state != "idle" and key not in group_modes and not manual_on:
                    plan.actions.append(Action(helper.entity_id, "select_option", "idle"))
                if helper is None and key not in group_modes and not manual_on:
                    plan.latches[key] = "idle"
                for room in group:
                    if room["ac"] in excluded and ac_boosts[room["ac"]] is not True:
                        continue
                    override = _state(states, room.get("override"))
                    if (
                        override is not None and override.state == "on"
                        and not any(
                            key in (manual_modes or {}).get(room["ac"], {})
                            for key in ("until", "resume_after")
                        )
                    ):
                        plan.actions.append(Action(override.entity_id, "turn_off"))
                if key not in group_modes:
                    latched = "idle"

            demands: dict[str, ACDemand] = {}
            overrides: dict[str, bool] = {}
            uncertain: set[str] = set()
            for room in group:
                entity_id = room["ac"]
                boost = ac_boosts[entity_id]
                if entity_id in excluded and boost is False:
                    demands[entity_id] = ACDemand(None, None, False)
                    overrides[entity_id] = False
                    continue
                override = _state(states, room.get("override"))
                if room.get("override") and (override is None or override.state not in ("on", "off")):
                    plan.issues.append(f"{room['override']} has an unknown override state")
                    uncertain.add(entity_id)
                overridden = bool(
                    ac_schedule and (
                        entity_id in manual_overrides
                        or override is not None and override.state == "on"
                    )
                )
                if entity_id in active_manual:
                    overridden = True
                    if active_manual[entity_id] in ("heat", "cool"):
                        target_state = _state(states, room.get("ac_target"))
                        if target_state is None or not _available(target_state) or _number(target_state.state) is None:
                            plan.issues.append(f"{entity_id} has an invalid target")
                            uncertain.add(entity_id)
                if entity_id in window_uncertain:
                    uncertain.add(entity_id)
                blocked = entity_id in window_blocked
                if boost is None:
                    uncertain.add(entity_id)
                eligible = (
                    entity_id not in uncertain
                    and (normal_active and entity_id not in excluded or boost is True)
                    and not overridden and not blocked
                    and not (entity_id in window_resume_holds and ac_schedule is not True)
                )
                overrides[entity_id] = overridden
                if not eligible:
                    demands[entity_id] = ACDemand(None, None, False)
                    continue
                sensor = _state(states, room.get("sensor"))
                target_state = _state(states, room.get("ac_target"))
                temperature = _number(sensor.state) if _available(sensor) else None
                target = _number(target_state.state) if _available(target_state) else None
                if temperature is None or target is None:
                    plan.issues.append(f"{entity_id} has an invalid temperature or target")
                    uncertain.add(entity_id)
                demands[entity_id] = ACDemand(temperature, target, entity_id not in uncertain)

            # Unknown unit demand must not select a potentially conflicting mode.
            if uncertain:
                plan.issues.append(f"Multisplit {key} has incomplete inputs")
                continue
            calculated = calculate_ac_mode(list(demands.values()), outdoor_temperature=outdoor_temp)
            mode = effective_ac_mode(calculated, latched=latched, scheduled=normal_active)
            owner_mode = group_modes.get(key)
            manual_requested = {
                active_manual[room["ac"]] for room in group
                if room["ac"] in active_manual
                and active_manual[room["ac"]] in ("heat", "cool")
                and room["ac"] not in excluded
                and room["ac"] not in window_blocked
                and room["ac"] not in window_uncertain
                and not (room["ac"] in window_resume_holds and ac_schedule is not True)
            }
            if owner_mode is None and len(manual_requested) > 1:
                plan.issues.append(f"Multisplit {key}: manual modes conflict; review the equipment")
                continue
            if owner_mode is None and manual_requested:
                mode = next(iter(manual_requested))
                if helper is not None and helper.state != mode:
                    plan.actions.append(Action(helper.entity_id, "select_option", mode))
                elif helper is None:
                    plan.latches[key] = mode
            if owner_mode is not None:
                mode = "heat" if owner_mode == "heat" else "cool"
                if helper is not None and helper.state != mode:
                    plan.actions.append(Action(helper.entity_id, "select_option", mode))
                elif helper is None:
                    plan.latches[key] = mode
            elif normal_active and latched == "idle" and calculated != "idle" and not manual_requested:
                if helper is not None:
                    plan.actions.append(Action(helper.entity_id, "select_option", calculated))
                else:
                    plan.latches[key] = calculated
            for room in group:
                entity_id = room["ac"]
                entity = _state(states, entity_id)
                if entity is None:
                    plan.issues.append(f"{entity_id} is missing")
                    continue
                boost = ac_boosts[entity_id]
                if entity_id in excluded and boost is not True:
                    continue
                if entity_id in window_blocked or entity_id in window_uncertain:
                    continue
                manual_mode = active_manual.get(entity_id)
                if manual_mode is not None:
                    if manual_mode == "hold":
                        continue
                    if manual_mode == "off":
                        _mode_action(plan, entity, "off")
                    elif entity_id in window_resume_holds and ac_schedule is not True:
                        _mode_action(plan, entity, "off")
                    elif owner_mode is not None and owner_mode != manual_mode:
                        plan.issues.append(f"{entity_id}: manual mode conflicts with multisplit {key} {owner_mode}")
                    else:
                        target_state = _state(states, room.get("ac_target"))
                        target = _number(target_state.state) if _available(target_state) else None
                        if target is None:
                            plan.issues.append(f"{entity_id} has an invalid target")
                        elif _available(entity):
                            if _ac_start_settings(plan, entity, room):
                                _mode_action(plan, entity, manual_mode)
                                _temperature_action(plan, entity, target)
                    continue
                if not overrides[entity_id]:
                    demand = demands[entity_id]
                    rounded = ACDemand(
                        demand.temperature,
                        round(demand.target, 1) if demand.target is not None else None,
                        demand.eligible,
                    )
                    needed = ac_unit_needed(rounded, mode=mode, scheduled=normal_active)
                    if needed and _available(entity):
                        target = demands[entity_id].target
                        assert target is not None
                        target = round(target, 1)
                        if not _ac_start_settings(plan, entity, room):
                            continue
                        if entity.state != mode or _number(entity.attributes.get("temperature")) != target:
                            plan.actions.append(Action(entity_id, "set_hvac_mode", mode))
                            plan.actions.append(Action(entity_id, "set_temperature", target))
                    else:
                        _mode_action(plan, entity, "off")

    for room in radiator_rooms:
        entity_id = room["radiator"]
        entity = _state(states, entity_id)
        boost = heat_boosts[entity_id]
        if entity is None:
            plan.issues.append(f"{entity_id} is missing")
            continue
        if entity_id in excluded and boost is not True:
            continue
        if entity_id in window_blocked or entity_id in window_uncertain:
            continue
        if occupied is None or heat_schedule is None or boost is None:
            continue
        target_state = _state(states, room.get("heat_target"))
        target = _number(target_state.state) if _available(target_state) else None
        if target is None:
            plan.issues.append(f"{entity_id} has an invalid target")
            continue
        sensor = _state(states, room.get("sensor"))
        temperature = (
            _number(sensor.state) if room.get("sensor") and _available(sensor)
            else _number(entity.attributes.get("current_temperature")) if not room.get("sensor")
            else None
        )
        ac = _state(states, room.get("ac"))
        group = group_config.get(room.get("ac_system"), {})
        helper = _state(states, group.get("mode_helper"))
        ac_mode = helper.state if helper is not None else latches.get(room.get("ac_system", ""), "idle")
        allowed = radiator_allowed(
            scheduled=occupied and heat_schedule and entity_id not in excluded,
            boosted=boost, occupied=occupied, ac_mode=ac_mode,
            ac_available=_available(ac), temperature=temperature, target=target,
        )
        if entity_id in window_resume_holds and heat_schedule is not True:
            allowed = False
        if not _available(entity):
            plan.issues.append(f"{entity_id} is unavailable")
            continue
        manual_mode = active_manual.get(entity_id)
        if manual_mode is not None:
            if manual_mode == "heat" and not (entity_id in window_resume_holds and heat_schedule is not True):
                _mode_action(plan, entity, "heat")
                _temperature_action(plan, entity, target)
            else:
                _mode_action(plan, entity, "off")
            continue
        running = _state(states, room.get("running"))
        if running is not None and radiator_recovery_needed(
            room_allowed=(occupied and heat_schedule and entity_id not in excluded) or boost,
            allowed=allowed, mode=entity.state, running_state=running.state,
            temperature=temperature, target=target,
            idle_seconds=(now - running.last_changed).total_seconds(),
            mode_seconds=(now - entity.last_changed).total_seconds(),
        ):
            plan.actions.append(Action(entity_id, "recover_radiator"))
        if allowed:
            _mode_action(plan, entity, "heat")
            _temperature_action(plan, entity, target)
        else:
            _mode_action(plan, entity, "off")

    boiler_id = configuration.get("boiler")
    boiler = _state(states, boiler_id)
    if boiler_id:
        if not _available(boiler):
            plan.issues.append(f"{boiler_id} is unavailable")
        else:
            demand = False
            excluded_demand = False
            manual_demand = False
            for room in radiator_rooms:
                entity_id = room["radiator"]
                running_id = room.get("running")
                if running_id:
                    running = _state(states, running_id)
                    activity = running.state if running else None
                else:
                    entity = _state(states, entity_id)
                    activity = entity.attributes.get("hvac_action") if entity is not None and _available(entity) else None
                    if activity not in ("heating", "idle", "off"):
                        plan.issues.append(
                            f"{entity_id}: radiator activity unavailable or unknown; "
                            "radiator demand assumed idle"
                        )
                if activity in ("heat", "heating"):
                    demand = True
                    excluded_demand |= entity_id in excluded
                    manual_demand |= active_manual.get(entity_id) == "heat" and entity_id not in excluded
            known_gate = occupied is not None and heat_schedule is not None and all(
                boost is not None for boost in heat_boosts.values()
            )
            requested = boiler_requested(
                scheduled=bool(occupied and heat_schedule),
                any_boosted=any(boost is True for boost in heat_boosts.values()),
                radiator_demand=demand, excluded_radiator_demand=excluded_demand or manual_demand,
            )
            if requested:
                _mode_action(plan, boiler, "heat")
            elif not demand or known_gate:
                _mode_action(plan, boiler, "off")
            else:
                plan.issues.append("Boiler schedule or boost state is uncertain; leaving its mode unchanged")
    return plan
