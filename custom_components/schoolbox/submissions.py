"""Whether a student has handed in a piece of due work, read from its assessment page.

Schoolbox's calendar marks due work ``completed`` only when a teacher does, so work that
has been handed in still looks open there. The hand-in is only on the task's assessment
page (the calendar event's ``moreDetailsLink``), in its Submission History: one entry per
submission, "Submission by <student>" with the time. The calendar links three kinds of page:

- an assessment taking online hand-ins: it loads Schoolbox's submissions script, and has
  a Submission History once something is handed in;
- an assessment without online hand-ins: "This assessment does not accept online submissions";
- a learning activity, which has no hand-in at all: "Your teacher has (not) verified that
  you have completed this task".

A page with none of these is unrecognised, most likely because a Schoolbox update changed
the page, so hand-ins could be missed; the coordinator raises an issue for it.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from enum import StrEnum

_HISTORY = re.compile(r"<section\b[^>]*\bdata-submission-history\b[^>]*>(.*?)</section>", re.S | re.I)
_SUBMISSION = re.compile(r"Submission\s+by\s+[^<]*?</p>\s*<p\s+class=\"meta\">\s*([^<]*?)\s*</p>", re.S | re.I)
_NO_ONLINE = re.compile(r"does\s+not\s+accept\s+online\s+submissions", re.I)
_LEARNING_ACTIVITY = re.compile(r"teacher\s+has\s+(?:not\s+)?verified\s+that\s+you\s+have\s+completed", re.I)
_ASSESSMENT = re.compile(r"/js/submissions/|\bdata-submission-history\b", re.I)


class HandIn(StrEnum):
    """What a task's assessment page says about hand-ins."""

    SUBMITTED = "submitted"
    NOT_SUBMITTED = "not_submitted"
    NO_ONLINE_SUBMISSION = "no_online_submission"
    UNRECOGNISED = "unrecognised"


@dataclass(frozen=True, slots=True)
class SubmissionStatus:
    """A task's hand-in status; ``submitted_at`` is Schoolbox's text for the latest hand-in."""

    state: HandIn
    submitted_at: str | None = None

    @property
    def submitted(self) -> bool:
        """Whether the work has been handed in."""
        return self.state is HandIn.SUBMITTED


def parse_assessment_page(page: str) -> SubmissionStatus:
    """Read the hand-in status from an assessment page's HTML."""
    history = _HISTORY.search(page or "")
    if history:
        times = [html.unescape(t).strip() for t in _SUBMISSION.findall(history.group(1))]
        if times:
            # Schoolbox lists the newest submission first
            return SubmissionStatus(HandIn.SUBMITTED, times[0] or None)
    if _NO_ONLINE.search(page or "") or _LEARNING_ACTIVITY.search(page or ""):
        return SubmissionStatus(HandIn.NO_ONLINE_SUBMISSION)
    if _ASSESSMENT.search(page or ""):
        return SubmissionStatus(HandIn.NOT_SUBMITTED)
    return SubmissionStatus(HandIn.UNRECOGNISED)
