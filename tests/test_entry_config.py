"""Tests for reading a config entry's students and settings."""

from unittest.mock import MagicMock

from custom_components.schoolbox.entry_config import entry_option, student_ids, student_names, students


def _entry(data, options=None):
    entry = MagicMock()
    entry.data = data
    entry.options = options or {}
    return entry


def test_students_in_setup_order():
    entry = _entry({"students": [{"id": "4021", "name": "Alex"}, {"id": 1002}]})
    assert students(entry) == [{"id": "4021", "name": "Alex"}, {"id": "1002", "name": ""}]
    assert student_ids(entry) == ["4021", "1002"]
    assert student_names(entry) == {"4021": "Alex", "1002": ""}


def test_bad_or_missing_students_ignored():
    assert not student_ids(_entry({}))
    assert not student_ids(_entry({"students": None}))
    assert student_ids(_entry({"students": ["4021", {"name": "No ID"}, {"id": ""}, {"id": "5"}]})) == ["5"]


def test_entry_option_prefers_options_then_data_then_default():
    assert entry_option(_entry({"x": 2}, {"x": 1}), "x", 3) == 1
    assert entry_option(_entry({"x": 2}), "x", 3) == 2
    assert entry_option(_entry({}), "x", 3) == 3
