"""Tests for applying dashboard due date changes in the coordinator."""

import copy
from datetime import datetime, timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.schoolbox.coordinator import SchoolboxUpdateCoordinator
from custom_components.schoolbox.exceptions import SchoolboxConnectionError
from tests.conftest import sb_due_work, schoolbox_due


@pytest.fixture
def change_store():
    """A TaskChangeStore whose persistence is mocked."""
    from unittest.mock import MagicMock, patch

    from custom_components.schoolbox.task_changes import TaskChangeStore

    with patch("custom_components.schoolbox.task_changes.Store"):
        store = TaskChangeStore(MagicMock(), "entry-1")
    return store


def _dated_task(task_id, days_from_today, title=None):
    return sb_due_work(task_id, title=title or f"task {task_id}", due=schoolbox_due(days_from_today))


def _student(data):
    return next(iter(data.students.values()))


def _titles(tasks):
    return [t.title for t in tasks]


async def _coordinator_with(hass, mock_api, change_store, tasks):
    mock_api.get_events.return_value = tasks
    coordinator = SchoolboxUpdateCoordinator(
        hass=hass, api=mock_api, student_ids=["s1"], task_lookahead_days=7, change_store=change_store
    )
    coordinator.data = await coordinator._async_update_data()
    return coordinator


def _today():
    from custom_components.schoolbox.dates import get_offset_time

    return get_offset_time().date()


@pytest.mark.asyncio
async def test_change_moves_task_out_of_overdue(hass: HomeAssistant, mock_api, change_store):
    """A dashboard date change counts straight away in the filters."""
    from custom_components.schoolbox.task_changes import set_change

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, -1, "Late")])
    student_id = next(iter(coordinator.data.students))
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today() - timedelta(days=1),
        new_due=_today() + timedelta(days=3),
        reason="x",
        now=datetime.now(),
    )

    student = _student(await coordinator._async_update_data())

    assert _titles(student.overdue) == []
    assert _titles(student.upcoming) == ["Late"]
    [task] = student.upcoming
    assert task.due_date_changed is True
    assert task.change_reason == "x"
    assert task.schoolbox_due == _today() - timedelta(days=1)
    assert task.due == _today() + timedelta(days=3)
    assert task.change["active"]["new_due_date"] == (_today() + timedelta(days=3)).isoformat()


@pytest.mark.asyncio
async def test_unchanged_task_fields(hass: HomeAssistant, mock_api, change_store):
    """Tasks without a change report Schoolbox's date and no change."""
    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, 2)])
    [task] = _student(coordinator.data).tasks
    assert task.due_date_changed is False
    assert task.change_reason is None
    assert task.schoolbox_due == _today() + timedelta(days=2)
    assert task.change["active"] is None


@pytest.mark.asyncio
async def test_note_only_stays_overdue(hass: HomeAssistant, mock_api, change_store):
    """A note doesn't change the date, so the task stays overdue."""
    from custom_components.schoolbox.task_changes import set_change

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, -1, "Late")])
    student_id = next(iter(coordinator.data.students))
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today() - timedelta(days=1),
        new_due=None,
        reason="Doing it in class today",
        now=datetime.now(),
    )

    overdue = _student(await coordinator._async_update_data()).overdue

    assert _titles(overdue) == ["Late"]
    assert overdue[0].due_date_changed is False
    assert overdue[0].change_reason == "Doing it in class today"


@pytest.mark.asyncio
async def test_school_change_wins(hass: HomeAssistant, mock_api, change_store):
    """When Schoolbox's date changes, it replaces the dashboard date."""
    from custom_components.schoolbox.task_changes import set_change

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, 0)])
    student_id = next(iter(coordinator.data.students))
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today(),
        new_due=_today() + timedelta(days=5),
        reason=None,
        now=datetime.now(),
    )

    mock_api.get_events.return_value = [_dated_task(1, 2)]
    [task] = _student(await coordinator._async_update_data()).tasks

    assert task.due == _today() + timedelta(days=2)
    assert task.due_date_changed is False
    assert task.change["ended"][-1]["ended_by"] == "school_changed"


@pytest.mark.asyncio
async def test_observing_saves_store(hass: HomeAssistant, mock_api, change_store):
    """New or changed Schoolbox dates are saved; an unchanged poll doesn't save again."""
    from unittest.mock import MagicMock

    change_store.async_save_delayed = MagicMock()
    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, 2)])
    saves = change_store.async_save_delayed.call_count
    assert saves >= 1
    await coordinator._async_update_data()
    assert change_store.async_save_delayed.call_count == saves


@pytest.mark.asyncio
async def test_rebuild_does_not_call_api(hass: HomeAssistant, mock_api, change_store):
    """Rebuilding after a change reuses the last fetch and pushes the new data."""
    from unittest.mock import MagicMock

    from custom_components.schoolbox.task_changes import set_change

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, -1, "Late")])
    coordinator.async_set_updated_data = MagicMock()
    coordinator.async_update_listeners = MagicMock()
    change_store.async_save_delayed = MagicMock()
    calls = (mock_api.get_timetable.call_count, mock_api.get_events.call_count)
    student_id = next(iter(coordinator.data.students))
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today() - timedelta(days=1),
        new_due=_today(),
        reason=None,
        now=datetime.now(),
    )

    await coordinator.async_rebuild_from_last_fetch()

    assert (mock_api.get_timetable.call_count, mock_api.get_events.call_count) == calls
    # Entities are updated without rescheduling the next Schoolbox poll
    coordinator.async_set_updated_data.assert_not_called()
    coordinator.async_update_listeners.assert_called_once()
    assert coordinator.last_update_success is True
    new_data = coordinator.data
    assert _titles(_student(new_data).due_today) == ["Late"]
    assert _student(new_data).lessons == _student(coordinator.data).lessons
    # The service saves the change itself; with no new Schoolbox dates the rebuild has nothing to save
    change_store.async_save_delayed.assert_not_called()


@pytest.mark.asyncio
async def test_rebuild_without_data_does_nothing(hass: HomeAssistant, mock_api, change_store):
    """Before the first successful update there's nothing to rebuild."""
    from unittest.mock import MagicMock

    coordinator = SchoolboxUpdateCoordinator(hass=hass, api=mock_api, student_ids=["s1"], change_store=change_store)
    coordinator.async_set_updated_data = MagicMock()
    await coordinator.async_rebuild_from_last_fetch()
    coordinator.async_set_updated_data.assert_not_called()


@pytest.mark.asyncio
async def test_failed_update_keeps_changes(hass: HomeAssistant, mock_api, change_store):
    """A failed fetch never clears saved changes."""
    from custom_components.schoolbox.task_changes import set_change, task_record

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, -1)])
    student_id = next(iter(coordinator.data.students))
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today() - timedelta(days=1),
        new_due=_today(),
        reason=None,
        now=datetime.now(),
    )

    mock_api.get_events.side_effect = SchoolboxConnectionError("down")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert task_record(change_store.state, student_id, 1)["active"] is not None


@pytest.mark.asyncio
async def test_partial_failure_leaves_store_and_last_fetch_untouched(hass: HomeAssistant, mock_api, change_store):
    """If any student's fetch fails, no student's dates are observed and the last fetch is kept as it was."""
    from custom_components.schoolbox.task_changes import set_change, task_record

    mock_api.get_events.side_effect = None
    mock_api.get_events.return_value = [_dated_task(1, 0)]
    coordinator = SchoolboxUpdateCoordinator(
        hass=hass, api=mock_api, task_lookahead_days=7, change_store=change_store, student_ids=["a", "b"]
    )
    coordinator.data = await coordinator._async_update_data()
    set_change(
        change_store.state,
        "a",
        1,
        schoolbox_due=_today(),
        new_due=_today() + timedelta(days=5),
        reason=None,
        now=datetime.now(),
    )
    last_raw = {sid: dict(raw) for sid, raw in coordinator._last_raw.items()}

    async def tasks_for(student_id, start, end):  # pylint: disable=unused-argument
        if student_id == "b":
            raise SchoolboxConnectionError("down")
        return [_dated_task(1, 2)]  # the school moved student a's task

    mock_api.get_events.side_effect = tasks_for
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert task_record(change_store.state, "a", 1)["active"] is not None
    assert task_record(change_store.state, "a", 1)["school_changes"] == []
    assert coordinator._last_raw == last_raw


@pytest.mark.asyncio
async def test_rebuild_during_outage_keeps_entities_unavailable(hass: HomeAssistant, mock_api, change_store):
    """A change saved while Schoolbox is down is applied, but doesn't mark the stale data as a successful update."""
    from unittest.mock import MagicMock

    from custom_components.schoolbox.task_changes import set_change

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, -1, "Late")])
    coordinator.last_update_success = False  # the last poll failed
    coordinator.async_set_updated_data = MagicMock()
    coordinator.async_update_listeners = MagicMock()
    student_id = next(iter(coordinator.data.students))
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today() - timedelta(days=1),
        new_due=_today(),
        reason=None,
        now=datetime.now(),
    )

    await coordinator.async_rebuild_from_last_fetch()

    coordinator.async_set_updated_data.assert_not_called()
    coordinator.async_update_listeners.assert_called_once()
    assert coordinator.last_update_success is False
    assert _titles(_student(coordinator.data).due_today) == ["Late"]


@pytest.mark.asyncio
async def test_coordinator_data_is_schoolbox_data(hass: HomeAssistant, mock_api, change_store):
    """After a refresh the coordinator holds typed data."""
    from custom_components.schoolbox.models import SchoolboxData, Task

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, 2)])

    assert isinstance(coordinator.data, SchoolboxData)
    [student_id] = coordinator.data.students
    assert isinstance(coordinator.data.student(student_id).tasks[0], Task)


@pytest.mark.asyncio
async def test_rebuild_twice_is_stable(hass: HomeAssistant, mock_api, change_store):
    """Rebuilding re-applies changes to the cached raw data without altering it."""
    from unittest.mock import MagicMock

    from custom_components.schoolbox.task_changes import set_change

    coordinator = await _coordinator_with(hass, mock_api, change_store, [_dated_task(1, -1, "Late")])
    coordinator.async_update_listeners = MagicMock()
    [student_id] = coordinator.data.students
    set_change(
        change_store.state,
        student_id,
        1,
        schoolbox_due=_today() - timedelta(days=1),
        new_due=_today() + timedelta(days=2),
        reason="x",
        now=datetime.now(),
    )

    raw_before = copy.deepcopy(coordinator._last_raw)

    await coordinator.async_rebuild_from_last_fetch()
    first = coordinator.data.students
    await coordinator.async_rebuild_from_last_fetch()

    assert coordinator.data.students == first
    assert first[student_id].tasks[0].due == _today() + timedelta(days=2)
    assert coordinator._last_raw == raw_before
