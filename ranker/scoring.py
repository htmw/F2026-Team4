"""Sprint 3 preference-aware and budget-aware scoring."""

from ranker.features import interests_touched


def preference_boost(place: dict, profile: dict) -> float:
    interests = interests_touched(place)
    weights = profile.get("interests", {})

    preference_match = max(
        (float(weights.get(i, 0.0)) for i in interests),
        default=0.0,
    )

    return 0.3 * preference_match


def budget_penalty(place: dict, profile: dict) -> float:
    budget = float(profile.get("budget", {}).get("total", 0.0))
    cost = float(place.get("cost", {}).get("amount", 0.0))

    return 0.5 * min(cost / budget, 1.0) if budget > 0 else (0.5 if cost > 0 else 0.0)


def enhanced_score(
    base_score: float,
    place: dict,
    profile: dict,
) -> float:
    return base_score + preference_boost(place, profile) - budget_penalty(place, profile)
