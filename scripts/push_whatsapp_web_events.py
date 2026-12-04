#!/usr/bin/env python3
"""POST WhatsApp Web inbound records to the clinic receiver.

Prints aggregate counts only. Reads WHATSAPP_INGEST_URL and INGEST_API_TOKEN
from the environment. The same file can be submitted again; the receiver
counts repeated ids as duplicates.

The JSON file is either {"events": [...]} or a list of records. Each record
has phone, timestamp, and id. Extra fields are refused locally and are not
uploaded.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

# Keep aligned with whatsapp_webhook/ingest.py MAX_EVENTS.
MAX_BATCH = 500
_COUNT_KEYS = ("received", "accepted", "duplicate", "skipped_before_capture")
_EVENT_KEYS = {"phone", "timestamp", "id"}
_SAFE_ERRORS = {
    "unauthorized",
    "invalid request",
    "invalid ingest url",
    "ingest unavailable",
    "live capture not configured",
}


class IngestClientError(Exception):
    def __init__(self, status: int, error: str, index: int | None = None, counts: dict | None = None):
        self.status = status
        self.error = error if error in _SAFE_ERRORS else "ingest failed"
        self.index = index
        self.counts = counts
        super().__init__(self.public_message())

    def public_message(self) -> str:
        if self.status:
            text = f"ingest failed: status={self.status} error={self.error}"
        else:
            text = f"ingest failed: error={self.error}"
        if self.index is not None:
            text += f" index={self.index}"
        return text


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint_url(base: str) -> str:
    parsed = urlsplit((base or "").strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise IngestClientError(0, "invalid ingest url")
    path = parsed.path.rstrip("/")
    if path.endswith("/api/ingest-events"):
        return f"https://{parsed.netloc}{path}"
    return f"https://{parsed.netloc}{path}/api/ingest-events"


def load_events(path: Path) -> list:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        raise IngestClientError(0, "invalid request") from None
    except json.JSONDecodeError:
        raise IngestClientError(0, "invalid request") from None
    if isinstance(raw, list):
        events = raw
    elif isinstance(raw, dict) and set(raw) == {"events"} and isinstance(raw["events"], list):
        events = raw["events"]
    else:
        raise IngestClientError(0, "invalid request")
    for index, event in enumerate(events):
        if not isinstance(event, dict) or set(event) != _EVENT_KEYS:
            raise IngestClientError(0, "invalid request", index)
        phone, event_id, stamp = event["phone"], event["id"], event["timestamp"]
        if not isinstance(phone, str) or not phone.strip() or len(phone) > 32:
            raise IngestClientError(0, "invalid request", index)
        if not isinstance(event_id, str) or not 8 <= len(event_id) <= 200:
            raise IngestClientError(0, "invalid request", index)
        if isinstance(stamp, bool) or not isinstance(stamp, (str, int)):
            raise IngestClientError(0, "invalid request", index)
        if isinstance(stamp, str) and (not stamp.strip() or len(stamp) > 40):
            raise IngestClientError(0, "invalid request", index)
    return events


def _counts(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise IngestClientError(200, "ingest failed")
    counts = {}
    for key in _COUNT_KEYS:
        value = payload.get(key)
        if type(value) is not int or value < 0:
            raise IngestClientError(200, "ingest failed")
        counts[key] = value
    return counts


def _error_from_body(status: int, raw: bytes) -> IngestClientError:
    error = "ingest failed"
    index = None
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (UnicodeError, json.JSONDecodeError):
        payload = None
    if isinstance(payload, dict):
        code = payload.get("error")
        if isinstance(code, str) and code in _SAFE_ERRORS:
            error = code
        if type(payload.get("index")) is int and payload["index"] >= 0:
            index = payload["index"]
    return IngestClientError(status, error, index)


def _default_opener():
    return urllib.request.build_opener(_RejectRedirect).open


def post_batch(endpoint: str, token: str, events: list, opener=None) -> dict:
    body = json.dumps({"events": events}, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    open_fn = opener or _default_opener()
    try:
        with open_fn(request, timeout=45) as response:
            raw = response.read()
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp is not None else b""
        raise _error_from_body(exc.code, raw) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise IngestClientError(0, "ingest failed") from None
    if status != 200:
        raise _error_from_body(status, raw) from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise IngestClientError(200, "ingest failed") from None
    return _counts(payload)


def format_counts(counts: dict) -> str:
    return "\n".join(f"{key}={counts[key]}" for key in _COUNT_KEYS)


def push_events(base_url: str, token: str, events: list, opener=None) -> dict:
    if not token:
        raise IngestClientError(0, "unauthorized")
    endpoint = endpoint_url(base_url)
    totals = {key: 0 for key in _COUNT_KEYS}
    chunks = [events[offset : offset + MAX_BATCH] for offset in range(0, len(events), MAX_BATCH)] or [[]]
    sent = 0
    try:
        for chunk in chunks:
            try:
                counts = post_batch(endpoint, token, chunk, opener=opener)
            except IngestClientError as exc:
                if exc.index is not None:
                    exc.index += sent
                exc.counts = totals
                raise
            for key in _COUNT_KEYS:
                totals[key] += counts[key]
            sent += len(chunk)
    except IngestClientError:
        raise
    return totals


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="JSON file of inbound records")
    args = parser.parse_args(argv)
    base_url = os.environ.get("WHATSAPP_INGEST_URL", "").strip()
    token = os.environ.get("INGEST_API_TOKEN", "").strip()
    if not base_url:
        print("ingest failed: error=invalid ingest url", file=sys.stderr)
        return 2
    try:
        events = load_events(Path(args.file))
        counts = push_events(base_url, token, events)
    except IngestClientError as exc:
        if exc.counts:
            print(format_counts(exc.counts))
        print(exc.public_message(), file=sys.stderr)
        return 2
    print(format_counts(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
