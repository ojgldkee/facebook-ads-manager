import json
from decimal import Decimal
from pathlib import Path

from src.config import load_config
from src.launcher import LaunchBlocked, campaign_params, creative_params, launch
from src.meta_client import MetaClient, SafetyError
from src.rules import PriceInfo, check_batch
from src.sheet_loader import LaunchRow

LINK = "https://shop.presela.com/products/plantable-seed-calendar-2027"


class FakeMeta:
    def __init__(self):
        self.campaigns = {}
        self.adsets = {}
        self.ads = {}
        self.creatives = {}
        self.statuses = []

    def find_by_name(self, edge, name):
        store = {"campaigns": self.campaigns, "adsets": self.adsets, "ads": self.ads}[edge]
        for item in store.values():
            if item["name"] == name:
                return item
        return None

    def create_campaign(self, params):
        assert params["status"] == "PAUSED"
        assert "daily_budget" not in params
        object_id = f"c{len(self.campaigns) + 1}"
        self.campaigns[object_id] = {"id": object_id, "name": params["name"], "status": "PAUSED"}
        return {"id": object_id}

    def create_adset(self, params):
        assert params["status"] == "PAUSED"
        object_id = f"s{len(self.adsets) + 1}"
        self.adsets[object_id] = {"id": object_id, "name": params["name"], "status": "PAUSED"}
        return {"id": object_id}

    def create_creative(self, params):
        blob = json.dumps(params)
        assert "standard_enhancements" not in blob
        assert params["asset_feed_spec"]["audios"] == []
        features = params["degrees_of_freedom_spec"]["creative_features_spec"]
        assert features
        assert all(item["enroll_status"] == "OPT_OUT" for item in features.values())
        object_id = f"cr{len(self.creatives) + 1}"
        self.creatives[object_id] = params
        return {"id": object_id}

    def read_creative(self, creative_id):
        params = self.creatives[creative_id]
        return {
            "id": creative_id,
            "degrees_of_freedom_spec": params["degrees_of_freedom_spec"],
            "asset_feed_spec": params["asset_feed_spec"],
        }

    def create_ad(self, params):
        assert params["status"] == "PAUSED"
        object_id = f"a{len(self.ads) + 1}"
        self.ads[object_id] = {"id": object_id, "name": params["name"], "status": "PAUSED"}
        return {"id": object_id}

    def upload_video(self, path):
        assert Path(path).exists()
        return "video-1"

    def upload_image(self, path):
        assert Path(path).exists()
        return "hash-1"

    def set_status(self, object_type, object_id, status, current=None):
        assert status in {"ACTIVE", "PAUSED"}
        self.statuses.append((object_type, object_id, status))
        return {"id": object_id, "status": status}


class RejectOnce(FakeMeta):
    def __init__(self):
        super().__init__()
        self.creative_calls = 0

    def create_creative(self, params):
        self.creative_calls += 1
        if self.creative_calls == 1:
            from src.meta_client import MetaError

            raise MetaError("Invalid parameter creative_features_spec.image_touchups is not supported")
        assert "image_touchups" not in params["degrees_of_freedom_spec"]["creative_features_spec"]
        return super().create_creative(params)


def _ready(tmp_path):
    cfg = load_config()
    cfg["account"]["page_id"] = "page-1"
    cfg["account"]["ig_user_id"] = "ig-1"
    media = tmp_path / "seed.mp4"
    media.write_bytes(b"video")
    primary = (
        "A year of flowers, wrapped up as a gift for mom. "
        f"Ships within 24 hours. $9 {LINK}"
    )
    primary_2 = f"Another way to say it, still for mom, near the end. $9 {LINK}"
    row = LaunchRow(
        row_number=2,
        product="Seed Calendar",
        test="1",
        ad_code="V2",
        angle="Gift Mom",
        hook="The Gift That Grows",
        format="video",
        media_file=str(media),
        primary_text_1=primary,
        primary_text_2=primary_2,
        headline_1="Get The Calendar That Grows Flowers For $9",
        headline_2="Plant A Gift That Blooms All Year For $9",
        description="Ships within 24 hours. 30-day money-back guarantee.",
        link=LINK,
        price_in_ad=9,
        cta="SHOP_NOW",
        daily_budget=25,
        allow_urgency="no",
    )
    results = check_batch(
        [row],
        cfg,
        lambda _handle: PriceInfo(Decimal("9.00")),
        lambda _url: (True, "200"),
        tmp_path,
        False,
    )
    return cfg, [row], results


def test_launch_creates_paused_objects_and_refuses_activation_without_yes(tmp_path, monkeypatch):
    cfg, rows, results = _ready(tmp_path)
    monkeypatch.setattr("src.launcher.ROOT", tmp_path)
    client = FakeMeta()
    summary = launch(rows, results, cfg, client, tmp_path, reuse_existing=True, activate=True, confirm=lambda _prompt: "no")
    assert client.campaigns
    assert client.adsets
    assert client.ads
    assert client.statuses == []
    assert summary["campaigns"][0]["ads"][0]["enhancements"] == "ok"
    assert summary["campaigns"][0]["status"] == "PAUSED"
    blob = json.dumps(client.creatives)
    assert "standard_enhancements" not in blob
    assert '"audios": []' in blob or '"audios":[]' in blob


def test_failing_rules_create_nothing(tmp_path):
    cfg, rows, results = _ready(tmp_path)
    results[0].status = "FAIL"
    results[0].reasons.append("forced")
    try:
        launch(rows, results, cfg, FakeMeta(), tmp_path, reuse_existing=True)
    except LaunchBlocked:
        return
    raise AssertionError("launch should have stopped")


def test_rejected_feature_is_removed_and_retried_once(tmp_path, monkeypatch):
    cfg, rows, results = _ready(tmp_path)
    monkeypatch.setattr("src.launcher.ROOT", tmp_path)
    client = RejectOnce()
    summary = launch(rows, results, cfg, client, tmp_path, reuse_existing=True, confirm=lambda _p: "REUSE")
    assert client.creative_calls == 2
    assert summary["campaigns"][0]["ads"][0]["enhancements"] == "ok"


def test_existing_campaign_is_not_duplicated(tmp_path, monkeypatch):
    cfg, rows, results = _ready(tmp_path)
    monkeypatch.setattr("src.launcher.ROOT", tmp_path)
    client = FakeMeta()
    launch(rows, results, cfg, client, tmp_path, reuse_existing=True)
    launch(rows, results, cfg, client, tmp_path, reuse_existing=True)
    assert len(client.campaigns) == 1
    assert len(client.ads) == 1


def test_campaign_payload_is_abo_and_paused():
    params = campaign_params(load_config(), "Seed Calendar | Sales | TOF | Test 1")
    assert params["status"] == "PAUSED"
    assert params["objective"] == "OUTCOME_SALES"
    assert "daily_budget" not in params


def test_creative_uses_both_texts(tmp_path):
    cfg, rows, _results = _ready(tmp_path)
    params = creative_params(cfg, rows[0], {"video_id": "video-1"})
    assert len(params["asset_feed_spec"]["bodies"]) == 2
    assert len(params["asset_feed_spec"]["titles"]) == 2


def test_forbidden_catalog_is_refused():
    cfg = load_config()
    client = MetaClient.__new__(MetaClient)
    client.cfg = cfg
    try:
        client._guard({"catalog_id": "1123271050513865"})
    except SafetyError:
        return
    raise AssertionError("forbidden catalog should be refused")
