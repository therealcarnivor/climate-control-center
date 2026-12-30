"""Run the Agile AC schedule in place of the normal AC schedule when enabled.

The configured AC schedule entity ID stays the control identity (for pauses,
manual modes and window holds); only the state observed for it is replaced.
"""

import asyncio
from datetime import datetime, timedelta
import inspect
import logging
from typing import Any, TYPE_CHECKING

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context, Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .agile_schedule import (
    DAYS, agile_intervals, clock_changes, contains, parse_rates, subtract, weekly_schedule,
)
from .schedule_periods import schedule_signature

if TYPE_CHECKING:
    from .runtime import RuntimeData

_LOGGER = logging.getLogger(__name__)
_RATE_KEYS = ("current_rates", "next_rates")


class AgileManager:
    """Generate the Agile schedule, mirror it to a helper and supply its state."""

    def __init__(self, hass: HomeAssistant, runtime: "RuntimeData") -> None:
        self._hass = hass
        self._runtime = runtime
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, "climate_control_center.agile", atomic_writes=True
        )
        self._settings: dict[str, Any] | None = None
        self._ac_schedule = ""
        self._enabled = False
        self._rates: dict[str, dict[str, Any]] = {}
        self._sources: list[str] = []
        self._value: str | None = None
        self._changed_at: datetime | None = None
        self._carry: dict[str, str] | None = None
        self._on: list[tuple[datetime, datetime]] = []
        self._covered: list[tuple[datetime, datetime]] = []
        self._errors: dict[str, str] = {}
        self._helper_error: str | None = None
        self._generated_at: datetime | None = None
        self._unsubscribe = None
        self._unsubscribe_timer = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._flush_task: asyncio.Task[None] | None = None
        self._dirty = False
        self._store_used = False

    @property
    def active(self) -> bool:
        return self._enabled and self._settings is not None

    def owns(self, entity_id: str) -> bool:
        """Return whether raw state changes of this schedule must be ignored."""
        return self.active and entity_id == self._ac_schedule

    async def async_load(self, configuration: dict[str, Any]) -> None:
        data = await self._store.async_load()
        self._store_used = data is not None
        if data is not None:
            try:
                self._enabled = data["enabled"] is True
                self._rates = {
                    day: {"tariff": item["tariff"], "slots": [list(slot) for slot in item["slots"]]}
                    for day, item in data["rates"].items()
                }
                for item in self._rates.values():
                    for start, end, price in item["slots"]:
                        datetime.fromisoformat(start), datetime.fromisoformat(end), float(price)
                self._sources = list(data["sources"])
                self._value = data["value"]
                self._changed_at = (
                    datetime.fromisoformat(data["changed_at"]) if data["changed_at"] else None
                )
                self._carry = data["carry"]
            except (KeyError, TypeError, ValueError) as err:
                raise ValueError("Invalid stored Agile schedule") from err
        self._unsubscribe = self._hass.bus.async_listen(EVENT_STATE_CHANGED, self._state_changed)
        self._apply_configuration(configuration)
        self._refresh(emit=False)

    async def async_stop(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        self._cancel_timer()
        await self._async_wait()

    async def _async_wait(self) -> None:
        while pending := [task for task in self._tasks if not task.done()]:
            await asyncio.wait(pending)

    @callback
    def update_configuration(self, configuration: dict[str, Any]) -> None:
        """Regenerate after a configuration save; observers rebaseline themselves."""
        was_active = self.active
        previous = self._ac_schedule
        self._apply_configuration(configuration)
        self._refresh(emit=was_active and self.active and previous == self._ac_schedule)

    @callback
    def _apply_configuration(self, configuration: dict[str, Any]) -> None:
        self._settings = configuration.get("agile")
        ac_schedule = configuration.get("ac_schedule") or ""
        if self._ac_schedule and ac_schedule != self._ac_schedule:
            self._value = self._changed_at = self._carry = None
        self._ac_schedule = ac_schedule
        sources = [self._settings[key] for key in _RATE_KEYS] if self._settings else []
        if sources != self._sources:
            self._sources = sources
            self._rates = {}
        if self._settings is None:
            self._enabled = False
            self._value = None
            self._errors = {}
            self._helper_error = None
        else:
            self._store_used = True

    @callback
    def _state_changed(self, event: Event) -> None:
        entity_id = event.data["entity_id"]
        if self._settings is None:
            return
        if entity_id == self._ac_schedule or entity_id in self._sources:
            self._refresh(emit=True)

    @callback
    def _timer_due(self, _now: datetime) -> None:
        self._unsubscribe_timer = None
        self._refresh(emit=True)

    @callback
    def _cancel_timer(self) -> None:
        if self._unsubscribe_timer:
            self._unsubscribe_timer()
            self._unsubscribe_timer = None

    def _zone(self):
        return dt_util.get_default_time_zone()

    @callback
    def _read_rates(self, today) -> None:
        zone = self._zone()
        tomorrow = today + timedelta(days=1)
        self._rates = {
            day: value for day, value in self._rates.items() if day >= today.isoformat()
        }
        self._errors = {}
        for key, day in zip(_RATE_KEYS, (today, tomorrow)):
            entity_id = self._settings[key]
            state = self._hass.states.get(entity_id)
            if state is None or state.state == "unavailable":
                self._errors[key] = f"{entity_id} is unavailable"
                continue
            tariff = state.attributes.get("tariff_code")
            try:
                slots = parse_rates(state.attributes, day, zone)
                current = self._rates.get(today.isoformat())
                if key == "next_rates" and current and current["tariff"] != tariff:
                    raise ValueError("tariff does not match the current day rates")
            except (TypeError, ValueError, OverflowError) as err:
                self._errors[key] = f"{entity_id}: {err}"
                continue
            self._rates[day.isoformat()] = {
                "tariff": tariff,
                "slots": [[start.isoformat(), end.isoformat(), price] for start, end, price in slots],
            }
        current = self._rates.get(today.isoformat())
        following = self._rates.get(tomorrow.isoformat())
        if current and following and current["tariff"] != following["tariff"]:
            del self._rates[tomorrow.isoformat()]

    def _slots(self) -> list[tuple[datetime, datetime, float]]:
        return [
            (datetime.fromisoformat(start), datetime.fromisoformat(end), price)
            for day in sorted(self._rates) for start, end, price in self._rates[day]["slots"]
        ]

    @callback
    def _generate(self, now: datetime) -> None:
        zone = self._zone()
        today = now.astimezone(zone).date()
        if self._settings is None:
            self._on = []
            self._covered = []
            return
        self._read_rates(today)
        dates = [today + timedelta(days=offset) for offset in range(-1, 9)]
        self._on, self._covered = agile_intervals(self._settings, self._slots(), dates, zone)
        self._generated_at = now

    def _computed(self, now: datetime, raw: State | None) -> str | None:
        if contains(self._covered, now):
            return "on" if contains(self._on, now) else "off"
        return raw.state if raw else None

    @callback
    def _refresh(self, *, emit: bool) -> None:
        now = dt_util.utcnow()
        self._generate(now)
        if self.active:
            raw = self._hass.states.get(self._ac_schedule)
            value = self._computed(now, raw)
            if value != self._value:
                previous, previous_changed = self._value, self._changed_at
                self._value, self._changed_at = value, now
                if emit and previous is not None and value is not None:
                    self._emit(previous, previous_changed or now, value, now)
        self._cancel_timer()
        if self._settings is not None:
            self._unsubscribe_timer = async_track_point_in_utc_time(
                self._hass, self._timer_due, self._next_boundary(now),
            )
        self._queue_flush()

    def _next_boundary(self, now: datetime) -> datetime:
        zone = self._zone()
        midnight = datetime.combine(
            now.astimezone(zone).date() + timedelta(days=1), datetime.min.time(), zone,
        )
        edges = [edge for interval in self._on + self._covered for edge in interval if edge > now]
        return min([dt_util.as_utc(midnight), *edges])

    def _state(self, value: str, changed_at: datetime, raw: State | None = None) -> State:
        return State(
            self._ac_schedule, value, dict(raw.attributes) if raw else None,
            last_changed=changed_at, last_updated=changed_at, last_reported=changed_at,
        )

    def effective(self, entity_id: str, raw: State | None) -> State | None:
        """Return the state control decisions must use for a schedule entity."""
        if entity_id != self._ac_schedule or not entity_id:
            return raw
        if self.active:
            if self._value is None or self._changed_at is None:
                return raw
            return self._state(self._value, self._changed_at, raw)
        # After switching off Agile, keep holds until the normal schedule next changes.
        if self._carry and raw and raw.last_changed.isoformat() == self._carry["raw"]:
            return self._state(raw.state, datetime.fromisoformat(self._carry["changed_at"]), raw)
        return raw

    def apply(self, states: dict[str, State]) -> dict[str, State]:
        state = self.effective(self._ac_schedule, states.get(self._ac_schedule))
        if state is not None:
            states[self._ac_schedule] = state
        return states

    @callback
    def _emit(self, old: str, old_changed: datetime, new: str, now: datetime) -> None:
        raw = self._hass.states.get(self._ac_schedule)
        event = Event(
            EVENT_STATE_CHANGED,
            {
                "entity_id": self._ac_schedule,
                "old_state": self._state(old, old_changed, raw),
                "new_state": self._state(new, now, raw),
            },
            context=Context(),
        )
        if self._runtime.transition_monitor:
            self._runtime.transition_monitor.observe_schedule(event)
        if old == "off" and new == "on":
            self._create_task(self._async_resume_pauses(self._ac_schedule, now))
        if self._runtime.controller:
            self._runtime.controller.observe_schedule(event)

    async def _async_resume_pauses(self, schedule_id: str, at: datetime) -> None:
        """Treat an Agile on period like a normal schedule period start for pauses."""
        async with self._runtime.lock:
            records = await self._runtime.exclusions.async_load()
            if not any(record["schedule"] == schedule_id for record in records.values()):
                return
            configuration = (await self._runtime.configuration.async_load())["configuration"]
            try:
                response = await self._hass.services.async_call(
                    "schedule", "get_schedule", {"entity_id": schedule_id},
                    blocking=True, return_response=True,
                )
                signature = schedule_signature(response[schedule_id])
            except (HomeAssistantError, KeyError, TypeError, ValueError) as err:
                _LOGGER.warning("Could not check %s before resuming pauses: %s", schedule_id, err)
                return
            resumed = await self._runtime.exclusions.async_resume(
                schedule_id, signature, occurred_at=at,
                devices=frozenset(room["ac"] for room in configuration["rooms"] if room.get("ac")),
                timezone_name=self._hass.config.time_zone,
            )
        if resumed and self._runtime.controller:
            self._runtime.controller.request_evaluation()

    def next_on_start(self, after: datetime) -> datetime | None:
        return next((start for start, _ in self._on if start > after), None)

    async def async_set_enabled(self, enabled: bool) -> None:
        """Switch schedules without treating the switch as a schedule transition."""
        if enabled and self._settings is None:
            raise ValueError("Save the Agile settings before enabling Agile mode")
        if enabled == self.active:
            return
        now = dt_util.utcnow()
        raw = self._hass.states.get(self._ac_schedule)
        previous = self.effective(self._ac_schedule, raw)
        self._generate(now)
        if enabled:
            self._enabled = True
            self._value = self._computed(now, raw)
            self._changed_at = previous.last_changed if previous else now
            self._carry = None
        else:
            self._carry = (
                {"raw": raw.last_changed.isoformat(), "changed_at": self._changed_at.isoformat()}
                if raw and self._changed_at else None
            )
            self._enabled = False
            self._value = None
        self._refresh(emit=False)
        if self._runtime.transition_monitor:
            current = self.effective(self._ac_schedule, raw)
            self._runtime.transition_monitor.set_ac_schedule_state(current.state if current else None)
        if self._runtime.controller:
            self._runtime.controller.request_evaluation()
        await self._async_wait()

    async def async_generate(self) -> None:
        if self._settings is None:
            raise ValueError("Save the Agile settings before generating a schedule")
        self._refresh(emit=True)
        await self._async_wait()

    @callback
    def _create_task(self, coroutine) -> asyncio.Task[None]:
        task = self._hass.async_create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    @callback
    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOGGER.error("Agile schedule update failed", exc_info=error)

    @callback
    def _queue_flush(self) -> None:
        if self._settings is None and not self._store_used:
            return
        self._dirty = True
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = self._hass.async_create_task(self._async_flush(), eager_start=False)
            self._tasks.add(self._flush_task)
            self._flush_task.add_done_callback(self._task_done)

    async def _async_flush(self) -> None:
        while self._dirty:
            self._dirty = False
            await self._store.async_save({
                "enabled": self._enabled, "rates": self._rates, "sources": self._sources,
                "value": self._value,
                "changed_at": self._changed_at.isoformat() if self._changed_at else None,
                "carry": self._carry,
            })
            if self._settings is not None:
                try:
                    await self._async_write_helper()
                except Exception as err:  # the control schedule must keep working
                    self._helper_error = f"The Agile schedule helper could not be updated: {err}"
                    _LOGGER.warning("%s", self._helper_error)
                else:
                    self._helper_error = None

    def _window(self) -> tuple[list, list[tuple[datetime, datetime]]]:
        """Return today and tomorrow plus the on periods not yet finished."""
        zone = self._zone()
        now = dt_util.utcnow()
        today = now.astimezone(zone).date()
        dates = [today, today + timedelta(days=1)]
        start = dt_util.as_utc(datetime.combine(today, datetime.min.time(), zone))
        end = dt_util.as_utc(datetime.combine(dates[1] + timedelta(days=1), datetime.min.time(), zone))
        intervals = [
            (max(low, start), min(high, end))
            for low, high in self._on if high > now and low < end
        ]
        return dates, intervals

    async def _async_write_helper(self) -> None:
        entity_id = self._settings["schedule"]
        registered = self._hass.data.get("websocket_api", {}).get("schedule/update")
        entry = er.async_get(self._hass).async_get(entity_id)
        if registered is None or entry is None or entry.platform != "schedule":
            raise ValueError(f"{entity_id} was not found")
        collection = inspect.unwrap(registered[0]).__self__.storage_collection
        if entry.unique_id not in collection.data:
            raise ValueError(f"{entity_id} must be a schedule helper created in the UI")
        item = collection.data[entry.unique_id]
        dates, intervals = self._window()
        blocks = weekly_schedule(intervals, dates, self._zone())
        if all(_normalized(item.get(day, [])) == blocks[day] for day in DAYS):
            return
        data = {key: item[key] for key in ("name", "icon") if key in item}
        data.update(blocks)
        await collection.async_update_item(entry.unique_id, collection.SCHEMA(data))

    def status(self) -> dict[str, Any]:
        """Describe the generated schedule for the card."""
        if self._settings is None:
            return {"configured": False, "enabled": False}
        zone = self._zone()
        today = dt_util.utcnow().astimezone(zone).date()
        dates, intervals = self._window()
        day_start = dt_util.as_utc(datetime.combine(today, datetime.min.time(), zone))
        days = []
        for index, day in enumerate(dates):
            low = dt_util.as_utc(datetime.combine(day, datetime.min.time(), zone))
            high = dt_util.as_utc(datetime.combine(day + timedelta(days=1), datetime.min.time(), zone))
            clipped = [(max(start, low), min(end, high)) for start, end in self._on if start < high and end > low]
            fallback = subtract([(low, high)], self._covered)
            key = _RATE_KEYS[index]
            days.append({
                "date": day.isoformat(),
                "weekday": DAYS[day.weekday()],
                "schedule": weekly_schedule(clipped, [day], zone)[DAYS[day.weekday()]],
                "fallback": weekly_schedule(fallback, [day], zone)[DAYS[day.weekday()]],
                "rates_available": day.isoformat() in self._rates,
                "rates_error": None if day.isoformat() in self._rates else self._errors.get(key),
                "clock_change": clock_changes(day, zone),
            })
        return {
            "configured": True,
            "enabled": self.active,
            "helper": self._settings["schedule"],
            "max_price": self._settings["max_price"],
            "must_have": self._settings["must_have"],
            "must_not_have": self._settings["must_not_have"],
            "show_comparison": self._settings.get("show_comparison", False),
            "state": self._computed(dt_util.utcnow(), None) if contains(self._covered, dt_util.utcnow()) else "fallback",
            "generated_at": self._generated_at.isoformat() if self._generated_at else None,
            "from": day_start.isoformat(),
            "week": weekly_schedule(intervals, dates, zone),
            "days": days,
            "helper_error": self._helper_error,
        }


def _normalized(blocks: list[dict[str, Any]]) -> list[dict[str, str]]:
    def text(value: Any) -> str:
        if isinstance(value, str):
            return "24:00:00" if value.startswith("23:59:59.999999") else value
        return "24:00:00" if value == value.max else value.isoformat()

    return [{"from": text(block["from"]), "to": text(block["to"])} for block in blocks]
