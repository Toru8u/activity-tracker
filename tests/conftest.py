"""Shared pytest fixtures for synthetic ActivityWatch API data and rules."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from activity_tracker.config import load_rules
from activity_tracker.models import RawEvent, RulesConfig
from activity_tracker.reducer import PrivacyReducer

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def rules_config() -> RulesConfig:
    return load_rules(FIXTURES_DIR / "rules_test.json")


@pytest.fixture
def reducer(rules_config: RulesConfig) -> PrivacyReducer:
    return PrivacyReducer(rules_config)


@pytest.fixture
def scenarios() -> dict[str, Any]:
    with (FIXTURES_DIR / "aw_events_scenarios.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture
def buckets_fixture() -> dict[str, Any]:
    with (FIXTURES_DIR / "aw_buckets.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture
def parse_events() -> Callable[[list[dict[str, Any]]], list[RawEvent]]:
    def _parse(raw_list: list[dict[str, Any]]) -> list[RawEvent]:
        return [RawEvent.model_validate(item) for item in raw_list]

    return _parse
