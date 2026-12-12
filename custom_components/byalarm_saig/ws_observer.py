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
        self.snapshots: deque[str] = deque(maxlen=10)

    def observe(self, message: dict) -> None:
        correlation = self.client.message_correlation(message)
        self.counts[correlation] += 1
        self.recent.append({
            "utc": _now(),
            "session": self.client.ws_sessions,
            "correlation": correlation,
            "type": _label(message.get("type"), ("request", "response", "error", "event", "notification")),
            "function": _label(message.get("function"), ("attach", "sfdiscovery", "doaction", "keepalive")),
            "markers": _markers(message),
        })

    def snapshot_received(self) -> None:
        self.snapshots.append(_now())

    def report(self) -> dict:
        return {
            "started_utc": self.started,
            "collected_utc": _now(),
            "connected": self.client.connected,
            "sessions": self.client.ws_sessions,
            "matched_responses": self.client.matched_responses,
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
