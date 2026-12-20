"""Due date changes made on the dashboard, and changes the school made in Schoolbox.

Schoolbox's due date can't be changed from here, so a change made on the dashboard is
kept in Home Assistant and applied on top of Schoolbox's date. The rules are pure
functions over a JSON-able state, so they can be tested without Home Assistant:

    {student_id: {task_id: {
        "last_schoolbox_due": "YYYY-MM-DD" | None,   # Schoolbox's date when last seen
        "active": Change | None,                   # the change in force, if any
        "ended": [Change + ended_at/ended_by],     # history of earlier changes
        "school_changes": [{"from", "to", "seen_at"}],
        "missing_since": "YYYY-MM-DD",            # only while Schoolbox hasn't returned it
    }}}

A Change is {"new_due_date", "reason", "schoolbox_due_at_change", "changed_at",
"confirmed"}; a note is a change with no new_due_date. The school's date wins: when
Schoolbox's date moves, the active change ends, unless the school moved it to the same
date, which confirms it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .models import Task

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.task_changes.{{entry_id}}"

ENDED_UNDONE = "undone"
ENDED_SCHOOL_CHANGED = "school_changed"
ENDED_REPLACED = "replaced"

# How long a task's record is kept after Schoolbox stops returning it. Schoolbox's
# calendar is fetched for a window of dates, so a task can drop out because it fell
# outside the window, was deleted, or one response came back short; the grace period
# keeps a record (and its dashboard date and history) through all but a deletion.
MISSING_GRACE = timedelta(days=21)


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


def _new_record(schoolbox_due: date | None) -> dict[str, Any]:
    return {"last_schoolbox_due": _iso(schoolbox_due), "active": None, "ended": [], "school_changes": []}


def _end_active(record: dict[str, Any], ended_by: str, now: datetime) -> None:
    record["ended"].append({**record["active"], "ended_at": now.isoformat(), "ended_by": ended_by})
    record["active"] = None


def task_record(state: dict[str, Any], student_id: str, task_id: Any) -> dict[str, Any] | None:
    """Return the stored record for a task, or None."""
    return state.get(student_id, {}).get(str(task_id))


def observe_schoolbox_dates(
    state: dict[str, Any], student_id: str, schoolbox_dues: dict[str, date | None], now: datetime
) -> bool:
    """Record Schoolbox's current due dates for a student's tasks; return whether state changed.

    New tasks get a baseline (no school change). A changed date is logged as a school
    change and ends the active dashboard change, or confirms it if the dates now match.
    A task Schoolbox stops returning is kept for MISSING_GRACE before its record is
    dropped. When Schoolbox returned no due work at all, nothing is marked missing: that
    is more likely a short response than every task going at once.
    """
    dues = {str(task_id): _iso(due) for task_id, due in schoolbox_dues.items()}
    records = state.setdefault(student_id, {})
    changed = False

    if dues:
        changed = _note_missing(records, set(dues), now)

    for task_id, due in dues.items():
        record = records.get(task_id)
        if record is None:
            records[task_id] = {**_new_record(None), "last_schoolbox_due": due}
            changed = True
            continue
        if record.pop("missing_since", None) is not None:
            changed = True
        if record["last_schoolbox_due"] == due:
            continue
        record["school_changes"].append({"from": record["last_schoolbox_due"], "to": due, "seen_at": now.isoformat()})
        record["last_schoolbox_due"] = due
        active = record["active"]
        if active is not None:
            if active["new_due_date"] is not None and active["new_due_date"] == due:
                active["confirmed"] = True
            else:
                _end_active(record, ENDED_SCHOOL_CHANGED, now)
        changed = True

    if not records:
        del state[student_id]
    return changed


def _note_missing(records: dict[str, Any], seen: set[str], now: datetime) -> bool:
    """Stamp records Schoolbox didn't return, and drop those missing for longer than the grace period."""
    changed = False
    today = now.date()
    for task_id in [tid for tid in records if tid not in seen]:
        record = records[task_id]
        missing_since = record.get("missing_since")
        if missing_since is None:
            record["missing_since"] = today.isoformat()
            changed = True
        elif today - date.fromisoformat(missing_since) > MISSING_GRACE:
            del records[task_id]
            changed = True
    return changed


def earliest_active_change(state: dict[str, Any], student_id: str, since: date) -> date | None:
    """Schoolbox's date for the earliest task with a dashboard date on or after ``since``.

    A task moved later on the dashboard must still be fetched while its dashboard date is
    current, even once Schoolbox's own date is long past, or it would vanish from view.
    """
    earliest: date | None = None
    for record in state.get(student_id, {}).values():
        active = record.get("active")
        if not active or not active.get("new_due_date") or not record.get("last_schoolbox_due"):
            continue
        if date.fromisoformat(active["new_due_date"]) < since:
            continue
        schoolbox_due = date.fromisoformat(record["last_schoolbox_due"])
        if earliest is None or schoolbox_due < earliest:
            earliest = schoolbox_due
    return earliest


def set_change(
    state: dict[str, Any],
    student_id: str,
    task_id: Any,
    *,
    schoolbox_due: date | None,
    new_due: date | None,
    reason: str | None,
    now: datetime,
) -> None:
    """Make a dashboard change: a new due date, a note (reason only), or both.

    Raises:
        ValueError: "nothing_to_change" if there's neither a new date nor a reason.
    """
    reason = (reason or "").strip() or None
    if new_due is not None and new_due == schoolbox_due:
        # A "move" to Schoolbox's own date is no move: with a reason it's a note,
        # without one it puts a moved task back (undo)
        new_due = None
        existing = task_record(state, student_id, task_id)
        if reason is None and existing is not None and existing["active"] is not None:
            _end_active(existing, ENDED_UNDONE, now)
            return
    if new_due is None and reason is None:
        raise ValueError("nothing_to_change")
    records = state.setdefault(student_id, {})
    record = records.setdefault(str(task_id), _new_record(schoolbox_due))
    if record["active"] is not None:
        _end_active(record, ENDED_REPLACED, now)
    record["active"] = {
        "new_due_date": _iso(new_due),
        "reason": reason,
        "schoolbox_due_at_change": _iso(schoolbox_due),
        "changed_at": now.isoformat(),
        "confirmed": False,
    }


def clear_change(state: dict[str, Any], student_id: str, task_id: Any, now: datetime) -> None:
    """Undo the active dashboard change, keeping it in the history.

    Raises:
        ValueError: "no_change" if the task has no active change.
    """
    record = task_record(state, student_id, task_id)
    if record is None or record["active"] is None:
        raise ValueError("no_change")
    _end_active(record, ENDED_UNDONE, now)


def effective_due(state: dict[str, Any], student_id: str, task_id: Any, schoolbox_due: date | None) -> date | None:
    """Return the due date in force: the dashboard date if one is active, else Schoolbox's."""
    record = task_record(state, student_id, task_id)
    if record and record["active"] and record["active"]["new_due_date"]:
        return date.fromisoformat(record["active"]["new_due_date"])
    return schoolbox_due


def apply_changes(
    change_store: TaskChangeStore | None, student_id: str, tasks: list[Task], now: datetime
) -> list[Task]:
    """Record Schoolbox's dates for a student's tasks and return them with the date in force applied.

    Each returned task keeps Schoolbox's own date in ``schoolbox_due``, has the date in force
    in ``due`` and carries its change record in ``change``. The store is saved only if
    Schoolbox's dates changed. With no store the tasks are returned as they are.
    """
    if change_store is None:
        return tasks
    state = change_store.state
    if observe_schoolbox_dates(state, student_id, {task.id: task.schoolbox_due for task in tasks}, now):
        change_store.async_save_delayed()
    return [
        replace(
            task,
            due=effective_due(state, student_id, task.id, task.schoolbox_due),
            change=task_record(state, student_id, task.id),
        )
        for task in tasks
    ]


class TaskChangeStore:
    """Persists one config entry's task changes in Home Assistant's storage."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Create the store for a config entry."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY.format(entry_id=entry_id))
        self._state: dict[str, Any] = {}
        self._save_pending = False
        self._closed = False

    @property
    def state(self) -> dict[str, Any]:
        """The current state (mutated in place by the rule functions)."""
        return self._state

    async def async_load(self) -> None:
        """Load saved changes, starting empty if there are none."""
        data = await self._store.async_load() or {}
        self._state = data.get("tasks", {})

    def forget_students_except(self, student_ids: list[str]) -> bool:
        """Drop the changes of students no longer configured; return whether any were dropped."""
        removed = [sid for sid in self._state if sid not in student_ids]
        for sid in removed:
            del self._state[sid]
        return bool(removed)

    def async_save_delayed(self) -> None:
        """Save the state shortly, coalescing bursts of changes."""
        if self._closed:
            # Unloaded: a late save from an update still running must not overwrite a
            # reloaded entry's saves or recreate a removed entry's file
            return
        self._save_pending = True
        self._store.async_delay_save(self._data_to_save, 1)

    def _data_to_save(self) -> dict[str, Any]:
        self._save_pending = False
        return {"tasks": self._state}

    async def async_flush(self) -> None:
        """Write a pending save now and stop saving (on unload), so a reload or removal can't lose or resurrect it."""
        self._closed = True
        if self._save_pending:
            self._save_pending = False
            await self._store.async_save(self._data_to_save())

    async def async_remove(self) -> None:
        """Delete the saved state (the config entry was removed)."""
        await self._store.async_remove()
