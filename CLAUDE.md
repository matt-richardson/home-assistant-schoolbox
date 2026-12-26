# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Home Assistant custom integration for Schoolbox (a school learning platform common in Australia). It shows students' timetables, due work and school events on Home Assistant dashboards. It's a sibling of the Firefly Cloud integration (`matt-richardson/home-assistant-firefly-cloud`) and keeps the same structure, entities, cards and due date changes. Target quality level: Silver tier.

## Architecture

- **API Layer** (`api.py`): async client for Schoolbox's calendar endpoint, `/calendar/ajax/full`, authorised with a personal API token (a JWT the user creates while logged in). With `timetableCalendar=true` it returns timetable lessons; without, school events and due work. Ranges are fetched in month-long chunks. Hand-ins aren't in the calendar (its `completed` is a teacher's mark), so `get_assessment_page` reads each open task's assessment page (the event's `moreDetailsLink`, only under `/learning/assessments/` on the same site) and `submissions.py` reads its Submission History.
- **Models** (`models.py`): lessons (parsed from titles like "Day 6, Period 1, Year 9 Food Technology (-FT01-B), F12"), due work tasks, and school events
- **Data Coordinator** (`coordinator.py`): fetches each student every 15 minutes, applies dashboard due date changes, and raises repair issues (including one 30 days before the token expires)
- **Config Flow** (`config_flow.py`): site address (https only) + token + student IDs, checked against Schoolbox; reauth for a new token; reconfigure to change the token or students. The unique ID is the host plus the students, so siblings with their own tokens get an entry each
- **Sensor Platform** (`sensor.py`): upcoming tasks, tasks due today, overdue tasks, current class, next class
- **Calendar Platform** (`calendar.py`): a timetable calendar and a school events calendar (with due work) per student
- **Todo Platform** (`todo.py`): due work as a read-only todo list
- **Dashboard cards** (`www/`, `overview.py`, `websocket_api.py`): the tasks and classes cards, fed by the `schoolbox/student_overview` websocket command
- **Due date changes** (`task_changes.py`, `services.py`): dates changed on the dashboard, kept in Home Assistant's storage, with the school's date winning when it changes

## Reference

- Community API docs: https://github.com/alaress/schoolbox-api-docs (OpenAPI). The assessment endpoints there are superuser-only, which is why due work comes from the calendar.
- Community TypeScript client: https://github.com/schooltape/serrator (source of the undocumented `timetableCalendar=true` parameter).

## Data handling

Never commit real Schoolbox data: fixtures must be invented or anonymised (no real student, teacher or school names, IDs or tokens).

## Quality Requirements

This integration targets Home Assistant Silver tier certification, requiring:
- >95% test coverage across all modules
- Config entry unloading support
- UI-based reauthentication
- Proper error handling and entity unavailable states
- Modern Python async patterns (Python 3.14+)

See the [integration quality scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/) for the Bronze and Silver rules.

## Data Models

Key entities the integration handles:
- **Tasks**: Homework/assignments with due dates, subjects, and types
- **Events**: School calendar events (via calendar platform)
- **Todo Items**: open due work as a read-only todo list
- **Multi-student support**: Family dashboard + individual student views

## Testing Strategy

Comprehensive mocking required for:
- Schoolbox API HTTP responses (use anonymized fixtures)
- Token handling (format, rejection, expiry)
- Config flow user interactions
- Coordinator update cycles
- Error scenarios (network failures, auth expiry, rate limiting)

Target test structure in `tests/` with fixtures in `tests/conftest.py`.

**For detailed testing guidance**, see [docs/testing.md](docs/testing.md) which covers:
- Running tests and coverage reports
- Version compatibility across Home Assistant versions
- Writing new tests with proper fixtures
- Common testing patterns and troubleshooting

## Development Workflow

Use `venv` when running tests
Always run tests before saying that a change is complete.
Always ask the user if they want commit to git after a change is complete.

### Commit Message Format

This project uses [Conventional Commits](https://conventionalcommits.org) for automated release management via release-please.

**Required format:**
```
<type>: <description>

[optional body]

[optional footer(s)]
```

**Common types:**
- `feat:` - New feature (triggers minor version bump)
- `fix:` - Bug fix (triggers patch version bump)
- `docs:` - Documentation changes
- `chore:` - Maintenance tasks, dependency updates
- `refactor:` - Code refactoring without functional changes
- `test:` - Test additions or modifications
- `ci:` - CI/CD configuration changes

**Examples:**
```
feat: add sensor for current class schedule
fix: resolve timezone handling for next class sensor
docs: update installation instructions
chore: update dependencies to latest versions
```

**Breaking changes:** Add `BREAKING CHANGE:` in the footer to trigger a major version bump.

### Release Process

Releases are automated via release-please:
1. Push conventional commits to `main` branch
2. Release-please creates/updates a release PR automatically
3. Merge the release PR to publish the release
4. Version bumps happen in both `manifest.json` and `CHANGELOG.md`

Do not manually edit version numbers - let release-please manage them.

## Manual Testing Approach

### DevContainer Testing (Recommended)

The project includes a complete VS Code devcontainer setup for comprehensive manual testing:

**Setup:**
1. Open project in VS Code
2. Command Palette > "Dev Containers: Reopen in Container"
3. Wait for automatic setup completion

**Testing Commands:**
```bash
./dev.sh test-cov      # Unit tests with >95% coverage requirement
./dev.sh ha-test       # Start Home Assistant test instance on port 8123
./dev.sh validate      # Full validation suite (format + lint + test + config)
./dev.sh lint          # Run all linting tools (black, flake8, mypy, pylint)
```

**Manual Integration Testing:**
1. Run `./dev.sh ha-test` to start Home Assistant
2. Navigate to http://localhost:8123 in browser
3. Go to Settings > Devices & Services
4. Add Schoolbox integration
5. Enter the school's address, an API token and a student ID (see the README)
6. Verify sensors are created and updating with real data

**VS Code Integration:**
- Use Test Explorer to run/debug individual tests
- Set breakpoints in integration code for debugging
- Port 8123 automatically forwarded for Home Assistant access
- Code formatting on save with black/isort

### Error Scenario Testing

Test the following error conditions:
- Invalid addresses, tokens and student IDs during setup
- Network connectivity failures
- Authentication token expiry and reauthentication
- API rate limiting responses
- Missing or malformed API responses

### Sensor Validation

After successful setup, verify these entities are created for each student:
- Upcoming tasks, tasks due today, overdue tasks, current class and next class sensors
- A timetable calendar and a school events calendar
- A todo list of due work

Check entity attributes contain structured data suitable for dashboard cards.
