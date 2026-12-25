"""Classify state changes needed by the future equipment controller."""

from typing import Any, Mapping

from homeassistant.core import Event, EventStateChangedData


def manual_ac_change(
    configuration: Mapping[str, Any], event: Event[EventStateChangedData]
) -> str | None:
    """Identify a user-initiated AC mode change, not an attribute-only update."""
    state = event.data["new_state"]
    previous = event.data["old_state"]
    entity_id = event.data["entity_id"]
    if (
        state is None or state.context.user_id is None
        or previous is not None and previous.state == state.state
    ):
        return None
    if any(room.get("ac") == entity_id for room in configuration["rooms"]):
        return entity_id
    return None


def ended_boosts(
    configuration: Mapping[str, Any], event: Event[EventStateChangedData]
) -> frozenset[str]:
    """Identify devices whose active or paused boost was finished or cancelled."""
    old, new = event.data["old_state"], event.data["new_state"]
    if old is None or new is None or old.state not in ("active", "paused") or new.state != "idle":
        return frozenset()
    timer = event.data["entity_id"]
    return frozenset(
        room[device]
        for room in configuration["rooms"]
        for device, boost in (("radiator", "heat_boost"), ("ac", "ac_boost"))
        if room.get(device) and room.get(boost) == timer
    )
