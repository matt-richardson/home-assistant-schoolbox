"""Todo platform for Schoolbox integration."""

from typing import List

from homeassistant.components.todo import TodoItem, TodoListEntity
from homeassistant.components.todo.const import TodoItemStatus, TodoListEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SchoolboxUpdateCoordinator
from .entity import SchoolboxBaseEntity
from .entry_config import student_ids
from .models import Task


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Schoolbox todo platform."""
    coordinator: SchoolboxUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    # Create todo list for each student
    entities: List[TodoListEntity] = []

    for student_id in student_ids(config_entry):
        entities.append(
            SchoolboxTodoListEntity(
                coordinator=coordinator,
                config_entry=config_entry,
                student_id=student_id,
            )
        )

    async_add_entities(entities)


class SchoolboxTodoListEntity(SchoolboxBaseEntity, TodoListEntity):  # pylint: disable=abstract-method  # read-only
    """Schoolbox todo list entity."""

    def __init__(
        self,
        coordinator: SchoolboxUpdateCoordinator,
        config_entry: ConfigEntry,
        student_id: str,
    ) -> None:
        """Initialize the todo list entity."""
        base_name = "Tasks"

        super().__init__(coordinator, config_entry, student_id, base_name)

        self._config_entry = config_entry

        # Generate unique entity ID
        self._attr_unique_id = f"{config_entry.entry_id}_todo_{student_id}"

        # Set entity properties
        self._attr_icon = "mdi:clipboard-check"

        # Schoolbox is read-only here, so no creating, editing or deleting items
        self._attr_supported_features = TodoListEntityFeature(0)

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Return the todo items."""
        student = self._student
        if student is None:
            return None

        # Use a dict to deduplicate tasks by their unique ID
        unique_tasks: dict[str, TodoItem] = {}

        # Add tasks from all categories, but deduplicate by task ID
        for task_list in (student.upcoming, student.overdue, student.due_today):
            for task in task_list:
                if task.id and task.id not in unique_tasks:
                    status = TodoItemStatus.COMPLETED if task.is_completed else TodoItemStatus.NEEDS_ACTION
                    unique_tasks[task.id] = self._create_todo_item(task, status)

        return list(unique_tasks.values())

    def _create_todo_item(self, task: Task, status: TodoItemStatus) -> TodoItem:
        """Create a TodoItem from a task."""
        # Create unique ID from task data
        uid = f"{task.id}_{task.title}"
        uid = uid.replace(" ", "_").replace("/", "_")[:50]  # Limit length and sanitize

        # Create description with additional details
        description_parts = [part for part in (task.subject, task.work_type) if part]
        if task.setter:
            description_parts.append(f"Set by: {task.setter}")
        if task.description:
            description_parts.append(task.description)

        description = "\n".join(description_parts) if description_parts else None

        return TodoItem(
            uid=uid,
            summary=task.title,
            status=status,
            due=task.due,
            description=description,
        )
