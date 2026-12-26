"""Tests for reading hand-ins from assessment pages in the coordinator."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from conftest import assessment_page, sb_due_work, schoolbox_due

from custom_components.schoolbox.coordinator import ISSUE_ASSESSMENT_PAGE_UNRECOGNISED
from custom_components.schoolbox.coordinator import SchoolboxUpdateCoordinator as Coordinator
from custom_components.schoolbox.exceptions import SchoolboxConnectionError, SchoolboxPermissionError

MELB = timezone(timedelta(hours=11))
NOW = datetime(2027, 2, 17, 10, 30, tzinfo=MELB)
PAGE_503 = "/learning/assessments/503/4021"
PAGE_504 = "/learning/assessments/504/4021"


@pytest.fixture(autouse=True)
def frozen(melbourne):  # pylint: disable=unused-argument
    """Freeze the integration's clock at NOW; tests move it with ``clock.return_value``."""
    with patch("custom_components.schoolbox.dates.get_offset_time", return_value=NOW) as clock:
        yield clock


@pytest.fixture(autouse=True)
def issues():
    """Record repair issues created and deleted."""
    with (
        patch("custom_components.schoolbox.coordinator.ir.async_create_issue") as create,
        patch("custom_components.schoolbox.coordinator.ir.async_delete_issue") as delete,
    ):
        yield create, delete


def _issue_calls(mock):
    return [call for call in mock.call_args_list if call.args[2].startswith(ISSUE_ASSESSMENT_PAGE_UNRECOGNISED)]


def _api(events, pages):
    """An API whose assessment pages are ``pages`` (path → HTML, or an exception to raise)."""
    api = AsyncMock()
    api.get_timetable.return_value = []
    api.get_events.return_value = list(events)

    async def page(path):
        found = pages[path.split("?")[0]]
        if isinstance(found, BaseException):
            raise found
        return found

    api.get_assessment_page.side_effect = page
    return api


def _overdue_and_upcoming(**kwargs):
    return [
        sb_due_work(503, title="Overdue Essay", due=schoolbox_due(-3), details=f"{PAGE_503}?returnUrl=abc", **kwargs),
        sb_due_work(504, title="Upcoming Folio", due=schoolbox_due(2), details=PAGE_504),
    ]


def _titles(tasks):
    return [t.title for t in tasks]


@pytest.mark.asyncio
async def test_handed_in_work_is_not_open(hass):
    """Work handed in early or late leaves the overdue and upcoming lists, though Schoolbox hasn't marked it."""
    api = _api(
        _overdue_and_upcoming(),
        {PAGE_503: assessment_page(("Feb 12, 2027 3:06pm",)), PAGE_504: assessment_page(("Feb 16, 2027 9:00am",))},
    )
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)

    student = (await coordinator._async_update_data()).student("4021")

    assert student.overdue == [] and student.upcoming == []
    essay = next(t for t in student.tasks if t.id == "503")
    assert essay.submitted and essay.submitted_at == "Feb 12, 2027 3:06pm"
    assert essay.is_done and not essay.is_completed


@pytest.mark.asyncio
async def test_work_not_handed_in_stays_open(hass):
    """Without a hand-in (or with no online hand-ins) the work still counts."""
    api = _api(_overdue_and_upcoming(), {PAGE_503: assessment_page(), PAGE_504: assessment_page(online=False)})
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)

    student = (await coordinator._async_update_data()).student("4021")

    assert _titles(student.overdue) == ["Overdue Essay"]
    assert _titles(student.upcoming) == ["Upcoming Folio"]


@pytest.mark.asyncio
async def test_pages_read_only_when_needed(hass, frozen):
    """A hand-in is remembered; open work is re-read hourly, and work without online hand-ins daily."""
    api = _api(_overdue_and_upcoming(), {PAGE_503: assessment_page(), PAGE_504: assessment_page(online=False)})
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)

    def reads():
        return [call.args[0].split("?")[0] for call in api.get_assessment_page.call_args_list]

    await coordinator._async_update_data()
    assert reads() == [PAGE_503, PAGE_504]

    frozen.return_value = NOW + timedelta(minutes=30)
    await coordinator._async_update_data()
    assert len(reads()) == 2

    frozen.return_value = NOW + timedelta(hours=1)
    api.get_assessment_page.side_effect = None
    api.get_assessment_page.return_value = assessment_page(("Feb 17, 2027 11:00am",))
    student = (await coordinator._async_update_data()).student("4021")
    assert reads()[2:] == [PAGE_503]
    assert student.overdue == []

    frozen.return_value = NOW + timedelta(days=1)
    await coordinator._async_update_data()
    # The hand-in isn't re-read; the task without online hand-ins is, a day on
    assert reads()[3:] == [PAGE_504]


@pytest.mark.asyncio
async def test_unreadable_page_keeps_what_was_known(hass, frozen):
    """A page that can't be read never fails the update, and a known hand-in isn't lost."""
    pages = {PAGE_503: assessment_page(("Feb 12, 2027 3:06pm",)), PAGE_504: SchoolboxConnectionError("down")}
    api = _api(_overdue_and_upcoming(), pages)
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)

    student = (await coordinator._async_update_data()).student("4021")
    assert student.overdue == []
    assert _titles(student.upcoming) == ["Upcoming Folio"]

    frozen.return_value = NOW + timedelta(hours=2)
    pages[PAGE_503] = SchoolboxPermissionError("no")
    student = (await coordinator._async_update_data()).student("4021")
    assert student.overdue == []


@pytest.mark.asyncio
async def test_unreadable_page_after_a_read_keeps_the_last_status(hass, frozen):
    """When a re-read fails, the last status read is kept."""
    pages = {PAGE_503: assessment_page(), PAGE_504: assessment_page()}
    api = _api(_overdue_and_upcoming(), pages)
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)
    await coordinator._async_update_data()

    frozen.return_value = NOW + timedelta(hours=2)
    pages[PAGE_503] = SchoolboxConnectionError("down")
    student = (await coordinator._async_update_data()).student("4021")
    assert _titles(student.overdue) == ["Overdue Essay"]


@pytest.mark.asyncio
async def test_completed_and_unlinked_work_not_read(hass):
    """Work Schoolbox marks completed, or without an assessment page, isn't looked up."""
    events = [
        sb_due_work(503, due=schoolbox_due(-3), details=PAGE_503, completed=True),
        sb_due_work(504, due=schoolbox_due(2)),
        {"data": {"meta": {"type": "Due Work"}}},
    ]
    api = _api(events, {})
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"])

    await coordinator._async_update_data()

    api.get_assessment_page.assert_not_called()


@pytest.mark.asyncio
async def test_forgets_tasks_no_longer_listed(hass):
    """Statuses are dropped for tasks that leave the calendar."""
    events = _overdue_and_upcoming()
    api = _api(events, {PAGE_503: assessment_page(), PAGE_504: assessment_page()})
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"])
    await coordinator._async_update_data()
    assert set(coordinator._hand_ins) == {("4021", "503"), ("4021", "504")}

    api.get_events.return_value = events[1:]
    await coordinator._async_update_data()
    assert set(coordinator._hand_ins) == {("4021", "504")}


@pytest.mark.asyncio
async def test_rebuild_keeps_hand_ins(hass):
    """Rebuilding from the last fetch (a dashboard change, midnight) keeps the hand-ins without re-reading."""
    api = _api(_overdue_and_upcoming(), {PAGE_503: assessment_page(("Feb 12, 2027",)), PAGE_504: assessment_page()})
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)
    coordinator.data = await coordinator._async_update_data()
    api.get_assessment_page.reset_mock()

    await coordinator.async_rebuild_from_last_fetch()

    assert coordinator.data.student("4021").overdue == []
    api.get_assessment_page.assert_not_called()


@pytest.mark.asyncio
async def test_unrecognised_page_warns_and_raises_an_issue(hass, frozen, issues, caplog):
    """A page with none of the known parts is logged once per task and raises an issue until it's readable."""
    create, delete = issues
    pages = {PAGE_503: "<html>a new layout</html>", PAGE_504: assessment_page()}
    api = _api(_overdue_and_upcoming(), pages)
    api.url = "https://school.example.edu.au"
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"], task_lookahead_days=7)

    student = (await coordinator._async_update_data()).student("4021")

    # It still counts, as not handed in
    assert _titles(student.overdue) == ["Overdue Essay"]
    [issue] = _issue_calls(create)
    assert issue.kwargs["translation_key"] == ISSUE_ASSESSMENT_PAGE_UNRECOGNISED
    assert issue.kwargs["translation_placeholders"] == {
        "count": "1",
        "page": f"https://school.example.edu.au{PAGE_503}",
        "issues_url": "https://github.com/matt-richardson/home-assistant-schoolbox/issues",
    }
    assert caplog.text.count("Couldn't tell from task 503") == 1

    frozen.return_value = NOW + timedelta(hours=1)
    await coordinator._async_update_data()
    assert caplog.text.count("Couldn't tell from task 503") == 1

    frozen.return_value = NOW + timedelta(hours=2)
    pages[PAGE_503] = assessment_page(("Feb 12, 2027",))
    delete.reset_mock()
    student = (await coordinator._async_update_data()).student("4021")
    assert student.overdue == []
    assert _issue_calls(delete)


@pytest.mark.asyncio
async def test_unrecognised_task_leaving_the_calendar_clears_the_issue(hass, issues):
    """The issue goes when the task with the unrecognised page is no longer listed."""
    _create, delete = issues
    events = _overdue_and_upcoming()
    api = _api(events, {PAGE_503: "<html>a new layout</html>", PAGE_504: assessment_page()})
    coordinator = Coordinator(hass=hass, api=api, student_ids=["4021"])
    await coordinator._async_update_data()

    api.get_events.return_value = events[1:]
    delete.reset_mock()
    await coordinator._async_update_data()

    assert _issue_calls(delete)
    assert not coordinator._unrecognised
