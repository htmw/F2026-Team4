"""Tests for the city catalog the API reads places from."""

import json
from pathlib import Path

import pytest
import requests

from ingest import catalog
from ingest.to_place import make_validator

ROOT = Path(__file__).resolve().parents[2]


def _hours():
    hours = {d: [["09:00", "18:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    hours["confidence"] = "inferred"
    return hours


def _write_city(base: Path, key: str, name: str, aliases=(), n=3, country="IT", country_name=""):
    d = base / key
    d.mkdir(parents=True)
    places = [
        {
            "id": f"osm:node/{i}",
            "name": f"{name} place {i}",
            "lat": 41.9 + i * 0.001,
            "lon": 12.5,
            "categories": ["museum"],
            "typical_duration_minutes": 60,
            "cost": {"amount": 0.0, "currency": "EUR", "confidence": "unknown"},
            "hours": _hours(),
            "source": "osm",
        }
        for i in range(n)
    ]
    (d / "places.json").write_text(json.dumps(places), encoding="utf-8")
    (d / "destination.json").write_text(
        json.dumps({"name": name, "country": country, "lat": 41.9, "lon": 12.5}), encoding="utf-8"
    )
    meta = {"key": key, "name": name, "country": country, "aliases": list(aliases)}
    if country_name:
        meta["country_name"] = country_name
    (d / "city.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    cities, out = tmp_path / "cities", tmp_path / "out"
    cities.mkdir()
    out.mkdir()
    monkeypatch.setattr(catalog, "CITIES_DIR", cities)
    monkeypatch.setattr(catalog, "EXTRA_DIRS", [])
    return cities, out


@pytest.mark.parametrize("name", ["Rome", "rome", "Rome, Italy", "ROMA", "  roma "])
def test_snapshot_found_by_name_alias_or_city_country(dirs, name):
    cities, _ = dirs
    _write_city(cities, "rome", "Rome", aliases=["Roma", "Rome, Italy"])
    city = catalog.load_city(name)

    assert city.key == "rome"
    assert city.source == "snapshot"
    assert city.destination["country"] == "IT"
    assert len(city.places) == 3


@pytest.mark.parametrize("name", ["Rome, IT", "Rome, Lazio, Italy", "Roma, Italy"])
def test_city_with_its_own_country_is_accepted(dirs, name):
    cities, _ = dirs
    _write_city(cities, "rome", "Rome", aliases=["Roma"], country_name="Italy")

    assert catalog.load_city(name).key == "rome"


@pytest.mark.parametrize("name", ["Rome, Georgia", "Roma, Texas", "Rome, NY"])
def test_a_namesake_in_another_country_is_not_rome(dirs, name):
    cities, _ = dirs
    _write_city(cities, "rome", "Rome", aliases=["Roma", "Rome, Italy"])

    with pytest.raises(catalog.CityNotAvailable, match="No place data"):
        catalog.load_city(name)


def test_an_alias_with_a_region_counts_as_that_region(dirs):
    # Snapshots built before country_name existed still carry "Rome, Italy" as an alias.
    cities, _ = dirs
    _write_city(cities, "rome", "Rome", aliases=["Roma", "Rome, Italy"], country="")

    assert catalog.load_city("Roma, Italy").key == "rome"


@pytest.mark.parametrize("name", ["", "   ", None, ","])
def test_a_missing_name_is_rejected_with_the_cities_that_work(dirs, name):
    with pytest.raises(catalog.CityNotAvailable, match="no name.*Lisbon"):
        catalog.load_city(name)


def test_fixture_has_a_country(dirs):
    city = catalog.load_city("Lisbon, Portugal")

    assert city.destination["country"] == "PT"
    with pytest.raises(catalog.CityNotAvailable):
        catalog.load_city("Lisbon, Ohio")


def test_committed_data_beats_a_local_run_of_the_same_city(dirs, monkeypatch):
    _, out = dirs
    _write_city(out, "lisbon", "Lisbon", aliases=["Lisboa"])
    monkeypatch.setattr(catalog, "EXTRA_DIRS", [out])

    assert catalog.load_city("Lisbon").source == "fixture"
    # A local run can still add a city nobody committed.
    _write_city(out, "porto", "Porto")
    assert catalog.load_city("Porto").source == "local"


def test_a_local_run_of_a_committed_city_is_not_listed_twice(dirs, monkeypatch):
    cities, out = dirs
    _write_city(cities, "rome", "Rome", aliases=["Roma"], country_name="Italy")
    _write_city(out, "rome-italy", "Rome", aliases=["Rome, Italy"])
    _write_city(out, "lisbon-portugal", "Lisbon", aliases=["Lisbon, Portugal"])
    _write_city(out, "porto-portugal", "Porto", aliases=["Porto, Portugal"])
    monkeypatch.setattr(catalog, "EXTRA_DIRS", [out])

    listed = [(c["name"], c["source"]) for c in catalog.available_cities()]

    assert listed == [("Rome", "snapshot"), ("Lisbon", "fixture"), ("Porto", "local")]
    assert catalog.load_city("Rome, Italy").source == "snapshot"


def test_local_runs_are_ignored_unless_asked_for(dirs, monkeypatch):
    _, out = dirs
    _write_city(out, "porto-portugal", "Porto", aliases=["Porto, Portugal"])

    with pytest.raises(catalog.CityNotAvailable):
        catalog.load_city("Porto")

    monkeypatch.setattr(catalog, "EXTRA_DIRS", [out])
    city = catalog.load_city("Porto")

    assert city.source == "local"
    assert city.name == "Porto"


def test_snapshot_beats_local_output_for_the_same_city(dirs, monkeypatch):
    cities, out = dirs
    _write_city(cities, "rome", "Rome")
    _write_city(out, "rome", "Rome", n=1)
    monkeypatch.setattr(catalog, "EXTRA_DIRS", [out])

    assert catalog.load_city("Rome").source == "snapshot"


def test_fixture_city_still_works(dirs):
    city = catalog.load_city("Lisbon")

    assert city.source == "fixture"
    assert city.places[0]["id"].startswith("fixture:")
    assert 38.6 < city.destination["lat"] < 38.8


def test_unknown_city_says_which_cities_work(dirs):
    cities, _ = dirs
    _write_city(cities, "rome", "Rome")

    with pytest.raises(catalog.CityNotAvailable, match="New York.*Rome.*Lisbon"):
        catalog.load_city("New York")


def test_available_cities_lists_each_city_once(dirs, monkeypatch):
    cities, out = dirs
    _write_city(cities, "rome", "Rome")
    _write_city(out, "rome", "Rome")
    monkeypatch.setattr(catalog, "EXTRA_DIRS", [out])

    listed = catalog.available_cities()

    assert [c["key"] for c in listed] == ["rome", "lisbon"]
    assert listed[0]["source"] == "snapshot"


def test_travel_legs_cover_every_ordered_pair(dirs):
    cities, _ = dirs
    _write_city(cities, "rome", "Rome", n=4)
    places = catalog.load_places("Rome")

    legs = catalog.travel_legs(places, max_walk_minutes=15)

    assert len(legs) == 12
    assert {leg["mode"] for leg in legs.values()} == {"walk"}


def test_committed_snapshots_are_valid_places():
    """Every snapshot in data/cities must pass the Place contract and carry its metadata."""
    validator = make_validator(ROOT / "contracts" / "place.schema.json")
    for city_dir in sorted((ROOT / "data" / "cities").glob("*/")):
        places = json.loads((city_dir / "places.json").read_text(encoding="utf-8"))
        assert places, f"{city_dir.name}: empty snapshot"
        assert (city_dir / "destination.json").exists()
        assert (city_dir / "city.json").exists()
        ids = [p["id"] for p in places]
        assert len(ids) == len(set(ids)), f"{city_dir.name}: duplicate ids"
        for place in places:
            errors = list(validator.iter_errors(place))
            assert not errors, f"{city_dir.name} {place['id']}: {errors[0].message}"


def test_trip_weather_is_off_in_tests_and_never_breaks_a_plan(monkeypatch, tmp_path):
    assert catalog.trip_weather(41.9, 12.5, "2026-11-09", "2026-11-10") == {}

    monkeypatch.setenv("WANDERWISE_WEATHER", "1")
    monkeypatch.setattr(catalog, "CACHE_DIR", tmp_path)

    def down(*a, **kw):
        raise requests.ConnectionError("no forecast service")

    monkeypatch.setattr(catalog, "weather_get", down)
    assert catalog.trip_weather(41.9, 12.5, "2026-11-09", "2026-11-10") == {}


def test_trip_weather_gives_each_day_its_forecast(monkeypatch, tmp_path):
    payload = {"daily": {
        "time": ["2026-11-09", "2026-11-10"], "weather_code": [1, 63],
        "precipitation_probability_max": [10, 85], "precipitation_sum": [0.0, 7.4],
        "temperature_2m_max": [18.2, 15.1], "temperature_2m_min": [10.1, 11.3],
    }}

    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return payload

    monkeypatch.setenv("WANDERWISE_WEATHER", "1")
    monkeypatch.setattr(catalog, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(catalog, "weather_get", lambda *a, **kw: Answer())
    out = catalog.trip_weather(41.9, 12.5, "2026-11-09", "2026-11-10")

    assert out["2026-11-09"]["summary"] == "Sunny" and not out["2026-11-09"]["rainy"]
    assert out["2026-11-10"]["summary"] == "Rain likely" and out["2026-11-10"]["rainy"]


def test_saved_wikipedia_text_is_shown_without_its_pronunciation():
    """Rome was saved with "The Colosseum ( KOL-ə-SEE-əm; ...) is"; it loads without it."""
    rome = catalog.load_city("Rome")
    texts = [catalog.description_of(p["id"]) for p in rome.places]
    wiki = [d["text"] for d in texts if d and d["source"] == "wikipedia"]
    assert wiki, "Rome has Wikipedia descriptions"
    assert not [t for t in wiki if "ə" in t or "pronunc" in t.lower()]
    colosseum = next(t for t in wiki if t.startswith("The Colosseum"))
    assert colosseum.startswith("The Colosseum (Italian: Colosseo) is ")


def test_berlin_is_saved_in_the_repo_so_it_plans_without_the_network():
    """Live on Render every new city failed: Berlin (the User Manual's example) is saved."""
    for typed in ("Berlin", "Berlin, Germany", "berlin"):
        city = catalog.load_city(typed)
        assert city.source == "snapshot" and city.name == "Berlin", typed
    assert len(catalog.load_city("Berlin").places) > 1000


def test_lookup_failure_says_why(monkeypatch, tmp_path):
    monkeypatch.setenv("WANDERWISE_LIVE_INGEST", "1")
    monkeypatch.setattr(catalog, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(catalog, "LIVE_DIR", tmp_path / "live")

    def down(*a, **kw):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(catalog, "http_get", down)
    reason = r"look up 'Atlantis Town' \(ConnectionError\)"
    with pytest.raises(catalog.CityFetchFailed, match=reason):
        catalog.load_city("Atlantis Town")
