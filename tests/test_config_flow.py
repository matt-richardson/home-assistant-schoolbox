"""Test the Schoolbox config flow: setup, reauthentication, reconfiguration and options."""

from unittest.mock import AsyncMock, patch

import pytest
from conftest import TEST_TOKEN, sb_event
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.schoolbox.config_flow import format_students, parse_students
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
    assert result["result"].unique_id == "school.example.edu.au"
    assert get_events.await_args.args[0] == "4021"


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
async def test_user_flow_already_configured(hass: HomeAssistant, mock_config_entry) -> None:
    """The same Schoolbox site can't be added twice."""
    hass.config_entries._entries[mock_config_entry.entry_id] = mock_config_entry
    result, _ = await _submit(hass, _form())
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"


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
    suggested = {str(key): key.description["suggested_value"] for key in result["data_schema"].schema}
    assert suggested == {"token": TEST_TOKEN, "student_ids": "test-student-123=Alex, test-student-456"}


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
