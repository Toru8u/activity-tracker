"""Data models for raw ActivityWatch events, rules, reduced intervals, and slices."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

OSType = Literal["macos", "linux", "windows"]


def ensure_utc(dt: datetime) -> datetime:
    """Convert a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class RawEvent(BaseModel):
    """Raw event returned by the local ActivityWatch REST API (RAM-only)."""

    id: int | None = None
    timestamp: datetime
    duration: float = 0.0
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def _normalize_timestamp(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("duration")
    @classmethod
    def _clamp_negative_duration(cls, value: float) -> float:
        return max(0.0, float(value))

    @property
    def start(self) -> datetime:
        return self.timestamp

    @property
    def end(self) -> datetime:
        return self.timestamp + timedelta(seconds=self.duration)

    def __repr__(self) -> str:
        # Never expose raw data (URLs, titles) in logs or repr output.
        return f"RawEvent(id={self.id!r}, timestamp={self.timestamp.isoformat()!r}, duration={self.duration!r})"


class BucketInfo(BaseModel):
    """Metadata describing an ActivityWatch bucket."""

    id: str
    type: str
    client: str = ""
    hostname: str = ""
    created: datetime | None = None
    last_updated: datetime | None = None

    @field_validator("created", "last_updated")
    @classmethod
    def _normalize_optional_dt(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return ensure_utc(value)


class RuleMatch(BaseModel):
    """Match conditions evaluated against window/web metadata."""

    domain_regex: str | None = None
    app_regex: str | None = None
    title_regex: str | None = None
    is_browser: bool | None = None
    audible: bool | None = None

    @model_validator(mode="after")
    def _ensure_at_least_one_criterion(self) -> RuleMatch:
        if (
            self.domain_regex is None
            and self.app_regex is None
            and self.title_regex is None
            and self.is_browser is None
            and self.audible is None
        ):
            raise ValueError("RuleMatch must specify at least one match criterion.")
        return self


class Rule(BaseModel):
    """Ordered classification rule (first-match-wins)."""

    name: str
    match: RuleMatch
    category: str
    app_label: str
    ignore_afk: bool = False
    use_sanitized_app_name: bool = False
    app_label_from: Literal["rule_name_or_clean_app", "clean_app", "app_label"] | None = None


class FallbackRule(BaseModel):
    """Default classification when no rule matches."""

    category: str = "Sonstiges"
    app_label: str = "Andere App"
    ignore_afk: bool = False


class RulesConfig(BaseModel):
    """Top-level classification rule configuration (rules.json)."""

    version: int = 1
    browsers: list[str] = Field(default_factory=list)
    ignore_apps: list[str] = Field(default_factory=list)
    rules: list[Rule] = Field(default_factory=list)
    fallback: FallbackRule = Field(default_factory=FallbackRule)


class ReducedClassification(BaseModel):
    """Privacy-safe classification outcome without raw titles or URLs."""

    category: str
    app_label: str
    ignore_afk: bool
    is_browser: bool
    matched_rule: str | None = None
    ignored: bool = False


class MergedInterval(BaseModel):
    """Active, privacy-reduced time interval in UTC."""

    start: datetime
    end: datetime
    category: str
    app_label: str

    @field_validator("start", "end")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @property
    def duration_sec(self) -> float:
        return max(0.0, (self.end - self.start).total_seconds())


class ActivitySlice(BaseModel):
    """5-minute aggregated slice ready for local SQLite storage and future sync."""

    person_id: str
    device_id: str
    slice_start: datetime
    category: str
    app_label: str
    active_sec: int = Field(ge=1, le=300)
    synced_at: datetime | None = None

    @field_validator("slice_start")
    @classmethod
    def _normalize_slice_start(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("synced_at")
    @classmethod
    def _normalize_synced_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return ensure_utc(value)

    def slice_start_iso(self) -> str:
        """Return canonical UTC ISO-8601 string with Z suffix."""
        return self.slice_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
