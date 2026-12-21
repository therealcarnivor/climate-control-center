"""Pure decision rules for the climate control center.

These rules do not read Home Assistant state or control equipment.
"""

from dataclasses import dataclass
from math import isfinite
from typing import Literal


type SystemMode = Literal["heat", "cool", "idle"]


@dataclass(frozen=True, slots=True)
class ACDemand:
    """The inputs relevant to one AC unit's multisplit demand."""

    temperature: float | None
    target: float | None
    eligible: bool

    @property
    def valid(self) -> bool:
        """Return whether both measurements are usable."""
        return (
            self.temperature is not None
            and self.target is not None
            and isfinite(self.temperature)
            and isfinite(self.target)
        )


def calculate_ac_mode(
    units: list[ACDemand], *, outdoor_temperature: float
) -> SystemMode:
    """Match the original multisplit heat priority and cooling thresholds."""
    if not isfinite(outdoor_temperature):
        raise ValueError("Outdoor temperature must be finite")

    needs_heat = False
    needs_cool = False
    for unit in units:
        if not unit.eligible or not unit.valid:
            continue
        assert unit.target is not None and unit.temperature is not None
        difference = unit.target - unit.temperature
        if difference > 0.5:
            needs_heat = True
        elif difference < -1.8:
            needs_cool = True

    if needs_heat:
        return "heat"
    if outdoor_temperature >= 20.0 and needs_cool:
        return "cool"
    return "idle"


def effective_ac_mode(
    calculated: SystemMode, *, latched: str, scheduled: bool
) -> SystemMode:
    """Keep the original latched mode during an occupied scheduled period."""
    if scheduled and latched in ("heat", "cool"):
        return "heat" if latched == "heat" else "cool"
    return calculated


def ac_unit_needed(
    unit: ACDemand, *, mode: SystemMode, scheduled: bool
) -> bool:
    """Match the original per-unit continuous and boost thresholds."""
    if not unit.eligible or not unit.valid or mode == "idle":
        return False
    if scheduled:
        return True
    assert unit.temperature is not None and unit.target is not None
    if mode == "heat":
        return unit.temperature < unit.target - 0.3
    return unit.temperature > unit.target + 1.0


def radiator_allowed(
    *,
    scheduled: bool,
    boosted: bool,
    occupied: bool,
    ac_mode: str | None,
    ac_available: bool,
    temperature: float | None,
    target: float | None,
) -> bool:
    """Match the radiator automation's AC assistance and boost conditions."""
    room_allowed = scheduled or boosted
    if not room_allowed:
        return False
    if (
        not occupied
        or ac_mode not in ("heat", "cool")
        or not ac_available
        or temperature is None
        or target is None
        or not isfinite(temperature)
        or not isfinite(target)
    ):
        return True
    priority = temperature <= target - 4
    assistance = temperature < target - 2
    return boosted or not assistance or priority


def radiator_recovery_needed(
    *,
    room_allowed: bool,
    allowed: bool,
    mode: str,
    running_state: str,
    temperature: float | None,
    target: float | None,
    idle_seconds: float,
    mode_seconds: float,
) -> bool:
    """Match the original thermostat recovery conditions, without acting."""
    return (
        room_allowed
        and allowed
        and mode == "heat"
        and running_state == "idle"
        and temperature is not None
        and target is not None
        and isfinite(temperature)
        and isfinite(target)
        and temperature <= target - 2
        and idle_seconds >= 600
        and mode_seconds >= 600
    )


def boiler_requested(
    *,
    scheduled: bool,
    any_boosted: bool,
    radiator_demand: bool,
    excluded_radiator_demand: bool,
) -> bool:
    """Retain the original boiler gate and allow excluded manual demand."""
    return ((scheduled or any_boosted) and radiator_demand) or excluded_radiator_demand
