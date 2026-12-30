"""Validate SAIG/SAIG2 deltas and apply them to immutable copies of the latest snapshot."""
from __future__ import annotations

import json
from dataclasses import replace

from .api import (
    ANOMALY_FIELDS,
    AREA_STATE_MEMORY,
    SERVICE_FIELDS,
    ZONE_FLAGS,
    ZONE_ALARM_MEMORY,
    SystemStatus,
    normalize_insert,
    _parse_area_states,
    _saig2_area_alarm,
    parse_gateway_bool,
)

Changes = dict[tuple[int, str], str | bool | list[int]]
# "On"/"Int"/"Par": SAIG originale; "ParA".."ParD": By-alarm Plus
INSERT_STATES = ("Tot", "On", "Dis", "Int", "Par", "ParA", "ParB", "ParC", "ParD")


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
            if name in ZONE_FLAGS or name == "SFE_State_ExitTimeBuzzer":
                flag = parse_gateway_bool(value)
                if flag is not None:
                    changes[key, name] = flag
            elif name == "SFE_State_Maintenance":  # SAIG originale: "On" / "Off"
                if isinstance(value, str) and value in ("On", "Off"):
                    changes[key, name] = value == "On"
            elif name in SERVICE_FIELDS:
                flag = parse_gateway_bool(value)
                if flag is not None:
                    changes[key, name] = flag
            elif name == "SFE_State_AlarmInfo" or name in ANOMALY_FIELDS:
                if isinstance(value, str) and value in ("Idle", "Alarm", "Memory"):
                    changes[key, name] = value
            elif name == "SFE_State_ZoneAlarm":
                if isinstance(value, str) and len(value) <= 4096:
                    try:
                        value = json.loads(value)
                    except (ValueError, RecursionError):
                        continue
                if isinstance(value, list) and len(value) <= 512 and all(
                    type(number) is int and number > 0 for number in value
                ):
                    changes[key, name] = list(value)
            elif name == "SFE_State_Insert":
                if isinstance(value, str) and value in INSERT_STATES:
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
    if not changes:
        return status
    zones = list(status.zones)
    areas = list(status.areas)
    for index, zone in enumerate(zones):
        fields = {attr: changes[zone.idsf, name] for name, attr in ZONE_FLAGS.items()
                  if (zone.idsf, name) in changes}
        info = changes.get((zone.idsf, "SFE_State_AlarmInfo"))
        if isinstance(info, str):
            fields["alarm_info"] = info
        if fields:
            zones[index] = replace(zone, **fields)
    devices = list(status.devices)
    for index, device in enumerate(devices):
        tamper = changes.get((device.idsf, "SFE_State_DeviceTamper"))
        if isinstance(tamper, str):
            devices[index] = replace(device, tamper=tamper)
    anomalies = dict(status.anomalies)
    for name in anomalies:
        value = changes.get((status.anomalies_idsf, name))
        if isinstance(value, str):
            anomalies[name] = value
    for index, area in enumerate(areas):
        insert = changes.get((area.idsf, "SFE_State_Insert"))
        exit_time = changes.get((area.idsf, "SFE_State_ExitTimeBuzzer"))
        raw = changes.get((area.idsf, "SFE_State_AreaStatus"))
        alarms = changes.get((area.idsf, "SFE_State_ZoneAlarm"))
        updated = replace(area, zone_alarms=alarms) if isinstance(alarms, list) else area
        if isinstance(insert, str):
            updated = replace(updated, insert=normalize_insert(insert), raw_insert_state=insert,
                              armed=insert != "Dis")
        if isinstance(exit_time, bool):
            updated = replace(updated, exit_time=exit_time)
        if isinstance(raw, str):
            updated = replace(updated, raw_area_status=raw, area_states=_parse_area_states(raw),
                              status=raw if area.status == area.raw_area_status else area.status)
        if updated != area and status.saig2:
            # Never reuse stale zone history on an insertion-only event.
            if isinstance(alarms, list):
                updated = replace(updated, alarm=_saig2_area_alarm(updated.area_states, alarms, updated.insert))
            elif updated.area_states != area.area_states or insert == "Dis":
                updated = replace(updated, alarm=_saig2_area_alarm(updated.area_states, [], updated.insert))
        if updated != area:
            areas[index] = updated
    service = {attr: changes[status.service_idsf, name] for name, attr in SERVICE_FIELDS.items()
               if (status.service_idsf, name) in changes}
    if not status.saig2:
        # SAIG originale: lo stato generale arriva da SS_Service_Saig, non dalle aree
        changed = service and any(getattr(status, attr) != value for attr, value in service.items())
        if areas == status.areas and zones == status.zones and not changed:
            return status
        return replace(status, areas=areas, zones=zones, **service)
    if (areas == status.areas and zones == status.zones
            and devices == status.devices and anomalies == status.anomalies):
        return status
    return replace(
        status, areas=areas, zones=zones, devices=devices, anomalies=anomalies,
        area_alarm=any(area.alarm for area in areas),
        area_alarm_memory=any(AREA_STATE_MEMORY in area.area_states for area in areas)
        or any(zone.alarm_info == ZONE_ALARM_MEMORY for zone in zones),
    )
