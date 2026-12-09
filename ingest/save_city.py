"""Save cities into data/cities/ so the app plans them without reaching OpenStreetMap.

    uv run python -m ingest.save_city "Berlin, Germany" "Paris, France"

Each city is fetched the way the website fetches a new city (OpenStreetMap places,
Wikipedia text, bus stops), then copied to data/cities/<city>/ with the names a traveler
may type ("Berlin", "Berlin, DE", "Berlin, Germany") so the website finds it. A saved city
loads at once and keeps working when the deployed server cannot reach OpenStreetMap; commit
the folder to ship it. Run it again to refresh a city.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import catalog
from .cache import slugify


def aliases_for(city: dict, typed: str) -> list[str]:
    """The names a traveler may type for this city, without repeats."""
    name = city["name"]
    found = [
        name,
        f"{name}, {city.get('country', '')}",
        f"{name}, {city.get('country_name', '')}",
        typed.strip(),
        *city.get("aliases", []),
    ]
    out: list[str] = []
    for alias in found:
        alias = alias.strip().strip(",").strip()
        if alias and alias not in out:
            out.append(alias)
    return out


def save_city(typed: str, cities_dir: Path | None = None, fetch=None) -> Path:
    """Fetch `typed` from OpenStreetMap and save it as a city in the repo. Returns its folder."""
    cities_dir = Path(cities_dir or catalog.CITIES_DIR)
    live = (fetch or catalog.fetch_live)(typed)
    city = json.loads((live / "city.json").read_text(encoding="utf-8"))
    key = slugify(city["name"])
    target = cities_dir / key
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(live, target)
    city["key"] = key
    city["aliases"] = aliases_for(city, typed)
    (target / "city.json").write_text(
        json.dumps(city, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return target


def main(argv: list[str] | None = None) -> int:
    names = sys.argv[1:] if argv is None else argv
    if not names:
        print(__doc__)
        return 2
    failed = []
    for typed in names:
        print(f"Fetching {typed} ...", flush=True)
        try:
            folder = save_city(typed)
        except (catalog.CityNotAvailable, catalog.CityFetchFailed) as exc:
            print(f"  FAILED: {exc}")
            failed.append(typed)
            continue
        city = json.loads((folder / "city.json").read_text(encoding="utf-8"))
        print(f"  saved {city['places']} places in {folder}")
    if failed:
        print("Not saved:", ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())