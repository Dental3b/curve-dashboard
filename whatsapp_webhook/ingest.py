"""Validate operator-submitted inbound WhatsApp events.

Callers hash the normalized phone with the existing contact key and store it
through the daily-activity helpers. Phones, names, and message text are not
returned, logged, or written in clear text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from live_capture import normalize_phone

MAX_EVENTS = 500
MAX_PHONE_LEN = 32
MIN_ID_LEN = 8
MAX_ID_LEN = 200
_FUTURE_SKEW = timedelta(minutes=15)
_EARLIEST = datetime(2020, 1, 1, tzinfo=timezone.utc)
_EVENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:+/=-]{7,199}$")
# Stable prefix so a retried ingest id cannot collide with a Meta message id.
EVENT_ID_PREFIX = "waweb:"


class IngestRejected(Exception):
    """The batch cannot be stored. The message must not contain submitted values."""

    def __init__(self, index: int | None = None):
        super().__init__("invalid request")
        self.index = index


@dataclass(frozen=True)
class InboundEvent:
    phone: str
    event_id: str
    stamp: datetime

    def __repr__(self) -> str:
        return "InboundEvent()"


def parse_capture_since(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing capture boundary")
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("invalid capture boundary") from exc
    if parsed.tzinfo is None:
        raise ValueError("capture boundary requires a timezone")
    return parsed.astimezone(timezone.utc)


def _coerce_timestamp(value: object) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 40:
        return None
    if text.isdigit():
        return _coerce_timestamp(int(text))
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _parse_timestamp(value: object, *, now: datetime) -> datetime | None:
    parsed = _coerce_timestamp(value)
    if parsed is None or parsed < _EARLIEST or parsed > now + _FUTURE_SKEW:
        return None
    return parsed


def parse_events(payload: object, *, now: datetime) -> list[InboundEvent]:
    """Return normalized events, or raise IngestRejected without echoing input."""
    if now.tzinfo is None:
        raise IngestRejected()
    if not isinstance(payload, dict) or set(payload) != {"events"}:
        raise IngestRejected()
    events = payload["events"]
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise IngestRejected()
    prepared: list[InboundEvent] = []
    for index, item in enumerate(events):
        if not isinstance(item, dict) or set(item) != {"phone", "timestamp", "id"}:
            raise IngestRejected(index)
        phone_raw = item["phone"]
        event_id = item["id"]
        if not isinstance(phone_raw, str) or not phone_raw.strip() or len(phone_raw) > MAX_PHONE_LEN:
            raise IngestRejected(index)
        if not isinstance(event_id, str) or _EVENT_ID.fullmatch(event_id) is None:
            raise IngestRejected(index)
        if not MIN_ID_LEN <= len(event_id) <= MAX_ID_LEN:
            raise IngestRejected(index)
        phone = normalize_phone(phone_raw)
        if not phone:
            raise IngestRejected(index)
        stamp = _parse_timestamp(item["timestamp"], now=now.astimezone(timezone.utc))
        if stamp is None:
            raise IngestRejected(index)
        prepared.append(InboundEvent(phone=phone, event_id=EVENT_ID_PREFIX + event_id, stamp=stamp))
    return prepared
