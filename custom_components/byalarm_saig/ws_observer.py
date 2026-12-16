"""Aggregate connection and subscription diagnostics without retaining messages."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .api import ByAlarmClient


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

    def snapshot_received(self) -> None:
        self.snapshot_count += 1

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
