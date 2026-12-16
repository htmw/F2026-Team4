"""Geoapify as the places source: shaping, filtering, the key, caching, and the fallback."""

from __future__ import annotations

import pytest
import requests

from ingest import geoapify
from ingest.pipeline import resolve_places_source


def feature(osm_type="n", osm_id=1, lat=52.5, lon=13.4, **tags):
    raw = {"osm_type": osm_type, "osm_id": osm_id, "lat": lat, "lon": lon, **tags}
    return {
        "type": "Feature",
        "properties": {
            "lat": lat,
            "lon": lon,
            "datasource": {"sourcename": "openstreetmap", "raw": raw},
        },
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        return self.payload


class FakeGet:
    """Answers by category; records every call."""

    def __init__(self, by_category=None, status=200):
        self.by_category, self.status, self.calls = by_category or {}, status, []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        features = self.by_category.get(params["categories"], [])
        return FakeResponse({"type": "FeatureCollection", "features": features}, self.status)


BBOX = (52.47, 13.32, 52.56, 13.47)  # south, west, north, east


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("GEOAPIFY_API_KEY", "test-key")


def test_node_becomes_overpass_element():
    el = geoapify.to_element(feature("n", 42, name="Pergamonmuseum", tourism="museum", fee="yes"))
    assert el == {
        "type": "node",
        "id": 42,
        "lat": 52.5,
        "lon": 13.4,
        "tags": {"name": "Pergamonmuseum", "tourism": "museum", "fee": "yes"},
    }


def test_way_gets_a_centre_and_tags_become_strings():
    el = geoapify.to_element(feature("w", 7, name="Tiergarten", leisure="park", capacity=40))
    assert el["type"] == "way" and "lat" not in el
    assert el["center"] == {"lat": 52.5, "lon": 13.4}
    assert el["tags"]["capacity"] == "40"


def test_non_osm_results_are_skipped():
    f = feature(name="Somewhere")
    f["properties"]["datasource"] = {"sourcename": "whosonfirst", "raw": {"name": "Somewhere"}}
    assert geoapify.to_element(f) is None


def test_fetch_filters_like_overpass_and_dedupes(key, tmp_path):
    museum = feature("n", 1, name="Neues Museum", tourism="museum")
    get = FakeGet(
        {
            "entertainment.museum": [museum, feature("n", 2, tourism="museum")],  # no name: dropped
            "tourism.attraction": [museum],  # same place twice: kept once
            "catering.restaurant": [feature("n", 3, name="Borchardt", amenity="restaurant")],
            "catering.cafe": [feature("n", 4, name="Not a cafe", amenity="fast_food")],  # wrong tag
        }
    )
    wrapper = geoapify.fetch_places(
        ["sights", "food"], BBOX, tmp_path, "berlin", get=get, log=lambda *_: None
    )
    names = sorted(e["tags"]["name"] for e in wrapper["payload"]["elements"])
    assert names == ["Borchardt", "Neues Museum"]


def test_request_uses_header_key_box_and_centre_bias(key, tmp_path):
    get = FakeGet()
    geoapify.fetch_places(["nightlife"], BBOX, tmp_path, "berlin", get=get, log=lambda *_: None)
    call = get.calls[0]
    assert call["headers"]["x-api-key"] == "test-key"
    assert "apiKey" not in call["params"]  # the key never goes in the URL
    assert call["params"]["filter"] == "rect:13.32,52.47,13.47,52.56"
    assert call["params"]["bias"] == "proximity:13.395,52.515"
    assert call["params"]["limit"] == 500
    assert {c["params"]["categories"] for c in get.calls} == {
        "catering.bar",
        "catering.pub",
        "adult.nightclub",
    }


def test_transit_keeps_only_stop_nodes(key, tmp_path):
    get = FakeGet(
        {
            "public_transport.bus": [feature("n", 9, highway="bus_stop")],  # unnamed stops count
            "public_transport.train": [
                feature("w", 10, name="Hbf", railway="station")
            ],  # not a node
        }
    )
    wrapper = geoapify.fetch_places(
        ["transit_stops"], BBOX, tmp_path, "b", get=get, log=lambda *_: None
    )
    assert [e["id"] for e in wrapper["payload"]["elements"]] == [9]


def test_second_fetch_comes_from_the_cache(key, tmp_path):
    get = FakeGet({"catering.bar": [feature("n", 5, name="Bar", amenity="bar")]})
    geoapify.fetch_places(["nightlife"], BBOX, tmp_path, "b", get=get, log=lambda *_: None)
    calls = len(get.calls)
    again = geoapify.fetch_places(["nightlife"], BBOX, tmp_path, "b", get=get, log=lambda *_: None)
    assert len(get.calls) == calls
    assert again["payload"]["elements"][0]["tags"]["name"] == "Bar"


def test_no_key_and_http_errors_raise(monkeypatch, tmp_path):
    monkeypatch.delenv("GEOAPIFY_API_KEY", raising=False)
    with pytest.raises(geoapify.GeoapifyError):
        geoapify.fetch_places(["sights"], BBOX, tmp_path, "b", get=FakeGet(), log=lambda *_: None)
    monkeypatch.setenv("GEOAPIFY_API_KEY", "k")
    with pytest.raises(requests.HTTPError):
        geoapify.fetch_places(
            ["sights"], BBOX, tmp_path, "b", get=FakeGet(status=401), log=lambda *_: None
        )


def test_every_overpass_group_has_a_geoapify_mapping():
    from ingest.overpass import GROUPS as OVERPASS_GROUPS

    assert set(geoapify.GROUPS) == set(OVERPASS_GROUPS)


def test_source_choice(monkeypatch):
    monkeypatch.delenv("WANDERWISE_PLACES_SOURCE", raising=False)
    monkeypatch.delenv("GEOAPIFY_API_KEY", raising=False)
    assert resolve_places_source() == "overpass"
    monkeypatch.setenv("GEOAPIFY_API_KEY", "k")
    assert resolve_places_source() == "geoapify"
    monkeypatch.setenv("WANDERWISE_PLACES_SOURCE", "overpass")
    assert resolve_places_source() == "overpass"
    assert resolve_places_source("geoapify") == "geoapify"


# --- The whole pipeline with Geoapify as the source ------------------------------------

import json  # noqa: E402
from pathlib import Path  # noqa: E402

from ingest import pipeline  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ROME = {
    "name": "Rome",
    "lat": "41.8933",
    "lon": "12.4829",
    "boundingbox": ["41.6556", "42.1410", "12.2344", "12.8557"],
    "address": {"country_code": "it", "country": "Italy"},
    "display_name": "Rome, Lazio, Italy",
}


def _routing_get(geoapify_get):
    """Nominatim gets Rome; Geoapify gets the fake."""

    def get(url, params=None, headers=None, timeout=None):
        if "geoapify" in url:
            return geoapify_get(url, params=params, headers=headers, timeout=timeout)
        return FakeResponse([ROME])

    return get


def _run_rome(tmp_path, get, post):
    pipeline.run_city(
        "Rome, Italy",
        cache_dir=tmp_path / "cache",
        out_dir=tmp_path / "out",
        contracts_dir=ROOT / "contracts",
        groups=["sights"],
        slug="rome",
        matrix_top=0,
        get=get,
        post=post,
        sleep=lambda _: None,
        log=lambda _: None,
    )
    out = tmp_path / "out" / "rome"
    places = json.loads((out / "places.json").read_text(encoding="utf-8"))
    city = json.loads((out / "city.json").read_text(encoding="utf-8"))
    return [p["name"] for p in places], city


def _no_overpass(*args, **kwargs):
    raise AssertionError("Overpass must not be called when Geoapify works")


def test_pipeline_builds_places_from_geoapify(key, tmp_path):
    fake = FakeGet(
        {
            "entertainment.museum": [
                feature("n", 11, 41.8986, 12.4769, name="Pantheon", tourism="museum")
            ]
        }
    )
    names, city = _run_rome(tmp_path, _routing_get(fake), _no_overpass)
    assert names == ["Pantheon"]
    assert city["places_source"] == "geoapify"
    assert "Geoapify" in city["attribution"]


def test_pipeline_falls_back_to_overpass_when_geoapify_fails(key, tmp_path):
    overpass_answer = {
        "elements": [
            {
                "type": "node",
                "id": 12,
                "lat": 41.9,
                "lon": 12.48,
                "tags": {"name": "Galleria Borghese", "tourism": "museum"},
            }
        ]
    }

    def post(url, data=None, headers=None, timeout=None):
        return FakeResponse(overpass_answer)

    names, city = _run_rome(tmp_path, _routing_get(FakeGet(status=401)), post)
    assert names == ["Galleria Borghese"]
    assert city["places_source"] == "overpass"
