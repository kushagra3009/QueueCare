#!/usr/bin/env python3
"""QueueCare entrypoint (Python 3.10+ standard library only)."""

from __future__ import annotations

from pathlib import Path

from queuecare.app import QueueCareApplication
from queuecare.config import AppConfig


def create_app(root_dir: Path | None = None) -> QueueCareApplication:
    root = (root_dir or Path(__file__).resolve().parent).resolve()
    config = AppConfig.from_env(root)
    return QueueCareApplication(config)


def main() -> None:
    app = create_app()
    config = app.config
    server = app.create_server()
    wa_state = "configured" if app.whatsapp.is_configured else "not configured (local mode)"
    invite_state = "required" if config.setup_key else "open (local default)"
    print(f"QueueCare running at http://{config.host}:{config.port}")
    print(f"Registry DB: {config.registry_path}")
    print(f"Clinics dir: {config.clinics_dir}")
    print(f"WhatsApp Cloud API: {wa_state}")
    print(f"Clinic registration invite key: {invite_state}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down QueueCare.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
