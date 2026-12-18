"""Create campaigns, ad sets, and ads. Always PAUSED unless the owner types YES."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from src.config import ROOT, dollars_to_cents
from src.enhancements import (
    degrees_of_freedom_spec,
    empty_audios,
    enhancement_check_ok,
    feature_names,
    is_feature_rejection,
    rejected_feature_name,
)
from src.meta_client import MetaError, SafetyError
from src.naming import ad_name, adset_name, campaign_name
from src.rules import RowResult, batch_ok, check_batch, format_table
from src.sheet_loader import LaunchRow

Confirm = Callable[[str], str]


class LaunchBlocked(RuntimeError):
    pass


def _paused_copy(params: dict) -> dict:
    built = dict(params)
    built["status"] = "PAUSED"
    return built


def campaign_params(cfg: dict, name: str) -> dict:
    campaign = cfg["campaign"]
    return _paused_copy(
        {
            "name": name,
            "objective": campaign["objective"],
            "buying_type": campaign.get("buying_type", "AUCTION"),
            "special_ad_categories": campaign.get("special_ad_categories") or [],
            "status": "PAUSED",
        }
    )


def adset_params(cfg: dict, name: str, campaign_id: str, daily_dollars: float) -> dict:
    campaign = cfg["campaign"]
    targeting_cfg = cfg["targeting"]
    account = cfg["account"]
    targeting: dict[str, Any] = {
        "geo_locations": {"countries": targeting_cfg.get("countries") or ["US"]},
        "age_min": targeting_cfg.get("age_min", 18),
    }
    if targeting_cfg.get("age_max"):
        targeting["age_max"] = targeting_cfg["age_max"]
    if targeting_cfg.get("advantage_audience", True):
        targeting["targeting_automation"] = {"advantage_audience": 1}
    attribution = campaign.get("attribution") or {}
    return _paused_copy(
        {
            "name": name,
            "campaign_id": campaign_id,
            "daily_budget": dollars_to_cents(daily_dollars),
            "billing_event": campaign["billing_event"],
            "optimization_goal": campaign["optimization_goal"],
            "bid_strategy": campaign["bid_strategy"],
            "destination_type": campaign.get("destination_type", "WEBSITE"),
            "status": "PAUSED",
            "promoted_object": {
                "pixel_id": account["pixel_id"],
                "custom_event_type": campaign["custom_event_type"],
            },
            "targeting": targeting,
            "attribution_spec": [
                {"event_type": "CLICK_THROUGH", "window_days": attribution.get("click_days", 7)},
                {"event_type": "VIEW_THROUGH", "window_days": attribution.get("view_days", 1)},
            ],
        }
    )


def _texts(row: LaunchRow) -> tuple[list[str], list[str]]:
    bodies = [row.primary_text_1] + ([row.primary_text_2] if row.primary_text_2 else [])
    titles = [row.headline_1] + ([row.headline_2] if row.headline_2 else [])
    return bodies, titles


def creative_params(
    cfg: dict,
    row: LaunchRow,
    media: dict[str, str],
    names: list[str] | None = None,
) -> dict:
    account = cfg["account"]
    if not account.get("page_id"):
        raise LaunchBlocked("META_PAGE_ID is empty. Run: python cli.py whoami")
    bodies, titles = _texts(row)
    link = row.link
    cta = {"type": row.cta, "value": {"link": link}}
    story: dict[str, Any] = {"page_id": account["page_id"]}
    if account.get("ig_user_id"):
        story["instagram_user_id"] = account["ig_user_id"]

    multiple = len(bodies) > 1 or len(titles) > 1
    feed: dict[str, Any] = empty_audios()
    if row.format == "video":
        video_data: dict[str, Any] = {
            "video_id": media["video_id"],
            "title": titles[0],
            "message": bodies[0],
            "link_description": row.description,
            "call_to_action": cta,
        }
        if media.get("image_hash"):
            video_data["image_hash"] = media["image_hash"]
        story["video_data"] = video_data
        if multiple:
            feed.update(
                {
                    "videos": [{"video_id": media["video_id"]}],
                    "bodies": [{"text": text} for text in bodies],
                    "titles": [{"text": text} for text in titles],
                    "descriptions": [{"text": row.description}],
                    "link_urls": [{"website_url": link}],
                    "call_to_action_types": [row.cta],
                    "ad_formats": ["SINGLE_VIDEO"],
                }
            )
    else:
        link_data = {
            "link": link,
            "message": bodies[0],
            "name": titles[0],
            "description": row.description,
            "image_hash": media["image_hash"],
            "call_to_action": cta,
        }
        story["link_data"] = link_data
        if multiple:
            feed.update(
                {
                    "images": [{"hash": media["image_hash"]}],
                    "bodies": [{"text": text} for text in bodies],
                    "titles": [{"text": text} for text in titles],
                    "descriptions": [{"text": row.description}],
                    "link_urls": [{"website_url": link}],
                    "call_to_action_types": [row.cta],
                    "ad_formats": ["SINGLE_IMAGE"],
                }
            )

    params: dict[str, Any] = {
        "name": ad_name(row.product, row.ad_code, row.angle, row.hook),
        "object_story_spec": story,
        "asset_feed_spec": feed,
        "degrees_of_freedom_spec": degrees_of_freedom_spec(cfg, names),
    }
    if cfg.get("url_tags"):
        params["url_tags"] = cfg["url_tags"]
    # "Optimize text per person" is text_optimizations, which is OPT_OUT above.
    # Multiple texts are the options you wrote, not generated copy.
    if row.ai_media == "yes":
        params["_ai_media_requested"] = True
    return params


def _create_creative_with_retry(client, cfg: dict, row: LaunchRow, media: dict[str, str]) -> dict:
    names = feature_names(cfg)
    try:
        params = creative_params(cfg, row, media, names)
        params.pop("_ai_media_requested", None)
        return client.create_creative(params)
    except MetaError as exc:
        rejected = rejected_feature_name(str(exc), names)
        if not rejected or not is_feature_rejection(str(exc)):
            raise
        kept = [name for name in names if name != rejected]
        print(f"Meta rejected enhancement '{rejected}'. Removed it and retrying once.")
        params = creative_params(cfg, row, media, kept)
        params.pop("_ai_media_requested", None)
        return client.create_creative(params)


def _resolve_media(client, row: LaunchRow, cache: dict[str, dict[str, str]], root: Path) -> dict[str, str]:
    path = Path(row.media_file)
    if not path.is_absolute():
        path = root / path
    key = str(path.resolve())
    if key in cache:
        stored = dict(cache[key])
    elif row.format == "video":
        stored = {"video_id": client.upload_video(path)}
        cache[key] = stored
    else:
        stored = {"image_hash": client.upload_image(path)}
        cache[key] = stored
    if row.thumbnail_file and "image_hash" not in stored:
        thumb = Path(row.thumbnail_file)
        if not thumb.is_absolute():
            thumb = root / thumb
        stored = dict(stored)
        stored["image_hash"] = client.upload_image(thumb)
    return stored


def _ads_manager_link(account_id: str, ad_id: str) -> str:
    act = account_id.removeprefix("act_")
    return (
        "https://adsmanager.facebook.com/adsmanager/manage/ads"
        f"?act={act}&selected_ad_ids={ad_id}"
    )


def launch(
    rows: list[LaunchRow],
    results: list[RowResult],
    cfg: dict,
    client,
    root: Path | None = None,
    reuse_existing: bool | None = None,
    confirm: Confirm | None = None,
    activate: bool = False,
) -> dict:
    if not batch_ok(results):
        raise LaunchBlocked("Batch has failing rows. Nothing was created.\n" + format_table(results))
    root = root or ROOT
    confirm = confirm or input
    groups: dict[tuple[str, str], list[LaunchRow]] = {}
    for row in rows:
        groups.setdefault((row.product, row.test), []).append(row)

    summary: dict[str, Any] = {"campaigns": [], "failures": []}
    media_cache: dict[str, dict[str, str]] = {}
    zone = ZoneInfo(cfg["account"].get("timezone") or "America/Los_Angeles")

    for (product, test), group in groups.items():
        camp_name = campaign_name(product, test)
        set_name = adset_name(product, test)
        existing = client.find_by_name("campaigns", camp_name)
        if existing:
            if reuse_existing is None:
                answer = confirm(
                    f"Campaign already exists: {camp_name} ({existing.get('id')}). "
                    "Type REUSE to add ads to it, or anything else to stop: "
                )
                if answer.strip() != "REUSE":
                    raise LaunchBlocked(f"Stopped. Existing campaign was not changed: {camp_name}")
            elif not reuse_existing:
                raise LaunchBlocked(f"Campaign already exists and --fail-if-exists is set: {camp_name}")
            campaign_id = existing["id"]
            campaign_status = existing.get("status")
        else:
            created = client.create_campaign(campaign_params(cfg, camp_name))
            campaign_id = created["id"]
            campaign_status = "PAUSED"

        existing_set = client.find_by_name("adsets", set_name)
        if existing_set:
            adset_id = existing_set["id"]
        else:
            created_set = client.create_adset(
                adset_params(cfg, set_name, campaign_id, group[0].daily_budget)
            )
            adset_id = created_set["id"]

        campaign_record: dict[str, Any] = {
            "name": camp_name,
            "id": campaign_id,
            "status": campaign_status,
            "adset": {"name": set_name, "id": adset_id, "daily_budget": group[0].daily_budget},
            "ads": [],
        }
        for row in group:
            name = ad_name(row.product, row.ad_code, row.angle, row.hook)
            existing_ad = client.find_by_name("ads", name)
            if existing_ad:
                campaign_record["ads"].append(
                    {
                        "name": name,
                        "id": existing_ad.get("id"),
                        "status": existing_ad.get("status"),
                        "note": "already existed; not edited",
                        "link": _ads_manager_link(cfg["account"]["ad_account_id"], existing_ad.get("id", "")),
                    }
                )
                continue
            try:
                media = _resolve_media(client, row, media_cache, root)
                creative = _create_creative_with_retry(client, cfg, row, media)
                creative_body = client.read_creative(creative["id"])
                ok, problems = enhancement_check_ok(creative_body)
                ad = client.create_ad(
                    {
                        "name": name,
                        "adset_id": adset_id,
                        "creative": {"creative_id": creative["id"]},
                        "status": "PAUSED",
                    }
                )
                record = {
                    "name": name,
                    "id": ad.get("id"),
                    "creative_id": creative.get("id"),
                    "status": "PAUSED",
                    "enhancements": "ok" if ok else "ENHANCEMENT_CHECK_FAILED",
                    "enhancement_problems": problems,
                    "link": _ads_manager_link(cfg["account"]["ad_account_id"], ad.get("id", "")),
                }
                if not ok:
                    print("\033[31mENHANCEMENT_CHECK_FAILED\033[0m " + name + " " + ", ".join(problems))
                    record["status"] = "PAUSED"
                campaign_record["ads"].append(record)
            except (MetaError, SafetyError, OSError) as exc:
                failure = {"name": name, "error": str(exc)}
                summary["failures"].append(failure)
                campaign_record["ads"].append({"name": name, "status": "NOT_CREATED", "error": str(exc)})
        summary["campaigns"].append(campaign_record)

    if activate:
        _activate(summary, client, confirm)

    stamp = datetime.now(zone).strftime("%Y%m%d")
    product_slug = next(iter(groups))[0].lower().replace(" ", "-")
    log_path = ROOT / "logs" / f"launch_{stamp}_{product_slug}.json"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    summary["log"] = str(log_path)
    return summary


def _activate(summary: dict, client, confirm: Confirm) -> None:
    print("Activation turns on the campaign, the ad set, and ads that passed the enhancement check.")
    print("Ads marked ENHANCEMENT_CHECK_FAILED stay paused.")
    answer = confirm("Type YES to activate: ")
    if answer != "YES":
        print("Not activated. Everything stays as it was.")
        return
    for campaign in summary["campaigns"]:
        client.set_status("campaign", campaign["id"], "ACTIVE", campaign.get("status"))
        campaign["status"] = "ACTIVE"
        adset = campaign["adset"]
        client.set_status("adset", adset["id"], "ACTIVE", adset.get("status"))
        adset["status"] = "ACTIVE"
        for ad in campaign["ads"]:
            if ad.get("enhancements") == "ENHANCEMENT_CHECK_FAILED" or not ad.get("id"):
                continue
            if ad.get("note") == "already existed; not edited":
                continue
            client.set_status("ad", ad["id"], "ACTIVE", "PAUSED")
            ad["status"] = "ACTIVE"


def run_checks(rows, cfg, price_lookup, link_check, root: Path, allow_over_25: bool) -> list[RowResult]:
    return check_batch(rows, cfg, price_lookup, link_check, root, allow_over_25)


def http_link_check(url: str) -> tuple[bool, str]:
    import requests

    try:
        response = requests.get(url, timeout=20, allow_redirects=True)
    except requests.RequestException as exc:
        return False, str(exc)
    if response.status_code == 200:
        return True, "200"
    return False, f"HTTP {response.status_code}"


def shopify_price_lookup(cfg: dict):
    from src.shopify_client import ShopifyClient

    client = ShopifyClient(
        cfg["account"]["shopify_store"],
        cfg["secrets"]["shopify_admin_token"],
        cfg.get("shopify_api_version") or "2026-10",
    )

    def lookup(handle: str):
        return client.price_for_handle(handle)

    return lookup
