"""Observed zone membership for UI hints only. Never used to authorize an action."""

from .partial_modes import DEFAULT_MODES, INSERT_MODES


def _layout(status, area):
    ids = area.zone_ids
    if (not isinstance(ids, list) or not ids or any(type(i) is not int or i <= 0 for i in ids)
            or len(set(ids)) != len(ids)):
        return None
    for other in status.areas:
        if other is area:
            continue
        if (other.idsf == area.idsf or not isinstance(other.zone_ids, list) or not other.zone_ids
                or any(type(i) is not int or i in ids for i in other.zone_ids)):
            return None
    zones = [z for z in status.zones if z.zone_id in ids]
    if len(zones) != len(ids) or {z.zone_id for z in zones} != set(ids):
        return None
    return sorted(zones, key=lambda z: z.zone_id)


class ZoneProfiles:
    """Replace each profile on complete armed snapshots, including external arming."""

    def __init__(self, store, saved):
        self.store = store
        self.data = saved if isinstance(saved, dict) else {}

    def _publish(self, data):
        if self.data != data:
            self.data = data
            self.store.async_delay_save(lambda: self.data, 1)

    def invalidate(self, area):
        key = str(area.idsf)
        record = self.data.get(key)
        if isinstance(record, dict) and area.insert in record.get("modes", {}):
            modes = dict(record["modes"])
            del modes[area.insert]
            self._publish({**self.data, key: {**record, "modes": modes}})

    def observe(self, status, *, mixed=False):
        result = {}
        for area in status.areas:
            zones = _layout(status, area)
            if not zones:
                continue
            key = str(area.idsf)
            layout = [[z.zone_id, z.idsf] for z in zones]
            previous = self.data.get(key)
            saved = previous.get("modes") if isinstance(previous, dict) and previous.get("layout") == layout else None
            modes = {}
            for mode in INSERT_MODES:
                if mode not in area.insert_modes:
                    continue
                ids = saved.get(mode) if isinstance(saved, dict) else None
                if mode == area.insert:
                    if (mixed or area.exit_time or area.alarm or not area.exit_known
                            or any(z.excluded or not z.exclusion_known or z.armed is None for z in zones)):
                        continue
                    ids = [z.zone_id for z in zones if z.armed]
                if isinstance(ids, list) and ids and all(type(i) is int and i in area.zone_ids for i in ids):
                    modes[mode] = ids
            result[key] = {"layout": layout, "modes": modes}
        self._publish(result)

    def has_profile(self, area, mode):
        return mode in self.data.get(str(area.idsf), {}).get("modes", {})

    def partial_activity(self, area, mode, zones, active):
        """Unknown membership keeps every candidate. A known partial can match none."""
        if mode not in DEFAULT_MODES:
            return active
        ids = self.data.get(str(area.idsf), {}).get("modes", {}).get(mode)
        if not ids:
            return active
        return {z.idsf for z in zones if z.idsf in active and z.zone_id in ids}

    def partial_warnings(self, area, zones):
        """Expose open names only, never the full membership of a partial."""
        active = {z.idsf for z in zones if z.opened and not z.excluded}
        known = self.data.get(str(area.idsf), {}).get("modes", {})
        result = {}
        for mode in DEFAULT_MODES:
            if mode in known and mode in area.insert_modes:
                relevant = self.partial_activity(area, mode, zones, active)
                result[mode] = [z.name for z in zones if z.idsf in relevant]
        return result
