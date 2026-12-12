"""Validate SAIG2 deltas and apply them to immutable copies of the latest snapshot."""
from __future__ import annotations

from dataclasses import replace

from .api import (
    AREA_STATE_MEMORY,
    ZONE_ALARM_MEMORY,
    SystemStatus,
    _parse_area_states,
    _saig2_area_alarm,
)

Changes = dict[tuple[int, str], str | bool]


def parse_changes(message: dict, targets: dict[int, list[str]]) -> Changes:
    """Keep only values for the exact fields requested on this connection."""
    changes: Changes = {}
    args = message.get("args")
    if not isinstance(args, list):
        return changes
    for item in args:
        if not isinstance(item, dict) or type(item.get("idsf")) is not int:
            continue
        key = item["idsf"]
        elements = item.get("elements")
        if key not in targets or not isinstance(elements, list):
            continue
        for element in elements:
            if not isinstance(element, dict):
                continue
            name, value = element.get("sfetype"), element.get("value")
            if name not in targets[key]:
                continue
            if name in ("SFE_State_Opened", "SFE_State_ExitTimeBuzzer"):
                if type(value) is bool:
                    changes[key, name] = value
                elif value in ("True", "False"):
                    changes[key, name] = value == "True"
            elif name == "SFE_State_Insert":
                if isinstance(value, str) and value in ("Tot", "Dis", "ParA", "ParB", "ParC", "ParD"):
                    changes[key, name] = value
            elif name == "SFE_State_AreaStatus" and isinstance(value, str):
                if len(value) <= 256 and value.startswith("[") and value.endswith("]"):
                    states = _parse_area_states(value)
                    if value[1:-1].strip() and any(not item.strip() for item in value[1:-1].split(",")):
                        continue
                    if all(state in ("Burglar", "Technical", AREA_STATE_MEMORY) for state in states):
                        changes[key, name] = value
    return changes


def merge_changes(status: SystemStatus, changes: Changes) -> SystemStatus:
    """Update all fields of one notification together, preserving unrelated data."""
    if not changes or not status.saig2:
        return status
    zones = list(status.zones)
    areas = list(status.areas)
    for index, zone in enumerate(zones):
        opened = changes.get((zone.idsf, "SFE_State_Opened"))
        if isinstance(opened, bool) and opened != zone.opened:
            zones[index] = replace(zone, opened=opened)
    for index, area in enumerate(areas):
        insert = changes.get((area.idsf, "SFE_State_Insert"))
        exit_time = changes.get((area.idsf, "SFE_State_ExitTimeBuzzer"))
        raw = changes.get((area.idsf, "SFE_State_AreaStatus"))
        updated = area
        if isinstance(insert, str):
            updated = replace(updated, insert=insert, raw_insert_state=insert, armed=insert != "Dis")
        if isinstance(exit_time, bool):
            updated = replace(updated, exit_time=exit_time)
        if isinstance(raw, str):
            updated = replace(updated, raw_area_status=raw, area_states=_parse_area_states(raw),
                              status=raw if area.status == area.raw_area_status else area.status)
        if updated != area:
            # A partial event carries no fresh zone alarm history. Do not infer a
            # new intrusion from an old zone list when the insertion mode changes.
            if updated.area_states != area.area_states or insert == "Dis":
                updated = replace(updated, alarm=_saig2_area_alarm(updated.area_states, [], updated.insert))
            areas[index] = updated
    if areas == status.areas and zones == status.zones:
        return status
    return replace(
        status, areas=areas, zones=zones,
        area_alarm=any(area.alarm for area in areas),
        area_alarm_memory=any(AREA_STATE_MEMORY in area.area_states for area in areas)
        or any(zone.alarm_info == ZONE_ALARM_MEMORY for zone in zones),
    )
