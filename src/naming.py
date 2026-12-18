"""Consistent campaign, ad set, and ad names."""


def campaign_name(product: str, test: str) -> str:
    return f"{product} | Sales | TOF | Test {test}"


def adset_name(product: str, test: str) -> str:
    return f"{product} | Broad US | Test {test}"


def ad_name(product: str, ad_code: str, angle: str, hook: str) -> str:
    control = " CONTROL" if ad_code == "V1" else ""
    return f"{product} | {ad_code}{control} | {angle} | {hook}"
