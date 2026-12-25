"""Settings, read from the environment once at start-up."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_REQUIRED = ("DATABASE_URL", "SERVICE_TOKEN", "HOOK_TOKEN", "WEBHOOK_SECRET", "LINK_SECRET", "UI_PASSWORD")


@dataclass(frozen=True)
class Settings:
    database_url: str
    service_token: str = field(repr=False)  # n8n -> this service
    hook_token: str = field(repr=False)  # this service -> n8n
    webhook_secret: str = field(repr=False)  # the web form's server signs submissions with it
    link_secret: str = field(repr=False)  # signs approval links and browser sessions
    ui_password: str = field(repr=False)
    public_url: str = "http://localhost:8221"
    crm_url: str = "http://crm:8000"
    crm_token: str = field(default="", repr=False)
    chat_url: str = "http://chat:8000"
    chat_token: str = field(default="", repr=False)
    chat_channel: str = "sales-leads"
    ops_channel: str = "ops-alerts"
    calendar_url: str = "http://calendar:8000"
    calendar_token: str = field(default="", repr=False)
    smtp_host: str = "mail"
    smtp_port: int = 1025
    mail_from: str = "Quillmarsh IT <hello@quillmarsh.example>"
    n8n_url: str = "http://n8n:5678"
    enrich_mode: str = "demo"  # demo: bundled sites only; live: the public web, behind the address checks
    demo_sites_url: str = "http://sites:8000"
    signature_tolerance: int = 300
    stalled_after: int = 120  # seconds without progress before a lead is picked up again
    retention_days: int = 365  # leads untouched for longer are deleted here; 0 keeps them
    max_attempts: int = 4
    backoff_base: float = 2.0
    backoff_max: float = 60.0
    icp_path: str = str(ROOT / "config" / "icp.yml")
    team_path: str = str(ROOT / "config" / "team.yml")

    @classmethod
    def from_env(cls) -> Settings:
        missing = [name for name in _REQUIRED if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"Missing settings: {', '.join(missing)}. Run: python3 scripts/setup.py")
        values = {}
        for name, spec in cls.__dataclass_fields__.items():
            raw = os.environ.get(name.upper())
            if raw in (None, ""):
                continue
            values[name] = {"int": int, "float": float}.get(spec.type, str)(raw)
        settings = cls(**values)
        if settings.enrich_mode not in ("demo", "live"):
            raise RuntimeError("ENRICH_MODE must be demo or live")
        return settings
