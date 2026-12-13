"""Passive WebSocket observations. Retain only bounded, allowlisted metadata."""
from __future__ import annotations

from collections import Counter, deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .api import ByAlarmClient


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _label(value: object, allowed: tuple[str, ...]) -> str:
    if value is None:
        return "absent"
    return value if isinstance(value, str) and value in allowed else "other"


def _markers(message: dict) -> list[str]:
    """Look for known field names, never their values. Bound work per message."""
    found = set()
    queue = deque([message])
    budget = 256
    while queue and budget:
        node = queue.popleft()
        if isinstance(node, dict):
            if node.get("sstype") == "SS_Area_Saig2":
                found.add("area")
            if node.get("sfetype") in (
                "SFE_State_Insert", "SFE_State_AreaStatus", "SFE_State_ExitTimeBuzzer",
                "SFE_AvailableInsertMode",
                "SFE_State_Opened",
            ):
                found.add(node["sfetype"])
            children = node.values()
        else:
            children = node
        for child in children:
            budget -= 1
            if isinstance(child, (dict, list)):
                queue.append(child)
            if not budget:
                found.add("scan_limit")
                break
    return sorted(found)


class WebSocketObserver:
    """Summarize messages that did not resolve a pending request."""

    def __init__(self, client: ByAlarmClient) -> None:
        self.client = client
        self.started = _now()
        self.counts: Counter[str] = Counter()
        self.recent: deque[dict] = deque(maxlen=50)
        self.snapshot_count = 0
        self.snapshots: deque[str] = deque(maxlen=10)
        self.live_enabled = False
        self.validated_fields: Counter[str] = Counter()
        self.live_counts: Counter[str] = Counter()
        self.changes: Counter[str] = Counter()

    def _change_fields(self, message: dict) -> list[str]:
        """Count values for requested fields without retaining values or IDs."""
        args = message.get("args")
        if not self.client.is_probe_change(message) or not isinstance(args, list):
            return []
        seen = set()
        for item in args:
            if not isinstance(item, dict) or type(item.get("idsf")) is not int:
                continue
            allowed = self.client.probe_targets.get(item["idsf"], ())
            elements = item.get("elements")
            if not allowed or not isinstance(elements, list):
                continue
            for element in elements:
                if not isinstance(element, dict) or element.get("value") is None:
                    continue
                name = element.get("sfetype")
                if name in allowed:
                    self.changes[name] += 1
                    seen.add(name)
        return sorted(seen)

    def observe(self, message: dict) -> None:
        correlation = self.client.message_correlation(message)
        self.counts[correlation] += 1
        self.recent.append({
            "utc": _now(),
            "session": self.client.ws_sessions,
            "correlation": correlation,
            "type": _label(message.get("type"), ("request", "response", "error", "event", "notification")),
            "function": _label(message.get("function"), (
                "attach", "sfdiscovery", "doaction", "keepalive", "register", "changestatus",
            )),
            "requested_fields_with_values": self._change_fields(message),
            "markers": _markers(message),
        })

    def snapshot_received(self) -> None:
        self.snapshot_count += 1
        self.snapshots.append(_now())

    def report(self) -> dict:
        return {
            "started_utc": self.started,
            "collected_utc": _now(),
            "connected": self.client.connected,
            "sessions": self.client.ws_sessions,
            "last_arm_rejection": self.client.last_arm_rejection,
            "matched_responses": self.client.matched_responses,
            "live_push": {
                "enabled": self.live_enabled,
                "validated_fields": dict(self.validated_fields),
                **self.live_counts,
            },
            "push_probe": {
                "scope": self.client.probe_scope,
                "fallback_to_basic": self.client.probe_fallback,
                "extended_error_code": self.client.extended_error,
                "registration": self.client.probe_status,
                "session": self.client.probe_session,
                "current_session": self.client.connected and self.client.probe_session == self.client.ws_sessions,
                "error_code": self.client.probe_error,
                "target_count": len(self.client.probe_targets),
                "requested_fields": sorted({name for names in self.client.probe_targets.values() for name in names}),
                "values_received": dict(self.changes),
                "acknowledgements": self.client.probe_acks,
            },
            "stability": {
                "last_connected_utc": self.client.last_connected_utc,
                "last_disconnect": self.client.last_disconnect,
                "last_keepalive_utc": self.client.last_keepalive_utc,
                "snapshots": self.snapshot_count,
                **{key: self.client.ws_counts[key] for key in (
                    "attachments", "disconnects", "reconnect_attempts", "reconnections",
                    "keepalives", "keepalive_failures", "request_timeouts",
                    "registration_attempts", "registrations", "recovery_refreshes", "recovered_snapshots",
                )},
            },
            "transport": {
                key: self.client.ws_counts[key]
                for key in (
                    "frames", "messages", "fragmented_messages", "ping", "pong", "close",
                    "frame_errors", "json_errors", "non_object", "unclassified", "id_collisions",
                )
            },
            "unmatched_total": sum(self.counts.values()),
            "correlations": dict(self.counts),
            "recent_snapshots_utc": list(self.snapshots),
            "recent_unmatched": list(self.recent),
        }
