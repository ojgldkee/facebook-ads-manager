"""Turn every Advantage+ creative enhancement OFF, then verify the read-back.

Do not send the retired `standard_enhancements` bundle (error 3858504).
Music is opted out with asset_feed_spec.audios = [], not a feature key.
"""

from __future__ import annotations

import re
from typing import Any

ENROLLED = {"OPT_IN", "ENROLLED", "ON", "ENABLED", "USER_ENROLLED"}


class EnhancementError(RuntimeError):
    pass


def feature_names(cfg: dict[str, Any]) -> list[str]:
    block = cfg.get("enhancements") or {}
    banned = {name.lower() for name in block.get("never_send") or []}
    banned.update(name.lower() for name in (block.get("renamed_or_invalid") or {}))
    names: list[str] = []
    for name in block.get("features") or []:
        if name.lower() in banned:
            continue
        if name not in names:
            names.append(name)
    return names


def creative_features_spec(cfg: dict[str, Any], names: list[str] | None = None) -> dict[str, Any]:
    spec = {}
    for name in names if names is not None else feature_names(cfg):
        if name.lower() == "standard_enhancements":
            raise EnhancementError("Refusing to send standard_enhancements")
        spec[name] = {"enroll_status": "OPT_OUT"}
    if "standard_enhancements" in spec:
        raise EnhancementError("Refusing to send standard_enhancements")
    return spec


def degrees_of_freedom_spec(cfg: dict[str, Any], names: list[str] | None = None) -> dict[str, Any]:
    return {"creative_features_spec": creative_features_spec(cfg, names)}


def empty_audios() -> dict[str, Any]:
    return {"audios": []}


def rejected_feature_name(error_text: str, names: list[str]) -> str | None:
    """Pick the single feature name Meta named in an error, if any."""
    text = error_text or ""
    lowered = text.lower()
    if "standard enhancements" in lowered or "3858504" in lowered:
        return None
    found = [name for name in names if name.lower() in lowered]
    if len(found) == 1:
        return found[0]
    # Graph often returns creative_features_spec.feature_name
    match = re.search(r"creative_features_spec\.([a-z0-9_]+)", lowered)
    if match:
        raw = match.group(1)
        for name in names:
            if name.lower() == raw:
                return name
    return None


def is_feature_rejection(error_text: str) -> bool:
    lowered = (error_text or "").lower()
    needles = (
        "creative_features_spec",
        "enroll_status",
        "invalid parameter",
        "unsupported",
        "unknown",
    )
    return any(needle in lowered for needle in needles)


def _status_of(node: Any) -> str | None:
    if isinstance(node, dict):
        value = node.get("enroll_status")
        if value is None and "enroll_status" not in node:
            return None
        return str(value).upper() if value is not None else None
    if isinstance(node, str):
        return node.upper()
    return None


def enrolled_features(creative: dict[str, Any]) -> list[str]:
    """Return feature names that read back as on. Absent keys are not 'on'."""
    problems: list[str] = []
    degrees = creative.get("degrees_of_freedom_spec") or {}
    features = degrees.get("creative_features_spec") or {}
    if isinstance(features, dict):
        for name, node in features.items():
            status = _status_of(node)
            if status in ENROLLED:
                problems.append(name)
    # Some reads surface the bundle even when we never send it.
    bundle = features.get("standard_enhancements") if isinstance(features, dict) else None
    if _status_of(bundle) in ENROLLED and "standard_enhancements" not in problems:
        problems.append("standard_enhancements")
    audios = (creative.get("asset_feed_spec") or {}).get("audios")
    if isinstance(audios, list) and len(audios) > 0:
        problems.append("music")
    return problems


def enhancement_check_ok(creative: dict[str, Any]) -> tuple[bool, list[str]]:
    problems = enrolled_features(creative)
    return (len(problems) == 0, problems)
