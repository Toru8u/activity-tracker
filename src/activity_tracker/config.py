"""Configuration and rule-set loading with Pydantic validation."""

from __future__ import annotations

import importlib.resources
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
    rules_path: Path | None = None
    rules_override_path: Path | None = None


class ProcessingConfig(BaseModel):
    """Sync lookback and slice aggregation parameters."""

    lookback_hours: int = Field(default=240, ge=1)
    slice_minutes: int = Field(default=5, ge=1, le=60)

    @field_validator("slice_minutes")
    @classmethod
    def _validate_slice_divisor(cls, value: int) -> int:
        if 60 % value != 0:
            raise ValueError("slice_minutes must evenly divide 60 (e.g. 5).")
        return value


class ServerConfig(BaseModel):
    """Optional central server connection settings for Phase 3 sync."""

    base_url: str | None = None
    api_token: str | None = None
    admin_token: str | None = None
    timeout_sec: float = Field(default=15.0, gt=0.0)
    rules_cache_path: Path = Path("./data/server_rules.json")

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().rstrip("/")
        return cleaned or None

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_token)


class AppConfig(BaseModel):
    """Complete client configuration loaded from config.toml."""

    identity: IdentityConfig
    activitywatch: ActivityWatchConfig = Field(default_factory=ActivityWatchConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)


def load_config(path: Path) -> AppConfig:
    """Load and validate config.toml, resolving relative paths from its directory."""
    resolved_path = path.expanduser().resolve()
    with resolved_path.open("rb") as fh:
        raw = tomllib.load(fh)

    config = AppConfig.model_validate(raw)
    base_dir = resolved_path.parent
    if not config.storage.db_path.is_absolute():
        config.storage.db_path = (base_dir / config.storage.db_path).resolve()
    if config.storage.rules_path is not None and not config.storage.rules_path.is_absolute():
        config.storage.rules_path = (base_dir / config.storage.rules_path).resolve()
    if (
        config.storage.rules_override_path is not None
        and not config.storage.rules_override_path.is_absolute()
    ):
        config.storage.rules_override_path = (
            base_dir / config.storage.rules_override_path
        ).resolve()
    if not config.server.rules_cache_path.is_absolute():
        config.server.rules_cache_path = (base_dir / config.server.rules_cache_path).resolve()
    return config


def load_bundled_default_rules() -> RulesConfig:
    """Load the default rules JSON bundled inside the activity_tracker package."""
    data_file = importlib.resources.files("activity_tracker").joinpath("default_rules.json")
    raw = json.loads(data_file.read_text(encoding="utf-8"))
    return RulesConfig.model_validate(raw)


def load_rules(path: Path) -> RulesConfig:
    """Load and validate a single rules JSON file."""
    resolved_path = path.expanduser().resolve()
    with resolved_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return RulesConfig.model_validate(raw)


def _merge_unique_strings(base: list[str], override: list[str]) -> list[str]:
    merged = list(base)
    seen = {item.strip().lower() for item in merged if item.strip()}
    for item in override:
        key = item.strip().lower()
        if key and key not in seen:
            merged.append(item)
            seen.add(key)
    return merged


def merge_rules_configs(base: RulesConfig, override: RulesConfig) -> RulesConfig:
    """Merge an optional local/family rules overlay on top of a base ruleset.

    Override rules are evaluated first (before base rules and before browser fallback).
    """
    fallback = override.fallback if "fallback" in override.model_fields_set else base.fallback
    return RulesConfig(
        version=max(base.version, override.version),
        browsers=_merge_unique_strings(base.browsers, override.browsers),
        ignore_apps=_merge_unique_strings(base.ignore_apps, override.ignore_apps),
        rules=[*override.rules, *base.rules],
        fallback=fallback,
    )


def load_effective_rules(
    base_path: Path | None = None,
    override_path: Path | None = None,
    server_cache_path: Path | None = None,
) -> tuple[RulesConfig, bool]:
    """Load base rules (or bundled defaults) and optionally merge server & local overlays.

    Precedence (highest first): local override_path -> server_cache_path -> base.
    Returns (rules_config, override_loaded).
    """
    effective = load_rules(base_path) if base_path is not None else load_bundled_default_rules()
    override_loaded = False
    if server_cache_path is not None and server_cache_path.exists():
        server_overlay = load_rules(server_cache_path)
        effective = merge_rules_configs(effective, server_overlay)
        override_loaded = True
    if override_path is not None and override_path.exists():
        local_overlay = load_rules(override_path)
        effective = merge_rules_configs(effective, local_overlay)
        override_loaded = True
    return effective, override_loaded
