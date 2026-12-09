"""Area-code classification for the December 2026 campaign window.

The live funnel drops a contact only when all of these are true:

- the first message the counter has seen falls on 2026-12-01 through
  2026-12-31 in America/New_York,
- the number is a US +1 number whose area code is outside Metro Atlanta,
- the number does not match a Curve patient.

Atlanta numbers, international numbers, Curve patients, earlier months, and
any first message on or after 2027-01-01 stay in the funnel. This module never
returns or stores a full phone number.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("America/New_York")
# Inclusive clinic dates. Not an open-ended rule.
DECEMBER_FILTER_START = date(2026, 12, 1)
DECEMBER_FILTER_END = date(2026, 12, 31)
ATLANTA_AREA_CODES = frozenset({"404", "470", "678", "770", "943"})
MAX_CLASSIFY = 200
_MAX_PHONE_LEN = 40


class ClassifyRejected(Exception):
    """The classify request cannot be applied. The message must not echo input."""

    def __init__(self) -> None:
        super().__init__("invalid request")


@dataclass(frozen=True)
class ClassifyBatch:
    phones: tuple[str, ...]
    received: int
    invalid: int
    duplicate: int
    dry_run: bool


def normalized_digits(value: object) -> str:
    """Digits only, with the same US 10-digit rule as live capture."""
    digits = "".join(c for c in str(value) if c.isdigit())
    if len(digits) == 10:
        digits = "1" + digits
    if 11 <= len(digits) <= 15:
        return digits
    return ""


def us_area_code(value: object) -> str | None:
    """NANP area code for a +1 number, or None when the number is not a US number."""
    digits = normalized_digits(value)
    if len(digits) != 11 or not digits.startswith("1"):
        return None
    area = digits[1:4]
    if area[0] in "01":
        return None
    return area


def clean_area_code(value: object) -> str | None:
    """Accept only a 3-digit NANP area code. Anything else is not returned."""
    if isinstance(value, str) and len(value) == 3 and value.isdigit() and value[0] not in "01":
        return value
    return None


def region_fields(phone: str) -> dict:
    """Fields safe to store next to the contact hash. No full phone number."""
    digits = normalized_digits(phone)
    if not digits:
        return {"region_classified": False, "us_area_code": None}
    return {"region_classified": True, "us_area_code": us_area_code(digits)}


def region_kind(phone: str) -> str:
    area = us_area_code(phone)
    if area is None:
        return "international"
    if area in ATLANTA_AREA_CODES:
        return "atlanta"
    return "us_other"


def resolve_region(primary: dict | None, fallback: dict | None = None) -> tuple[bool, str | None]:
    """Prefer the first-contact record. Fall back to daily activity when needed."""
    for source in (primary or {}, fallback or {}):
        if source.get("region_classified") is True:
            return True, clean_area_code(source.get("us_area_code"))
    return False, None


def _as_local(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(ZONE)


def in_december_window(value: object) -> bool:
    local = _as_local(value)
    if local is None:
        return False
    return DECEMBER_FILTER_START <= local.date() <= DECEMBER_FILTER_END


def funnel_region_decision(contact: dict) -> str:
    """Return 'exclude', 'unclassified', or 'keep' for one funnel person.

    Curve matches are always kept. Outside December 2026 the area code is ignored.
    A December contact with no stored area code stays in the funnel as unclassified.
    """
    ids = contact.get("patient_ids")
    if isinstance(ids, list) and len(ids) > 0:
        return "keep"
    first = _as_local(contact.get("first_observed_at"))
    if first is None:
        first = _as_local(contact.get("first_received_at"))
    if first is None or not (DECEMBER_FILTER_START <= first.date() <= DECEMBER_FILTER_END):
        return "keep"
    if contact.get("region_classified") is True:
        area = clean_area_code(contact.get("us_area_code"))
        if area is not None and area not in ATLANTA_AREA_CODES:
            return "exclude"
        return "keep"
    return "unclassified"


def parse_classify_payload(payload: object) -> ClassifyBatch:
    """Normalize a classify request. Raises ClassifyRejected without echoing values."""
    if not isinstance(payload, dict) or "phones" not in payload or not set(payload) <= {"phones", "dry_run"}:
        raise ClassifyRejected()
    phones = payload["phones"]
    dry_run = payload.get("dry_run", False)
    if not isinstance(phones, list) or len(phones) > MAX_CLASSIFY or type(dry_run) is not bool:
        raise ClassifyRejected()
    unique: list[str] = []
    seen: set[str] = set()
    invalid = 0
    duplicate = 0
    for phone in phones:
        if not isinstance(phone, str) or not phone.strip() or len(phone) > _MAX_PHONE_LEN:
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
    return ClassifyBatch(tuple(unique), len(phones), invalid, duplicate, dry_run)
