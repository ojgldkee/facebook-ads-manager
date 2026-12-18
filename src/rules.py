"""Pre-launch checks. Any FAIL blocks the whole batch."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Callable

from src.naming import ad_name
from src.sheet_loader import LaunchRow

MONEY_RE = re.compile(r"\$\s*(\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?)")
REVIEW_RE = re.compile(
    r"\b\d[\d,]*(?:\.\d+)?\s*\+?\s*(?:reviews?|ratings?|stars?)\b|\brated\s+\d",
    re.IGNORECASE,
)
UNIT_RES = (
    re.compile(r"\b(\d+)\s*[- ]?\s*(?:packs?|units?|bundles?|calendars)\b", re.IGNORECASE),
    re.compile(r"\b(?:pack|bundle|set)\s+of\s+(\d+)\b", re.IGNORECASE),
)
ALLOWED_CTAS = {
    "SHOP_NOW",
    "LEARN_MORE",
    "GET_OFFER",
    "ORDER_NOW",
    "BUY_NOW",
}


@dataclass
class PriceInfo:
    price: Decimal
    compare_at: Decimal | None = None
    title: str = ""


@dataclass
class RowResult:
    row_number: int
    ad_name: str
    status: str
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "PASS"


PriceLookup = Callable[[str], PriceInfo | None]
LinkCheck = Callable[[str], tuple[bool, str]]


def money_eq(left: Decimal | float, right: Decimal | float) -> bool:
    return abs(Decimal(str(left)) - Decimal(str(right))) <= Decimal("0.001")


def parse_money(text: str) -> list[Decimal]:
    found = []
    for raw in MONEY_RE.findall(text or ""):
        found.append(Decimal(raw.replace(",", "")))
    return found


def product_handle(link: str) -> str:
    prefix = "https://shop.presela.com/products/"
    if not link.startswith(prefix):
        return ""
    tail = link[len(prefix) :].split("?", 1)[0].split("#", 1)[0].strip("/")
    return tail


def price_matches(price_in_ad: float, live: Decimal, allow_round_down: bool) -> bool:
    advertised = Decimal(str(price_in_ad))
    if money_eq(advertised, live):
        return True
    if allow_round_down and advertised == Decimal(int(live)):
        # floor, and only when the live price is not already a whole dollar away
        return advertised == live.to_integral_value(rounding="ROUND_FLOOR")
    return False


def _near_end(text: str, snippet: str) -> bool:
    if not snippet:
        return False
    index = text.rfind(snippet)
    if index < 0:
        return False
    threshold = min(int(len(text) * 0.55), max(len(text) - 220, 0))
    return index >= threshold


def _dollar_snippet(price: float) -> str:
    amount = Decimal(str(price))
    if amount == amount.to_integral():
        return f"${int(amount)}"
    return f"${amount}"


def _starts_badly(text: str) -> str | None:
    stripped = text.lstrip().lower()
    if stripped.startswith("$"):
        return "primary text starts with a price"
    if stripped.startswith("today only"):
        return "primary text starts with 'today only'"
    if stripped.startswith("sale"):
        return "primary text starts with 'sale'"
    return None


def _bundle_warning(text: str, unit_cap: int, value_cap: float) -> list[str]:
    warnings = []
    for pattern in UNIT_RES:
        for match in pattern.findall(text):
            count = int(match)
            if count > unit_cap:
                warnings.append(f"bundle language implies {count} units (store reminder: max {unit_cap})")
    for amount in parse_money(text):
        if amount > Decimal(str(value_cap)):
            warnings.append(f"${amount} is over the ${value_cap:.0f} store reminder")
    return warnings


def check_row(
    row: LaunchRow,
    cfg: dict,
    price: PriceInfo | None,
    price_error: str | None,
    link_ok: bool,
    link_detail: str,
    media_root: Path,
    allow_over_25: bool,
) -> RowResult:
    rules = cfg.get("rules") or {}
    budgets = cfg.get("budgets") or {}
    name = ad_name(row.product, row.ad_code, row.angle, row.hook)
    reasons: list[str] = []
    warnings: list[str] = []
    allow_round_down = bool(rules.get("allow_round_down"))
    prefix = rules.get("link_prefix") or "https://shop.presela.com/products/"

    if price_error:
        reasons.append(price_error)
    elif price is None:
        reasons.append("Shopify price could not be loaded")
    elif not price_matches(row.price_in_ad, price.price, allow_round_down):
        reasons.append(
            f"price_in_ad ${row.price_in_ad:g} does not match Shopify ${price.price}"
        )

    allowed_amounts = []
    if price is not None:
        allowed_amounts.append(Decimal(str(row.price_in_ad)))
        if price.compare_at is not None:
            allowed_amounts.append(price.compare_at)
    else:
        allowed_amounts.append(Decimal(str(row.price_in_ad)))

    def amounts_ok(text: str, label: str) -> None:
        for amount in parse_money(text):
            if not any(money_eq(amount, allowed) for allowed in allowed_amounts):
                reasons.append(f"{label} has ${amount}, which is not price_in_ad or the compare-at price")

    headlines = [row.headline_1] + ([row.headline_2] if row.headline_2 else [])
    price_token = _dollar_snippet(row.price_in_ad)
    min_words = int(rules.get("headline_min_words") or 4)
    for headline in headlines:
        words = headline.split()
        if len(words) < min_words:
            reasons.append(f"headline '{headline}' must be at least {min_words} words")
        if not headline[:1].isupper():
            reasons.append(f"headline '{headline}' must start with a capital letter")
        if price_token not in headline and f"${row.price_in_ad:.2f}" not in headline:
            reasons.append(f"headline '{headline}' must contain the price ({price_token})")
        amounts_ok(headline, "headline")

    if "$" in row.description or parse_money(row.description):
        reasons.append("description must not contain a price or '$'")

    primaries = [row.primary_text_1] + ([row.primary_text_2] if row.primary_text_2 else [])
    handle = product_handle(row.link)
    link_in_copy = f"{prefix}{handle}" if handle else row.link
    for primary in primaries:
        start_problem = _starts_badly(primary)
        if start_problem:
            reasons.append(start_problem)
        if "tap shop now" in primary.lower():
            reasons.append("primary text must not say 'tap Shop Now'")
        if link_in_copy not in primary:
            reasons.append("primary text must include the product link near the end")
        elif not _near_end(primary, link_in_copy):
            reasons.append("product link must appear near the end of the primary text")
        if price_token not in primary and f"${row.price_in_ad:.2f}" not in primary:
            reasons.append(f"primary text must include the price ({price_token}) near the end")
        elif not (_near_end(primary, price_token) or _near_end(primary, f"${row.price_in_ad:.2f}")):
            reasons.append("price must appear near the end of the primary text")
        amounts_ok(primary, "primary text")

    blob = " ".join(primaries + headlines + [row.description])
    if row.allow_urgency != "yes":
        for phrase in rules.get("urgency_phrases") or []:
            if phrase.lower() in blob.lower():
                reasons.append(f"urgency phrase '{phrase}' needs allow_urgency=yes")

    banned_hits = []
    lowered = blob.lower()
    for phrase in rules.get("banned_phrases") or []:
        if phrase.lower() in lowered:
            banned_hits.append(phrase)
    if REVIEW_RE.search(blob):
        banned_hits.append("review count")
    mode = (rules.get("banned_claims_mode") or "block").lower()
    for hit in banned_hits:
        message = f"banned claim: {hit}"
        if mode == "warn":
            warnings.append(message)
        else:
            reasons.append(message)

    if not row.link.startswith(prefix):
        reasons.append(f"link must start with {prefix}")
    elif not handle:
        reasons.append("link is missing a product handle")
    elif not link_ok:
        reasons.append(f"link check failed: {link_detail}")

    if row.cta not in ALLOWED_CTAS:
        reasons.append(f"cta {row.cta} is not allowed")

    media_path = Path(row.media_file)
    if not media_path.is_absolute():
        media_path = media_root / media_path
    if not media_path.exists():
        reasons.append(f"media file not found: {row.media_file}")
    else:
        size = media_path.stat().st_size
        if row.format == "video" and size > int(rules.get("max_video_bytes") or 0):
            reasons.append("video is over Meta's size limit")
        if row.format == "image" and size > int(rules.get("max_image_bytes") or 0):
            reasons.append("image is over Meta's size limit")
        warnings.append("aspect ratio not verified here; prefer 9:16 or 4:5")

    hard_max = Decimal(str(budgets.get("hard_max_daily_dollars") or 25))
    if Decimal(str(row.daily_budget)) > hard_max and not allow_over_25:
        reasons.append(
            f"daily budget ${row.daily_budget:g} is over ${hard_max} (pass --allow-over-25 to override)"
        )

    unit_cap = int(budgets.get("store_unit_warning") or 3)
    value_cap = float(budgets.get("store_value_warning") or 60)
    warnings.extend(_bundle_warning(blob, unit_cap, value_cap))

    if row.ai_media == "yes":
        warnings.append("row says the media is AI-made; the Ads Manager checkbox stays off unless you set it")

    status = "FAIL" if reasons else "PASS"
    return RowResult(row.row_number, name, status, reasons, warnings)


def check_batch(
    rows: list[LaunchRow],
    cfg: dict,
    price_lookup: PriceLookup,
    link_check: LinkCheck,
    media_root: Path,
    allow_over_25: bool = False,
) -> list[RowResult]:
    results: list[RowResult] = []
    groups: dict[tuple[str, str], set[float]] = {}
    for row in rows:
        groups.setdefault((row.product, row.test), set()).add(row.daily_budget)
        handle = product_handle(row.link)
        price = None
        price_error = None
        try:
            price = price_lookup(handle) if handle else None
            if handle and price is None and price_error is None:
                price_error = f"Shopify has no product for handle '{handle}'"
        except Exception as exc:  # network / auth failures fail closed
            price_error = f"Shopify price check failed: {exc}"
        try:
            link_ok, link_detail = link_check(row.link)
        except Exception as exc:
            link_ok, link_detail = False, str(exc)
        results.append(
            check_row(
                row,
                cfg,
                price,
                price_error,
                link_ok,
                link_detail,
                media_root,
                allow_over_25,
            )
        )
    for (product, test), budgets in groups.items():
        if len(budgets) > 1:
            for result, row in zip(results, rows):
                if row.product == product and row.test == test:
                    result.reasons.append(
                        f"rows in {product} test {test} disagree on daily_budget"
                    )
                    result.status = "FAIL"
    return results


def batch_ok(results: list[RowResult]) -> bool:
    return all(result.ok for result in results)


def format_table(results: list[RowResult]) -> str:
    lines = [f"{'row':<6}{'status':<8}ad", "-" * 72]
    for result in results:
        lines.append(f"{result.row_number:<6}{result.status:<8}{result.ad_name}")
        for reason in result.reasons:
            lines.append(f"      FAIL  {reason}")
        for warning in result.warnings:
            lines.append(f"      warn  {warning}")
    passed = sum(1 for result in results if result.ok)
    lines.append(f"{passed}/{len(results)} passed")
    return "\n".join(lines)
