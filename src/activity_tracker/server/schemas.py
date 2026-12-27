"""Strict Pydantic API schemas implementing docs/API_CONTRACT.md."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from activity_tracker.models import Rule, RulesConfig, ensure_utc
from activity_tracker.reducer import PrivacyReducer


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


ProposalStatus = Literal["pending", "merged", "dismissed"]
RuleDiffStatus = Literal["new", "duplicate", "conflict"]


class ProposalSubmitRequest(BaseModel):
    """Privacy-reduced rule proposal submitted by a family device or web upload."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(default=1, ge=1)
    rules: list[Rule] = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _validate_rule_regexes(self) -> ProposalSubmitRequest:
        PrivacyReducer(RulesConfig(version=self.version, rules=self.rules))
        return self


class ProposalSummary(BaseModel):
    """Metadata summary of a stored rule proposal."""

    id: str
    person_id: str
    device_id: str
    submitted_at: str
    rules_count: int
    status: ProposalStatus
    note: str = ""
    filename: str


class ProposalRuleDiff(BaseModel):
    """Comparison of a single proposed rule against the active server ruleset."""

    index: int
    rule: dict[str, object]
    status: RuleDiffStatus
    existing_rule: dict[str, object] | None = None


class ProposalDetail(ProposalSummary):
    """Full proposal view including per-rule diff against active rules."""

    rules_diff: list[ProposalRuleDiff]
    payload: dict[str, object]


class AdminMergeRequest(BaseModel):
    """Selection parameters for 1-click admin merging of a proposal."""

    model_config = ConfigDict(extra="forbid")

    rule_indices: list[int] | None = None
    overwrite_conflicts: bool = False


class AdminMergeResponse(BaseModel):
    """Summary returned after merging a proposal into central server rules."""

    proposal_id: str
    version: int
    rules_count: int
    etag: str
    added: int
    updated: int
    skipped_duplicates: int
    conflicts: int
    backup_id: str | None = None


class BackupInfo(BaseModel):
    """Metadata for a stored automatic rule backup snapshot."""

    id: str
    filename: str
    created_at: str
    version: int
    rules_count: int
    size_bytes: int


class AdminStatusResponse(BaseModel):
    """Overview metrics shown in the /admin web dashboard."""

    rules_version: int
    rules_count: int
    etag: str
    pending_proposals: int
    total_proposals: int
    backups_count: int
