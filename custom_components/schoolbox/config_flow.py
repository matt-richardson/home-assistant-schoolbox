"""Config flow for the Schoolbox integration.

Setup asks for the school's Schoolbox address, a personal API token and the
students to show. Each student is checked by reading a week of their calendar, which
also finds their name. A new token (they last up to a year) goes in through
reauthentication; reconfiguring changes the token or the students.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import Any

import probatio
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers import aiohttp_client, selector

from . import dates
from .api import InsecureURLError, SchoolboxAPIClient, looks_like_jwt, normalise_url
from .const import (
    CALENDAR_SCOPE,
    CONF_SCHOOL_NAME,
    CONF_SHOW_CLASS_TIMES,
    CONF_STUDENTS,
    CONF_TASK_LOOKAHEAD_DAYS,
    CONF_TOKEN,
    CONF_URL,
    DEFAULT_SHOW_CLASS_TIMES,
    DEFAULT_TASK_LOOKAHEAD_DAYS,
    DOMAIN,
    TOKEN_HELP_URL,
)
from .entry_config import entry_option, student_ids, students
from .exceptions import (
    SchoolboxAuthenticationError,
    SchoolboxConnectionError,
    SchoolboxPermissionError,
    SchoolboxUnexpectedResponseError,
)

_LOGGER = logging.getLogger(__name__)

CONF_STUDENT_IDS = "student_ids"

_STUDENT_ENTRY = re.compile(r"^\s*(\d+)\s*(?:[=:]\s*(.*?))?\s*$")


def parse_students(value: str) -> list[dict[str, str]]:
    """Parse "4021, 1002=Sam" into students: IDs, each with an optional name after = or :.

    Raises:
        ValueError: an entry isn't a number (optionally followed by a name), or there are none.
    """
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in re.split(r"[,;\n]", value or ""):
        if not item.strip():
            continue
        match = _STUDENT_ENTRY.match(item)
        if match is None:
            raise ValueError(item.strip())
        student_id, name = match.group(1), (match.group(2) or "").strip()
        if student_id not in seen:
            seen.add(student_id)
            result.append({"id": student_id, "name": name})
    if not result:
        raise ValueError("no students")
    return result


def _pasted_json(value: Any) -> dict[str, Any]:
    """The pasted value as a JSON object, or {} if it isn't one."""
    text = str(value or "").strip()
    if not text.startswith("{"):
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def token_user_id(value: Any) -> str | None:
    """The Schoolbox user ID in a pasted token response ("user"."id"), or None."""
    user = _pasted_json(value).get("user")
    user_id = user.get("id") if isinstance(user, dict) else None
    if isinstance(user_id, bool) or not isinstance(user_id, (int, str)) or not str(user_id).strip().isdigit():
        return None
    return str(user_id).strip()


def extract_token(value: Any) -> str:
    """Return the JWT from what was pasted: the token itself, "Bearer <token>", or Schoolbox's JSON response.

    Schoolbox answers a token request with JSON holding the JWT in its "token" field, so
    the whole response can be pasted. Anything else is returned as it is, for the JWT check.
    """
    text = str(value or "").strip()
    if text.startswith("{"):
        found = _pasted_json(text).get("token")
        return found.strip() if isinstance(found, str) else text
    if text.lower().startswith("bearer "):
        return text[7:].strip()
    return text


def entry_unique_id(url: str, found: list[dict[str, str]]) -> str:
    """An entry's unique ID: the site's host and its students, so each student is set up once per site."""
    return f"{url.split('://', 1)[1]}/{','.join(sorted(student['id'] for student in found))}"


def format_students(items: list[dict[str, str]]) -> str:
    """Format students for the form, the inverse of parse_students."""
    return ", ".join(f"{s['id']}={s['name']}" if s.get("name") else s["id"] for s in items)


def _token_selector() -> selector.TextSelector:
    return selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))


def _user_schema(defaults: dict[str, Any]) -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_URL, default=defaults.get(CONF_URL, "")): str,
            probatio.Required(CONF_TOKEN, default=defaults.get(CONF_TOKEN, "")): _token_selector(),
            probatio.Optional(CONF_STUDENT_IDS, default=defaults.get(CONF_STUDENT_IDS, "")): str,
            probatio.Optional(CONF_SCHOOL_NAME, default=defaults.get(CONF_SCHOOL_NAME, "")): str,
        }
    )


class _CheckFailed(Exception):
    """A setup check failed with a form error key."""

    def __init__(self, key: str, **placeholders: str) -> None:
        super().__init__(key)
        self.key = key
        self.placeholders = placeholders


async def _check_students(api: SchoolboxAPIClient, wanted: list[dict[str, str]]) -> list[dict[str, str]]:
    """Read a week of each student's calendar; return them with names filled in where Schoolbox gives one.

    Raises:
        _CheckFailed: with the form error for the first problem found.
    """
    start = dates.get_offset_time()
    checked = []
    for student in wanted:
        try:
            events = await api.get_events(student["id"], start, start + timedelta(days=7))
        except SchoolboxPermissionError as err:
            raise _CheckFailed("student_not_accessible", student_id=student["id"]) from err
        except SchoolboxAuthenticationError as err:
            raise _CheckFailed("invalid_auth") from err
        except SchoolboxConnectionError as err:
            raise _CheckFailed("cannot_connect") from err
        except SchoolboxUnexpectedResponseError as err:
            raise _CheckFailed("unexpected_response", status_code=str(err.status_code)) from err
        checked.append({"id": student["id"], "name": student["name"] or _name_from(events, student["id"])})
    return checked


def _name_from(events: list[dict[str, Any]], student_id: str) -> str:
    """The student's first name from the attendance details on their events, or empty."""
    for event in events:
        data = event.get("data")
        attendance = data.get("attendance") if isinstance(data, dict) else None
        if isinstance(attendance, dict) and str(attendance.get("userId")) == student_id:
            name = str(attendance.get("userName") or "").strip()
            if name:
                return name.split()[0]
    return ""


class SchoolboxConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg]
    """Handle a config flow for Schoolbox."""

    VERSION = 1

    def is_matching(self, other_flow: config_entries.ConfigFlow) -> bool:
        """Whether another flow is setting up the same Schoolbox site."""
        return self.unique_id is not None and self.unique_id == other_flow.unique_id

    async def _validate(
        self, url_text: str, token_text: str, wanted: list[dict[str, str]] | str
    ) -> tuple[str, str, list[dict[str, str]]]:
        """Check an address, token and students against Schoolbox.

        ``wanted`` is either the form's student text or an entry's saved students.

        Returns:
            The base URL, the token and the students with names.

        Raises:
            _CheckFailed: with the form error to show.
        """
        try:
            url = normalise_url(url_text)
        except InsecureURLError as err:
            raise _CheckFailed("insecure_url") from err
        except ValueError as err:
            raise _CheckFailed("invalid_url") from err
        token = extract_token(token_text)
        if not looks_like_jwt(token):
            raise _CheckFailed("invalid_token_format")
        if isinstance(wanted, str):
            user_id = token_user_id(token_text)
            if not wanted.strip() and user_id:
                # A student's own token: the account it belongs to is the student
                wanted = user_id
            try:
                wanted = parse_students(wanted)
            except ValueError as err:
                raise _CheckFailed("invalid_student_ids") from err
        api = SchoolboxAPIClient(aiohttp_client.async_get_clientsession(self.hass), url, token)
        return url, token, await _check_students(api, wanted)

    async def _run_checks(
        self,
        url_text: str,
        token_text: str,
        wanted: list[dict[str, str]] | str,
        errors: dict[str, str],
        placeholders: dict[str, str],
    ) -> tuple[str, str, list[dict[str, str]]] | None:
        """Run the checks, putting any problem in ``errors`` and ``placeholders``; None if one was found."""
        try:
            return await self._validate(url_text, token_text, wanted)
        except _CheckFailed as failed:
            errors["base"] = failed.key
            placeholders.update(failed.placeholders)
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Unexpected error checking the Schoolbox setup")
            errors["base"] = "unknown"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the address, token and students."""
        errors: dict[str, str] = {}
        placeholders = {"scope": CALENDAR_SCOPE, "help_url": TOKEN_HELP_URL, "student_id": "", "status_code": ""}
        if user_input is not None:
            checked = await self._run_checks(
                user_input[CONF_URL],
                user_input[CONF_TOKEN],
                user_input.get(CONF_STUDENT_IDS, ""),
                errors,
                placeholders,
            )
            if checked is not None:
                url, token, found = checked
                if self._entry_with_students(url, found) is not None:
                    return self.async_abort(reason="already_configured")
                await self.async_set_unique_id(entry_unique_id(url, found))
                self._abort_if_unique_id_configured()
                school_name = str(user_input.get(CONF_SCHOOL_NAME) or "").strip()
                return self.async_create_entry(
                    title=self._entry_title(url, school_name, found),
                    data={
                        CONF_URL: url,
                        CONF_TOKEN: token,
                        CONF_STUDENTS: found,
                        CONF_SCHOOL_NAME: school_name,
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_user_schema({}), user_input or {}),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _entry_with_students(
        self, url: str, found: list[dict[str, str]], ignore: str | None = None
    ) -> config_entries.ConfigEntry | None:
        """Another entry for the same site that already shows one of these students, if any."""
        wanted = {student["id"] for student in found}
        for entry in self._async_current_entries(include_ignore=False):
            if entry.entry_id != ignore and entry.data.get(CONF_URL) == url and wanted & set(student_ids(entry)):
                return entry
        return None

    def _entry_title(self, url: str, school_name: str, found: list[dict[str, str]]) -> str:
        """The school's name or address, plus the students' names when the site already has an entry.

        Brothers and sisters with their own student tokens each need an entry, so this tells them apart.
        """
        title = school_name or url.split("://", 1)[1]
        others = [e for e in self._async_current_entries(include_ignore=False) if e.data.get(CONF_URL) == url]
        names = ", ".join(student["name"] or student["id"] for student in found)
        return f"{title} ({names})" if others and names else title

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Start reauthentication: Schoolbox rejected the token or it expired."""
        del entry_data  # the entry is read from the flow's context
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for a new token and check it can still see every student."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        placeholders = {"scope": CALENDAR_SCOPE, "help_url": TOKEN_HELP_URL, "student_id": "", "status_code": ""}
        if user_input is not None:
            checked = await self._run_checks(
                entry.data[CONF_URL], user_input[CONF_TOKEN], students(entry), errors, placeholders
            )
            if checked is not None:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_TOKEN: checked[1]})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema({probatio.Required(CONF_TOKEN): _token_selector()}),
            errors=errors,
            description_placeholders={**placeholders, "url": entry.data[CONF_URL]},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the token or the students (e.g. to add a child once a parent account arrives)."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        placeholders = {"scope": CALENDAR_SCOPE, "help_url": TOKEN_HELP_URL, "student_id": "", "status_code": ""}
        if user_input is not None:
            checked = await self._run_checks(
                entry.data[CONF_URL],
                str(user_input.get(CONF_TOKEN) or "").strip() or entry.data[CONF_TOKEN],
                user_input.get(CONF_STUDENT_IDS, ""),
                errors,
                placeholders,
            )
            if checked is not None:
                url, token, found = checked
                if self._entry_with_students(url, found, ignore=entry.entry_id) is not None:
                    errors["base"] = "student_already_configured"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        unique_id=entry_unique_id(url, found),
                        data_updates={CONF_TOKEN: token, CONF_STUDENTS: found},
                    )
        # The saved token isn't sent back to the browser: leaving the field empty keeps it
        defaults = {CONF_STUDENT_IDS: format_students(students(entry))}
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_TOKEN): _token_selector(),
                probatio.Optional(CONF_STUDENT_IDS): str,
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or defaults),
            errors=errors,
            description_placeholders={**placeholders, "url": entry.data[CONF_URL]},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> SchoolboxOptionsFlowHandler:
        """Get the options flow for this handler."""
        return SchoolboxOptionsFlowHandler()


class SchoolboxOptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """Handle Schoolbox options."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options_schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_TASK_LOOKAHEAD_DAYS,
                    default=entry_option(self.config_entry, CONF_TASK_LOOKAHEAD_DAYS, DEFAULT_TASK_LOOKAHEAD_DAYS),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=1, max=30, mode=selector.NumberSelectorMode.BOX)
                ),
                probatio.Optional(
                    CONF_SHOW_CLASS_TIMES,
                    default=entry_option(self.config_entry, CONF_SHOW_CLASS_TIMES, DEFAULT_SHOW_CLASS_TIMES),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=options_schema)
