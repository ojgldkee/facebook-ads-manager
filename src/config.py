"""Load defaults.yaml and .env. Never print secrets."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS_PATH = ROOT / "config" / "defaults.yaml"


class ConfigError(RuntimeError):
    pass


def load_config(env_file: Path | None = None) -> dict[str, Any]:
    load_dotenv(env_file or ROOT / ".env", override=False)
    if not DEFAULTS_PATH.exists():
        raise ConfigError(f"Missing {DEFAULTS_PATH}")
    with DEFAULTS_PATH.open("r", encoding="utf-8") as handle:
        cfg = yaml.safe_load(handle) or {}
    account = cfg.setdefault("account", {})
    account["ad_account_id"] = os.getenv("META_AD_ACCOUNT_ID") or account.get("ad_account_id")
    account["pixel_id"] = os.getenv("META_PIXEL_ID") or account.get("pixel_id")
    account["page_id"] = os.getenv("META_PAGE_ID") or account.get("page_id") or ""
    account["ig_user_id"] = os.getenv("META_IG_USER_ID") or account.get("ig_user_id") or ""
    account["shopify_store"] = os.getenv("SHOPIFY_STORE") or account.get("shopify_store")
    cfg["secrets"] = {
        "meta_access_token": os.getenv("META_ACCESS_TOKEN", ""),
        "meta_app_id": os.getenv("META_APP_ID", ""),
        "meta_app_secret": os.getenv("META_APP_SECRET", ""),
        "shopify_admin_token": os.getenv("SHOPIFY_ADMIN_TOKEN", ""),
        "alert_webhook_url": os.getenv("ALERT_WEBHOOK_URL", ""),
    }
    return cfg


def require_secret(cfg: dict[str, Any], key: str) -> str:
    value = (cfg.get("secrets") or {}).get(key, "")
    if not value:
        raise ConfigError(
            f"{key} is empty. Copy .env.example to .env and fill it in. "
            "The file is gitignored."
        )
    return value


def dollars_to_cents(amount: float | Decimal | str) -> int:
    cents = (Decimal(str(amount)) * Decimal("100")).quantize(Decimal("1"))
    return int(cents)


def redact(payload: Any) -> Any:
    """Strip token-like values before they hit the log."""
    if isinstance(payload, dict):
        cleaned = {}
        for key, value in payload.items():
            if any(word in key.lower() for word in ("token", "secret", "password", "authorization")):
                cleaned[key] = "[redacted]"
            else:
                cleaned[key] = redact(value)
        return cleaned
    if isinstance(payload, list):
        return [redact(item) for item in payload]
    return payload
