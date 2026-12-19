"""Meta Marketing API wrapper. Retries rate limits, logs every write, refuses the other store's catalog."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import redact, require_secret

RATE_LIMIT_CODES = {4, 17, 32, 613, 80004}
CATALOG_KEYS = {"catalog_id", "product_catalog_id", "product_set_id", "associated_product_set_id"}


class SafetyError(RuntimeError):
    pass


class MetaError(RuntimeError):
    pass


def _export(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {key: _export(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_export(item) for item in obj]
    exporter = getattr(obj, "export_all_data", None)
    if callable(exporter):
        return exporter()
    getter = getattr(obj, "export_data", None)
    if callable(getter):
        return getter()
    return str(obj)


class MetaClient:
    def __init__(self, cfg: dict[str, Any], audit_path: Path | None = None):
        self.cfg = cfg
        self.account_id = cfg["account"]["ad_account_id"]
        if not str(self.account_id).startswith("act_"):
            raise SafetyError("META_AD_ACCOUNT_ID must look like act_123")
        token = require_secret(cfg, "meta_access_token")
        try:
            from facebook_business.api import FacebookAdsApi
        except ImportError as exc:
            raise MetaError("Install dependencies: pip install -r requirements.txt") from exc
        FacebookAdsApi.init(
            cfg["secrets"].get("meta_app_id") or None,
            cfg["secrets"].get("meta_app_secret") or None,
            token,
            api_version=cfg.get("graph_api_version") or "v27.0",
        )
        self.api = FacebookAdsApi.get_default_api()
        self.audit_path = audit_path

    def _audit(self, action: str, before: Any, after: Any, ok: bool, error: str | None = None) -> None:
        if not self.audit_path:
            return
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "at": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "ok": ok,
            "before": redact(before),
            "after": redact(after),
            "error": error,
        }
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")

    def _guard(self, payload: Any) -> None:
        forbidden = str((self.cfg.get("account") or {}).get("forbidden_catalog_id") or "")
        allowed = str((self.cfg.get("account") or {}).get("allowed_catalog_id") or "")

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in CATALOG_KEYS and value not in (None, "", allowed):
                        raise SafetyError(
                            f"Refusing catalog field {key}={value}. "
                            f"The only catalog this tool may use is {allowed}."
                        )
                    if forbidden and forbidden in str(value):
                        raise SafetyError(f"Refusing forbidden catalog {forbidden}")
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
            elif forbidden and forbidden in str(node):
                raise SafetyError(f"Refusing forbidden catalog {forbidden}")

        walk(payload)

    def _retry(self, action: str, before: Any, fn):
        from facebook_business.exceptions import FacebookRequestError

        delay = 2
        for attempt in range(5):
            try:
                result = fn()
                self._audit(action, before, _export(result), True)
                return result
            except FacebookRequestError as exc:
                code = exc.api_error_code()
                status = exc.http_status()
                limited = code in RATE_LIMIT_CODES or status == 429
                if limited and attempt < 4:
                    time.sleep(delay)
                    delay *= 2
                    continue
                self._audit(action, before, None, False, exc.api_error_message())
                raise MetaError(
                    f"{action} failed ({code}/{exc.api_error_subcode()}): {exc.api_error_message()}"
                ) from exc
        raise MetaError(f"{action} failed after retries")

    def _account(self):
        from facebook_business.adobjects.adaccount import AdAccount

        return AdAccount(self.account_id)

    def _call(self, method: str, path: tuple, params: dict | None = None):
        self._guard(params or {})
        return self._retry(
            f"{method} {'/'.join(path)}",
            params or {},
            lambda: self.api.call(method, path, params=params or {}),
        )

    def account_info(self) -> dict[str, Any]:
        result = self._retry(
            "read account",
            {},
            lambda: self._account().api_get(fields=["name", "timezone_name", "currency", "account_status"]),
        )
        return _export(result)

    def list_campaigns(self, limit: int = 50) -> list[dict]:
        """Read-only list of campaigns with status and effective status."""
        params = {
            "fields": "id,name,status,effective_status,objective,daily_budget,lifetime_budget",
            "limit": limit,
        }
        result = self._retry(
            "list campaigns",
            params,
            lambda: self.api.call("GET", (self.account_id, "campaigns"), params=params),
        )
        exported = _export(result)
        return exported.get("data") if isinstance(exported, dict) else []

    def list_ads(self, limit: int = 100) -> list[dict]:
        """Read-only list of ads with campaign and ad set names."""
        params = {
            "fields": "id,name,status,effective_status,campaign{id,name},adset{id,name}",
            "limit": limit,
        }
        result = self._retry(
            "list ads",
            params,
            lambda: self.api.call("GET", (self.account_id, "ads"), params=params),
        )
        exported = _export(result)
        return exported.get("data") if isinstance(exported, dict) else []

    def lookup_page_and_instagram(self) -> dict[str, Any]:
        """Find Shop Presela and @preselaofficial. Does not write."""
        pages = self._retry(
            "read pages",
            {},
            lambda: self.api.call(
                "GET",
                ("me", "accounts"),
                params={"fields": "id,name,instagram_business_account{id,username}", "limit": 100},
            ),
        )
        exported = _export(pages)
        data = exported.get("data") if isinstance(exported, dict) else exported
        wanted_page = (self.cfg.get("account") or {}).get("page_name", "Shop Presela").lower()
        wanted_ig = (self.cfg.get("account") or {}).get("instagram_handle", "preselaofficial").lower()
        found: dict[str, Any] = {"pages": data if isinstance(data, list) else []}
        for page in found["pages"]:
            if str(page.get("name", "")).lower() == wanted_page:
                found["page_id"] = page.get("id")
                ig = page.get("instagram_business_account") or {}
                if str(ig.get("username", "")).lower() == wanted_ig:
                    found["ig_user_id"] = ig.get("id")
        return found

    def find_by_name(self, edge: str, name: str) -> dict | None:
        params = {
            "fields": "id,name,status",
            "filtering": [{"field": "name", "operator": "EQUAL", "value": name}],
            "limit": 10,
        }
        result = self._retry(
            f"find {edge} {name}",
            params,
            lambda: self.api.call("GET", (self.account_id, edge), params=params),
        )
        exported = _export(result)
        rows = exported.get("data") if isinstance(exported, dict) else []
        for row in rows or []:
            if row.get("name") == name and row.get("status") not in {"DELETED", "ARCHIVED"}:
                return row
        return None

    def create_campaign(self, params: dict) -> dict:
        self._require_paused(params)
        self._guard(params)
        if params.get("daily_budget") or params.get("lifetime_budget"):
            raise SafetyError("Campaign budget is not used. Budgets belong on the ad set (ABO).")
        created = self._retry(
            "create campaign",
            params,
            lambda: self._account().create_campaign(fields=[], params=params),
        )
        return _export(created)

    def create_adset(self, params: dict) -> dict:
        self._require_paused(params)
        self._guard(params)
        created = self._retry(
            "create ad set",
            params,
            lambda: self._account().create_ad_set(fields=[], params=params),
        )
        return _export(created)

    def create_creative(self, params: dict) -> dict:
        self._guard(params)
        created = self._retry(
            "create creative",
            _public_creative(params),
            lambda: self._account().create_ad_creative(fields=[], params=params),
        )
        return _export(created)

    def create_ad(self, params: dict) -> dict:
        self._require_paused(params)
        self._guard(params)
        created = self._retry(
            "create ad",
            params,
            lambda: self._account().create_ad(fields=[], params=params),
        )
        return _export(created)

    def read_creative(self, creative_id: str) -> dict:
        from facebook_business.adobjects.adcreative import AdCreative

        result = self._retry(
            "read creative",
            {"id": creative_id},
            lambda: AdCreative(creative_id).api_get(
                fields=["id", "name", "degrees_of_freedom_spec", "asset_feed_spec", "object_story_spec"]
            ),
        )
        return _export(result)

    def upload_image(self, path: Path) -> str:
        created = self._retry(
            "upload image",
            {"filename": str(path)},
            lambda: self._account().create_ad_image(fields=[], params={"filename": str(path)}),
        )
        exported = _export(created)
        images = exported.get("images") if isinstance(exported, dict) else None
        if not images:
            raise MetaError(f"Image upload returned no hash: {exported}")
        first = next(iter(images.values()))
        return first["hash"]

    def upload_video(self, path: Path) -> str:
        with path.open("rb") as handle:
            def _upload():
                handle.seek(0)
                return self._account().create_ad_video(
                    fields=[],
                    params={"name": path.name, "source": handle},
                )

            created = self._retry("upload video", {"filename": path.name}, _upload)
        video_id = _export(created).get("id")
        if not video_id:
            raise MetaError("Video upload returned no id")
        self._wait_until_video_ready(video_id)
        return video_id

    def _wait_until_video_ready(self, video_id: str) -> None:
        from facebook_business.adobjects.advideo import AdVideo

        for _ in range(120):
            info = _export(
                self._retry(
                    "poll video",
                    {"id": video_id},
                    lambda: AdVideo(video_id).api_get(fields=["status"]),
                )
            )
            status = ((info or {}).get("status") or {}).get("video_status")
            if status == "ready":
                return
            if status == "error":
                raise MetaError(f"Video {video_id} failed processing: {info}")
            time.sleep(5)
        raise MetaError(f"Video {video_id} was not ready after 10 minutes")

    def set_status(self, object_type: str, object_id: str, status: str, current: str | None = None) -> dict:
        if status not in {"ACTIVE", "PAUSED"}:
            raise SafetyError(f"Refusing status {status}. Pause or active only; never delete.")
        classes = {
            "campaign": "facebook_business.adobjects.campaign.Campaign",
            "adset": "facebook_business.adobjects.adset.AdSet",
            "ad": "facebook_business.adobjects.ad.Ad",
        }
        if object_type not in classes:
            raise SafetyError(f"Unknown object {object_type}")
        module_name, class_name = classes[object_type].rsplit(".", 1)
        import importlib

        klass = getattr(importlib.import_module(module_name), class_name)
        before = {"id": object_id, "status": current}
        updated = self._retry(
            f"set {object_type} {status}",
            before,
            lambda: klass(object_id).api_update(params={"status": status}),
        )
        return _export(updated)

    def insights(self, level: str, since: str, until: str) -> list[dict]:
        fields = [
            "campaign_id",
            "campaign_name",
            "adset_id",
            "adset_name",
            "ad_id",
            "ad_name",
            "spend",
            "impressions",
            "cpm",
            "inline_link_click_ctr",
            "actions",
            "action_values",
            "cost_per_action_type",
        ]
        params = {"level": level, "time_range": {"since": since, "until": until}, "limit": 500}
        def pull():
            cursor = self._account().get_insights(fields=fields, params=params)
            return [_export(item) for item in cursor]

        return self._retry(f"insights {level}", params, pull)

    @staticmethod
    def _require_paused(params: dict) -> None:
        if params.get("status") != "PAUSED":
            raise SafetyError("Refusing to create anything that is not PAUSED")


def _public_creative(params: dict) -> dict:
    """Audit copy without huge nested surprises. Still complete enough to debug."""
    return json.loads(json.dumps(params, default=str))
