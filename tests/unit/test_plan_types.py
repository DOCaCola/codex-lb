from __future__ import annotations

import pytest

from app.core.plan_types import account_plan_matches_allowed, normalize_account_plan_type

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("plan", ["prolite", "promax"])
def test_pro_tiers_match_pro_model_plan_entitlement(plan):
    assert account_plan_matches_allowed(plan, frozenset({"pro"})) is True
    assert account_plan_matches_allowed(plan, frozenset({"plus"})) is False


def test_promax_is_a_recognized_account_plan():
    assert normalize_account_plan_type(" ProMax ") == "promax"


def test_unknown_plan_passes_when_explicitly_allowed():
    assert account_plan_matches_allowed("future_plan", frozenset({"future_plan", "plus"})) is True


def test_unknown_plan_matching_is_case_insensitive_and_trims_account_value():
    assert account_plan_matches_allowed(" Future_Plan ", frozenset({"future_plan"})) is True


def test_unknown_plan_blocked_when_not_explicitly_allowed():
    assert account_plan_matches_allowed("future_plan", frozenset({"plus"})) is False
