#!/usr/bin/env python3
"""Attach area codes to WhatsApp contacts that are already stored as hashes.

Firestore cannot recover an area code from the hash. This script reads phone
numbers from a local file and asks the Cloud Run receiver to hash them and,
when that hash already exists, store only the area code (or a mark that the
number is not a US number). The full number is not written to the database
and is not printed.

The funnel uses that area code only for first messages on 2026-12-01 through
2026-12-31 (America/New_York). Atlanta numbers, international numbers, Curve
patients, and any first message on or after 2027-01-01 stay counted. Classifying
a January number does not remove it. Running this again is safe and does not
create contacts.

File format: one number per line (# comments and blank lines are ignored), a
JSON list of numbers, {"phones": [...]}, or the WhatsApp Web events file
{"events": [{"phone": "...", ...}]}. Do not commit the file.

    python3 scripts/backfill_contact_regions.py december-phones.txt --dry-run
    export WHATSAPP_INGEST_URL="https://SERVICE_URL"
    export INGEST_API_TOKEN="VALUE_FROM_SECRET_MANAGER"
    python3 scripts/backfill_contact_regions.py december-phones.txt --check
    python3 scripts/backfill_contact_regions.py december-phones.txt

--dry-run only tallies the file on this machine. --check sends the numbers so
the receiver can report how many already exist, and writes nothing. The last
command stores area codes on matching records.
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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from whatsapp_webhook.region import (  # noqa: E402
    DECEMBER_FILTER_END,
    DECEMBER_FILTER_START,
    MAX_CLASSIFY,
    normalized_digits,
    region_kind,
    us_area_code,
)

_FILE_KEYS = ("received", "invalid", "duplicate", "atlanta", "us_other", "international")
_SERVER_KEYS = (
    "received", "invalid", "duplicate", "not_found", "classified",
    "atlanta", "us_other", "international",
)
_SAFE_ERRORS = {
    "unauthorized",
    "invalid request",
    "classify unavailable",
    "invalid ingest url",
    "missing credential",
    "classify failed",
}


class ClassifyClientError(Exception):
    def __init__(self, status: int, error: str):
        self.status = status
        self.error = error if error in _SAFE_ERRORS else "classify failed"
        super().__init__(self.public_message())

    def public_message(self) -> str:
        if self.status:
            return f"classify failed: status={self.status} error={self.error}"
        return f"classify failed: error={self.error}"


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
        raise ClassifyClientError(0, "invalid ingest url")
    path = parsed.path.rstrip("/")
    if path.endswith("/api/classify-regions"):
        return f"https://{parsed.netloc}{path}"
    return f"https://{parsed.netloc}{path}/api/classify-regions"


def _phones_from_json(raw: object) -> list[str]:
    if isinstance(raw, list):
        phones: list[str] = []
        for item in raw:
            if isinstance(item, str):
                phones.append(item)
            elif isinstance(item, dict) and isinstance(item.get("phone"), str):
                phones.append(item["phone"])
            else:
                raise ClassifyClientError(0, "invalid request")
        return phones
    if isinstance(raw, dict) and set(raw) == {"phones"} and isinstance(raw["phones"], list):
        if not all(isinstance(phone, str) for phone in raw["phones"]):
            raise ClassifyClientError(0, "invalid request")
        return list(raw["phones"])
    if isinstance(raw, dict) and set(raw) == {"events"} and isinstance(raw["events"], list):
        phones = []
        for item in raw["events"]:
            if not isinstance(item, dict) or not isinstance(item.get("phone"), str):
                raise ClassifyClientError(0, "invalid request")
            phones.append(item["phone"])
        return phones
    raise ClassifyClientError(0, "invalid request")


def load_phones(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        raise ClassifyClientError(0, "invalid request") from None
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "{[":
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError:
            raise ClassifyClientError(0, "invalid request") from None
        return _phones_from_json(raw)
    phones = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        phones.append(line)
    return phones


def tally_phones(phones: list[str]) -> dict:
    invalid = duplicate = 0
    atlanta = us_other = international = 0
    areas: dict[str, int] = {}
    seen: set[str] = set()
    unique: list[str] = []
    for phone in phones:
        if not isinstance(phone, str) or not phone.strip() or len(phone) > 40:
            invalid += 1
            continue
        digits = normalized_digits(phone)
        if not digits:
            invalid += 1
            continue
        if digits in seen:
            duplicate += 1
            continue
        seen.add(digits)
        unique.append(digits)
        kind = region_kind(digits)
        if kind == "international":
            international += 1
            continue
        area = us_area_code(digits)
        if area:
            areas[area] = areas.get(area, 0) + 1
        if kind == "atlanta":
            atlanta += 1
        else:
            us_other += 1
    return {
        "received": len(phones),
        "invalid": invalid,
        "duplicate": duplicate,
        "atlanta": atlanta,
        "us_other": us_other,
        "international": international,
        "areas": areas,
        "unique": unique,
    }


def format_file_tally(tally: dict) -> str:
    lines = [f"window={DECEMBER_FILTER_START.isoformat()}..{DECEMBER_FILTER_END.isoformat()}"]
    for key in _FILE_KEYS:
        lines.append(f"file_{key}={tally[key]}")
    for area in sorted(tally["areas"]):
        lines.append(f"file_area_{area}={tally['areas'][area]}")
    return "\n".join(lines)


def _default_opener():
    return urllib.request.build_opener(_RejectRedirect).open


def _error_from_body(status: int, raw: bytes) -> ClassifyClientError:
    error = "classify failed"
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (UnicodeError, json.JSONDecodeError):
        payload = None
    if isinstance(payload, dict):
        code = payload.get("error")
        if isinstance(code, str) and code in _SAFE_ERRORS:
            error = code
    return ClassifyClientError(status, error)


def _server_counts(payload: object, *, expect_dry_run: bool) -> dict:
    if not isinstance(payload, dict) or payload.get("dry_run") is not expect_dry_run:
        raise ClassifyClientError(200, "classify failed")
    counts = {}
    for key in _SERVER_KEYS:
        value = payload.get(key)
        if type(value) is not int or value < 0:
            raise ClassifyClientError(200, "classify failed")
        counts[key] = value
    return counts


def post_batch(endpoint: str, token: str, phones: list[str], *, dry_run: bool, opener=None) -> dict:
    body = json.dumps({"phones": phones, "dry_run": dry_run}, separators=(",", ":")).encode("utf-8")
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
        with open_fn(request, timeout=60) as response:
            raw = response.read()
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp is not None else b""
        raise _error_from_body(exc.code, raw) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ClassifyClientError(0, "classify failed") from None
    if status != 200:
        raise _error_from_body(status, raw) from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise ClassifyClientError(200, "classify failed") from None
    return _server_counts(payload, expect_dry_run=dry_run)


def classify_phones(base_url: str, token: str, phones: list[str], *, dry_run: bool, opener=None) -> dict:
    if not token:
        raise ClassifyClientError(0, "missing credential")
    endpoint = endpoint_url(base_url)
    totals = {key: 0 for key in _SERVER_KEYS}
    if not phones:
        return totals
    for offset in range(0, len(phones), MAX_CLASSIFY):
        counts = post_batch(
            endpoint, token, phones[offset:offset + MAX_CLASSIFY], dry_run=dry_run, opener=opener,
        )
        for key in _SERVER_KEYS:
            totals[key] += counts[key]
    return totals


def format_server_counts(counts: dict) -> str:
    return "\n".join(f"server_{key}={counts[key]}" for key in _SERVER_KEYS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="Phone list or WhatsApp Web events JSON. Do not commit it.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Tally the file locally. Do not send numbers.")
    mode.add_argument("--check", action="store_true", help="Ask the receiver which numbers exist. Write nothing.")
    args = parser.parse_args(argv)
    try:
        tally = tally_phones(load_phones(Path(args.file)))
    except ClassifyClientError as exc:
        print(exc.public_message(), file=sys.stderr)
        return 2
    print(format_file_tally(tally))
    if args.dry_run:
        print("Dry run only. No numbers were sent.")
        return 0
    base_url = os.environ.get("WHATSAPP_INGEST_URL", "").strip()
    token = os.environ.get("INGEST_API_TOKEN", "").strip()
    if not base_url:
        print("classify failed: error=invalid ingest url", file=sys.stderr)
        return 2
    try:
        counts = classify_phones(base_url, token, tally["unique"], dry_run=args.check)
    except ClassifyClientError as exc:
        print(exc.public_message(), file=sys.stderr)
        return 2
    print(format_server_counts(counts))
    if args.check:
        print("Check only. Nothing was written.")
    else:
        print("Matching contacts now have an area code stored. Full numbers were not saved.")
    if counts["not_found"]:
        print("not_found numbers are not in the counter and were not created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
