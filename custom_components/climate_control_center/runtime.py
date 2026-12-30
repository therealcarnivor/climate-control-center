"""Runtime objects for the inactive-by-default integration."""

import asyncio
from dataclasses import dataclass, field
from typing import Awaitable, Callable, TYPE_CHECKING

from .action_history import ActionHistory
from .control_state import ControlStateStore
from .exclusions import ExclusionStore
from .storage import AutomationSelectionStore, ConfigurationStore, HandoverStore

if TYPE_CHECKING:
    from .agile import AgileManager
    from .controller import Controller
    from .notifications import NotificationStore, ReviewNotifier
    from .transition_monitor import TransitionMonitor


@dataclass(slots=True)
class RuntimeData:
    """Shared stores and an inactive controller."""

    configuration: ConfigurationStore
    exclusions: ExclusionStore
    control_state: ControlStateStore
    handover: HandoverStore
    automation_selection: AutomationSelectionStore
    action_history: ActionHistory
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stop_monitor: Callable[[], Awaitable[None]] | None = None
    transition_monitor: "TransitionMonitor | None" = None
    controller: "Controller | None" = None
    agile: "AgileManager | None" = None
    notifications: "NotificationStore | None" = None
    notifier: "ReviewNotifier | None" = None
