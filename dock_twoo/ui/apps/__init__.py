"""Apps package for Dock T(w)oo."""

from dock_twoo.ui.apps.scheduler_app import SchedulerAppWidget
from dock_twoo.ui.apps.meetings_app import MeetingsAppWidget
from dock_twoo.ui.apps.summary_app import SummaryAppWidget
from dock_twoo.ui.apps.tracer_app import SystemTracerAppWidget
from dock_twoo.ui.apps.browser_app import BrowserAppWidget
from dock_twoo.ui.apps.live_trail_app import LiveTrailAppWidget
from dock_twoo.ui.apps.dashboard_app import DashboardAppWidget
from dock_twoo.ui.apps.tasks_app import TasksAppWidget
from dock_twoo.ui.apps.base_app import BaseAttachedApp
from dock_twoo.ui.apps.brain_app import BrainAppWidget
from dock_twoo.ui.apps.calendar_app import CalendarAppWidget
from dock_twoo.ui.apps.chat_app import ChatAppWidget
from dock_twoo.ui.apps.notes_app import NotesAppWidget
from dock_twoo.ui.apps.notifications_app import NotificationsAppWidget
from dock_twoo.ui.apps.settings_app import SettingsAppWidget
from dock_twoo.ui.apps.vault_app import VaultAppWidget
from dock_twoo.ui.apps.weather_app import WeatherAppWidget

__all__ = [
    "BaseAttachedApp",
    "NotesAppWidget",
    "TasksAppWidget",
    "SummaryAppWidget",
    "SystemTracerAppWidget",
    "BrowserAppWidget",
    "MeetingsAppWidget",
    "SchedulerAppWidget",
    "DashboardAppWidget",
    "LiveTrailAppWidget",
    "VaultAppWidget",
    "BrainAppWidget",
    "CalendarAppWidget",
    "WeatherAppWidget",
    "NotificationsAppWidget",
    "ChatAppWidget",
    "SettingsAppWidget",
]
