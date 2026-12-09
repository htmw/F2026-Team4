"""Cities with no committed data are fetched live from OpenStreetMap (faked here)."""

from __future__ import annotations

import json
import os
import re
import time

import pytest
import requests
from fastapi.testclient import TestClient

from api.main import app
from ingest import catalog
from ingest.describe import WIKIDATA_API, WIKIPEDIA_API
from ingest.overpass import CONNECT_TIMEOUT, ENDPOINTS, LIVE_TIMEOUT

PORTO = {
    "name": "Porto",
    "display_name": "Porto, Portugal",
    "addresstype": "city",
    "lat": "41.1494",
    "lon": "-8.6107",
    "boundingbox": ["41.1383", "41.1859", "-8.6912", "-8.5526"],
    "address": {"country_code": "pt", "country": "Portugal"},
}
PORTUGAL = {
    **PORTO,
    "name": "Portugal",
    "addresstype": "country",
    "boundingbox": ["36.96", "42.15", "-9.52", "-6.19"],
}
JAPAN = {
    **PORTO,
    "name": "Japan",
    "addresstype": "country",
    "boundingbox": ["20.21", "45.71", "122.71", "154.21"],
    "address": {"country_code": "jp", "country": "Japan"},
}
DELHI = {
    **PORTO,
    "name": "Delhi",
    "addresstype": "state",
    "boundingbox": ["28.40", "28.88", "76.84", "77.35"],
    "address": {"country_code": "in", "country": "India"},
}
TOWER = {
    "type": "node",
    "id": 1,
    "lat": 41.1458,
    "lon": -8.6110,
    "tags": {"name": "Torre dos Clérigos", "tourism": "attraction", "wikidata": "Q1145985",
             "website": "https://www.torredosclerigos.pt", "phone": "+351 22 014 5489"},
}


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self.payload


@pytest.fixture
def osm(tmp_path, monkeypatch):
    """Live fetching on, with a fake OpenStreetMap. Returns the Overpass queries sent."""
    queries = []
    monkeypatch.setenv("WANDERWISE_LIVE_INGEST", "1")
    monkeypatch.setattr(catalog, "LIVE_DIR", tmp_path / "live")
    monkeypatch.setattr(catalog, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("ingest.overpass.time.sleep", lambda s: None)

    def nominatim(url, params, **kw):
        if url == WIKIDATA_API:
            return FakeResponse({"entities": {
                "Q1145985": {"sitelinks": {"enwiki": {"title": "Clérigos Church"}}},
            }})
        if url == WIKIPEDIA_API:
            return FakeResponse({"query": {"pages": {"1": {
                "title": "Clérigos Church",
                "extract": "The Clérigos Church is a Baroque church in Porto. Its tower can "
                "be seen from various points of the city.",
            }}}})
        if params.get("featureType") == "settlement":  # what a plan is built from
            found = {"porto": [PORTO], "portugal": [PORTUGAL], "delhi": [DELHI]}
        else:  # the open search, only to name what a non-city is
            found = {"japan": [JAPAN]}
        return FakeResponse(found.get(params["q"].lower(), []))

    def overpass(url, data, **kw):
        queries.append(data["data"])
        return FakeResponse({"elements": [TOWER]})

    monkeypatch.setattr(catalog, "http_get", nominatim)
    monkeypatch.setattr(catalog, "http_post", overpass)
    return queries


def plan(city):
    profile = json.loads((catalog.ROOT / "fixtures" / "sample.profile.json").read_text())
    body = {"profile": profile, "destination": {"name": city},
            "start_date": "2026-11-10", "end_date": "2026-11-10"}
    return TestClient(app).post("/plan", json=body)


def test_new_city_is_fetched_once_and_kept(osm):
    city = catalog.load_city("Porto")
    catalog.load_city("Porto")

    assert city.source == "live"
    assert city.destination["country"] == "PT"
    assert [p["name"] for p in city.places] == ["Torre dos Clérigos"]
    assert len(osm) == 1, "one Overpass query, and the second request reads the saved folder"


def test_plan_for_a_live_city(osm):
    resp = plan("Porto")

    assert resp.status_code == 200, resp.text
    item = resp.json()["days"][0]["items"][0]
    assert item["name"] == "Torre dos Clérigos"
    assert item["description"].startswith("The Clérigos Church is a Baroque church")
    assert item["description_source"] == "wikipedia"
    assert item["website"] == "https://www.torredosclerigos.pt"


def test_a_live_city_is_shown_with_its_own_name_and_currency(osm, monkeypatch):
    india = {**PORTO, "name": "Karimnagar", "address": {"country_code": "in", "country": "India"}}
    monkeypatch.setattr(catalog, "http_get", lambda *a, **kw: FakeResponse([india]))
    itinerary = plan("karimnagar").json()

    assert itinerary["destination"]["name"] == "Karimnagar, India"
    assert itinerary["totals"]["currency"] == "INR"


def test_a_country_is_not_a_city_but_a_city_state_is(osm):
    assert catalog.load_city("Delhi").source == "live", "a city-state is a city"
    with pytest.raises(catalog.CityNotAvailable, match="country, not a city"):
        catalog.load_city("Portugal")


def test_a_name_openstreetmap_does_not_know(osm):
    assert plan("Atlantisville").status_code == 422


def test_openstreetmap_down_is_a_503(osm, monkeypatch):
    monkeypatch.setattr(catalog, "http_get", lambda *a, **kw: FakeResponse([], status=503))

    assert plan("Porto").status_code == 503


def test_rome_and_lisbon_are_never_fetched(osm):
    assert catalog.load_city("Rome").source == "snapshot"
    assert catalog.load_city("Lisbon").source == "fixture"
    assert osm == []


def test_a_hanging_server_does_not_keep_the_traveler_waiting(osm, monkeypatch):
    tried = []

    def hangs(url, data, timeout, **kw):
        tried.append((url, timeout))
        raise requests.Timeout("no answer")

    monkeypatch.setattr(catalog, "http_post", hangs)

    assert plan("Porto").status_code == 503
    backups = [(url, (CONNECT_TIMEOUT, LIVE_TIMEOUT)) for url in ENDPOINTS[1:]]
    assert tried == [(ENDPOINTS[0], LIVE_TIMEOUT)] * 3 + backups, (
        "three tries of the main server, one of each backup, then a clear 503"
    )


def test_a_busy_main_server_is_tried_again_before_the_backup(osm, monkeypatch):
    tried = []

    def busy_once(url, data, **kw):
        tried.append(url)
        if len(tried) == 1:
            return FakeResponse({}, status=502)
        return FakeResponse({"elements": [TOWER]})

    monkeypatch.setattr(catalog, "http_post", busy_once)

    assert plan("Porto").status_code == 200
    assert tried == [ENDPOINTS[0], ENDPOINTS[0]]


def test_a_city_too_dense_for_one_query_is_fetched_smaller(osm, monkeypatch):
    boxes = []

    def gives_up_on_the_big_box(url, data, **kw):
        boxes.append(data["data"])
        if len(boxes) == 1:
            return FakeResponse({}, status=504)
        return FakeResponse({"elements": [TOWER]})

    monkeypatch.setattr(catalog, "http_post", gives_up_on_the_big_box)

    assert plan("Porto").status_code == 200
    assert len(boxes) == 2, "no second try of the same heavy query"
    first, second = (_height(query) for query in boxes)
    assert second == pytest.approx(first / 2), "the same query for half the distance"


def _height(query):
    south, _, north, _ = map(float, re.search(r"\(([-\d.,]+)\)", query).group(1).split(","))
    return north - south


def _age_saved_porto(days):
    saved = catalog.LIVE_DIR / "porto-pt" / "places.json"
    old = time.time() - days * 86400
    os.utime(saved, (old, old))


def test_a_city_older_than_a_month_is_fetched_again(osm):
    catalog.load_city("Porto")
    _age_saved_porto(31)
    catalog.load_city("Porto")

    assert len(osm) == 2, "fetched again, not read back from the raw cache"


def test_an_old_city_is_still_served_when_openstreetmap_is_down(osm, monkeypatch):
    catalog.load_city("Porto")
    _age_saved_porto(31)
    monkeypatch.setattr(catalog, "http_post", lambda *a, **kw: FakeResponse({}, status=502))

    assert [p["name"] for p in catalog.load_city("Porto").places] == ["Torre dos Clérigos"]


def test_an_empty_refresh_keeps_the_old_city(osm, monkeypatch):
    catalog.load_city("Porto")
    _age_saved_porto(31)
    monkeypatch.setattr(catalog, "http_post", lambda *a, **kw: FakeResponse({"elements": []}))

    assert [p["name"] for p in catalog.load_city("Porto").places] == ["Torre dos Clérigos"]
    assert not (catalog.LIVE_DIR / ".incoming" / "porto-pt").exists()


def test_lisbon_is_shown_with_its_country_name():
    assert plan("Lisbon").json()["destination"]["name"] == "Lisbon, Portugal"


def test_a_restaurant_gets_a_typical_price_marked_as_an_estimate(osm, monkeypatch):
    restaurant = {
        "type": "node",
        "id": 2,
        "lat": 41.1460,
        "lon": -8.6112,
        "tags": {"name": "Café Santiago", "amenity": "restaurant"},
    }
    monkeypatch.setattr(
        catalog, "http_post", lambda *a, **kw: FakeResponse({"elements": [restaurant]})
    )
    place = catalog.load_city("Porto").places[0]
    assert place["cost"] == {"amount": 25.0, "currency": "EUR", "confidence": "inferred"}
    assert plan("Porto").json()["days"][0]["items"][0]["cost"] == 25.0


def test_a_country_typed_as_a_city_is_named_as_a_country(osm):
    resp = plan("japan")

    assert resp.status_code == 422
    assert "'japan' is a country, not a city" in resp.json()["detail"]["destination_errors"][0]
    assert osm == [], "never fetched"


def test_the_walk_to_the_nearest_bus_stop_is_saved_with_the_city(osm, monkeypatch):
    stop = {"type": "node", "id": 3, "lat": 41.1458, "lon": -8.6122,
            "tags": {"highway": "bus_stop", "name": "Clérigos"}}  # about 100 m west
    monkeypatch.setattr(
        catalog, "http_post", lambda *a, **kw: FakeResponse({"elements": [TOWER, stop]})
    )
    city = catalog.load_city("Porto")

    walks = json.loads((city.path / "stop_walks.json").read_text())
    assert [p["name"] for p in city.places] == ["Torre dos Clérigos"], "a stop is not a sight"
    assert walks["osm:node/1"] == pytest.approx(2.0, abs=0.5)


def test_a_famous_place_is_described_from_wikipedia(osm):
    city = catalog.load_city("Porto")

    about = catalog.description_of("osm:node/1")
    assert about["text"] == ("The Clérigos Church is a Baroque church in Porto. Its tower can "
                             "be seen from various points of the city.")
    assert about["source"] == "wikipedia"
    assert (city.path / "descriptions.json").exists()


def test_wikipedia_down_still_gives_every_place_a_line(osm, monkeypatch):
    def no_wikipedia(url, params, **kw):
        if url in (WIKIDATA_API, WIKIPEDIA_API):
            raise requests.ConnectionError("down")
        return FakeResponse([PORTO])

    monkeypatch.setattr(catalog, "http_get", no_wikipedia)
    catalog.load_city("Porto")

    about = catalog.description_of("osm:node/1")
    assert (about["text"], about["source"]) == ("Landmark.", "openstreetmap")
