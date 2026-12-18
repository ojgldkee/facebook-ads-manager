"""Shopify Admin lookups: product price and orders. Read-only."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from src.rules import PriceInfo


class ShopifyError(RuntimeError):
    pass


class ShopifyClient:
    def __init__(self, store: str, token: str, api_version: str = "2026-10"):
        if not store or not token:
            raise ShopifyError("SHOPIFY_STORE and SHOPIFY_ADMIN_TOKEN are required")
        self.store = store.replace("https://", "").strip("/")
        self.token = token
        self.api_version = api_version
        self.session = requests.Session()
        self.session.headers["X-Shopify-Access-Token"] = token

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = f"https://{self.store}/admin/api/{self.api_version}/{path}"
        response = self.session.get(url, params=params, timeout=30)
        if response.status_code != 200:
            raise ShopifyError(f"Shopify {response.status_code} on {path}: {response.text[:300]}")
        return response.json()

    def price_for_handle(self, handle: str) -> PriceInfo | None:
        if not handle:
            return None
        payload = self._get("products.json", {"handle": handle, "limit": 1})
        products = payload.get("products") or []
        if not products:
            return None
        product = products[0]
        variants = product.get("variants") or []
        if not variants:
            raise ShopifyError(f"{handle} has no variants")
        prices = {Decimal(str(variant.get("price"))) for variant in variants}
        if len(prices) != 1:
            raise ShopifyError(
                f"{handle} has more than one price ({', '.join(str(p) for p in sorted(prices))})"
            )
        compare_values = []
        for variant in variants:
            raw = variant.get("compare_at_price")
            if raw not in (None, "", "null"):
                compare_values.append(Decimal(str(raw)))
        compare_at = compare_values[0] if len(set(compare_values)) == 1 else None
        if len(set(compare_values)) > 1:
            raise ShopifyError(f"{handle} has mixed compare-at prices")
        return PriceInfo(price=prices.pop(), compare_at=compare_at, title=product.get("title") or "")

    def orders_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        orders: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "status": "any",
            "limit": 250,
            "created_at_min": start.isoformat(),
            "created_at_max": end.isoformat(),
        }
        url = f"https://{self.store}/admin/api/{self.api_version}/orders.json"
        while url:
            response = self.session.get(url, params=params, timeout=45)
            if response.status_code != 200:
                raise ShopifyError(f"Shopify orders {response.status_code}: {response.text[:300]}")
            orders.extend(response.json().get("orders") or [])
            url = _next_link(response.headers.get("Link", ""))
            params = {}
        return orders


def _next_link(header: str) -> str:
    for part in header.split(","):
        if 'rel="next"' in part:
            return part.split(";")[0].strip().strip("<>")
    return ""


def day_bounds(day: str, timezone: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone)
    if day == "yesterday":
        today = datetime.now(zone).date()
        target = today - timedelta(days=1)
    else:
        target = datetime.strptime(day, "%Y-%m-%d").date()
    start = datetime(target.year, target.month, target.day, tzinfo=zone)
    return start, start + timedelta(days=1)


def net_revenue(orders: list[dict[str, Any]]) -> Decimal:
    total = Decimal("0")
    for order in orders:
        if order.get("financial_status") in {"voided", "refunded"} and not order.get("current_total_price"):
            continue
        raw = order.get("current_total_price")
        if raw is None:
            continue
        total += Decimal(str(raw))
    return total


def campaign_from_order(order: dict[str, Any]) -> str:
    for key in ("landing_site", "referring_site"):
        text = order.get(key) or ""
        if "utm_campaign=" in text:
            tail = text.split("utm_campaign=", 1)[1]
            return tail.split("&", 1)[0].replace("+", " ")
    return ""


def quote_handle(handle: str) -> str:
    return quote(handle, safe="")
