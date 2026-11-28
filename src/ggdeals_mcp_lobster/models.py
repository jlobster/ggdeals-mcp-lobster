"""Pydantic models for GG.deals API responses and tool result metadata."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class GamePrices(_Model):
    title: str
    url: str
    current_retail: Decimal | None = None
    current_keyshops: Decimal | None = None
    historical_retail: Decimal | None = None
    historical_keyshops: Decimal | None = None
    currency: str

    @model_validator(mode="before")
    @classmethod
    def _flatten_prices(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("prices"), dict):
            merged = {k: v for k, v in data.items() if k != "prices"}
            merged.update(data["prices"])
            return merged
        return data


class BundleTierGame(_Model):
    title: str
    url: str


class BundleTier(_Model):
    price: Decimal
    currency: str
    games_count: int | None = None
    games: list[BundleTierGame] = Field(default_factory=list)


def _parse_utc(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return datetime.strptime(value, _DATE_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        )
    return value


class Bundle(_Model):
    title: str
    url: str | None = None
    date_from: datetime
    date_to: datetime | None = None
    tiers: list[BundleTier] = Field(default_factory=list)

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _utc(cls, value: Any) -> Any:
        return None if value is None else _parse_utc(value)


class GameBundles(_Model):
    title: str
    url: str
    bundles: list[Bundle] = Field(default_factory=list)


class ResultMeta(BaseModel):
    records_spent: int = 0
    records_from_cache: int = 0
    quota_remaining: int | None = None
    region: Literal["us"] = "us"
    quota_limited: bool = False
    reset_at: str | None = None
