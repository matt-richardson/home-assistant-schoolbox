"""Test the Schoolbox config flow: setup, reauthentication, reconfiguration and options."""

import json
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

import pytest
from conftest import TEST_TOKEN, create_config_entry_with_version_compat, sb_event
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.schoolbox.config_flow import extract_token, format_students, parse_students, token_user_id
from custom_components.schoolbox.const import DOMAIN
from custom_components.schoolbox.exceptions import (
    SchoolboxAuthenticationError,
    SchoolboxConnectionError,
    SchoolboxPermissionError,
    SchoolboxUnexpectedResponseError,
)

GET_EVENTS = "custom_components.schoolbox.config_flow.SchoolboxAPIClient.get_events"
NEW_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJuZXcifQ.bmV3"


@pytest.fixture(autouse=True)
def no_http_session():
    """The flow's checks are patched, so no real HTTP session is needed."""
    with patch("custom_components.schoolbox.config_flow.aiohttp_client.async_get_clientsession"):
        yield


@pytest.fixture
def mock_setup_entry():
    """Don't really set up the entry once the flow creates it."""
    with patch("custom_components.schoolbox.async_setup_entry", return_value=True) as mock_setup:
        yield mock_setup


def _form(**overrides):
    return {
        "url": "https://school.example.edu.au/homepage",
        "token": TEST_TOKEN,
        "student_ids": "4021",
        "school_name": "",
        **overrides,
    }


async def _submit(hass, user_input, events=None, side_effect=None):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    with patch(GET_EVENTS, new=AsyncMock(return_value=events or [], side_effect=side_effect)) as get_events:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    return result, get_events


# --- Parsing students --------------------------------------------------------


def test_parse_students():
    assert parse_students("4021") == [{"id": "4021", "name": ""}]
    assert parse_students(" 4021=Alex, 1002: Sam ;4021=Dup\n") == [
        {"id": "4021", "name": "Alex"},
        {"id": "1002", "name": "Sam"},
    ]
    for bad in ("", " , ", "alex", "4021 Alex"):
        with pytest.raises(ValueError):
            parse_students(bad)


def test_extract_token():
    """The token can be pasted bare, after "Bearer", or as Schoolbox's JSON response."""
    assert extract_token(f"  {TEST_TOKEN}\n") == TEST_TOKEN
    assert extract_token(f"Bearer {TEST_TOKEN}") == TEST_TOKEN
    response = json.dumps({"id": 12, "name": "home-assistant", "token": f" {TEST_TOKEN} ", "scopes": []})
    assert extract_token(response) == TEST_TOKEN
    # JSON without a usable token, or that isn't JSON, is passed on for the format check to reject
    assert extract_token('{"id": 12}') == '{"id": 12}'
    assert extract_token('{"token": 5}') == '{"token": 5}'
    assert extract_token("{not json") == "{not json"
    assert extract_token(None) == ""


def test_token_user_id():
    """The user ID comes from "user"."id" in the pasted JSON response, if there is one."""
    assert token_user_id(json.dumps({"token": TEST_TOKEN, "user": {"id": 4021}})) == "4021"
    assert token_user_id(json.dumps({"user": {"id": " 4021 "}})) == "4021"
    for value in (
        TEST_TOKEN,
        "{not json",
        "[1]",
        json.dumps({"token": TEST_TOKEN}),
        json.dumps({"user": 4021}),
        json.dumps({"user": {"id": None}}),
        json.dumps({"user": {"id": True}}),
        json.dumps({"user": {"id": "alex"}}),
    ):
        assert token_user_id(value) is None


def test_format_students_round_trips():
    students = [{"id": "4021", "name": "Alex"}, {"id": "1002", "name": ""}]
    assert format_students(students) == "4021=Alex, 1002"
    assert parse_students(format_students(students)) == students


# --- Setup ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_flow_creates_entry(
    hass: HomeAssistant, mock_setup_entry
) -> None:  # pylint: disable=unused-argument
    """A working token and student give an entry named after the site, with the name found in Schoolbox."""
    result, get_events = await _submit(
        hass, _form(token=f"Bearer {TEST_TOKEN}"), events=[sb_event(1, attendee=(4021, "Alex Example"))]
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "school.example.edu.au"
    assert result["data"] == {
        "url": "https://school.example.edu.au",
        "token": TEST_TOKEN,
        "students": [{"id": "4021", "name": "Alex"}],
        "school_name": "",
    }
    assert result["result"].unique_id == "school.example.edu.au/4021"
    assert get_events.await_args.args[0] == "4021"


@pytest.mark.asyncio
async def test_user_flow_accepts_json_response(
    hass: HomeAssistant, mock_setup_entry
) -> None:  # pylint: disable=unused-argument
    """Pasting Schoolbox's whole token response saves just the JWT."""
    pasted = json.dumps({"token": TEST_TOKEN, "name": "home-assistant"}, indent=2)
    result, _ = await _submit(hass, _form(token=pasted))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["token"] == TEST_TOKEN


@pytest.mark.asyncio
async def test_user_flow_defaults_to_tokens_user(
    hass: HomeAssistant, mock_setup_entry
) -> None:  # pylint: disable=unused-argument
    """With no student IDs, the user in the pasted JSON response is the student."""
    pasted = json.dumps({"token": TEST_TOKEN, "user": {"id": 4021}})
    result, get_events = await _submit(
        hass, _form(token=pasted, student_ids=""), events=[sb_event(1, attendee=(4021, "Alex Example"))]
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["token"] == TEST_TOKEN
    assert result["data"]["students"] == [{"id": "4021", "name": "Alex"}]
    assert get_events.await_args.args[0] == "4021"


@pytest.mark.asyncio
async def test_user_flow_given_ids_win_over_tokens_user(
    hass: HomeAssistant, mock_setup_entry
) -> None:  # pylint: disable=unused-argument
    """Student IDs given in the form are used, not the token's user (e.g. a parent listing children)."""
    pasted = json.dumps({"token": TEST_TOKEN, "user": {"id": 9}})
    result, _ = await _submit(hass, _form(token=pasted, student_ids="4021, 1002"))
    assert [s["id"] for s in result["data"]["students"]] == ["4021", "1002"]


@pytest.mark.asyncio
async def test_user_flow_no_ids_and_bare_token(hass: HomeAssistant) -> None:
    """With a bare token there's no user to fall back on, so the IDs are needed."""
    result, _ = await _submit(hass, _form(student_ids=""))
    assert result["errors"] == {"base": "invalid_student_ids"}


@pytest.mark.asyncio
async def test_user_flow_names(hass: HomeAssistant, mock_setup_entry) -> None:  # pylint: disable=unused-argument
    """Names given in the form win; a student with no name from Schoolbox keeps an empty one.

    The school name, when given, titles the entry.
    """
    result, _ = await _submit(
        hass,
        _form(student_ids="4021=Jamie, 1002", school_name=" Example College "),
        events=[sb_event(1, attendee=(4021, "Alex Example"))],
    )
    assert result["title"] == "Example College"
    assert result["data"]["students"] == [{"id": "4021", "name": "Jamie"}, {"id": "1002", "name": ""}]
    assert result["data"]["school_name"] == "Example College"


@pytest.mark.parametrize(
    ("form", "error"),
    [
        (_form(url="not a url"), "invalid_url"),
        (_form(token="paste-here"), "invalid_token_format"),
        (_form(token='{"id": 12}'), "invalid_token_format"),
        (_form(student_ids="Alex"), "invalid_student_ids"),
    ],
)
@pytest.mark.asyncio
async def test_user_flow_form_errors(hass: HomeAssistant, form, error) -> None:
    """Problems in the form are reported without calling Schoolbox."""
    result, get_events = await _submit(hass, form)
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": error}
    get_events.assert_not_awaited()


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (SchoolboxAuthenticationError("bad"), "invalid_auth"),
        (SchoolboxConnectionError("down"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
@pytest.mark.asyncio
async def test_user_flow_schoolbox_errors(hass: HomeAssistant, failure, error) -> None:
    result, _ = await _submit(hass, _form(), side_effect=failure)
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": error}


@pytest.mark.asyncio
async def test_user_flow_student_not_accessible(hass: HomeAssistant) -> None:
    """A student the token can't see is named in the error."""
    result, _ = await _submit(hass, _form(student_ids="4021, 5"), side_effect=[[], SchoolboxPermissionError("no")])
    assert result["errors"] == {"base": "student_not_accessible"}
    assert result["description_placeholders"]["student_id"] == "5"


@pytest.mark.asyncio
async def test_user_flow_unexpected_response(hass: HomeAssistant) -> None:
    result, _ = await _submit(hass, _form(), side_effect=SchoolboxUnexpectedResponseError("teapot", 418))
    assert result["errors"] == {"base": "unexpected_response"}
    assert result["description_placeholders"]["status_code"] == "418"


@pytest.mark.asyncio
def _entry_for(student_ids, entry_id="existing", title="school.example.edu.au"):
    return create_config_entry_with_version_compat(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title=title,
        data={
            "url": "https://school.example.edu.au",
            "token": TEST_TOKEN,
            "students": [{"id": sid, "name": ""} for sid in student_ids],
            "school_name": "",
        },
        options={},
        entry_id=entry_id,
        unique_id=f"school.example.edu.au/{','.join(sorted(student_ids))}",
        source="user",
        discovery_keys=MappingProxyType({}),
    )


@pytest.mark.asyncio
async def test_user_flow_already_configured(hass: HomeAssistant) -> None:
    """A student already shown for the site can't be added again, even alongside others."""
    existing = _entry_for(["4021"])
    hass.config_entries._entries[existing.entry_id] = existing
    for student_ids in ("4021", "1002, 4021"):
        result, _ = await _submit(hass, _form(student_ids=student_ids))
        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "already_configured"


@pytest.mark.asyncio
async def test_user_flow_sibling_with_own_token(
    hass: HomeAssistant, mock_setup_entry
) -> None:  # pylint: disable=unused-argument
    """A brother or sister with their own student token gets their own entry, titled with their name."""
    existing = _entry_for(["4021"])
    hass.config_entries._entries[existing.entry_id] = existing
    result, _ = await _submit(hass, _form(student_ids="1002=Sam"))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "school.example.edu.au (Sam)"
    assert result["result"].unique_id == "school.example.edu.au/1002"


@pytest.mark.asyncio
async def test_user_flow_rejects_http(hass: HomeAssistant) -> None:
    """The token goes with every request, so a plain http address is refused."""
    result, get_events = await _submit(hass, _form(url="http://school.example.edu.au"))
    assert result["errors"] == {"base": "insecure_url"}
    get_events.assert_not_awaited()


# --- Reauthentication --------------------------------------------------------


async def _start(hass, entry, source):
    hass.config_entries._entries[entry.entry_id] = entry
    # Home Assistant hands reauth the entry's data; reconfigure starts with no input
    data = dict(entry.data) if source == config_entries.SOURCE_REAUTH else None
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source, "entry_id": entry.entry_id}, data=data
    )


@pytest.mark.asyncio
async def test_reauth_saves_new_token(hass: HomeAssistant, mock_config_entry) -> None:
    """A new token that can see every student replaces the old one."""
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_REAUTH)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["url"] == "https://school.example.edu.au"

    with (
        patch(GET_EVENTS, new=AsyncMock(return_value=[])) as get_events,
        patch.object(hass.config_entries, "async_update_entry", return_value=True) as update,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": NEW_TOKEN})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert [call.args[0] for call in get_events.await_args_list] == ["test-student-123", "test-student-456"]
    assert update.call_args.kwargs["data"]["token"] == NEW_TOKEN
    assert update.call_args.kwargs["data"]["students"] == mock_config_entry.data["students"]
    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.asyncio
async def test_reauth_rejected_token(hass: HomeAssistant, mock_config_entry) -> None:
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_REAUTH)
    with patch(GET_EVENTS, new=AsyncMock(side_effect=SchoolboxAuthenticationError("bad"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": NEW_TOKEN})
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


# --- Reconfiguration -----------------------------------------------------------


@pytest.mark.asyncio
async def test_reconfigure_shows_current_students(hass: HomeAssistant, mock_config_entry) -> None:
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_RECONFIGURE)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    suggested = {str(key): (key.description or {}).get("suggested_value") for key in result["data_schema"].schema}
    # The saved token isn't sent back to the browser
    assert suggested == {"token": None, "student_ids": "test-student-123=Alex, test-student-456"}


@pytest.mark.asyncio
async def test_reconfigure_empty_token_keeps_the_saved_one(hass: HomeAssistant, mock_config_entry) -> None:
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_RECONFIGURE)
    with (
        patch(GET_EVENTS, new=AsyncMock(return_value=[])),
        patch.object(hass.config_entries, "async_update_entry", return_value=True) as update,
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"student_ids": "4021=Jamie"})
    assert result["reason"] == "reconfigure_successful"
    assert update.call_args.kwargs["data"]["token"] == TEST_TOKEN
    assert update.call_args.kwargs["unique_id"] == "school.example.edu.au/4021"


@pytest.mark.asyncio
async def test_reconfigure_student_in_another_entry(hass: HomeAssistant, mock_config_entry) -> None:
    """A student another entry for the site already shows can't be added."""
    other = _entry_for(["1002"], entry_id="other")
    hass.config_entries._entries[other.entry_id] = other
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_RECONFIGURE)
    with patch(GET_EVENTS, new=AsyncMock(return_value=[])):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"token": NEW_TOKEN, "student_ids": "4021, 1002"}
        )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "student_already_configured"}


@pytest.mark.asyncio
async def test_reconfigure_adds_a_student(hass: HomeAssistant, mock_config_entry) -> None:
    """Reconfiguring can add a student (e.g. once a parent account arrives) and change the token."""
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_RECONFIGURE)
    with (
        patch(GET_EVENTS, new=AsyncMock(return_value=[sb_event(1, attendee=(1002, "Sam Example"))])),
        patch.object(hass.config_entries, "async_update_entry", return_value=True) as update,
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"token": NEW_TOKEN, "student_ids": "4021=Jamie, 1002"}
        )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    data = update.call_args.kwargs["data"]
    assert data["token"] == NEW_TOKEN
    assert data["students"] == [{"id": "4021", "name": "Jamie"}, {"id": "1002", "name": "Sam"}]
    assert data["url"] == "https://school.example.edu.au"


@pytest.mark.asyncio
async def test_reconfigure_error_keeps_input(hass: HomeAssistant, mock_config_entry) -> None:
    result = await _start(hass, mock_config_entry, config_entries.SOURCE_RECONFIGURE)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token": NEW_TOKEN, "student_ids": "sam"}
    )
    assert result["errors"] == {"base": "invalid_student_ids"}
    suggested = {str(key): key.description["suggested_value"] for key in result["data_schema"].schema}
    assert suggested["student_ids"] == "sam"


# --- Options -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_options_flow(hass: HomeAssistant, mock_config_entry) -> None:
    hass.config_entries._entries[mock_config_entry.entry_id] = mock_config_entry

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"task_lookahead_days": 10, "show_class_times": True}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {"task_lookahead_days": 10, "show_class_times": True}


def test_is_matching():
    from custom_components.schoolbox.config_flow import SchoolboxConfigFlow  # pylint: disable=import-outside-toplevel

    one, two, three = SchoolboxConfigFlow(), SchoolboxConfigFlow(), SchoolboxConfigFlow()
    one.context = {"unique_id": "school.example.edu.au/4021"}
    two.context = {"unique_id": "school.example.edu.au/4021"}
    three.context = {}
    assert one.is_matching(two)
    assert not three.is_matching(one)
