"""Tests for the typed Schoolbox models, built from events shaped like Schoolbox's calendar API."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import make_data, make_student, make_task, sb_due_work, sb_event, sb_lesson

from custom_components.schoolbox.models import (
    UNKNOWN_SUBJECT,
    Bucket,
    Lesson,
    SchoolEvent,
    Task,
    bucket,
    is_due_work,
    parse_time,
    without_code,
)

TODAY = date(2026, 11, 14)
MELB = timezone(timedelta(hours=11))


def test_bucket_edges():
    assert bucket(None, TODAY, 7) is Bucket.NO_DATE
    assert bucket(date(2026, 11, 13), TODAY, 7) is Bucket.OVERDUE
    assert bucket(date(2026, 11, 14), TODAY, 7) is Bucket.THIS_WEEK
    assert bucket(date(2026, 11, 20), TODAY, 7) is Bucket.THIS_WEEK
    assert bucket(date(2026, 11, 21), TODAY, 7) is Bucket.LATER


def test_bucket_accepts_float_lookahead():
    assert bucket(date(2026, 11, 20), TODAY, 7.0) is Bucket.THIS_WEEK
    assert bucket(date(2026, 11, 21), TODAY, 7.0) is Bucket.LATER


def test_parse_time(melbourne):  # pylint: disable=unused-argument
    """Offsets are kept, naive times and dates are Home Assistant local, junk is None."""
    assert parse_time("2027-02-01T08:55:00+11:00") == datetime(2027, 2, 1, 8, 55, tzinfo=MELB)
    assert parse_time("2027-02-01T08:55:00Z") == datetime(2027, 2, 1, 8, 55, tzinfo=timezone.utc)
    naive = parse_time("2027-02-01T08:55:00")
    assert naive.utcoffset() == timedelta(hours=11)
    assert parse_time("2027-02-01").hour == 0
    for value in ("", None, "soon", 5):
        assert parse_time(value) is None


def test_without_code():
    assert without_code("Year 10A English (-EN01-A)") == "Year 10A English"
    assert without_code("Year 9 Homegroup 9D") == "Year 9 Homegroup 9D"
    assert without_code("(-EN01-A)") is None
    assert without_code(None) is None


def test_is_due_work():
    assert is_due_work(sb_due_work())
    assert not is_due_work(sb_event())
    assert is_due_work({"data": {"meta": {"assessmentType": "task"}}})
    assert not is_due_work({"data": "not a dict"})
    assert not is_due_work({})


# --- Lessons ---------------------------------------------------------------


def test_lesson_from_timetable_event():
    """The title gives the day, period, subject (without its code) and room."""
    lesson = Lesson.from_schoolbox(
        sb_lesson(
            datetime(2027, 2, 1, 8, 55, tzinfo=MELB), subject="Year 9 Food Technology", code="-FT01-B", room="F12"
        )
    )
    assert lesson.start == datetime(2027, 2, 1, 8, 55, tzinfo=MELB)
    assert lesson.end == datetime(2027, 2, 1, 9, 55, tzinfo=MELB)
    assert lesson.subject == "Year 9 Food Technology"
    assert lesson.period == "Period 1"
    assert lesson.day == "Day 6"
    assert lesson.location == "F12"
    assert lesson.code == "-FT01-B"
    assert lesson.description == "-FT01-B"


def test_lesson_homegroup_title():
    """A homegroup lesson: "Day 6, Homegroup, Year 9 Homegroup 9D (-HG01-D), B07"."""
    event = sb_lesson(
        datetime(2027, 2, 1, 8, 40, tzinfo=MELB),
        10,
        subject="Year 9 Homegroup 9D",
        code="-HG01-D",
        period="Homegroup",
    )
    lesson = Lesson.from_schoolbox(event)
    assert (lesson.subject, lesson.period, lesson.location) == ("Year 9 Homegroup 9D", "Homegroup", "B07")


def test_lesson_code_found_from_title_when_missing():
    """Without data.timetable.code, the bracketed code in the title is used, and the room comes from the title."""
    event = sb_lesson(datetime(2027, 2, 1, 10, 0, tzinfo=MELB), subject="Year 9 Science", code="-SC01-D")
    del event["data"]["timetable"]
    event["data"]["meta"]["location"] = ""
    lesson = Lesson.from_schoolbox(event)
    assert (lesson.subject, lesson.code, lesson.location) == ("Year 9 Science", "-SC01-D", "B07")


def test_lesson_without_day_or_period():
    """A title with just the class and room still parses."""
    event = sb_lesson(datetime(2027, 2, 1, 10, 0, tzinfo=MELB), day=None, period=None, room="S03")
    lesson = Lesson.from_schoolbox(event)
    assert (lesson.day, lesson.period, lesson.subject, lesson.location) == (None, None, "Year 9 Mathematics", "S03")


def test_lesson_subject_falls_back_to_category_then_title():
    """With no bracketed class in the title, the category's name is used, then the title itself."""
    event = sb_lesson(datetime(2027, 2, 1, 10, 0, tzinfo=MELB), code=None, subject="Assembly")
    event["data"]["links"]["category"]["name"] = "Whole School Assembly (-ASM-)"
    assert Lesson.from_schoolbox(event).subject == "Whole School Assembly"

    event["data"]["links"] = []
    assert Lesson.from_schoolbox(event).subject == event["title"]

    event["title"] = ""
    assert Lesson.from_schoolbox(event).subject == UNKNOWN_SUBJECT


def test_lesson_without_times_raises():
    event = sb_lesson(datetime(2027, 2, 1, 10, 0, tzinfo=MELB))
    event["end"] = ""
    with pytest.raises(ValueError):
        Lesson.from_schoolbox(event)


# --- Due work --------------------------------------------------------------


def test_task_from_due_work(melbourne):  # pylint: disable=unused-argument
    """Due work gives the task, its subject (without the class code), kind of work and local due date."""
    task = Task.from_schoolbox(
        sb_due_work(
            504,
            due="2027-03-19T15:15:00+11:00",
            title="Novel Study - Analytical Essay",
            author="Ms Rivera",
        )
    )
    assert task.id == "504"
    assert task.title == "Novel Study - Analytical Essay"
    assert task.subject == "Year 10A English"
    assert task.work_type == "Summative Assessment Task"
    assert task.setter == "Ms Rivera"
    assert task.schoolbox_due == task.due == date(2027, 3, 19)
    assert task.set_at is None
    assert not task.is_completed
    assert task.description is None


def test_task_due_date_is_local(melbourne):  # pylint: disable=unused-argument
    """A due time sent in UTC lands on the local calendar date."""
    task = Task.from_schoolbox(sb_due_work(due="2027-03-18T23:30:00Z"))
    assert task.due == date(2027, 3, 19)


def test_task_completed_and_detail():
    """Completed comes from Schoolbox's flag; the detail's HTML is turned into text."""
    event = sb_due_work(completed=True)
    event["data"]["meta"]["detail"] = "<p>Read chapters 1&ndash;3</p>\n<br />\n<p>Bring the book</p>"
    task = Task.from_schoolbox(event)
    assert task.is_completed
    assert task.description == "Read chapters 1–3\nBring the book"


def test_task_fallbacks():
    """Without meta.title the title's last line is used; no author or work type gives None; no date gives None."""
    event = sb_due_work(due="")
    del event["data"]["meta"]["title"]
    event["data"]["meta"]["workType"] = ""
    task = Task.from_schoolbox(event)
    assert task.title == "Analytical Essay"
    assert task.setter is None
    assert task.work_type is None
    assert task.due is None

    event["title"] = ""
    assert Task.from_schoolbox(event).title == "Untitled Task"


def test_task_without_id_raises():
    event = sb_due_work()
    event["data"]["meta"]["eventId"] = None
    with pytest.raises(ValueError):
        Task.from_schoolbox(event)


def test_task_change_properties():
    plain = make_task("1", completion_status="Completed")
    assert plain.is_completed
    assert not plain.due_date_changed
    assert plain.change_reason is None
    assert make_task("2", completion_status=None).is_completed is False

    moved = replace(plain, change={"active": {"new_due_date": "2026-11-22", "reason": "Away"}})
    assert moved.due_date_changed
    assert moved.change_reason == "Away"
    note = replace(plain, change={"active": {"new_due_date": None, "reason": "Note"}})
    assert not note.due_date_changed
    assert note.change_reason == "Note"
    assert replace(plain, change={"active": None}).change_reason is None


# --- School events -----------------------------------------------------------


def test_all_day_event_has_dates():
    """An all-day event gets dates with an exclusive end; one without an end lasts a day."""
    event = SchoolEvent.from_schoolbox(sb_event(501, start="2027-02-01", end="2027-02-02", detail="<p>Camp</p>"))
    assert (event.id, event.title, event.all_day) == ("501", "Year 7 Camp", True)
    assert (event.start, event.end) == (date(2027, 2, 1), date(2027, 2, 2))
    assert (event.category, event.description, event.location) == ("Camps", "Camp", None)

    no_end = SchoolEvent.from_schoolbox(sb_event(start="2027-02-01", end=""))
    assert no_end.end == date(2027, 2, 2)


def test_timed_event_keeps_times():
    """A timed event keeps its times; one without a usable end lasts an hour."""
    event = SchoolEvent.from_schoolbox(
        sb_event(
            502,
            title="Parent Information Evening",
            start="2027-02-04T18:00:00+11:00",
            end="2027-02-04T19:00:00+11:00",
            all_day=False,
            category="Community",
            location="Theatre",
        )
    )
    assert event.start == datetime(2027, 2, 4, 18, tzinfo=MELB)
    assert event.end == datetime(2027, 2, 4, 19, tzinfo=MELB)
    assert event.location == "Theatre"

    no_end = SchoolEvent.from_schoolbox(sb_event(start="2027-02-04T18:00:00+11:00", end="", all_day=False))
    assert no_end.end == datetime(2027, 2, 4, 19, tzinfo=MELB)


def test_event_fallbacks_and_errors():
    """No ID or title gives defaults; no start raises."""
    event = sb_event(None, title="  ")
    parsed = SchoolEvent.from_schoolbox(event)
    assert (parsed.id, parsed.title) == (None, "School event")
    with pytest.raises(ValueError):
        SchoolEvent.from_schoolbox(sb_event(start=""))


# --- Students ----------------------------------------------------------------


def test_student_lists_follow_buckets():
    tasks = [
        make_task("a", due=date(2026, 11, 13)),
        make_task("b", due=date(2026, 11, 13), completion_status="Completed"),
        make_task("c", due=date(2026, 11, 14)),
        make_task("d", due=date(2026, 11, 20)),
        make_task("e", due=date(2026, 11, 21)),
        make_task("f", due=None),
    ]
    student = make_student(tasks=tasks, today=TODAY)
    assert [t.id for t in student.overdue] == ["a"]
    assert [t.id for t in student.upcoming] == ["c", "d"]
    assert [t.id for t in student.due_today] == ["c"]


def test_handed_in_work_isnt_open():
    """Work handed in counts as done though Schoolbox hasn't marked it completed."""
    handed_in = replace(make_task("a", due=date(2026, 11, 13)), submitted=True, submitted_at="Nov 12, 2026 3:06pm")
    student = make_student(tasks=[handed_in, make_task("c", due=date(2026, 11, 14))], today=TODAY)
    assert handed_in.is_done and not handed_in.is_completed
    assert student.overdue == []
    assert [t.id for t in student.open_tasks] == ["c"]


def test_task_assessment_page_link():
    """The task keeps its assessment page link, where hand-ins are recorded."""
    link = "/learning/assessments/503/4021?returnUrl=abc"
    assert Task.from_schoolbox(sb_due_work(details=link)).details_path == link
    assert Task.from_schoolbox(sb_due_work()).details_path is None


def test_schoolbox_data_student():
    student = make_student(today=TODAY)
    data = make_data(student)
    assert data.student("student-1") is student
    assert data.student("nope") is None


def test_completed_work_isnt_counted():
    """Completed due work isn't upcoming, due today or overdue."""
    today = date(2027, 2, 17)
    tasks = [
        make_task(f"{when}-{status}", due=today + timedelta(days=offset), completion_status=status)
        for when, offset in (("past", -2), ("today", 0), ("soon", 3))
        for status in ("Completed", "Todo")
    ]
    student = make_student("4021", tasks=tasks, today=today)
    assert [t.id for t in student.open_tasks] == ["past-Todo", "today-Todo", "soon-Todo"]
    assert [t.id for t in student.overdue] == ["past-Todo"]
    assert [t.id for t in student.due_today] == ["today-Todo"]
    assert [t.id for t in student.upcoming] == ["today-Todo", "soon-Todo"]
