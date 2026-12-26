"""Tests for reading hand-ins from assessment pages."""

import pytest
from conftest import assessment_page, learning_activity_page

from custom_components.schoolbox.submissions import HandIn, SubmissionStatus, parse_assessment_page


def test_handed_in():
    """A Submission History entry means the work was handed in, at the time it shows."""
    status = parse_assessment_page(assessment_page(("Dec 2, 2026 11:43am",)))
    assert status == SubmissionStatus(HandIn.SUBMITTED, "Dec 2, 2026 11:43am")
    assert status.submitted


def test_newest_hand_in_wins():
    """Schoolbox lists the newest submission first."""
    page = assessment_page(("Dec 3, 2026 9:00am", "Dec 2, 2026 11:43am"))
    assert parse_assessment_page(page).submitted_at == "Dec 3, 2026 9:00am"


def test_not_handed_in():
    """A page without a Submission History hasn't been handed in."""
    status = parse_assessment_page(assessment_page())
    assert status == SubmissionStatus(HandIn.NOT_SUBMITTED)
    assert not status.submitted


def test_no_online_hand_ins():
    """A task that doesn't take online hand-ins says so; it can't be known whether it was handed in."""
    assert parse_assessment_page(assessment_page(online=False)).state is HandIn.NO_ONLINE_SUBMISSION


def test_script_mentioning_the_history_isnt_a_hand_in():
    """The page's script refers to the history section; only the section itself counts."""
    assert "data-submission-history" in assessment_page()
    assert not parse_assessment_page(assessment_page()).submitted


def test_empty_history_section():
    """A history section with no submissions in it isn't a hand-in."""
    page = '<section data-submission-history data-test="assessment-submission-history"><ul></ul></section>'
    assert parse_assessment_page(page).state is HandIn.NOT_SUBMITTED


def test_entities_in_the_time_are_decoded():
    """Times come back as plain text."""
    assert parse_assessment_page(assessment_page(("Dec&nbsp;2, 2026",))).submitted_at == "Dec\xa02, 2026"


def test_learning_activity():
    """A learning activity has no hand-in (the teacher verifies it), whether verified yet or not."""
    assert parse_assessment_page(learning_activity_page()).state is HandIn.NO_ONLINE_SUBMISSION
    assert parse_assessment_page(learning_activity_page(verified=True)).state is HandIn.NO_ONLINE_SUBMISSION


def test_assessment_recognised_by_its_submissions_script():
    """An assessment page that takes hand-ins loads the submissions script, even before any hand-in."""
    page = '<script src="https://schoolbox-static.cloud/26.2.4-0/js/submissions/jquery.kami-export.js"></script>'
    assert parse_assessment_page(page).state is HandIn.NOT_SUBMITTED


@pytest.mark.parametrize("page", ["", "<html><body><h1>Something else entirely</h1></body></html>"])
def test_unrecognised_page(page):
    """A page with none of the known parts is unrecognised, not taken as not handed in."""
    status = parse_assessment_page(page)
    assert status.state is HandIn.UNRECOGNISED
    assert not status.submitted
