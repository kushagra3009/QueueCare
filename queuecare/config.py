"""Configuration loading from environment variables."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class WhatsAppConfig:
    token: str
    phone_number_id: str
    graph_version: str = "v23.0"
    template_language: str = "en_US"
    template_confirmed: str = "queuecare_confirmed"
    template_called: str = "queuecare_called"
    template_cancelled: str = "queuecare_cancelled"
    timeout_seconds: int = 10

    @property
    def is_configured(self) -> bool:
        return bool(self.token and self.phone_number_id)


@dataclass(frozen=True)
class SmsConfig:
    webhook_url: str = ""
    api_key: str = ""
    sender_id: str = "QUECAR"
    provider: str = "webhook"
    timeout_seconds: int = 10

    @property
    def is_configured(self) -> bool:
        return bool(self.webhook_url and self.api_key)


@dataclass(frozen=True)
class AppConfig:
    root_dir: Path
    data_dir: Path
    registry_path: Path
    clinics_dir: Path
    legacy_db_path: Path | None
    host: str
    port: int
    session_ttl_seconds: int
    rate_limit_window_seconds: int
    login_max_attempts: int
    clinic_login_max_attempts: int
    clinic_create_max_attempts: int
    booking_max_attempts: int
    default_timezone: str
    whatsapp: WhatsAppConfig
    sms: SmsConfig = SmsConfig()
    database_url: str = ""
    setup_key: str = ""
    trust_proxy: bool = False
    secure_cookies: bool = False
    sse_enabled: bool = True

    @classmethod
    def from_env(cls, root_dir: Path) -> "AppConfig":
        data_dir = Path(os.environ.get("QUEUECARE_DATA_DIR", str(root_dir / "data"))).resolve()
        registry_path = Path(
            os.environ.get("QUEUECARE_REGISTRY_DB", str(data_dir / "registry.sqlite3"))
        ).resolve()
        clinics_dir = Path(
            os.environ.get("QUEUECARE_CLINICS_DIR", str(data_dir / "clinics"))
        ).resolve()
        legacy_raw = os.environ.get("QUEUECARE_LEGACY_DB", str(root_dir / "queuecare.sqlite3"))
        legacy_db_path = Path(legacy_raw).resolve() if legacy_raw else None

        wa = WhatsAppConfig(
            token=os.environ.get("WHATSAPP_TOKEN", "").strip(),
            phone_number_id=os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
            graph_version=os.environ.get("WHATSAPP_GRAPH_VERSION", "v23.0").strip() or "v23.0",
            template_language=os.environ.get("WHATSAPP_TEMPLATE_LANGUAGE", "en_US").strip() or "en_US",
            template_confirmed=os.environ.get("WA_TEMPLATE_CONFIRMED", "queuecare_confirmed").strip()
            or "queuecare_confirmed",
            template_called=os.environ.get("WA_TEMPLATE_CALLED", "queuecare_called").strip()
            or "queuecare_called",
            template_cancelled=os.environ.get("WA_TEMPLATE_CANCELLED", "queuecare_cancelled").strip()
            or "queuecare_cancelled",
            timeout_seconds=max(2, min(30, int(os.environ.get("WHATSAPP_TIMEOUT_SECONDS", "10")))),
        )

        sms = SmsConfig(
            webhook_url=os.environ.get("SMS_WEBHOOK_URL", "").strip(),
            api_key=os.environ.get("SMS_API_KEY", "").strip(),
            sender_id=os.environ.get("SMS_SENDER_ID", "QUECAR").strip() or "QUECAR",
            provider=os.environ.get("SMS_PROVIDER", "webhook").strip() or "webhook",
            timeout_seconds=max(2, min(30, int(os.environ.get("SMS_TIMEOUT_SECONDS", "10")))),
        )

        is_vercel = bool(os.environ.get("VERCEL", "").strip())
        default_host = "0.0.0.0" if os.environ.get("RENDER") else "127.0.0.1"
        return cls(
            root_dir=root_dir.resolve(),
            data_dir=data_dir,
            registry_path=registry_path,
            clinics_dir=clinics_dir,
            legacy_db_path=legacy_db_path,
            host=os.environ.get("QUEUECARE_HOST", default_host).strip() or default_host,
            port=int(os.environ.get("PORT", "8000")),
            session_ttl_seconds=max(300, int(os.environ.get("QUEUECARE_SESSION_TTL", "28800"))),
            rate_limit_window_seconds=max(
                30, int(os.environ.get("QUEUECARE_RATE_WINDOW", "300"))
            ),
            login_max_attempts=max(3, int(os.environ.get("QUEUECARE_LOGIN_MAX_ATTEMPTS", "5"))),
            clinic_login_max_attempts=max(
                10, int(os.environ.get("QUEUECARE_CLINIC_LOGIN_MAX_ATTEMPTS", "20"))
            ),
            clinic_create_max_attempts=max(
                2, int(os.environ.get("QUEUECARE_CREATE_MAX_ATTEMPTS", "5"))
            ),
            booking_max_attempts=max(3, int(os.environ.get("QUEUECARE_BOOK_MAX_ATTEMPTS", "15"))),
            default_timezone=os.environ.get("QUEUECARE_TIMEZONE", "Asia/Kolkata").strip()
            or "Asia/Kolkata",
            whatsapp=wa,
            sms=sms,
            database_url=os.environ.get("DATABASE_URL", "").strip(),
            setup_key=os.environ.get("QUEUECARE_SETUP_KEY", "").strip(),
            trust_proxy=_env_bool("QUEUECARE_TRUST_PROXY", is_vercel),
            secure_cookies=_env_bool("QUEUECARE_SECURE_COOKIES", is_vercel),
            sse_enabled=_env_bool("QUEUECARE_SSE_ENABLED", not is_vercel),
        )
