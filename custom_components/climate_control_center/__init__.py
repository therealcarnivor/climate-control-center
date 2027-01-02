"""Climate simulation and administrator-controlled equipment integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .action_history import ActionHistory
from .agile import AgileManager
from .card import async_register_card
from .const import DOMAIN
from .control_state import ControlStateStore
from .controller import Controller
from .exclusions import ExclusionStore
from .exclusion_monitor import ExclusionMonitor
from .notifications import NotificationStore, ReviewNotifier
from .runtime import RuntimeData
from .storage import AutomationSelectionStore, ConfigurationStore, HandoverStore
from .transition_monitor import TransitionMonitor
from .websocket import register_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the protected configuration and preview commands."""
    register_commands(hass)
    await async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Load configuration and watch for a recorded startup handover."""
    store = ConfigurationStore(hass)
    exclusions = ExclusionStore(hass)
    control_state = ControlStateStore(hass)
    handover = HandoverStore(hass)
    automation_selection = AutomationSelectionStore(hass)
    action_history = ActionHistory(hass)
    await action_history.async_load()
    try:
        snapshot = await store.async_load()
        await exclusions.async_load()
        await control_state.async_load()
        handover_record = await handover.async_load()
        await automation_selection.async_load()
    except ValueError as err:
        raise ConfigEntryError(f"Invalid stored climate settings: {err}") from err
    runtime = RuntimeData(store, exclusions, control_state, handover, automation_selection, action_history)
    monitor = ExclusionMonitor(hass, runtime)
    runtime.stop_monitor = monitor.async_stop
    runtime.agile = AgileManager(hass, runtime)
    try:
        await runtime.agile.async_load(snapshot["configuration"])
    except ValueError as err:
        await monitor.async_stop()
        raise ConfigEntryError(f"Invalid stored climate settings: {err}") from err
    runtime.transition_monitor = TransitionMonitor(hass, runtime, snapshot)
    runtime.controller = Controller(hass, runtime, recovery_required=handover_record["active"])
    runtime.notifications = NotificationStore(hass)
    runtime.notifier = ReviewNotifier(hass, runtime.notifications, runtime.controller, runtime.handover, runtime.configuration)
    runtime.notifier.async_start()
    hass.data[DOMAIN] = runtime
    if handover_record["active"] and hass.state in (CoreState.not_running, CoreState.starting):
        runtime.controller.start_auto_recovery(snapshot["configuration"], tuple(handover_record["legacy"]))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Remove access to the configuration when the entry is unloaded."""
    runtime = hass.data.pop(DOMAIN, None)
    if isinstance(runtime, RuntimeData):
        if runtime.notifier:
            runtime.notifier.async_stop()
        try:
            try:
                if runtime.controller:
                    await runtime.controller.async_deactivate(preserve_handover=True)
            finally:
                if runtime.transition_monitor:
                    await runtime.transition_monitor.async_stop()
        finally:
            try:
                if runtime.agile:
                    await runtime.agile.async_stop()
                if runtime.stop_monitor:
                    await runtime.stop_monitor()
            finally:
                await runtime.action_history.async_flush()
    return True
