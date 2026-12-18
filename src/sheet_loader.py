"""Read a launch sheet. One row is one ad."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field, field_validator

REQUIRED = (
    "product",
    "test",
    "ad_code",
    "angle",
    "hook",
    "format",
    "media_file",
    "primary_text_1",
    "headline_1",
    "description",
    "link",
    "price_in_ad",
    "cta",
    "daily_budget",
    "allow_urgency",
)


class SheetError(ValueError):
    pass


class LaunchRow(BaseModel):
    row_number: int
    product: str
    test: str
    ad_code: str
    angle: str
    hook: str
    format: str
    media_file: str
    primary_text_1: str
    primary_text_2: str = ""
    headline_1: str
    headline_2: str = ""
    description: str
    link: str
    price_in_ad: float
    cta: str
    daily_budget: float
    allow_urgency: str
    ai_media: str = "no"
    thumbnail_file: str = ""

    @field_validator("format")
    @classmethod
    def _format(cls, value: str) -> str:
        lowered = value.strip().lower()
        if lowered not in {"video", "image"}:
            raise ValueError("format must be video or image")
        return lowered

    @field_validator("allow_urgency", "ai_media")
    @classmethod
    def _yes_no(cls, value: str) -> str:
        lowered = value.strip().lower()
        if lowered not in {"yes", "no"}:
            raise ValueError("must be yes or no")
        return lowered

    @field_validator("cta")
    @classmethod
    def _cta(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("link", "product", "ad_code", "angle", "hook", "media_file", "primary_text_1", "headline_1", "description")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


def _cell(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = str(value).strip()
    if text.lower() == "nan":
        return ""
    return text


def _test_value(value: object) -> str:
    text = _cell(value)
    if text.endswith(".0"):
        head = text[:-2]
        if head.isdigit():
            return head
    return text


def load_sheet(path: str | Path) -> list[LaunchRow]:
    sheet = Path(path)
    if not sheet.exists():
        raise SheetError(f"Sheet not found: {sheet}")
    frame = pd.read_csv(sheet, dtype=str, keep_default_na=False)
    frame.columns = [str(column).strip() for column in frame.columns]
    missing = [column for column in REQUIRED if column not in frame.columns]
    if missing:
        raise SheetError(f"Sheet is missing columns: {', '.join(missing)}")
    rows: list[LaunchRow] = []
    errors: list[str] = []
    for index, record in frame.iterrows():
        if not any(_cell(record.get(column)) for column in REQUIRED):
            continue
        payload = {
            "row_number": int(index) + 2,
            "product": _cell(record.get("product")),
            "test": _test_value(record.get("test")),
            "ad_code": _cell(record.get("ad_code")),
            "angle": _cell(record.get("angle")),
            "hook": _cell(record.get("hook")),
            "format": _cell(record.get("format")),
            "media_file": _cell(record.get("media_file")),
            "primary_text_1": _cell(record.get("primary_text_1")),
            "primary_text_2": _cell(record.get("primary_text_2")),
            "headline_1": _cell(record.get("headline_1")),
            "headline_2": _cell(record.get("headline_2")),
            "description": _cell(record.get("description")),
            "link": _cell(record.get("link")),
            "price_in_ad": _cell(record.get("price_in_ad")),
            "cta": _cell(record.get("cta")) or "SHOP_NOW",
            "daily_budget": _cell(record.get("daily_budget")),
            "allow_urgency": _cell(record.get("allow_urgency")) or "no",
            "ai_media": _cell(record.get("ai_media")) or "no",
            "thumbnail_file": _cell(record.get("thumbnail_file")),
        }
        try:
            rows.append(LaunchRow(**payload))
        except Exception as exc:  # pydantic ValidationError
            errors.append(f"row {int(index) + 2}: {exc}")
    if errors:
        raise SheetError("Sheet validation failed:\n" + "\n".join(errors))
    if not rows:
        raise SheetError("Sheet has no ads")
    return rows
