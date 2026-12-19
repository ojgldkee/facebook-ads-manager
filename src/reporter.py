"""Daily performance report. Shopify revenue is the source of truth for the store."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

from src.shopify_client import campaign_from_order, day_bounds, net_revenue

ATC = ("omni_add_to_cart", "offsite_conversion.fb_pixel_add_to_cart", "add_to_cart")
CHECKOUT = (
    "omni_initiated_checkout",
    "offsite_conversion.fb_pixel_initiate_checkout",
    "initiate_checkout",
)
PURCHASE = ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase")


def _pick(actions: list[dict] | None, keys: tuple[str, ...]) -> Decimal:
    for action in actions or []:
        if action.get("action_type") in keys:
            return Decimal(str(action.get("value") or 0))
    return Decimal("0")


def _row_metrics(row: dict) -> dict[str, Any]:
    spend = Decimal(str(row.get("spend") or 0))
    impressions = int(float(row.get("impressions") or 0))
    ctr_raw = Decimal(str(row.get("inline_link_click_ctr") or 0))
    # Meta returns link CTR as a percentage (1.25 means 1.25%).
    ctr = ctr_raw / Decimal("100")
    purchases = _pick(row.get("actions"), PURCHASE)
    revenue = _pick(row.get("action_values"), PURCHASE)
    roas = (revenue / spend) if spend else Decimal("0")
    cost_per = (spend / purchases) if purchases else None
    return {
        "name": row.get("ad_name") or row.get("campaign_name") or "",
        "id": row.get("ad_id") or row.get("campaign_id") or "",
        "campaign_name": row.get("campaign_name") or "",
        "campaign_id": row.get("campaign_id") or "",
        "adset_name": row.get("adset_name") or "",
        "spend": spend,
        "impressions": impressions,
        "cpm": Decimal(str(row.get("cpm") or 0)),
        "ctr": ctr,
        "add_to_carts": _pick(row.get("actions"), ATC),
        "checkouts": _pick(row.get("actions"), CHECKOUT),
        "purchases": purchases,
        "revenue": revenue,
        "roas": roas,
        "cost_per_purchase": cost_per,
    }


def _flags(level: str, metrics: dict, cfg: dict, previous: dict | None) -> list[str]:
    rules = cfg.get("reporter") or {}
    flags = []
    spend = metrics["spend"]
    if (
        level == "ad"
        and spend >= Decimal(str(rules.get("low_ctr_spend", 10)))
        and metrics["impressions"] >= int(rules.get("low_ctr_impressions", 1000))
        and metrics["ctr"] < Decimal(str(rules.get("low_ctr", 0.01)))
    ):
        flags.append("pause ad")
    if level == "adset" and spend >= Decimal(str(rules.get("no_atc_spend", 20))) and metrics["add_to_carts"] == 0:
        flags.append("hook/page problem")
    if (
        level == "campaign"
        and spend >= Decimal(str(rules.get("no_sales_campaign_spend", 35)))
        and metrics["purchases"] == 0
    ):
        flags.append("TURN CAMPAIGN OFF")
    breakeven = Decimal(str(rules.get("breakeven_roas", 2)))
    if previous is not None and level == "campaign" and spend > 0 and previous.get("spend", 0) > 0:
        if metrics["roas"] < breakeven and Decimal(str(previous.get("roas") or 0)) < breakeven:
            flags.append("turn off")
        if metrics["roas"] >= breakeven and Decimal(str(previous.get("roas") or 0)) >= breakeven:
            pct = Decimal(str(rules.get("scale_pct", 0.2))) * 100
            flags.append(f"scale max +{pct:.0f}% (recommendation only)")
    return flags


def _vip_stats(orders: list[dict], cfg: dict) -> dict[str, Any]:
    vip = cfg.get("vip") or {}
    needles = [item.lower() for item in vip.get("match") or []]
    gross = Decimal(str(vip.get("gross_price") or "39.99"))
    net = Decimal(str(vip.get("net_per_charge") or "38.53"))
    rebills = 0
    trials = 0
    for order in orders:
        for item in order.get("line_items") or []:
            name = f"{item.get('title', '')} {item.get('sku', '')}".lower()
            if not any(needle in name for needle in needles):
                continue
            price = Decimal(str(item.get("price") or 0))
            qty = int(item.get("quantity") or 1)
            if price == 0:
                trials += qty
            elif abs(price - gross) <= Decimal("0.02"):
                rebills += qty
    return {"trials": trials, "rebills": rebills, "net": net * rebills, "gross": gross * rebills}


def _product_cost(orders: list[dict], cfg: dict) -> Decimal | None:
    costs = cfg.get("costs") or {}
    if not costs:
        return None
    total = Decimal("0")
    known = False
    for order in orders:
        for item in order.get("line_items") or []:
            title = item.get("title") or ""
            qty = int(item.get("quantity") or 1)
            for name, spec in costs.items():
                if name.lower() in title.lower():
                    known = True
                    unit = Decimal(str(spec.get("unit_cost") or 0))
                    units = int(spec.get("units_per_order") or 1)
                    total += unit * units * qty
    return total if known else None


def build_report(cfg: dict, ad_rows: list[dict], campaign_rows: list[dict], previous_campaigns: list[dict], orders: list[dict], day: str) -> dict:
    ads = [_row_metrics(row) for row in ad_rows]
    previous = {_row_metrics(row)["campaign_id"]: _row_metrics(row) for row in previous_campaigns}
    # Ad-set rollup from ads, because the sheet's stop-loss talks about ad sets.
    adsets: dict[str, dict] = {}
    for row in ad_rows:
        metrics = _row_metrics(row)
        key = row.get("adset_id") or row.get("adset_name") or "unknown"
        bucket = adsets.setdefault(
            key,
            {
                "name": row.get("adset_name") or "",
                "id": key,
                "campaign_name": row.get("campaign_name") or "",
                "spend": Decimal("0"),
                "impressions": 0,
                "add_to_carts": Decimal("0"),
                "checkouts": Decimal("0"),
                "purchases": Decimal("0"),
                "revenue": Decimal("0"),
                "ctr_weight": Decimal("0"),
            },
        )
        bucket["spend"] += metrics["spend"]
        bucket["impressions"] += metrics["impressions"]
        bucket["add_to_carts"] += metrics["add_to_carts"]
        bucket["checkouts"] += metrics["checkouts"]
        bucket["purchases"] += metrics["purchases"]
        bucket["revenue"] += metrics["revenue"]
        bucket["ctr_weight"] += metrics["ctr"] * metrics["impressions"]
    adset_metrics = []
    for bucket in adsets.values():
        impressions = bucket["impressions"] or 1
        spend = bucket["spend"]
        bucket["ctr"] = bucket["ctr_weight"] / Decimal(impressions) if bucket["impressions"] else Decimal("0")
        bucket["roas"] = (bucket["revenue"] / spend) if spend else Decimal("0")
        bucket["cpm"] = (spend / Decimal(bucket["impressions"]) * 1000) if bucket["impressions"] else Decimal("0")
        bucket["cost_per_purchase"] = (spend / bucket["purchases"]) if bucket["purchases"] else None
        bucket["flags"] = _flags("adset", bucket, cfg, None)
        adset_metrics.append(bucket)

    campaigns = []
    for row in campaign_rows:
        metrics = _row_metrics(row)
        metrics["flags"] = _flags("campaign", metrics, cfg, previous.get(metrics["id"]))
        campaigns.append(metrics)
    for metrics in ads:
        metrics["flags"] = _flags("ad", metrics, cfg, None)

    shopify_revenue = net_revenue(orders)
    ad_spend = sum((item["spend"] for item in campaigns), Decimal("0"))
    shopify_roas = (shopify_revenue / ad_spend) if ad_spend else Decimal("0")
    vip = _vip_stats(orders, cfg)
    included = bool((cfg.get("vip") or {}).get("included_in_shopify", True))
    vip_revenue = shopify_revenue if included else shopify_revenue + vip["net"]
    if included and vip["rebills"]:
        # Shopify recorded the gross charge. Profit should use the net figure.
        vip_revenue = shopify_revenue - vip["gross"] + vip["net"]
    vip_roas = (vip_revenue / ad_spend) if ad_spend else Decimal("0")
    fees_cfg = cfg.get("fees") or {}
    fees = shopify_revenue * Decimal(str(fees_cfg.get("percent", 0))) + Decimal(str(fees_cfg.get("fixed", 0))) * len(orders)
    cost = _product_cost(orders, cfg)
    profit = None
    if cost is not None:
        profit = vip_revenue - cost - fees - ad_spend

    by_campaign: dict[str, Decimal] = {}
    for order in orders:
        name = unquote_plus(campaign_from_order(order))
        if not name:
            continue
        raw = order.get("current_total_price") or 0
        by_campaign[name] = by_campaign.get(name, Decimal("0")) + Decimal(str(raw))

    return {
        "day": day,
        "ads": ads,
        "adsets": adset_metrics,
        "campaigns": campaigns,
        "shopify": {
            "orders": len(orders),
            "revenue": shopify_revenue,
            "roas": shopify_roas,
            "vip": vip,
            "vip_revenue": vip_revenue,
            "vip_roas": vip_roas,
            "fees": fees,
            "product_cost": cost,
            "profit": profit,
            "revenue_by_campaign": {key: str(value) for key, value in by_campaign.items()},
        },
        "ad_spend": ad_spend,
    }


def format_report(report: dict) -> str:
    lines = [f"Presela report {report['day']}", ""]

    def line(item: dict) -> str:
        flags = ", ".join(item.get("flags") or []) or "-"
        cpp = item.get("cost_per_purchase")
        cpp_text = f"${cpp:.2f}" if cpp is not None else "-"
        return (
            f"{item['name'][:48]:<48} ${item['spend']:.2f}  "
            f"impr {item['impressions']:<6} ctr {item['ctr']*100:.2f}%  "
            f"atc {item['add_to_carts']:.0f}  chk {item['checkouts']:.0f}  "
            f"purch {item['purchases']:.0f}  rev ${item['revenue']:.2f}  "
            f"roas {item['roas']:.2f}  cpp {cpp_text}  {flags}"
        )

    lines.append("Campaigns")
    for item in report["campaigns"]:
        lines.append(line(item))
    lines.append("")
    lines.append("Ad sets")
    for item in report["adsets"]:
        lines.append(line(item))
    lines.append("")
    lines.append("Ads")
    for item in report["ads"]:
        lines.append(line(item))
    shop = report["shopify"]
    lines.append("")
    lines.append(
        f"Shopify orders {shop['orders']}  revenue ${shop['revenue']:.2f}  "
        f"ROAS {shop['roas']:.2f}  VIP ROAS {shop['vip_roas']:.2f}  "
        f"VIP rebills {shop['vip']['rebills']}  trials {shop['vip']['trials']}"
    )
    if shop["profit"] is None:
        lines.append("Profit: product cost is missing in config/defaults.yaml")
    else:
        lines.append(f"Profit ${shop['profit']:.2f}  fees ${shop['fees']:.2f}  ad spend ${report['ad_spend']:.2f}")
    return "\n".join(lines)


def previous_day(day: str, timezone: str) -> str:
    if day == "yesterday":
        start, _end = day_bounds("yesterday", timezone)
        return (start.date() - timedelta(days=1)).isoformat()
    current = datetime.strptime(day, "%Y-%m-%d").date()
    return (current - timedelta(days=1)).isoformat()


def post_webhook(url: str, text: str) -> None:
    if not url:
        return
    import requests

    requests.post(url, json={"text": text, "content": text}, timeout=20)


def write_dashboard_json(report: dict, path: Path | None = None) -> Path:
    """Write a dashboard-friendly JSON next to the static HTML."""
    if path is None:
        path = Path(__file__).resolve().parent.parent / "docs" / "data.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    shop = report["shopify"]
    revenue = float(shop["revenue"] or 0)
    profit = float(shop["profit"] or 0) if shop["profit"] is not None else 0
    ad_spend = float(report["ad_spend"] or 0)
    expenses = ad_spend + float(shop.get("fees") or 0) + float(shop.get("product_cost") or 0)
    data = {
        "period": "1D",
        "label": f"Day {report['day']}",
        "net_profit": profit,
        "profit_change_pct": 0,
        "margin": round((profit / revenue * 100), 1) if revenue else 0,
        "margin_excl_wtc": round((profit / revenue * 100), 1) if revenue else 0,
        "after_tax": round(profit * 0.615),
        "tax_amount": round(profit * 0.385),
        "tax_pct": 38.5,
        "revenue": revenue,
        "revenue_change_pct": 0,
        "orders": shop["orders"],
        "expenses": expenses,
        "expenses_pct": round((expenses / revenue * 100), 1) if revenue else 0,
        "refunds": 0,
        "refund_orders": 0,
        "best_day": {"date": report["day"], "revenue": revenue},
        "days": [{"date": report["day"], "revenue": revenue, "profit": profit}],
        "note": f"Live data for {report['day']}. Generated by Presela Ads Launcher.",
    }
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path
