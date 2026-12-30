"""WhatsApp Business Cloud API integration with graceful unconfigured fallback."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import WhatsAppConfig


@dataclass(frozen=True)
class WhatsAppResult:
    status: str  # 'sent' | 'failed' | 'skipped_unconfigured'
    template_name: str
    recipient: str
    message_id: str = ""
    http_status: int | None = None
    error_detail: str = ""


TransportFn = Callable[[Request, int], tuple[int, str]]


def _default_transport(req: Request, timeout_seconds: int) -> tuple[int, str]:
    with urlopen(req, timeout=timeout_seconds) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        return int(resp.status), body


class WhatsAppClient:
    """Sends template notifications via Meta WhatsApp Business Cloud API."""

    def __init__(
        self,
        config: WhatsAppConfig,
        transport: TransportFn | None = None,
    ) -> None:
        self._config = config
        self._transport = transport or _default_transport

    @property
    def is_configured(self) -> bool:
        return self._config.is_configured

    def status_summary(self) -> dict[str, object]:
        return {
            "configured": self._config.is_configured,
            "graphVersion": self._config.graph_version,
            "templateLanguage": self._config.template_language,
            "templates": {
                "confirmed": self._config.template_confirmed,
                "called": self._config.template_called,
                "cancelled": self._config.template_cancelled,
            },
        }

    def template_for_event(self, event_type: str) -> str | None:
        mapping = {
            "confirm": self._config.template_confirmed,
            "call": self._config.template_called,
            "cancel": self._config.template_cancelled,
        }
        return mapping.get(event_type)

    def send_booking_event(
        self,
        *,
        event_type: str,
        recipient_phone: str,
        patient_name: str,
        token_number: int,
        visit_day: str,
    ) -> WhatsAppResult:
        template = self.template_for_event(event_type)
        if not template:
            return WhatsAppResult(
                status="failed",
                template_name="",
                recipient=recipient_phone,
                error_detail=f"Unsupported WhatsApp event type: {event_type}",
            )

        if not self._config.is_configured:
            return WhatsAppResult(
                status="skipped_unconfigured",
                template_name=template,
                recipient=recipient_phone,
                error_detail=(
                    "WhatsApp Cloud API credentials are not configured "
                    "(set WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID)."
                ),
            )

        wa_to = re.sub(r"\D", "", recipient_phone)
        payload = {
            "messaging_product": "whatsapp",
            "to": wa_to,
            "type": "template",
            "template": {
                "name": template,
                "language": {"code": self._config.template_language},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": str(patient_name)[:120]},
                            {"type": "text", "text": str(token_number)},
                            {"type": "text", "text": str(visit_day)},
                        ],
                    }
                ],
            },
        }
        url = (
            f"https://graph.facebook.com/{self._config.graph_version}/"
            f"{self._config.phone_number_id}/messages"
        )
        req = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._config.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            status_code, body = self._transport(req, self._config.timeout_seconds)
            if 200 <= status_code < 300:
                msg_id = _extract_message_id(body)
                return WhatsAppResult(
                    status="sent",
                    template_name=template,
                    recipient=recipient_phone,
                    message_id=msg_id,
                    http_status=status_code,
                )
            return WhatsAppResult(
                status="failed",
                template_name=template,
                recipient=recipient_phone,
                http_status=status_code,
                error_detail=_extract_error_message(body) or f"Unexpected HTTP {status_code}",
            )
        except HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = ""
            detail = _extract_error_message(err_body) or f"HTTP {exc.code}: {exc.reason}"
            return WhatsAppResult(
                status="failed",
                template_name=template,
                recipient=recipient_phone,
                http_status=int(exc.code),
                error_detail=detail[:300],
            )
        except (URLError, TimeoutError, OSError) as exc:
            return WhatsAppResult(
                status="failed",
                template_name=template,
                recipient=recipient_phone,
                error_detail=f"Network error: {str(exc)[:250]}",
            )


def _extract_message_id(body: str) -> str:
    try:
        parsed = json.loads(body or "{}")
        messages = parsed.get("messages")
        if isinstance(messages, list) and messages:
            msg_id = messages[0].get("id")
            if isinstance(msg_id, str):
                return msg_id[:120]
    except Exception:
        pass
    return ""


def _extract_error_message(body: str) -> str:
    try:
        parsed = json.loads(body or "{}")
        err = parsed.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or ""
            code = err.get("code")
            if msg and code is not None:
                return f"Meta API ({code}): {msg}"[:300]
            if msg:
                return str(msg)[:300]
    except Exception:
        pass
    return (body or "")[:200].strip()
