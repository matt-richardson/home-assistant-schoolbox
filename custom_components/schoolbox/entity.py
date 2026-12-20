"""Base entity class for Schoolbox integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_SCHOOL_NAME, CONF_URL, DOMAIN
from .coordinator import SchoolboxUpdateCoordinator
from .models import StudentData


class SchoolboxBaseEntity(CoordinatorEntity[SchoolboxUpdateCoordinator]):
    """Base entity for Schoolbox integration."""

    def __init__(
        self,
        coordinator: SchoolboxUpdateCoordinator,
        config_entry: ConfigEntry,
        student_id: str,
        base_name: str,
    ) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)
        self._student_id = student_id
        self._base_name = base_name
        self._attr_name = None

        school_name = config_entry.data.get(CONF_SCHOOL_NAME) or config_entry.title or "Schoolbox"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name=f"Schoolbox - {school_name}",
            manufacturer="Schoolbox",
            model="Schoolbox Integration",
            configuration_url=config_entry.data.get(CONF_URL),
        )

    @property
    def _student(self) -> StudentData | None:
        """Return this student's data, or None if the coordinator has no data for it."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.student(self._student_id)

    @property
    def name(self) -> str:
        """Return the display name of the entity."""
        student = self._student
        if student is not None and student.name:
            return f"{self._base_name} ({student.name})"
        return self._attr_name or f"{self._base_name} ({self.coordinator.student_name(self._student_id)})"

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self.coordinator.last_update_success and self._student is not None
