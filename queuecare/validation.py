"""Input validation and normalization helpers with structured error codes."""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RESERVED_SLUGS = frozenset(
    {
        "api",
        "assets",
        "static",
        "new",
        "new-clinic",
        "create",
        "health",
        "patient",
        "reception",
        "admin",
        "staff",
        "c",
    }
)

WEAK_PINS = frozenset({"1234", "4321", "0123", "3210", "1212", "2580"})
VALID_SHIFTS = frozenset({"all", "morning", "evening"})
VALID_FEE_STATUSES = frozenset({"", "paid", "pending", "waived"})


def validate_fee_status(raw: object) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValidationError("Fee status must be text.", "ERR_INVALID_TEXT")
    val = raw.strip().lower()
    if val not in VALID_FEE_STATUSES:
        raise ValidationError("Fee status must be paid, pending, waived, or empty.", "ERR_INVALID_TEXT")
    return val


def validate_booking_day(raw: object, *, today_str: str, max_ahead_days: int = 3) -> str:
    """Validate YYYY-MM-DD visit date between today and today + max_ahead_days."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return today_str
    if not isinstance(raw, str):
        raise ValidationError("Visit date must be YYYY-MM-DD.", "ERR_INVALID_DATE")
    s = raw.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValidationError("Visit date must be YYYY-MM-DD.", "ERR_INVALID_DATE")
    from datetime import date

    try:
        target = date.fromisoformat(s)
        base = date.fromisoformat(today_str)
    except ValueError as exc:
        raise ValidationError("Invalid calendar date.", "ERR_INVALID_DATE") from exc
    delta = (target - base).days
    if delta < 0 or delta > max_ahead_days:
        raise ValidationError(
            f"Bookings are open from today up to {max_ahead_days} days ahead.",
            "ERR_DATE_OUT_OF_RANGE",
        )
    return s


class ValidationError(ValueError):
    """Raised when user-supplied input fails validation."""

    def __init__(self, message: str, error_code: str = "ERR_VALIDATION") -> None:
        super().__init__(message)
        self.error_code = error_code


def clean_text(value: object, field_name: str, *, min_len: int, max_len: int) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be text.", "ERR_INVALID_TEXT")
    collapsed = " ".join(value.split())
    if len(collapsed) < min_len or len(collapsed) > max_len:
        raise ValidationError(
            f"{field_name} must be between {min_len} and {max_len} characters.",
            "ERR_INVALID_TEXT",
        )
    return collapsed


def validate_slug(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValidationError("Clinic URL slug is required.", "ERR_INVALID_SLUG")
    slug = raw.strip().lower()
    if slug in RESERVED_SLUGS:
        raise ValidationError("That clinic URL slug is reserved. Choose another.", "ERR_INVALID_SLUG")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?", slug):
        raise ValidationError(
            "Clinic URL slug must be 2–40 characters using lowercase letters, numbers, or hyphens.",
            "ERR_INVALID_SLUG",
        )
    return slug


def validate_clinic_code(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValidationError("Clinic code must be 4–8 digits.", "ERR_INVALID_CODE")
    code = re.sub(r"[\s-]+", "", raw.strip())
    if not re.fullmatch(r"\d{4,8}", code):
        raise ValidationError("Clinic code must be 4–8 digits.", "ERR_INVALID_CODE")
    return code


def validate_clinic_lookup(raw: object) -> tuple[str, str]:
    """Return ('code', digits) for numeric clinic codes or ('slug', slug) for URL slugs."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationError("Enter a clinic code or clinic link name.", "ERR_LOOKUP_EMPTY")
    cleaned = raw.strip()
    compact = re.sub(r"[\s-]+", "", cleaned)
    if re.fullmatch(r"\d{4,8}", compact):
        return "code", compact
    return "slug", validate_slug(cleaned)


def validate_username(raw: object, default: str = "reception") -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if not isinstance(raw, str):
        raise ValidationError("Staff username must be text.", "ERR_INVALID_USERNAME")
    username = raw.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{1,31}", username):
        raise ValidationError(
            "Staff username must be 2–32 characters (letters, numbers, ., _, -).",
            "ERR_INVALID_USERNAME",
        )
    return username


def validate_pin(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValidationError("Staff PIN must be provided as 4 digits.", "ERR_INVALID_PIN")
    pin = raw.strip()
    if not re.fullmatch(r"\d{4}", pin):
        raise ValidationError("Staff PIN must be exactly 4 digits.", "ERR_INVALID_PIN")
    if len(set(pin)) == 1 or pin in WEAK_PINS:
        raise ValidationError(
            "Choose a stronger 4-digit PIN (avoid 1234, 0000, etc.).",
            "ERR_WEAK_PIN",
        )
    return pin


def normalize_indian_mobile(raw: object) -> str:
    """Enforce fixed +91 Indian mobile: exactly 10 digits starting with 6–9."""
    if not isinstance(raw, str):
        raise ValidationError(
            "Enter a valid Indian mobile number: +91 followed by 10 digits starting with 6–9.",
            "ERR_INVALID_PHONE",
        )
    compact = re.sub(r"[\s-]+", "", raw.strip())
    if compact.startswith("+91"):
        compact = compact[3:]
    if not re.fullmatch(r"[6-9]\d{9}", compact):
        raise ValidationError(
            "Enter a valid Indian mobile number: 10 digits starting with 6, 7, 8, or 9.",
            "ERR_INVALID_PHONE",
        )
    return "+91" + compact


def validate_optional_clinic_whatsapp(raw: object) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValidationError("Clinic WhatsApp number must be text.", "ERR_INVALID_PHONE")
    stripped = raw.strip()
    if not stripped:
        return ""
    return normalize_indian_mobile(stripped)


def validate_patient_key(raw: object) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{30,80}", raw.strip()):
        raise ValidationError("Invalid booking tracking key.", "ERR_INVALID_KEY")
    return raw.strip()


def validate_shift(raw: object) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "all"
    if not isinstance(raw, str):
        raise ValidationError("Invalid clinic shift.", "ERR_INVALID_SHIFT")
    shift = raw.strip().lower()
    if shift not in VALID_SHIFTS:
        raise ValidationError("Shift must be morning, evening, or all.", "ERR_INVALID_SHIFT")
    return shift


def validate_timezone(raw: object, default: str = "Asia/Kolkata") -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if not isinstance(raw, str):
        raise ValidationError("Timezone must be a valid IANA timezone name.", "ERR_INVALID_TIMEZONE")
    tz = raw.strip()
    if tz == "local":
        return "Asia/Kolkata"
    try:
        ZoneInfo(tz)
    except ZoneInfoNotFoundError as exc:
        raise ValidationError(f"Unsupported timezone: {tz}", "ERR_INVALID_TIMEZONE") from exc
    return tz


def validate_int_range(raw: object, field_name: str, *, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool):
        raise ValidationError(f"{field_name} must be an integer.", "ERR_INVALID_INT")
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field_name} must be a whole number.", "ERR_INVALID_INT") from exc
    if value < minimum or value > maximum:
        raise ValidationError(
            f"{field_name} must be between {minimum} and {maximum}.",
            "ERR_INVALID_INT",
        )
    return value


def validate_reason(raw: object) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "General consultation"
    return clean_text(raw, "Reason for visit", min_len=2, max_len=80)
