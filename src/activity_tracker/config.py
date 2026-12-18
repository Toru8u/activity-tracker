"""Configuration and rule-set loading with Pydantic validation."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from activity_tracker.models import OSType, RulesConfig


class IdentityConfig(BaseModel):
    """Client identity metadata for multi-device and multi-user tracking."""

    person_id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)
    os_type: OSType


class ActivityWatchConfig(BaseModel):
    """Connection settings for the local ActivityWatch REST API."""

    base_url: str = "http://127.0.0.1:5600"
    timeout_sec: float = Field(default=10.0, gt=0.0)

    @field_validator("base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.strip().rstrip("/")


class StorageConfig(BaseModel):
    """Local file paths for SQLite storage and privacy reduction rules."""

    db_path: Path = Path("./data/activity.sqlite")
    rules_path: Path = Path("./rules.json")


class ProcessingConfig(BaseModel):
    """Sync lookback and slice aggregation parameters."""

    lookback_hours: int = Field(default=24, ge=1)
    slice_minutes: int = Field(default=5, ge=1, le=60)

    @field_validator("slice_minutes")
    @classmethod
    def _validate_slice_divisor(cls, value: int) -> int:
        if 60 % value != 0:
            raise ValueError("slice_minutes must evenly divide 60 (e.g. 5).")
        return value


class AppConfig(BaseModel):
    """Complete client configuration loaded from config.toml."""

    identity: IdentityConfig
    activitywatch: ActivityWatchConfig = Field(default_factory=ActivityWatchConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)


def load_config(path: Path) -> AppConfig:
    """Load and validate config.toml, resolving relative paths from its directory."""
    resolved_path = path.expanduser().resolve()
    with resolved_path.open("rb") as fh:
        raw = tomllib.load(fh)

    config = AppConfig.model_validate(raw)
    base_dir = resolved_path.parent
    if not config.storage.db_path.is_absolute():
        config.storage.db_path = (base_dir / config.storage.db_path).resolve()
    if not config.storage.rules_path.is_absolute():
        config.storage.rules_path = (base_dir / config.storage.rules_path).resolve()
    return config


def load_rules(path: Path) -> RulesConfig:
    """Load and validate rules.json."""
    resolved_path = path.expanduser().resolve()
    with resolved_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return RulesConfig.model_validate(raw)
