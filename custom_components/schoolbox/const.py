"""Constants for the Schoolbox integration."""

from datetime import timedelta
from typing import TypedDict

DOMAIN = "schoolbox"

# Configuration keys
CONF_URL = "url"
CONF_TOKEN = "token"
CONF_STUDENTS = "students"  # list of {"id": "4021", "name": "Alex"}
CONF_SCHOOL_NAME = "school_name"
CONF_TASK_LOOKAHEAD_DAYS = "task_lookahead_days"
CONF_SHOW_CLASS_TIMES = "show_class_times"

# Defaults
DEFAULT_SCAN_INTERVAL = timedelta(minutes=15)
DEFAULT_TASK_LOOKAHEAD_DAYS = 7
DEFAULT_SHOW_CLASS_TIMES = False

# How far around today the coordinator fetches
TIMETABLE_DAYS_AHEAD = 70  # lessons: far enough to reach next term across the summer holidays
EVENTS_DAYS_BEHIND = 28  # due work still open (overdue) and recent school events
# Furthest back the events fetch reaches to keep tasks moved later on the dashboard in view
EVENTS_MAX_DAYS_BEHIND = 180
EVENTS_DAYS_AHEAD = 90  # due work and school events coming up

# Warn this many days before the API token expires
TOKEN_EXPIRY_WARNING_DAYS = 30

# Websocket command for the dashboard cards
WS_TYPE_CHILD_OVERVIEW = f"{DOMAIN}/student_overview"

# Dashboard cards, served by the integration
FRONTEND_URL_BASE = "/schoolbox_frontend"
CARD_FILENAME = "schoolbox-cards.js"

# API
CALENDAR_PATH = "/calendar/ajax/full"
# The calendar endpoint is documented for ranges of up to a month
MAX_CALENDAR_RANGE = timedelta(days=31)
CALENDAR_SCOPE = "https://schoolbox.education/scope/calendar:readonly"
TOKEN_HELP_URL = "https://github.com/matt-richardson/home-assistant-schoolbox#getting-a-token"
ISSUES_URL = "https://github.com/matt-richardson/home-assistant-schoolbox/issues"
# Hand-ins are only on each task's assessment page (the calendar's "completed" is the
# teacher's mark), so open tasks' pages are read, no more often than these
ASSESSMENT_PATH_PREFIX = "/learning/assessments/"
SUBMISSION_RECHECK = timedelta(hours=1)  # not handed in yet
NO_ONLINE_SUBMISSION_RECHECK = timedelta(days=1)  # the task doesn't take online hand-ins

# Calendar event types (data.meta.type) Schoolbox uses for due work
DUE_WORK_TYPE = "Due Work"

# Sensor types
SENSOR_UPCOMING_TASKS = "upcoming_tasks"
SENSOR_TASKS_DUE_TODAY = "tasks_due_today"
SENSOR_OVERDUE_TASKS = "overdue_tasks"
SENSOR_CURRENT_CLASS = "current_class"
SENSOR_NEXT_CLASS = "next_class"


class SensorConfig(TypedDict):
    """Type definition for sensor configuration."""

    name: str
    icon: str
    unit: str | None
    device_class: str | None


# Sensor configurations
SENSOR_TYPES: dict[str, SensorConfig] = {
    SENSOR_UPCOMING_TASKS: {
        "name": "Upcoming Tasks",
        "icon": "mdi:clipboard-text",
        "unit": "tasks",
        "device_class": None,
    },
    SENSOR_TASKS_DUE_TODAY: {
        "name": "Tasks Due Today",
        "icon": "mdi:clipboard-alert",
        "unit": "tasks",
        "device_class": None,
    },
    SENSOR_OVERDUE_TASKS: {
        "name": "Overdue Tasks",
        "icon": "mdi:alert-circle",
        "unit": "tasks",
        "device_class": None,
    },
    SENSOR_CURRENT_CLASS: {
        "name": "Current Class",
        "icon": "mdi:school",
        "unit": None,
        "device_class": None,
    },
    SENSOR_NEXT_CLASS: {
        "name": "Next Class",
        "icon": "mdi:clock-outline",
        "unit": None,
        "device_class": None,
    },
}

# Task completion statuses
TASK_STATUS_TODO = "Todo"
TASK_STATUS_COMPLETED = "Completed"

# Error retry configuration
MAX_RETRIES = 3
RETRY_DELAY_BASE = 2  # Exponential backoff base in seconds
TIMEOUT_SECONDS = 30
