from decimal import Decimal
from pathlib import Path

from src.config import load_config
from src.rules import PriceInfo, batch_ok, check_batch
from src.sheet_loader import LaunchRow, load_sheet

LINK = "https://shop.presela.com/products/plantable-seed-calendar-2027"
PRIMARY = (
    "A year of flowers, wrapped up as a gift for mom. "
    "The plantable pages go in soil after the year ends. "
    "Ships within 24 hours with a 30-day money-back guarantee. "
    f"$9 {LINK}"
)


def _row(tmp: Path, **overrides) -> LaunchRow:
    media = tmp / "seed.mp4"
    media.write_bytes(b"not a real video")
    payload = {
        "row_number": 2,
        "product": "Seed Calendar",
        "test": "1",
        "ad_code": "V2",
        "angle": "Gift Mom",
        "hook": "The Gift That Grows",
        "format": "video",
        "media_file": str(media),
        "primary_text_1": PRIMARY,
        "headline_1": "Get The Calendar That Grows Flowers For $9",
        "description": "Ships within 24 hours. 30-day money-back guarantee.",
        "link": LINK,
        "price_in_ad": 9,
        "cta": "SHOP_NOW",
        "daily_budget": 25,
        "allow_urgency": "no",
    }
    payload.update(overrides)
    return LaunchRow(**payload)


def _check(tmp, cfg, row, price="9.00", compare="14.00"):
    info = PriceInfo(Decimal(price), Decimal(compare) if compare else None)

    def lookup(_handle):
        return info

    return check_batch([row], cfg, lookup, lambda _url: (True, "200"), tmp, False)[0]


def test_good_row_passes(tmp_path):
    result = _check(tmp_path, load_config(), _row(tmp_path))
    assert result.reasons == []
    assert result.status == "PASS"


def test_price_mismatch_blocks(tmp_path):
    result = _check(tmp_path, load_config(), _row(tmp_path), price="12.00")
    assert result.status == "FAIL"
    assert any("does not match Shopify" in reason for reason in result.reasons)


def test_round_down_is_opt_in(tmp_path):
    cfg = load_config()
    cfg["rules"]["allow_round_down"] = True
    row = _row(tmp_path, price_in_ad=9)
    result = _check(tmp_path, cfg, row, price="9.95", compare=None)
    assert result.status == "PASS"


def test_headline_description_and_urgency(tmp_path):
    cfg = load_config()
    headline = _check(tmp_path, cfg, _row(tmp_path, headline_1="flowers for mom today"))
    assert headline.status == "FAIL"
    description = _check(
        tmp_path,
        cfg,
        _row(tmp_path, description="Only $9 today."),
    )
    assert any("description" in reason for reason in description.reasons)
    urgency = _check(
        tmp_path,
        cfg,
        _row(tmp_path, primary_text_1="TODAY ONLY. " + PRIMARY),
    )
    assert any("urgency" in reason for reason in urgency.reasons)


def test_banned_claim_and_budget_and_bad_link(tmp_path):
    cfg = load_config()
    banned = _check(
        tmp_path,
        cfg,
        _row(tmp_path, primary_text_1=PRIMARY.replace("mom", "mom, unlike Infinity Hoop")),
    )
    assert any("infinity hoop" in reason for reason in banned.reasons)
    budget = _check(tmp_path, cfg, _row(tmp_path, daily_budget=30))
    assert any("over $25" in reason for reason in budget.reasons)
    link = _check(tmp_path, cfg, _row(tmp_path, link="https://example.com/products/nope", primary_text_1=PRIMARY))
    assert link.status == "FAIL"


def test_budget_disagreement_fails_the_batch(tmp_path):
    cfg = load_config()
    first = _row(tmp_path, daily_budget=25)
    second = _row(tmp_path, ad_code="V1", daily_budget=20)
    results = check_batch(
        [first, second],
        cfg,
        lambda _handle: PriceInfo(Decimal("9")),
        lambda _url: (True, "200"),
        tmp_path,
        False,
    )
    assert not batch_ok(results)
    assert any("disagree" in reason for result in results for reason in result.reasons)


def test_sheet_loads_example():
    rows = load_sheet(Path(__file__).resolve().parents[1] / "sheets" / "examples" / "seed_calendar_test1.csv")
    assert len(rows) == 2
    assert {row.ad_code for row in rows} == {"V1", "V2"}
    assert rows[0].test == "1"
