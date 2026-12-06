"""Tests for routed walking times (optimizer.routing, TS-09). No test reaches a real server."""

from copy import deepcopy

import pytest
import requests

from api.contracts import validate
from optimizer import routing
from optimizer.routing import ESTIMATES_WARNING, TRANSIT_ONLY_WARNING, route_itinerary
from optimizer.tests.test_scheduler import PROFILE, make_place, run


def three_stops(lat_step=0.005):
    """Three museums about 550 m apart in a row: two estimated walks of about 10 minutes."""
    places = []
    for i in range(3):
        place = make_place(f"m{i}")
        place["lat"] = 38.72 + i * lat_step
        places.append(place)
    return places


def plan(places, profile=PROFILE):
    itinerary = run(places, profile=profile)
    assert ESTIMATES_WARNING in itinerary["warnings"]
    return itinerary


def fixed_table(minutes_between):
    """A fake OSRM: the same routed minutes between any two different stops."""
    def table(points):
        n = len(points)
        return [[0 if i == j else minutes_between for j in range(n)] for i in range(n)]
    return table


def walks(itinerary):
    return [
        item["travel_from_prev"]["minutes"]
        for day in itinerary["days"] for item in day["items"]
        if item["travel_from_prev"]["mode"] == "walk"
    ]


def test_routed_walks_replace_the_estimates_and_the_day_is_retimed():
    places = three_stops()
    itinerary = plan(places)
    before = [i["start"] for i in itinerary["days"][0]["items"]]

    route_itinerary(itinerary, {p["id"]: p for p in places}, PROFILE, table=fixed_table(4))

    assert walks(itinerary) == [4, 4]
    after = [i["start"] for i in itinerary["days"][0]["items"]]
    assert after[0] == before[0]
    assert after[1] < before[1]  # a shorter real walk brings the next stop forward
    assert itinerary["totals"]["walking_minutes"] == 8
    assert ESTIMATES_WARNING not in itinerary["warnings"]
    assert validate("itinerary", itinerary) == []


def test_osrm_down_leaves_the_plan_exactly_as_it_was():
    places = three_stops()
    itinerary = plan(places)
    untouched = deepcopy(itinerary)

    route_itinerary(itinerary, {p["id"]: p for p in places}, PROFILE, table=lambda pts: None)

    assert itinerary == untouched


def test_a_routed_walk_over_the_limit_keeps_the_estimates_for_that_day():
    places = three_stops()
    itinerary = plan(places)
    untouched = deepcopy(itinerary)

    route_itinerary(itinerary, {p["id"]: p for p in places}, PROFILE, table=fixed_table(25))

    assert itinerary["days"] == untouched["days"]
    assert ESTIMATES_WARNING in itinerary["warnings"]


def test_a_routed_walk_that_would_miss_closing_time_keeps_the_estimates():
    places = three_stops()
    profile = deepcopy(PROFILE)
    profile["max_walk_minutes"] = 200
    profile["daily_active_hours"] = 12  # so only the opening hours can rule it out
    itinerary = plan(places, profile)
    untouched = deepcopy(itinerary)

    # 200-minute real walks: the second museum ends 14:35, the third would start 18:10,
    # after it closes at 18:00.
    route_itinerary(itinerary, {p["id"]: p for p in places}, profile, table=fixed_table(200))

    assert itinerary["days"] == untouched["days"]


def test_transit_stays_an_estimate_and_the_warning_says_so():
    places = three_stops()
    itinerary = plan(places)
    itinerary["days"][0]["items"][2]["travel_from_prev"]["mode"] = "transit"

    route_itinerary(itinerary, {p["id"]: p for p in places}, PROFILE, table=fixed_table(4))

    assert TRANSIT_ONLY_WARNING in itinerary["warnings"]
    assert ESTIMATES_WARNING not in itinerary["warnings"]


def test_routing_is_off_in_tests_unless_a_table_is_given():
    places = three_stops()
    itinerary = plan(places)
    untouched = deepcopy(itinerary)

    route_itinerary(itinerary, {p["id"]: p for p in places}, PROFILE)

    assert itinerary == untouched


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


@pytest.fixture
def fresh_cache():
    routing.osrm_table.cache_clear()
    yield
    routing.osrm_table.cache_clear()


POINTS = ((38.720, -9.14), (38.725, -9.14))  # about 556 m apart


def test_osrm_answer_becomes_minutes(monkeypatch, fresh_cache):
    asked = {}

    def get(url, params, timeout):
        asked.update(url=url, params=params, timeout=timeout)
        return FakeResponse({"code": "Ok", "durations": [[0, 480], [470, 0]]})

    monkeypatch.setattr(routing.requests, "get", get)

    assert routing.osrm_table(POINTS) == [[0, 8.0], [470 / 60, 0]]
    assert asked["url"].endswith("/table/v1/walking/-9.14,38.72;-9.14,38.725")
    assert asked["params"] == {"annotations": "duration"}
    assert asked["timeout"] == routing.TIMEOUT_SECONDS


def test_car_speed_answers_are_rejected(monkeypatch, fresh_cache):
    # 556 m in 20 seconds is 100 km/h: the server is not routing on foot.
    monkeypatch.setattr(
        routing.requests, "get",
        lambda url, params, timeout: FakeResponse({"code": "Ok", "durations": [[0, 20], [20, 0]]}),
    )

    assert routing.osrm_table(POINTS) is None


@pytest.mark.parametrize("failure", [
    requests.ConnectionError("down"),
    requests.Timeout("slow"),
    FakeResponse({}, status=503),
    FakeResponse({"code": "InvalidQuery"}),
])
def test_an_unreachable_or_failing_server_gives_no_table(monkeypatch, fresh_cache, failure):
    def get(url, params, timeout):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(routing.requests, "get", get)

    assert routing.osrm_table(POINTS) is None


def test_a_failing_server_is_asked_only_once_per_plan():
    places = three_stops() + [make_place(f"d2-{i}") for i in range(3)]
    for i, place in enumerate(places[3:]):
        place["lat"] = 38.72 + i * 0.005
    itinerary = run(places, dates=["2026-10-19", "2026-10-20"])
    calls = []

    def down(points):
        calls.append(points)
        return None

    route_itinerary(itinerary, {p["id"]: p for p in places}, PROFILE, table=down)

    assert len(calls) == 1
