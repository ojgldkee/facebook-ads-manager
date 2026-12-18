from src.naming import ad_name, adset_name, campaign_name


def test_names_match_the_pattern():
    assert campaign_name("Seed Calendar", "1") == "Seed Calendar | Sales | TOF | Test 1"
    assert adset_name("Seed Calendar", "1") == "Seed Calendar | Broad US | Test 1"
    assert ad_name("Seed Calendar", "V2", "Gift Mom", "The Gift That Grows") == (
        "Seed Calendar | V2 | Gift Mom | The Gift That Grows"
    )
    assert ad_name("Seed Calendar", "V1", "Gift Mom", "The Gift That Grows") == (
        "Seed Calendar | V1 CONTROL | Gift Mom | The Gift That Grows"
    )
