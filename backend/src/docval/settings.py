# SPDX-License-Identifier: Apache-2.0
"""Settings that the admin portal edits at runtime (DynamoDB `config` table).

Layout: pk="SETTINGS", sk="<kind>", attribute `doc` (camelCase). The service IdP is NOT here: its
public data lives in SSM and its secret in Secrets Manager (`docval.auth`).
"""

from __future__ import annotations

import re
import time
from typing import Any, Literal, Self, TypeVar

from pydantic import Field, field_validator, model_validator

from docval.models import ApiModel, Outcome

SETTINGS_PK = "SETTINGS"
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# Keys of the "outcome → channels" table (one per event)
RouteKey = Literal["approved", "rejected", "needs_review", "request_completed", "request_failed"]
ROUTE_OF_OUTCOME: dict[Outcome, str] = {
    Outcome.APPROVED: "approved",
    Outcome.REJECTED: "rejected",
    Outcome.NEEDS_REVIEW: "needs_review",
}


class NotificationSettings(ApiModel):
    """Channels are free labels (ses, whatsapp, crm...). The system only writes them in the
    events' `detail.channels`; the consumers subscribed to the bus do the sending."""

    channels: list[str] = Field(default_factory=list, max_length=20)
    routes: dict[RouteKey, list[str]] = Field(default_factory=dict)

    @field_validator("channels")
    @classmethod
    def _labels(cls, channels: list[str]) -> list[str]:
        bad = [c for c in channels if not CHANNEL_RE.match(c)]
        if bad:
            raise ValueError(f"invalid channel labels {bad}: use a-z, 0-9, - and _ (max 32)")
        if len(set(channels)) != len(channels):
            raise ValueError("duplicate channels")
        return channels

    @model_validator(mode="after")
    def _known_channels(self) -> Self:
        for route, channels in self.routes.items():
            unknown = set(channels) - set(self.channels)
            if unknown:
                raise ValueError(f"{route}: unknown channels {sorted(unknown)}")
        return self

    def channels_for(self, route: str) -> list[str]:
        return list(self.routes.get(route, []))  # type: ignore[call-overload]


LOGO_PATH_RE = re.compile(r"^/branding/logo-[0-9a-f]{16}\.(png|jpg|webp)$")


class BrandingSettings(ApiModel):
    name: str = Field(default="Document Validator", min_length=1, max_length=60)
    logo_url: str | None = Field(default=None, max_length=2048)
    primary_color: str = Field(default="#2563eb", pattern=r"^#[0-9a-fA-F]{6}$")
    default_language: Literal["es", "en"] = "es"

    @field_validator("logo_url")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        """The upload sets `/branding/logo-<hash>.<ext>`; a legacy https URL still renders."""
        if v is None or LOGO_PATH_RE.match(v) or re.match(r"^https://[^\s/?#]+[^\s]*$", v):
            return v
        raise ValueError("logoUrl must be an uploaded logo path or an https URL")


SETTINGS_MODELS: dict[str, type[ApiModel]] = {
    "notifications": NotificationSettings,
    "branding": BrandingSettings,
}
M = TypeVar("M", bound=ApiModel)


class SettingsStore:
    def __init__(self, table: Any, ttl_seconds: float = 60.0) -> None:
        self.table = table
        self.ttl_seconds = ttl_seconds
        self._cache: dict[str, tuple[float, ApiModel]] = {}

    def get(self, model: type[M]) -> M:
        kind = _kind(model)
        hit = self._cache.get(kind)
        if hit and time.monotonic() - hit[0] < self.ttl_seconds:
            return hit[1]  # type: ignore[return-value]
        item = self.table.get_item(Key={"pk": SETTINGS_PK, "sk": kind}).get("Item")
        value = model.model_validate(item["doc"]) if item else model()
        self._cache[kind] = (time.monotonic(), value)
        return value

    def put(self, value: ApiModel) -> None:
        kind = _kind(type(value))
        self.table.put_item(
            Item={
                "pk": SETTINGS_PK,
                "sk": kind,
                "doc": value.model_dump(mode="json", by_alias=True),
            }
        )
        self._cache.pop(kind, None)


def _kind(model: type[ApiModel]) -> str:
    for kind, m in SETTINGS_MODELS.items():
        if m is model:
            return kind
    raise KeyError(model.__name__)
