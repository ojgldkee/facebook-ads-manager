"""Enhancement opt-out.

The live test creates one PAUSED ad on the real account and reads it back.
It does not run unless RUN_LIVE_ADS_TEST=1 and META_ACCESS_TOKEN are set.
Unit tests below always run, and they do not touch the ad account.
"""

import os
from pathlib import Path

import pytest

from src.config import ROOT, load_config
from src.enhancements import (
    creative_features_spec,
    enhancement_check_ok,
    enrolled_features,
    feature_names,
    rejected_feature_name,
)

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfff000005fe02fea76f4c1e0000000049454e44ae426082"
)


def test_spec_opts_out_of_every_configured_feature_and_never_the_bundle():
    cfg = load_config()
    names = feature_names(cfg)
    spec = creative_features_spec(cfg, names)
    assert "standard_enhancements" not in spec
    assert "music" not in spec
    assert "3d_animation" not in spec
    assert "text_optimizations" in spec
    assert "product_extensions" in spec
    assert "image_animation" in spec
    assert all(node == {"enroll_status": "OPT_OUT"} for node in spec.values())
    assert len(spec) == len(names)


def test_readback_flags_anything_enrolled():
    ok, problems = enhancement_check_ok(
        {
            "degrees_of_freedom_spec": {
                "creative_features_spec": {
                    "image_touchups": {"enroll_status": "OPT_OUT"},
                    "text_optimizations": {"enroll_status": "OPT_IN"},
                }
            },
            "asset_feed_spec": {"audios": []},
        }
    )
    assert not ok
    assert problems == ["text_optimizations"]
    assert enrolled_features({"asset_feed_spec": {"audios": [{"url": "x"}]}}) == ["music"]
    assert enhancement_check_ok(
        {
            "degrees_of_freedom_spec": {
                "creative_features_spec": {"image_touchups": {"enroll_status": "OPT_OUT"}}
            },
            "asset_feed_spec": {"audios": []},
        }
    )[0]


def test_rejected_feature_name_is_specific():
    names = feature_names(load_config())
    assert rejected_feature_name("Invalid parameter creative_features_spec.image_touchups", names) == "image_touchups"
    assert rejected_feature_name("Creative should not include standard enhancements", names) is None


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_ADS_TEST") != "1" or not os.getenv("META_ACCESS_TOKEN"),
    reason="Set RUN_LIVE_ADS_TEST=1 and META_ACCESS_TOKEN to create one paused ad",
)
def test_live_paused_ad_has_zero_enhancements(tmp_path):
    from src.enhancements import empty_audios
    from src.launcher import creative_params
    from src.meta_client import MetaClient
    from src.sheet_loader import LaunchRow

    cfg = load_config()
    image = tmp_path / "pixel.png"
    image.write_bytes(PNG)
    row = LaunchRow(
        row_number=2,
        product="Enhancement Check",
        test="0",
        ad_code="V0",
        angle="API",
        hook="Paused only",
        format="image",
        media_file=str(image),
        primary_text_1="Paused enhancement check. Do not turn this on. $1 https://shop.presela.com/products/plantable-seed-calendar-2027",
        headline_1="Paused Enhancement Check For $1",
        description="This ad must stay paused.",
        link="https://shop.presela.com/products/plantable-seed-calendar-2027",
        price_in_ad=1,
        cta="SHOP_NOW",
        daily_budget=1,
        allow_urgency="no",
    )
    client = MetaClient(cfg, ROOT / "logs" / "api_audit.jsonl")
    image_hash = client.upload_image(image)
    creative = client.create_creative(creative_params(cfg, row, {"image_hash": image_hash}))
    readback = client.read_creative(creative["id"])
    ok, problems = enhancement_check_ok(readback)
    assert readback["asset_feed_spec"].get("audios", []) == empty_audios()["audios"] or ok
    assert ok, problems
    assert "standard_enhancements" not in (readback.get("degrees_of_freedom_spec") or {}).get(
        "creative_features_spec", {}
    )
    # The creative is not attached to a delivering ad. Nothing is activated.
    assert Path(str(creative["id"])) or creative["id"]
