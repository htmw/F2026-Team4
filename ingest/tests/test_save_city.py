"""Saving a live-fetched city into data/cities/ (python -m ingest.save_city)."""

import json
import shutil

import pytest

from ingest import catalog
from ingest.save_city import aliases_for, main, save_city


@pytest.fixture
def live_berlin(tmp_path):
    """A folder shaped like what the website's live fetch writes to data/live/."""
    folder = tmp_path / "live" / "berlin-de"
    shutil.copytree(catalog.CITIES_DIR / "rome", folder)
    city = json.loads((folder / "city.json").read_text(encoding="utf-8"))
    city.update(key="berlin-de", name="Berlin", country="DE", country_name="Germany")
    city["aliases"] = ["Berlin"]
    (folder / "city.json").write_text(json.dumps(city), encoding="utf-8")
    destination = json.loads((folder / "destination.json").read_text(encoding="utf-8"))
    destination.update(name="Berlin", country="DE")
    (folder / "destination.json").write_text(json.dumps(destination), encoding="utf-8")
    return folder


def test_a_saved_city_is_found_by_every_usual_name_without_the_network(
    tmp_path, live_berlin, monkeypatch
):
    cities = tmp_path / "cities"
    asked = []

    def fetch(name):
        asked.append(name)
        return live_berlin

    folder = save_city("Berlin, Germany", cities_dir=cities, fetch=fetch)

    assert asked == ["Berlin, Germany"]
    assert folder == cities / "berlin"
    saved = json.loads((folder / "city.json").read_text(encoding="utf-8"))
    assert saved["key"] == "berlin"
    assert saved["aliases"] == ["Berlin", "Berlin, DE", "Berlin, Germany"]

    monkeypatch.setattr(catalog, "CITIES_DIR", cities)
    monkeypatch.setattr(catalog, "EXTRA_DIRS", [])
    monkeypatch.setattr(catalog, "fetch_live", lambda name: pytest.fail("no network"))
    for typed in ("Berlin", "berlin", "Berlin, Germany", "Berlin, DE"):
        city = catalog.load_city(typed)
        assert (city.source, city.key, city.name) == ("snapshot", "berlin", "Berlin"), typed


def test_saving_again_replaces_the_old_copy(tmp_path, live_berlin):
    cities = tmp_path / "cities"
    (cities / "berlin").mkdir(parents=True)
    (cities / "berlin" / "stale.json").write_text("{}", encoding="utf-8")

    save_city("Berlin", cities_dir=cities, fetch=lambda name: live_berlin)

    assert not (cities / "berlin" / "stale.json").exists()
    assert (cities / "berlin" / "places.json").exists()


def test_aliases_keep_what_was_typed_and_skip_repeats():
    city = {"name": "Paris", "country": "FR", "country_name": "France", "aliases": ["Paris"]}
    assert aliases_for(city, " Paris, Ile-de-France ") == [
        "Paris",
        "Paris, FR",
        "Paris, France",
        "Paris, Ile-de-France",
    ]
    assert aliases_for({"name": "Nowhere"}, "Nowhere") == ["Nowhere"]


def test_one_failing_city_does_not_stop_the_others(monkeypatch, capsys):
    saved = []

    def fake_save(name):
        if name == "Atlantis":
            raise catalog.CityFetchFailed("Could not reach OpenStreetMap")
        saved.append(name)
        raise SystemExit("stop before reading a real folder")

    monkeypatch.setattr("ingest.save_city.save_city", fake_save)
    with pytest.raises(SystemExit):
        main(["Atlantis", "Berlin"])
    assert saved == ["Berlin"]
    assert "FAILED: Could not reach OpenStreetMap" in capsys.readouterr().out