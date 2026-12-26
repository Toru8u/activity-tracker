"""Strict Pydantic API schemas implementing docs/API_CONTRACT.md."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from activity_tracker.models import ensure_utc


class SliceItem(BaseModel):
    """Single privacy-reduced 5-minute slice item accepted by the server."""

    model_config = ConfigDict(extra="forbid")

    slice_start: datetime
    category: str = Field(min_length=1, max_length=128)
    app_label: str = Field(min_length=1, max_length=128)
    active_sec: int = Field(ge=1, le=300)

    @field_validator("slice_start")
    @classmethod
    def _normalize_slice_start(cls, value: datetime) -> datetime:
        utc = ensure_utc(value)
        if utc.minute % 5 != 0 or utc.second != 0 or utc.microsecond != 0:
            raise ValueError("slice_start must align to a 5-minute UTC boundary.")
        return utc


class SliceBatchRequest(BaseModel):
    """Batch upload request with optional atomic window replacement."""

    model_config = ConfigDict(extra="forbid")

    person_id: str = Field(min_length=1, max_length=64)
    device_id: str = Field(min_length=1, max_length=64)
    window_start: datetime | None = None
    window_end: datetime | None = None
    replace_window: bool = False
    slices: list[SliceItem] = Field(default_factory=list)

    @field_validator("window_start", "window_end")
    @classmethod
    def _normalize_optional_dt(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return ensure_utc(value)

    @model_validator(mode="after")
    def _validate_window_and_slice_sums(self) -> SliceBatchRequest:
        if self.replace_window:
            if self.window_start is None or self.window_end is None:
                raise ValueError("window_start and window_end are required when replace_window=true.")
            if self.window_start >= self.window_end:
                raise ValueError("window_start must be strictly earlier than window_end.")
        elif (self.window_start is None) != (self.window_end is None):
            raise ValueError("Provide both window_start and window_end, or neither.")

        totals: dict[datetime, int] = defaultdict(int)
        for item in self.slices:
            totals[item.slice_start] += item.active_sec
            if totals[item.slice_start] > 300:
                raise ValueError(
                    f"Combined active_sec for slice_start {item.slice_start.isoformat()} exceeds 300."
                )
        return self


class SliceBatchResponse(BaseModel):
    """Confirmation payload returned after a successful batch ingest."""

    accepted: int
    deleted: int
    synced_at: datetime


class HealthResponse(BaseModel):
    """Server readiness response."""

    status: Literal["ok"] = "ok"
    rules_version: int = 1


class RulesUploadResponse(BaseModel):
    """Response returned after validating and storing an updated rules overlay."""

    version: int
    rules_count: int
    etag: str
