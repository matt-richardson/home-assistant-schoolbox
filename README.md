# Home Assistant Schoolbox Integration

[![Test](https://github.com/matt-richardson/home-assistant-schoolbox/actions/workflows/test.yml/badge.svg)](https://github.com/matt-richardson/home-assistant-schoolbox/actions/workflows/test.yml)

A Home Assistant custom integration for [Schoolbox](https://schoolbox.education), the learning platform used by many Australian schools. It shows students' timetables, due work and school events on your dashboards.

It's a sibling of the [Firefly Cloud integration](https://github.com/matt-richardson/home-assistant-firefly-cloud) and works the same way: the same sensors, to-do list, dashboard cards and due date changes.

This is an unofficial integration, not made or supported by Schoolbox.

## Features

- **Upcoming tasks, tasks due today, overdue tasks**: due work from Schoolbox, with its subject and kind of work (e.g. a summative assessment task)
- **Current and next class**: from the student's timetable, with the room and period
- **Calendars**: the timetable, and a second calendar of school events (camps, excursions, holidays, parent evenings) with due work on its due dates
- **To-do list**: the student's due work
- **Dashboard cards**: a tasks card and an upcoming classes card, the same as the Firefly integration's
- **Several students**: one entry can show several students (with a parent's token), or each student can have their own entry (with their own token)

## Supported versions

Requires **Home Assistant 2026.9 or newer**. Tested in CI on **Python 3.14 and 3.15** against the latest Home Assistant release.

## Installation

### HACS (recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=matt-richardson&repository=home-assistant-schoolbox&category=integration)

1. **Add the repository**: use the badge above, or add `matt-richardson/home-assistant-schoolbox` as a custom repository in HACS
2. **Install**: search for "Schoolbox" in HACS and install it
3. **Restart** Home Assistant
4. **Configure**: add the integration under Settings > Devices & services

### Manual installation

1. Copy `custom_components/schoolbox/` into your Home Assistant `custom_components/` directory
2. Restart Home Assistant
3. Add the integration under Settings > Devices & services

## Configuration

Setup asks for three things: your school's Schoolbox address (https only, since the token is sent with every request), an API token, and the students to show.

### Getting a token

Schoolbox lets a logged-in user create personal API tokens. The integration only needs to read the calendar, so make a read-only calendar token:

1. Log in to your school's Schoolbox in a browser.
2. On any Schoolbox page, open the browser's developer console (e.g. Cmd+Option+J in Chrome on a Mac, Ctrl+Shift+J on Windows).
3. Paste this and press Enter:

   ```js
   fetch('/user/token', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: 'home-assistant', expiryInterval: 12, scopes: ['https://schoolbox.education/scope/calendar:readonly']})}).then(r => r.json()).then(j => console.log(JSON.stringify(j)))
   ```

4. It prints Schoolbox's response: JSON with the token (a long string starting `eyJ`) in its `token` field and your account in `user`. Copy the whole response into the setup form's token field; the integration takes the token from it. Pasting just the token works too.

Treat the token like a password: anyone with it can read the calendar. It lasts 12 months (the most Schoolbox allows). Home Assistant raises a repair issue 30 days before it expires; make a new one the same way and enter it by reconfiguring the integration. Reconfiguring doesn't show the current token; leave the field empty to keep it. If Schoolbox rejects the token sooner (e.g. it was revoked), Home Assistant asks for a new one.

Some schools turn API tokens off. If the snippet prints an error instead of a token, ask the school.

### Student IDs

Students are their Schoolbox user IDs, separated by commas. A student's ID is the number at the end of their profile page's address in Schoolbox.

You can give each a name after an equals sign, e.g. `4021=Alex, 1002=Sam`. Otherwise the name comes from Schoolbox.

If you paste the snippet's whole JSON response as the token, you can leave the student IDs empty: the integration uses the account the token belongs to (its `user.id`). That's right for a student's own token; with a parent's token, list the children's IDs.

A student's own token can only see their own calendar. A parent account's token can see each of their children's, so with a parent token you can list all your children in one entry. With students' own tokens, add the integration once per student; each student can only be in one entry per school.

To add or remove a student later (e.g. once the school issues a parent account), reconfigure the integration. A removed student's entities and saved due date changes are deleted. If the token loses access to one student (e.g. they've left the school), only that student's entities become unavailable, with a repair issue naming them.

### Options

After setup, **Configure** on the integration offers:

- **Task lookahead days**: how far ahead counts as upcoming (1-30 days). Default: 7.
- **Show class times**: prefix the current and next class with their times (e.g. "8.55-9.55: Year 9 English"). Default: off.

## Entities

For each student:

- `sensor.*_upcoming_tasks_*`: due work in the lookahead period
- `sensor.*_tasks_due_today_*`: due work due today
- `sensor.*_overdue_tasks_*`: due work past its due date, not handed in and not marked complete
- `sensor.*_current_class_*`: the lesson happening now
- `sensor.*_next_class_*`: the next lesson
- `calendar.*_schedule_*`: the timetable
- `calendar.*_school_events_*`: school events, and due work on its due dates
- `todo.*_tasks_*`: due work

Sensor attributes carry the details (subjects, due dates, rooms) for templates and cards.

## Dashboard cards

The integration ships two dashboard cards. There's nothing extra to install: add them from the card picker (search "Schoolbox") or in YAML. Use one of each per student.

### Tasks card

Lists the student's open tasks with counts (overdue, due this week, later), the subject, and how late or how far away each one is.

Tap a task to change its due date or add a note, with an optional reason (quick reasons such as "Doing it in class today" are offered). The change counts straight away in the card and the sensors, and is always marked on the task. Schoolbox itself isn't changed: if the school later changes the date in Schoolbox, the school's date wins and the change moves into the task's history. Undo is kept in the history too.

```yaml
type: custom:schoolbox-tasks-card
entity: todo.example_school_tasks_alex
title: Alex's tasks          # optional
changed_by_label: Alex       # optional: tags read "Alex moved from…" instead of "Changed on dashboard from…"
```

### Upcoming classes card

Shows the next school day's lessons with times and rooms, with kit lessons such as PE highlighted. After the last lesson, at weekends and in holidays it moves on to the next day with lessons. A strip underneath shows the coming school days, with kit days and tasks due; tap a day to see it.

```yaml
type: custom:schoolbox-classes-card
entity: todo.example_school_tasks_alex
kit_subjects:                 # optional; default: PE, Physical Education, Sport, Games, Swimming
  - PE
  - Sport
hide_subjects:                # optional; default: hide nothing
  - Year 9 Homegroup
```

### Services

The tasks card uses these services, which you can also call from scripts and automations:

- `schoolbox.set_task_due_date`: target the student's tasks list, and give `task_id` and a new `due_date` and/or a `reason`. A reason without a date is saved as a note.
- `schoolbox.clear_task_due_date`: target the tasks list and give `task_id`. Undoes the change (kept in the history).

```yaml
action: schoolbox.set_task_due_date
target:
  entity_id: todo.example_school_tasks_alex
data:
  task_id: "504"
  due_date: "2027-03-22"
  reason: Extended in class
```

Sensor task attributes include `schoolbox_due_date`, `due_date_changed` and `due_date_change_reason`; `due_date` is the date in force.

## How it works, and its limits

Everything comes from one Schoolbox endpoint, the calendar (`/calendar/ajax/full`), polled every 15 minutes:

- with `timetableCalendar=true` it returns the timetable: the next 70 days of lessons, enough to reach the next term across the summer holidays;
- without it, it returns school and group events and due work, from 4 weeks back to 3 months ahead.

The documented assessment endpoints are only open to Schoolbox superusers, so due work comes from the calendar instead. That means:

- **Handed in or completed work** is left out of the sensors, cards and to-do list; the school events calendar still shows it, marked handed in or completed. Schoolbox's calendar only knows whether a teacher marked a task completed, so the integration also reads each open task's assessment page, where hand-ins are recorded. A hand-in is remembered once seen; work not handed in yet is re-checked at most hourly. Tasks that don't take online hand-ins (handed in on paper, say) can't be checked, so they count until a teacher marks them completed. If Schoolbox changes these pages so they can't be read, the integration logs a warning and raises a repair issue, and those tasks count as not handed in until it's fixed.
- Due work older than 4 weeks drops off, even if it's still overdue. Work moved later on the dashboard stays until its new date (up to 6 months back).
- During holidays the timetable shows the next term's lessons once the school has published them; until then it's empty.

Timetable lessons arrive as titles like "Day 6, Period 1, Year 9 Food Technology (-FT01-B), F12". The integration reads the subject, period and room from that. Schools that format titles differently may show the whole title as the subject. Please open an issue with an example if yours does.

## Support

For issues, feature requests, or questions, please use the GitHub Issues tab.

## Development

See [docs/testing.md](docs/testing.md). In short:

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements-dev.txt
./dev.sh test-cov      # Python tests with coverage
./dev.sh node-setup    # once: Node for the cards' tests
./dev.sh test-js       # dashboard card tests
./dev.sh lint          # black, flake8, pylint, mypy
```

A VS Code dev container is included too (Command Palette > "Dev Containers: Reopen in Container"), with `./dev.sh ha-test` to run a Home Assistant test instance on port 8123.

Commits follow [Conventional Commits](https://conventionalcommits.org); releases are made by release-please.
