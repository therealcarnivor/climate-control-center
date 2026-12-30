"""Reconcile schedule exclusions without directly controlling equipment."""

import asyncio
from datetime import datetime, timedelta
import logging

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .runtime import RuntimeData
from .websocket import reconcile_exclusions

_LOGGER = logging.getLogger(__name__)


class ExclusionMonitor:
    """Keep schedule exclusions current while the integration is loaded."""

    def __init__(self, hass: HomeAssistant, runtime: RuntimeData) -> None:
        self._hass = hass
        self._runtime = runtime
        self._tasks: set[asyncio.Task[None]] = set()
        self._issues: tuple[str, ...] = ()
        self._unsubscribers = [
            hass.bus.async_listen(EVENT_STATE_CHANGED, self._state_changed),
            async_track_time_interval(hass, self._interval, timedelta(minutes=1)),
        ]
        self._start_refresh()

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        old = event.data["old_state"]
        new = event.data["new_state"]
        if (
            old is not None and new is not None
            and new.entity_id.startswith("schedule.")
            and old.state == "off" and new.state == "on"
            and not (self._runtime.agile and self._runtime.agile.owns(new.entity_id))
        ):
            self._start_refresh(new.entity_id, new.last_changed)

    @callback
    def _interval(self, _now: datetime) -> None:
        self._start_refresh()

    @callback
    def _start_refresh(
        self, schedule: str | None = None, occurred_at: datetime | None = None
    ) -> None:
        task = self._hass.async_create_task(self._refresh(schedule, occurred_at))
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    @callback
    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOGGER.error("Schedule exclusion reconciliation failed", exc_info=error)

    async def _refresh(self, schedule: str | None, occurred_at: datetime | None) -> None:
        async with self._runtime.lock:
            snapshot = await self._runtime.configuration.async_load()
            before = await self._runtime.exclusions.async_load() if self._runtime.controller and self._runtime.controller.enabled else None
            records, issues = await reconcile_exclusions(
                self._hass, self._runtime, snapshot["configuration"],
                observed_schedule=schedule, observed_at=occurred_at,
            )
            if before is not None and records != before and self._runtime.controller:
                self._runtime.controller.request_evaluation()
        current = tuple(issues)
        if current != self._issues:
            for issue in current:
                _LOGGER.warning("Schedule exclusion: %s", issue)
            self._issues = current

    async def async_stop(self) -> None:
        """Stop listeners and wait for pending reconciliations to cancel."""
        for unsubscribe in self._unsubscribers:
            unsubscribe()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
