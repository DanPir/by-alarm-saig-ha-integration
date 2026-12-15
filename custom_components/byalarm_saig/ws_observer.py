"""Aggregate connection and subscription diagnostics without retaining messages."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .api import ByAlarmClient, SystemStatus


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class WebSocketObserver:
    """Track polling and push activity across reconnects."""

    def __init__(self, client: ByAlarmClient) -> None:
        self.client = client
        self.started = _now()
        self.snapshot_count = 0
        self.live_enabled = False
        self.validated_fields: Counter[str] = Counter()
        self.live_counts: Counter[str] = Counter()
        self._memory_session: int | None = None
        self._reset_samples: dict[str, Counter[str]] = {}

    def snapshot_received(self, status: SystemStatus | None = None) -> None:
        self.snapshot_count += 1
        if status is None or not status.saig2:
            return
        session = getattr(self.client, "ws_sessions", None)
        if session != self._memory_session:
            self._reset_samples.clear()
            self._memory_session = session
        # A push can update memory without refreshing the command descriptor.
        # Only compare observations from successful full reads.
        if status.area_alarm_memory:
            state = "memory_present"
        elif (status.areas and all(a.raw_area_status is not None for a in status.areas)
              and all(z.alarm_info in ("Idle", "Alarm") for z in status.zones)):
            state = "no_memory_reported"
        else:
            state = "incomplete"
        descriptors = status.memory_reset_descriptors
        flag = descriptors[0]["flags"].get("enable") if len(descriptors) == 1 else None
        key = "unknown" if flag is None else ("true" if flag else "false")
        self._reset_samples.setdefault(state, Counter())[key] += 1

    def reset_samples(self) -> dict:
        """Return aggregate enable observations for the current session only."""
        if self._memory_session != getattr(self.client, "ws_sessions", None):
            return {}
        return {state: dict(counts) for state, counts in self._reset_samples.items()}

    def report(self) -> dict:
        return {
            "started_utc": self.started,
            "collected_utc": _now(),
            "connected": self.client.connected,
            "sessions": self.client.ws_sessions,
            "matched_responses": self.client.matched_responses,
            "live_push": {
                "enabled": self.live_enabled,
                "validated_fields": dict(self.validated_fields),
                **self.live_counts,
            },
            "subscription": {
                "fallback_to_basic": self.client.subscription_fallback,
                "extended_error_code": self.client.extended_error,
                "registration": self.client.subscription_status,
                "session": self.client.subscription_session,
                "current_session": self.client.connected and self.client.subscription_session == self.client.ws_sessions,
                "error_code": self.client.subscription_error,
                "target_count": len(self.client.subscription_targets),
                "requested_fields": sorted({name for names in self.client.subscription_targets.values() for name in names}),
                "acknowledgements": self.client.subscription_acks,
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
        }
