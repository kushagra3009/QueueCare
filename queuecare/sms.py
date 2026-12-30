"""Optional SMS notification adapter with graceful unconfigured/error handling."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import SmsConfig


@dataclass(frozen=True)
class SmsResult:
    status: str  # 'sent' | 'failed' | 'skipped_unconfigured'
    recipient: str
    message_id: str = ""
    http_status: int | None = None
    error_detail: str = ""


SmsTransportFn = Callable[[Request, int], tuple[int, str]]


def _default_sms_transport(req: Request, timeout_seconds: int) -> tuple[int, str]:
    with urlopen(req, timeout=timeout_seconds) as resp:
        return int(resp.status), resp.read().decode("utf-8", errors="replace")


class SmsClient:
    """Sends transactional SMS via configurable webhook (e.g. Fast2SMS/MSG91 relay)."""

    def __init__(
        self, config: SmsConfig, transport: SmsTransportFn | None = None
    ) -> None:
        self._config = config
        self._transport = transport or _default_sms_transport

    @property
    def is_configured(self) -> bool:
        return self._config.is_configured

    def status_summary(self) -> dict[str, object]:
        return {
            "configured": self._config.is_configured,
            "provider": self._config.provider or "unconfigured",
            "senderId": self._config.sender_id or "",
        }

    def send_booking_event(
        self,
        *,
        event_type: str,
        recipient_phone: str,
        clinic_name: str,
        patient_name: str,
        token_number: int,
        visit_day: str,
    ) -> SmsResult:
        if not self._config.is_configured:
            return SmsResult(
                status="skipped_unconfigured",
                recipient=recipient_phone,
                error_detail=(
                    "SMS gateway is not configured (set SMS_WEBHOOK_URL and SMS_API_KEY)."
                ),
            )

        digits_10 = re.sub(r"\D", "", recipient_phone)[-10:]
        if event_type == "confirm":
            text = (
                f"{clinic_name}: Booking confirmed for {patient_name}. "
                f"Token #{token_number} on {visit_day}."
            )
        elif event_type == "call":
            text = (
                f"{clinic_name}: Token #{token_number} ({patient_name}) is called now. "
                "Please proceed to the doctor."
            )
        elif event_type == "cancel":
            text = (
                f"{clinic_name}: Token #{token_number} ({patient_name}) on {visit_day} was cancelled."
            )
        else:
            return SmsResult(
                status="failed",
                recipient=recipient_phone,
                error_detail=f"Unsupported SMS event type: {event_type}",
            )

        payload = {
            "provider": self._config.provider or "webhook",
            "sender_id": self._config.sender_id,
            "to": "+91" + digits_10,
            "message": text[:320],
            "event": event_type,
        }
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        req = Request(
            self._config.webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            status_code, body = self._transport(req, self._config.timeout_seconds)
            if 200 <= status_code < 300:
                msg_id = ""
                try:
                    parsed = json.loads(body or "{}")
                    if isinstance(parsed.get("id"), str):
                        msg_id = parsed["id"][:120]
                    elif isinstance(parsed.get("request_id"), str):
                        msg_id = parsed["request_id"][:120]
                except Exception:
                    pass
                return SmsResult(
                    status="sent",
                    recipient=recipient_phone,
                    message_id=msg_id,
                    http_status=status_code,
                )
            return SmsResult(
                status="failed",
                recipient=recipient_phone,
                http_status=status_code,
                error_detail=(body or f"HTTP {status_code}")[:250],
            )
        except HTTPError as exc:
            return SmsResult(
                status="failed",
                recipient=recipient_phone,
                http_status=int(exc.code),
                error_detail=f"HTTP {exc.code}: {exc.reason}"[:250],
            )
        except (URLError, TimeoutError, OSError) as exc:
            return SmsResult(
                status="failed",
                recipient=recipient_phone,
                error_detail=f"Network error: {str(exc)[:220]}",
            )
