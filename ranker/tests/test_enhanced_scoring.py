"""Tests for Sprint 3 ranking enhancements."""

import pytest

from ranker.features import feature_names
from ranker.scoring import (
    budget_penalty,
    enhanced_score,
    preference_boost,
)


def test_strong_preference_match():
    place = {"categories": ["gallery"]}
    profile = {"interests": {"art": 1.0}}

    assert preference_boost(place, profile) == pytest.approx(0.3)


def test_partial_preference_match():
    place = {"categories": ["gallery"]}
    profile = {"interests": {"art": 0.5}}

    assert preference_boost(place, profile) == pytest.approx(0.15)


def test_no_preference_match():
    place = {"categories": ["gallery"]}
    profile = {"interests": {"food": 1.0}}

    assert preference_boost(place, profile) == 0.0


def test_free_attraction():
    place = {"cost": {"amount": 0}}
    profile = {"budget": {"total": 50}}

    assert budget_penalty(place, profile) == 0.0


def test_low_budget_penalty():
    place = {"cost": {"amount": 20}}
    profile = {"budget": {"total": 50}}

    assert budget_penalty(place, profile) == pytest.approx(0.2)


def test_high_budget_penalty():
    place = {"cost": {"amount": 20}}
    profile = {"budget": {"total": 1000}}

    assert budget_penalty(place, profile) == pytest.approx(0.01)


def test_zero_budget():
    place = {"cost": {"amount": 20}}
    profile = {"budget": {"total": 0}}

    assert budget_penalty(place, profile) == pytest.approx(0.5)


def test_budget_penalty_cap():
    place = {"cost": {"amount": 100}}
    profile = {"budget": {"total": 50}}

    assert budget_penalty(place, profile) == pytest.approx(0.5)


def test_combined_enhanced_score():
    place = {
        "categories": ["gallery"],
        "cost": {"amount": 10},
    }

    profile = {
        "interests": {"art": 1.0},
        "budget": {"total": 100},
    }

    assert enhanced_score(1.5, place, profile) == pytest.approx(1.75)


def test_feature_compatibility():
    assert len(feature_names()) == 11
