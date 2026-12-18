from datetime import datetime, timedelta, timezone
from decimal import Decimal

from src.guard import GuardError, recommendations, run_guard, veto
from src.reporter import build_report


def _cfg(trust):
    return {
        "guard": {"trust": trust, "veto_window_minutes": 30, "breakeven_roas": 2},
        "reporter": {
            "breakeven_roas": 2,
            "low_ctr_spend": 10,
            "low_ctr": 0.01,
            "low_ctr_impressions": 1000,
            "no_atc_spend": 20,
            "no_sales_campaign_spend": 35,
            "scale_pct": 0.2,
        },
        "vip": {"match": ["VIP"], "gross_price": 39.99, "net_per_charge": 38.53, "included_in_shopify": True},
        "fees": {"percent": 0.029, "fixed": 0.30},
        "costs": {},
    }


def _insight(name, spend, impressions, ctr_percent, atc, purchases, revenue, object_id, level):
    row = {
        "campaign_name": "Seed Calendar | Sales | TOF | Test 1",
        "campaign_id": "c1",
        "adset_name": "Seed Calendar | Broad US | Test 1",
        "adset_id": "s1",
        "spend": str(spend),
        "impressions": str(impressions),
        "inline_link_click_ctr": str(ctr_percent),
        "cpm": "10",
        "actions": [
            {"action_type": "omni_add_to_cart", "value": str(atc)},
            {"action_type": "omni_purchase", "value": str(purchases)},
        ],
        "action_values": [{"action_type": "omni_purchase", "value": str(revenue)}],
    }
    if level == "ad":
        row["ad_name"] = name
        row["ad_id"] = object_id
    return row


def test_flags_and_shopify_roas():
    cfg = _cfg("WATCH")
    ads = [_insight("Seed Calendar | V2 | Gift Mom | The Gift That Grows", 12, 2000, 0.4, 0, 0, 0, "a1", "ad")]
    campaigns = [_insight("camp", 40, 3000, 0.4, 0, 0, 0, "c1", "campaign")]
    previous = [_insight("camp", 10, 1000, 1, 0, 0, 0, "c1", "campaign")]
    orders = [
        {
            "financial_status": "paid",
            "current_total_price": "18.00",
            "landing_site": "/?utm_campaign=Seed+Calendar+%7C+Sales+%7C+TOF+%7C+Test+1",
            "line_items": [{"title": "Seed Calendar", "price": "9.00", "quantity": 2}],
        }
    ]
    report = build_report(cfg, ads, campaigns, previous, orders, "2026-12-17")
    assert report["ads"][0]["flags"] == ["pause ad"]
    assert "TURN CAMPAIGN OFF" in report["campaigns"][0]["flags"]
    assert report["shopify"]["revenue"] == Decimal("18.00")
    assert report["shopify"]["roas"] == Decimal("18") / Decimal("40")


def test_watch_does_not_pause_and_full_auto_is_refused(tmp_path):
    cfg = _cfg("WATCH")
    report = {"ads": [{"id": "a1", "name": "ad", "flags": ["pause ad"], "spend": "12", "roas": "0"}], "adsets": [], "campaigns": []}

    class Boom:
        def set_status(self, *args, **kwargs):
            raise AssertionError("WATCH must not write")

    result = run_guard(cfg, report, client=Boom(), state_path=tmp_path / "pending.json")
    assert result["executed"] == []
    assert "WATCH" in result["messages"][0]

    cfg["guard"]["trust"] = "FULL_AUTO"
    try:
        run_guard(cfg, report, state_path=tmp_path / "other.json")
    except GuardError:
        return
    raise AssertionError("FULL_AUTO should be refused")


def test_veto_window_and_winner_protection(tmp_path):
    cfg = _cfg("ACT_WITH_VETO")
    report = {
        "ads": [{"id": "a1", "name": "tired ad", "flags": ["pause ad"], "spend": "12", "roas": "0.4"}],
        "adsets": [],
        "campaigns": [
            {"id": "c9", "name": "winner", "flags": ["turn off"], "spend": "50", "roas": "3.2"},
            {"id": "c2", "name": "scale me", "flags": ["scale max +20% (recommendation only)"], "spend": "40", "roas": "3"},
        ],
    }
    assert recommendations(report, cfg)[0]["object_id"] == "a1"
    assert all(item["object_id"] != "c9" for item in recommendations(report, cfg))
    assert all(not item["kind"].startswith("scale") for item in recommendations(report, cfg))

    class Recorder:
        def __init__(self):
            self.calls = []

        def set_status(self, object_type, object_id, status, current=None):
            assert status == "PAUSED"
            self.calls.append((object_type, object_id, status))

    client = Recorder()
    path = tmp_path / "pending.json"
    start = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
    first = run_guard(cfg, report, client=client, now=start, state_path=path)
    assert client.calls == []
    assert first["pending"][0]["status"] == "pending"
    action_id = first["pending"][0]["id"]
    veto(action_id, path)
    later = start + timedelta(minutes=31)
    second = run_guard(cfg, report, client=client, now=later, state_path=path)
    assert client.calls == []
    assert second["executed"] == []

    fresh = tmp_path / "fresh.json"
    run_guard(cfg, report, client=client, now=start, state_path=fresh)
    run_guard(cfg, report, client=client, now=later, state_path=fresh)
    assert client.calls == [("ad", "a1", "PAUSED")]
