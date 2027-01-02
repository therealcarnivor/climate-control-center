"""Configuration, simulation, and administrator-controlled handover API."""

from dataclasses import asdict
from datetime import datetime
from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import automation, websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.util import dt as dt_util

from .configuration import AC_START_SETTINGS, configured_entities
from .const import DOMAIN
from .notifications import available_targets, review_required as review_is_required
from .planner import Action, build_plan, observed_boost_ends, observed_windows
from .runtime import RuntimeData
from .schedule_periods import schedule_signature
from .storage import ConfigurationConflict


def register_commands(hass: HomeAssistant) -> None:
    """Register configuration and control WebSocket commands."""
    websocket_api.async_register_command(hass, get_configuration)
    websocket_api.async_register_command(hass, get_dashboard_configuration)
    websocket_api.async_register_command(hass, save_configuration)
    websocket_api.async_register_command(hass, save_automation_selection)
    websocket_api.async_register_command(hass, save_notifications)
    websocket_api.async_register_command(hass, preview_configuration)
    websocket_api.async_register_command(hass, get_action_history)
    websocket_api.async_register_command(hass, set_exclusion)
    websocket_api.async_register_command(hass, clear_exclusions)
    websocket_api.async_register_command(hass, manual_action)
    websocket_api.async_register_command(hass, set_manual_override_end)
    websocket_api.async_register_command(hass, set_live_pause)
    websocket_api.async_register_command(hass, take_control)
    websocket_api.async_register_command(hass, stop_control)
    websocket_api.async_register_command(hass, resume_control)
    websocket_api.async_register_command(hass, review_command)
    websocket_api.async_register_command(hass, recovery_snapshot)
    websocket_api.async_register_command(hass, release_recovery)
    websocket_api.async_register_command(hass, resolve_target)
    websocket_api.async_register_command(hass, get_agile_status)
    websocket_api.async_register_command(hass, generate_agile_schedule)
    websocket_api.async_register_command(hass, set_agile_enabled)


def _runtime(hass: HomeAssistant) -> RuntimeData:
    runtime = hass.data.get(DOMAIN)
    if not isinstance(runtime, RuntimeData):
        raise RuntimeError("Climate Control Center integration is not loaded")
    return runtime


def _control_enabled(runtime: RuntimeData) -> bool:
    return bool(runtime.controller and runtime.controller.enabled)


def _control_status(runtime: RuntimeData) -> dict[str, Any]:
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    return {
        "enabled": controller.enabled,
        "starting": controller.starting,
        "recovery_required": controller.recovery_required,
        "issues": list(controller.issues),
        "last_error": controller.last_error,
        "external_review_required": controller.external_review_required,
        "external_commands": controller.external_commands,
        "pending_targets": controller.pending_targets,
        "pending_modes": controller.pending_modes,
        "recovery_holds": controller.recovery_holds,
    }


def _discover_automations(hass: HomeAssistant, configuration: dict[str, Any]) -> list[dict[str, Any]]:
    """Find possible conflicts, without assuming that a match is an old controller."""
    devices = {
        entity_id for room in configuration["rooms"]
        for field in ("radiator", "ac") if (entity_id := room.get(field))
    }
    if configuration.get("boiler"):
        devices.add(configuration["boiler"])
    references: dict[str, list[str]] = {}
    for entity_id in devices:
        for automation_id in automation.automations_with_entity(hass, entity_id):
            references.setdefault(automation_id, []).append(entity_id)
    aliases = {
        "climate - heating - radiator control",
        "climate - heating - boiler control",
        "climate - ac - multisplit control",
    }
    result = []
    for state in hass.states.async_all("automation"):
        name = state.attributes.get("friendly_name", state.entity_id)
        name_match = isinstance(name, str) and name.casefold().strip() in aliases
        matching_devices = sorted(references.get(state.entity_id, []))
        result.append({
            "entity_id": state.entity_id,
            "name": name,
            "state": state.state,
            "name_match": name_match,
            "devices": matching_devices,
            "candidate": name_match or bool(matching_devices),
        })
    return sorted(result, key=lambda item: (not item["candidate"], item["entity_id"]))


@websocket_api.websocket_command({
    "type": "climate_control_center/manual_action",
    "entity_id": str,
    "operation": str,
    "value": object,
})
@websocket_api.async_response
async def manual_action(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Run an authorized target or boost command without bypassing control."""
    context = connection.context(msg)
    if not connection.user.permissions.check_entity(msg["entity_id"], POLICY_CONTROL):
        raise Unauthorized(context=context)
    controller = _runtime(hass).controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    try:
        await controller.async_manual_action(
            Action(msg["entity_id"], msg["operation"], msg["value"]), context
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_action", str(err))
        return
    connection.send_result(msg["id"], {"completed": True})


@websocket_api.websocket_command({
    "type": "climate_control_center/manual_override_end",
    "entity_id": str,
    "time": vol.Any(str, None),
})
@websocket_api.async_response
async def set_manual_override_end(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Set a one-off end time for an authorized AC override."""
    runtime = _runtime(hass)
    context = connection.context(msg)
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_CONTROL):
        raise Unauthorized(context=context)
    async with runtime.lock:
        configuration = (await runtime.configuration.async_load())["configuration"]
        room = next((item for item in configuration["rooms"] if item.get("ac") == entity_id), None)
        helper = room.get("override") if room else None
    if helper and not connection.user.permissions.check_entity(helper, POLICY_CONTROL):
        raise Unauthorized(context=context)
    if runtime.controller is None:
        raise RuntimeError("Climate controller is not initialized")
    try:
        until = await runtime.controller.async_set_manual_override_end(
            entity_id, msg["time"], expected_helper=helper,
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_override", str(err))
        return
    connection.send_result(msg["id"], {"until": until})


def _agile_start(runtime: RuntimeData, schedule_id: str):
    agile = runtime.agile
    return agile.next_on_start if agile and agile.owns(schedule_id) else None


@websocket_api.websocket_command({"type": "climate_control_center/agile/status"})
@websocket_api.async_response
async def get_agile_status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the generated Agile schedule to users who can read the AC schedule."""
    runtime = _runtime(hass)
    async with runtime.lock:
        configuration = (await runtime.configuration.async_load())["configuration"]
    ac_schedule = configuration.get("ac_schedule")
    if not connection.user.is_admin and not (
        ac_schedule and connection.user.permissions.check_entity(ac_schedule, POLICY_READ)
    ):
        connection.send_result(msg["id"], {"configured": False, "enabled": False})
        return
    connection.send_result(msg["id"], runtime.agile.status() if runtime.agile else {
        "configured": False, "enabled": False,
    })


@websocket_api.websocket_command({"type": "climate_control_center/agile/generate"})
@websocket_api.require_admin
@websocket_api.async_response
async def generate_agile_schedule(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Regenerate the schedule and its helper from the current rates."""
    agile = _runtime(hass).agile
    try:
        if agile is None:
            raise ValueError("Agile mode is not available")
        await agile.async_generate()
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_agile", str(err))
        return
    connection.send_result(msg["id"], agile.status())


@websocket_api.websocket_command({
    "type": "climate_control_center/agile/enable",
    "enabled": bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def set_agile_enabled(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Switch the AC between the normal and Agile schedules."""
    agile = _runtime(hass).agile
    try:
        if agile is None:
            raise ValueError("Agile mode is not available")
        await agile.async_set_enabled(msg["enabled"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_agile", str(err))
        return
    connection.send_result(msg["id"], agile.status())


def _device_schedules(configuration: dict[str, Any]) -> dict[str, str]:
    devices = {}
    for room in configuration["rooms"]:
        for field, schedule in (("radiator", "heating_schedule"), ("ac", "ac_schedule")):
            if room.get(field):
                devices[room[field]] = configuration[schedule]
    return devices


async def _schedule(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    state = hass.states.get(entity_id)
    if state is None or state.state not in ("on", "off"):
        raise ValueError(f"{entity_id} is unavailable")
    response = await hass.services.async_call(
        "schedule", "get_schedule", {"entity_id": entity_id},
        blocking=True, return_response=True,
    )
    if not isinstance(response, dict) or not isinstance(response.get(entity_id), dict):
        raise ValueError(f"{entity_id} did not return a schedule")
    return response[entity_id]


@websocket_api.websocket_command({"type": "climate_control_center/configuration"})
@websocket_api.require_admin
@websocket_api.async_response
async def get_configuration(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read shared configuration."""
    runtime = _runtime(hass)
    async with runtime.lock:
        result = await runtime.configuration.async_load()
        exclusions = await runtime.exclusions.async_load()
        handover = await runtime.handover.async_load()
        automation_selection = await runtime.automation_selection.async_load()
    try:
        notifications = {**await runtime.notifications.async_load(), "available": available_targets(hass)}
    except ValueError:
        notifications = None
    connection.send_result(msg["id"], {
        **result, "exclusions": exclusions, "control_enabled": _control_enabled(runtime),
        "notifications": notifications,
        "control_status": _control_status(runtime), "handover": handover,
        "automation_selection": automation_selection,
        "automations": _discover_automations(hass, result["configuration"]),
    })


@websocket_api.websocket_command({"type": "climate_control_center/dashboard_configuration"})
@websocket_api.async_response
async def get_dashboard_configuration(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return only dashboard entities the authenticated user may read."""
    runtime = _runtime(hass)
    async with runtime.lock:
        snapshot = await runtime.configuration.async_load()
        exclusions = await runtime.exclusions.async_load() if _control_enabled(runtime) else {}
        manual_modes = runtime.controller.manual_modes if _control_enabled(runtime) and runtime.controller else {}
        if not _control_enabled(runtime):
            exclusions = {}
        # Reviews are resolved in Setup, which only administrators can open.
        review_required = bool(connection.user.is_admin) and review_is_required(runtime.controller)
    configuration = snapshot["configuration"]

    def readable(entity_id: str | None) -> bool:
        return bool(entity_id) and (
            connection.user.is_admin or connection.user.permissions.check_entity(entity_id, POLICY_READ)
        )

    result: dict[str, Any] = {
        key: configuration.get(key, "") if readable(configuration.get(key)) else ""
        for key in ("occupancy", "heating_schedule", "ac_schedule", "boiler", "outdoor", "weather")
    }
    result["systems"] = [
        system["mode_helper"] for system in configuration["systems"]
        if readable(system.get("mode_helper"))
    ]
    rooms = []
    control_overrides = {}
    for room in configuration["rooms"]:
        heat = readable(room.get("radiator"))
        ac = readable(room.get("ac"))
        if not heat and not ac:
            continue
        visible = {key: room[key] for key in ("name", "area_id") if key in room}
        fields = ["sensor"]
        if heat:
            fields += ["radiator", "heat_target", "heat_boost", "running"]
        if ac:
            fields += ["ac", "ac_target", "ac_boost", "override"]
            visible.update({key: room[key] for key in AC_START_SETTINGS if key in room})
        if heat or ac:
            fields.append("window")
        visible.update({key: room[key] for key in fields if readable(room.get(key))})
        rooms.append(visible)
        for field, can_read, inputs in (
            ("radiator", heat, ("heat_boost",)),
            ("ac", ac, ("ac_boost", "override")),
        ):
            if can_read and all(not room.get(key) or readable(room[key]) for key in inputs):
                entity_id = room[field]
                control_overrides[entity_id] = {
                    "paused": entity_id in exclusions, "manual": entity_id in manual_modes,
                }
                if field == "ac":
                    control_overrides[entity_id]["timed_available"] = _control_enabled(runtime)
                    control_overrides[entity_id]["until"] = manual_modes.get(entity_id, {}).get("until")
    result["rooms"] = rooms
    connection.send_result(msg["id"], {
        "revision": snapshot["revision"], "configured": snapshot["revision"] > 0,
        "configuration": result,
        "control_overrides": control_overrides,
        "review_required": review_required,
    })


@websocket_api.websocket_command({
    "type": "climate_control_center/configuration/save",
    "revision": int,
    "configuration": dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def save_configuration(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save a validated, revision-checked configuration."""
    try:
        runtime = _runtime(hass)
        if runtime.controller is None:
            raise RuntimeError("Climate controller is not initialized")
        result = await runtime.controller.async_save_configuration(msg["configuration"], msg["revision"])
    except ConfigurationConflict as err:
        connection.send_error(msg["id"], "conflict", str(err))
        return
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_configuration", str(err))
        return
    connection.send_result(msg["id"], {**result, "control_enabled": _control_enabled(runtime)})


@websocket_api.websocket_command({
    "type": "climate_control_center/automation_selection/save",
    "revision": int,
    "automations": [str],
})
@websocket_api.require_admin
@websocket_api.async_response
async def save_automation_selection(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save administrator choices without changing control or equipment."""
    try:
        result = await _runtime(hass).automation_selection.async_save(msg["automations"], msg["revision"])
    except ConfigurationConflict as err:
        connection.send_error(msg["id"], "conflict", str(err))
        return
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_selection", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    "type": "climate_control_center/notifications/save",
    "revision": int,
    "targets": [str],
    vol.Optional("categories"): [str],
})
@websocket_api.require_admin
@websocket_api.async_response
async def save_notifications(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save the devices alerted when a review is waiting."""
    try:
        result = await _runtime(hass).notifications.async_save(
            msg["targets"], msg["revision"], msg.get("categories"),
        )
    except ConfigurationConflict as err:
        connection.send_error(msg["id"], "conflict", str(err))
        return
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_selection", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({"type": "climate_control_center/action_history"})
@websocket_api.require_admin
@websocket_api.async_response
async def get_action_history(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return history without running a preview or changing control."""
    history = _runtime(hass).action_history
    await history.async_flush()
    connection.send_result(msg["id"], {
        "action_history": history.snapshot(dt_util.utcnow()),
        "action_history_error": history.error,
    })


@websocket_api.websocket_command({"type": "climate_control_center/preview"})
@websocket_api.require_admin
@websocket_api.async_response
async def preview_configuration(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return a single simulation without controlling devices."""
    runtime = _runtime(hass)
    if runtime.transition_monitor:
        try:
            await runtime.transition_monitor.async_flush()
        except RuntimeError as err:
            connection.send_error(msg["id"], "tracking_error", str(err))
            return
    async with runtime.lock:
        result = await _preview(hass, runtime)
    connection.send_result(msg["id"], result)


async def _preview(hass: HomeAssistant, runtime: RuntimeData) -> dict[str, Any]:
    snapshot = await runtime.configuration.async_load()
    before = await runtime.exclusions.async_load()
    records, issues = await reconcile_exclusions(hass, runtime, snapshot["configuration"])
    if records != before and runtime.controller:
        runtime.controller.request_evaluation()
    observations = await runtime.control_state.async_snapshot()
    if runtime.transition_monitor:
        issues.extend(runtime.transition_monitor.issues)
    for entity_id, boost in observations["boosts"].items():
        record = records.get(entity_id)
        if record and boost["review"] and boost["review"]["excluded_at"] == record["created_at"]:
            issues.append(f"{entity_id}: boost may have ended while tracking was interrupted; review before control")
    states = {state.entity_id: state for state in hass.states.async_all()}
    if runtime.agile:
        runtime.agile.apply(states)
    boost_ended = observed_boost_ends(snapshot["configuration"], observations, records, states)
    captured_at = dt_util.utcnow()
    window_holds, window_opened = observed_windows(observations)
    plan = build_plan(
        snapshot["configuration"], states, now=captured_at, excluded=frozenset(records),
        boost_ended=boost_ended, manual_overrides=frozenset(observations["manual_ac"]),
        window_resume_holds=window_holds, window_opened=window_opened,
        ac_owners=observations["ac_owners"],
        manual_modes=runtime.controller.manual_modes if _control_enabled(runtime) and runtime.controller else None,
    )
    if _control_enabled(runtime) and runtime.controller is not None:
        plan.actions = [
            action for action in plan.actions
            if not runtime.controller.target_action_held(
                action, snapshot["configuration"], observations, states,
            )
        ]
    if not _control_enabled(runtime):
        runtime.action_history.record_simulation(plan.actions, captured_at)
    await runtime.action_history.async_flush()
    inputs = {}
    for entity_id in configured_entities(snapshot["configuration"]):
        state = states.get(entity_id)
        inputs[entity_id] = None if state is None else {
            "state": state.state,
            "last_changed": state.last_changed.isoformat(),
            "attributes": {
                key: state.attributes[key]
                for key in ("temperature", "current_temperature", "hvac_action")
                if key in state.attributes
            },
        }
    return {
        "revision": snapshot["revision"],
        "captured_at": captured_at.isoformat(),
        "inputs": inputs,
        "control_enabled": _control_enabled(runtime),
        "control_status": _control_status(runtime),
        "actions": [asdict(action) for action in plan.actions],
        "action_history": runtime.action_history.snapshot(dt_util.utcnow()),
        "action_history_error": runtime.action_history.error,
        "issues": issues + plan.issues,
        "exclusions": records,
        "latches": plan.latches,
        "observations": observations,
        "limitations": [
            (
                "Schedule pauses are active; boosts can still operate paused devices."
                if _control_enabled(runtime) else "Exclusions are simulated and do not control equipment."
            ),
            "This preview does not itself control equipment.",
            "Manual changes while unloaded, or without a user-attributed state event, cannot be detected.",
            "Multisplit modes without a mode helper are not yet tracked across previews.",
            "Schedule changes that occur and are reversed between checks cannot be detected.",
        ],
    }


async def reconcile_exclusions(
    hass: HomeAssistant, runtime: RuntimeData, configuration: dict[str, Any],
    *, observed_schedule: str | None = None, observed_at: datetime | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Reconcile schedule exclusions while the caller holds the runtime lock."""
    devices = _device_schedules(configuration)
    records = await runtime.exclusions.async_load()
    schedules: dict[str, dict[str, Any]] = {}
    issues: list[str] = []
    for entity_id, record in records.items():
        schedule_id = record["schedule"]
        if devices.get(entity_id) != schedule_id:
            continue
        if schedule_id not in schedules:
            try:
                schedule = await _schedule(hass, schedule_id)
                schedule_signature(schedule)
                schedules[schedule_id] = schedule
            except (HomeAssistantError, ValueError) as err:
                issues.append(f"{schedule_id}: {err}")
    records, exclusion_issues = await runtime.exclusions.async_reconcile(
        schedules, device_schedules=devices, timezone_name=hass.config.time_zone,
        now=dt_util.utcnow()
    )
    if observed_schedule in schedules and observed_at is not None:
        resumed = await runtime.exclusions.async_observe_period_start(
            observed_schedule, schedules[observed_schedule], occurred_at=observed_at,
            device_schedules=devices, timezone_name=hass.config.time_zone,
        )
        for entity_id in resumed:
            records.pop(entity_id, None)
        if resumed:
            exclusion_issues = [
                issue for issue in exclusion_issues
                if not any(issue.startswith(f"{entity_id}:") for entity_id in resumed)
            ]
    return records, issues + exclusion_issues


@websocket_api.websocket_command({
    "type": "climate_control_center/exclusion/set",
    "entity_id": str,
    "excluded": bool,
    "revision": int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def set_exclusion(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Set a preview-only exclusion; this never controls a device."""
    runtime = _runtime(hass)
    try:
        async with runtime.lock:
            if _control_enabled(runtime) or (runtime.controller and runtime.controller.recovery_required):
                connection.send_error(
                    msg["id"], "controller_active",
                    "Simulated pauses can only be changed while control is inactive",
                )
                return
            snapshot = await runtime.configuration.async_load()
            if snapshot["revision"] != msg["revision"]:
                raise ConfigurationConflict("Climate configuration changed; reload before editing")
            if msg["excluded"]:
                schedule_id = _device_schedules(snapshot["configuration"]).get(msg["entity_id"])
                if schedule_id is None:
                    raise ValueError("The device is not configured for schedule control")
                schedule = await _schedule(hass, schedule_id)
                record = await runtime.exclusions.async_exclude(
                    msg["entity_id"], schedule_id, schedule,
                    timezone_name=hass.config.time_zone, now=dt_util.utcnow(),
                    agile_start=_agile_start(runtime, schedule_id),
                )
            else:
                await runtime.exclusions.async_include(msg["entity_id"])
                record = None
            if runtime.transition_monitor:
                runtime.transition_monitor.refresh()
            if runtime.controller:
                runtime.controller.request_evaluation()
    except ConfigurationConflict as err:
        connection.send_error(msg["id"], "conflict", str(err))
        return
    except (HomeAssistantError, ValueError) as err:
        connection.send_error(msg["id"], "invalid_exclusion", str(err))
        return
    connection.send_result(msg["id"], {"exclusion": record, "control_enabled": _control_enabled(runtime)})


@websocket_api.websocket_command({
    "type": "climate_control_center/exclusion/clear",
    "revision": int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def clear_exclusions(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Clear simulated pauses without controlling equipment."""
    runtime = _runtime(hass)
    try:
        async with runtime.lock:
            if _control_enabled(runtime) or (runtime.controller and runtime.controller.recovery_required):
                connection.send_error(
                    msg["id"], "controller_active",
                    "Simulated pauses can only be changed while control is inactive",
                )
                return
            snapshot = await runtime.configuration.async_load()
            if snapshot["revision"] != msg["revision"]:
                raise ConfigurationConflict("Climate configuration changed; reload before editing")
            await runtime.exclusions.async_load()
            await runtime.exclusions.async_clear()
            if runtime.transition_monitor:
                runtime.transition_monitor.refresh()
    except ConfigurationConflict as err:
        connection.send_error(msg["id"], "conflict", str(err))
        return
    connection.send_result(msg["id"], {"exclusions": {}})


@websocket_api.websocket_command({
    "type": "climate_control_center/control/pause",
    "entity_id": str,
    "paused": bool,
    "revision": int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def set_live_pause(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Pause or resume scheduled control without changing the device's current state."""
    runtime = _runtime(hass)
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")

    async def update() -> dict[str, Any] | None:
        snapshot = await runtime.configuration.async_load()
        if snapshot["revision"] != msg["revision"]:
            raise ConfigurationConflict("Climate configuration changed; reload before editing")
        schedule_id = _device_schedules(snapshot["configuration"]).get(msg["entity_id"])
        if schedule_id is None:
            raise ValueError("The device is not configured for schedule control")
        await runtime.exclusions.async_load()
        if msg["paused"]:
            schedule = await _schedule(hass, schedule_id)
            record = await runtime.exclusions.async_exclude(
                msg["entity_id"], schedule_id, schedule,
                timezone_name=hass.config.time_zone, now=dt_util.utcnow(),
                agile_start=_agile_start(runtime, schedule_id),
            )
        else:
            await runtime.exclusions.async_include(msg["entity_id"])
            record = None
        if runtime.transition_monitor:
            runtime.transition_monitor.refresh()
        return record

    try:
        record = await controller.async_change_live_pauses(update)
    except ConfigurationConflict as err:
        connection.send_error(msg["id"], "conflict", str(err))
        return
    except (HomeAssistantError, ValueError) as err:
        connection.send_error(msg["id"], "invalid_pause", str(err))
        return
    connection.send_result(msg["id"], {"exclusion": record, "control_status": _control_status(runtime)})


@websocket_api.websocket_command({
    "type": "climate_control_center/control/takeover",
    "automations": [str],
    "reviewed": [dict],
    "revision": int,
    "confirmed": bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def take_control(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Stop only administrator-confirmed automations and take control."""
    runtime = _runtime(hass)
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    if not msg["confirmed"]:
        connection.send_error(msg["id"], "confirmation_required", "Confirm the handover first")
        return
    try:
        async with runtime.lock:
            snapshot = await runtime.configuration.async_load()
        if any(
            not isinstance(item.get("entity_id"), str) or type(item.get("candidate")) is not bool
            for item in msg["reviewed"]
        ):
            raise ValueError("Invalid automation review")
        reviewed = {item.get("entity_id"): item for item in msg["reviewed"]}
        if len(reviewed) != len(msg["reviewed"]):
            raise ValueError("Automation review contains duplicates")

        def verify_discovery() -> None:
            found = _discover_automations(hass, snapshot["configuration"])
            current = {item["entity_id"]: item for item in found}
            candidates = {item["entity_id"] for item in found if item["candidate"]}
            previous = {key for key, item in reviewed.items() if item.get("candidate")}
            if candidates != previous or any(
                entity_id not in reviewed or entity_id not in current
                or reviewed[entity_id] != current[entity_id]
                for entity_id in candidates | set(msg["automations"])
            ):
                raise ValueError("Automation discovery changed; reopen setup and review the list")

        verify_discovery()
        await controller.async_activate(
            tuple(msg["automations"]),
            expected_revision=msg["revision"], clear_simulations=True,
            disable_legacy=True, context=connection.context(msg),
            before_disable=verify_discovery,
        )
    except ValueError as err:
        connection.send_error(msg["id"], "handover_rejected", str(err))
        return
    connection.send_result(msg["id"], {"control_status": _control_status(runtime)})


@websocket_api.websocket_command({
    "type": "climate_control_center/control/stop",
    "confirmed": bool,
    vol.Optional("restore_automations", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def stop_control(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Stop control and restore the automation states recorded at handover."""
    runtime = _runtime(hass)
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    if not msg["confirmed"]:
        connection.send_error(msg["id"], "confirmation_required", "Confirm the rollback first")
        return
    if not controller.enabled and not controller.recovery_required and not controller.starting:
        connection.send_error(msg["id"], "handover_rejected", "There is no active handover to stop")
        return
    if msg["restore_automations"]:
        try:
            manual = await controller.async_stop_and_restore(connection.context(msg))
        except (HomeAssistantError, ValueError) as err:
            connection.send_error(msg["id"], "handover_rejected", str(err))
            return
        connection.send_result(msg["id"], {"control_status": _control_status(runtime), "manual_automations": manual})
    else:
        try:
            await controller.async_deactivate()
            if controller.recovery_required:
                await controller.async_abandon_handover_after_review()
        except ValueError as err:
            connection.send_error(msg["id"], "handover_rejected", str(err))
            return
        connection.send_result(msg["id"], {"control_status": _control_status(runtime)})


@websocket_api.websocket_command({"type": "climate_control_center/control/resume", "confirmed": bool})
@websocket_api.require_admin
@websocket_api.async_response
async def resume_control(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Resume a recorded handover only after an administrator reviews it."""
    runtime = _runtime(hass)
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    if not msg["confirmed"]:
        connection.send_error(msg["id"], "confirmation_required", "Confirm the equipment review first")
        return
    if controller.enabled or not controller.recovery_required:
        connection.send_error(msg["id"], "handover_rejected", "There is no stopped handover to resume")
        return
    try:
        await controller.async_deactivate(preserve_handover=True)
        await controller.async_resume_handover_after_review()
    except ValueError as err:
        connection.send_error(msg["id"], "handover_rejected", str(err))
        return
    connection.send_result(msg["id"], {"control_status": _control_status(runtime)})


@websocket_api.websocket_command({
    "type": "climate_control_center/control/recovery_snapshot", "entity_id": str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def recovery_snapshot(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return a precise radiator state for an interrupted recovery review."""
    runtime = _runtime(hass)
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    entity_id = msg["entity_id"]
    record = await runtime.handover.async_snapshot()
    if not record["active"] or record.get("pending_recovery") != entity_id or not (
        controller.enabled and entity_id in controller.recovery_holds
        or not controller.enabled and controller.recovery_required
    ):
        connection.send_error(msg["id"], "handover_rejected", "There is no radiator recovery to review")
        return
    state = hass.states.get(entity_id)
    if state is None or state.state in ("unknown", "unavailable"):
        connection.send_error(msg["id"], "handover_rejected", "Radiator state is unavailable; refresh the review")
        return
    connection.send_result(msg["id"], {
        "entity_id": entity_id, "state": state.state,
        "last_updated": state.last_updated.isoformat(),
        "temperature": state.attributes.get("temperature"),
    })


@websocket_api.websocket_command({
    "type": "climate_control_center/control/release_recovery", "confirmed": bool,
    "entity_id": str, "expected_state": str, "expected_updated": str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def release_recovery(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Release a radiator recovery hold after an administrator checks it."""
    controller = _runtime(hass).controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    if not msg["confirmed"]:
        connection.send_error(msg["id"], "confirmation_required", "Confirm the equipment review first")
        return
    try:
        await controller.async_release_recovery_after_review(
            msg["entity_id"], msg["expected_state"], msg["expected_updated"],
        )
    except ValueError as err:
        connection.send_error(msg["id"], "handoover_rejected", str(err))
        return
    connection.send_result(msg["id"], {"control_status": _control_status(_runtime(hass))})


@websocket_api.websocket_command({
    "type": "climate_control_center/control/review_command", "confirmed": bool,
    vol.Optional("review_kind"): vol.In(("external", "modes")),
    vol.Optional("expected_commands"): [dict], vol.Optional("expected_modes"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def review_command(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Acknowledge outside commands only after an administrator checks completion."""
    runtime = _runtime(hass)
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    if not msg["confirmed"]:
        connection.send_error(msg["id"], "confirmation_required", "Confirm the command review first")
        return
    try:
        if msg.get("review_kind") == "external":
            if "expected_commands" not in msg:
                raise ValueError("Refresh the outside command review first")
            if controller.enabled:
                await controller.async_resume_after_external_review(expected_commands=msg["expected_commands"])
            else:
                await controller.async_review_before_activation(expected_commands=msg["expected_commands"])
        elif msg.get("review_kind") == "modes":
            if not msg.get("expected_modes"):
                raise ValueError("Refresh the outside mode review first")
            await controller.async_resume_after_mode_review(expected=msg["expected_modes"])
        elif controller.enabled:
            if controller.external_review_required:
                await controller.async_resume_after_external_review()
            elif controller.pending_modes:
                await controller.async_resume_after_mode_review()
            else:
                await controller.async_resume_after_target_review()
        else:
            await controller.async_review_before_activation()
    except ValueError as err:
        connection.send_error(msg["id"], "handover_rejected", str(err))
        return
    connection.send_result(msg["id"], {"control_status": _control_status(runtime)})


@websocket_api.websocket_command({
    "type": "climate_control_center/control/resolve_target",
    "confirmed": bool,
    "entity_id": str,
    "expected": {"value": vol.Any(int, float), "at": str, vol.Optional("source"): str},
    "reported": vol.Any(int, float),
    "resolution": vol.In(("retry", "reported")),
})
@websocket_api.require_admin
@websocket_api.async_response
async def resolve_target(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Resolve one target hold after an administrator chooses an action."""
    runtime = _runtime(hass)
    if not msg["confirmed"]:
        connection.send_error(msg["id"], "confirmation_required", "Confirm the target choice first")
        return
    controller = runtime.controller
    if controller is None:
        raise RuntimeError("Climate controller is not initialized")
    try:
        await controller.async_resume_after_target_review(
            expected={msg["entity_id"]: msg["expected"]},
            resolution=msg["resolution"], reported=msg["reported"],
        )
    except ValueError as err:
        connection.send_error(msg["id"], "handover_rejected", str(err))
        return
    connection.send_result(msg["id"], {"control_status": _control_status(runtime)})
