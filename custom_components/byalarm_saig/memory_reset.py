"""Shared eligibility checks for the panel and native reset button."""
from __future__ import annotations

from .api import AreaStatus
from .coordinator import ByAlarmCoordinator


def has_reset_status(area: AreaStatus) -> bool:
    raw = area.raw_area_status
    return isinstance(raw, str) and raw.strip().startswith("[") and raw.strip().endswith("]")


def reset_blocker(coordinator: ByAlarmCoordinator, area_idsf: int, *, multi=False, pending=False) -> str | None:
    status = coordinator.data
    if not coordinator.last_update_success or not status or not status.saig2:
        return "status"
    if multi or len(status.areas) != 1:
        return "area_count"
    if status.has_active_tamper():
        return "active_tamper"
    if not status.area_alarm_memory:
        return "no_memory"
    area = status.areas[0]
    if area.idsf != area_idsf or not has_reset_status(area) or not area.raw_insert_state:
        return "status"
    if pending or area.exit_time or area.raw_insert_state != "Dis":
        return "not_disarmed"
    if area.alarm or any(z.alarm_info == "Alarm" for z in status.zones):
        return "active_alarm"
    if area.logical_area_id is None:
        return "status"
    if status.memory_reset_all_enabled is False:
        return "disabled"
    if status.memory_reset_all_enabled is not True or status.memory_reset_target is None:
        return "unknown_command"
    return None
