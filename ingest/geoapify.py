"""Places for a bounding box from Geoapify, shaped like an Overpass answer.

The public Overpass servers refuse shared cloud hosts (overpass-api.de banned Render's
addresses in December 2026). Geoapify serves the same OpenStreetMap data through a keyed API,
and each result carries the place's original OSM tags (`datasource.raw`). So this module asks
Geoapify for each query group and turns every result back into the element Overpass would have
returned ({type, id, lat/lon or center, tags}). Everything after the fetch (build_place, the
travel matrix, descriptions) stays the same.

Two differences from Overpass, both deliberate:
- Geoapify returns at most 500 places per request and cannot page past that, so every request
  asks for the 500 closest to the middle of the box. That is far more than a trip can use.
- Geoapify has no category for named squares, so `public_spaces` only brings fountains.

GEOAPIFY_API_KEY holds the key. It is sent in the x-api-key header, never in the URL, so it
does not end up in logs. Free plan: 3,000 credits a day, one credit per 20 places returned.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import requests

from .cache import load_cached, store

GEOAPIFY_URL = "https://api.geoapify.com/v2/places"
PAGE_LIMIT = 500  # Geoapify's maximum; offset does not page past it.
TIMEOUT = 30
ATTRIBUTION = "Places via Geoapify (https://www.geoapify.com/)"
USER_AGENT = "Wanderwise-Travel-Recommender/1.0 (OpenStreetMap data ingestion)"


class GeoapifyError(RuntimeError):
    """Geoapify could not be used: no key, or an answer that is not a place list."""


def _named(tags: dict) -> bool:
    return bool(tags.get("name"))


_STOP_RAILWAY = {"station", "halt", "tram_stop", "subway_entrance"}

# Group -> (one request per Geoapify category, the Overpass filter applied to the OSM tags).
# The filters repeat ingest/overpass.py GROUPS, because a Geoapify category is wider than
# the Overpass query (tourism.sights also brings castles, which belong to "historic").
GROUPS: dict[str, tuple[list[str], Callable[[dict, str], bool]]] = {
    "sights": (
        ["tourism.attraction", "entertainment.museum", "entertainment.culture.gallery"],
        lambda t, _: (
            _named(t) and t.get("tourism") in {"attraction", "museum", "gallery", "viewpoint"}
        ),
    ),
    "historic": (
        ["heritage", "tourism.sights"],
        lambda t, _: _named(t) and "historic" in t,
    ),
    "worship": (
        ["religion.place_of_worship"],
        lambda t, _: (
            _named(t)
            and t.get("amenity") == "place_of_worship"
            and (
                t.get("building") in {"church", "cathedral", "chapel", "basilica"}
                or t.get("religion") == "christian"
                or "wikidata" in t
            )
        ),
    ),
    "nature": (
        ["leisure.park", "beach"],
        lambda t, _: (
            _named(t) and (t.get("leisure") in {"park", "garden"} or t.get("natural") == "beach")
        ),
    ),
    "food": (
        [
            "catering.restaurant",
            "catering.cafe",
            "commercial.marketplace",
            "commercial.food_and_drink.bakery",
        ],
        lambda t, _: (
            _named(t)
            and (
                t.get("amenity") in {"restaurant", "cafe", "marketplace"}
                or t.get("shop") == "bakery"
            )
        ),
    ),
    "nightlife": (
        ["catering.bar", "catering.pub", "adult.nightclub"],
        lambda t, _: _named(t) and t.get("amenity") in {"bar", "pub", "nightclub"},
    ),
    "shopping": (
        [
            "commercial.shopping_mall",
            "commercial.department_store",
            "commercial.gift_and_souvenir",
            "commercial.antiques",
        ],
        lambda t, _: (
            _named(t)
            and t.get("shop") in {"mall", "department_store", "souvenir", "gift", "antiques"}
        ),
    ),
    "public_spaces": (
        ["tourism.attraction.fountain"],
        lambda t, _: (
            _named(t)
            and "wikidata" in t
            and (t.get("place") == "square" or t.get("amenity") == "fountain")
        ),
    ),
    "neighborhoods": (
        ["populated_place.quarter", "populated_place.neighbourhood"],
        lambda t, _: (
            _named(t) and "wikidata" in t and t.get("place") in {"neighbourhood", "quarter"}
        ),
    ),
    "transit_stops": (
        [
            "public_transport.bus",
            "public_transport.train",
            "public_transport.subway",
            "public_transport.tram",
            "public_transport.light_rail",
        ],
        lambda t, kind: (
            kind == "node"
            and (
                t.get("highway") == "bus_stop"
                or t.get("railway") in _STOP_RAILWAY
                or t.get("public_transport") == "station"
            )
        ),
    ),
}

_OSM_TYPES = {"n": "node", "w": "way", "r": "relation"}
_NOT_TAGS = {"osm_id", "osm_type", "lat", "lon"}


def api_key() -> str:
    return os.environ.get("GEOAPIFY_API_KEY", "").strip()


def to_element(feature: dict) -> dict | None:
    """One Geoapify feature as the Overpass element it came from, or None when it is not an
    OSM object (Geoapify also mixes in other sources) or has no position."""
    props = feature.get("properties") or {}
    source = props.get("datasource") or {}
    raw = source.get("raw") or {}
    kind = _OSM_TYPES.get(str(raw.get("osm_type", "")))
    osm_id = raw.get("osm_id")
    if kind is None or osm_id is None:
        return None

    coords = (feature.get("geometry") or {}).get("coordinates") or []
    lon = props.get("lon", coords[0] if len(coords) >= 2 else None)
    lat = props.get("lat", coords[1] if len(coords) >= 2 else None)
    if lat is None or lon is None:
        return None

    tags = {k: v if isinstance(v, str) else str(v) for k, v in raw.items() if k not in _NOT_TAGS}
    element = {"type": kind, "id": abs(int(osm_id)), "tags": tags}
    if kind == "node":
        element["lat"], element["lon"] = float(lat), float(lon)
    else:  # Overpass "out center" gives ways and relations a centre point
        element["center"] = {"lat": float(lat), "lon": float(lon)}
    return element


def _request(category: str, bbox, centre, key: str, get) -> list[dict]:
    south, west, north, east = bbox
    resp = get(
        GEOAPIFY_URL,
        params={
            "categories": category,
            "filter": f"rect:{west},{south},{east},{north}",
            "bias": f"proximity:{centre[1]},{centre[0]}",
            "limit": PAGE_LIMIT,
        },
        headers={"x-api-key": key, "User-Agent": USER_AGENT},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        raise GeoapifyError(f"unexpected Geoapify answer for {category}")
    return features


def fetch_places(
    groups,
    bbox,
    cache_dir: Path,
    slug: str,
    *,
    refresh: bool = False,
    get=requests.get,
    log=print,
) -> dict:
    """The cache wrapper {key, fetched_at, endpoint, payload} for all groups, with
    payload = {"elements": [...]} as Overpass would answer. Raises GeoapifyError or
    requests.RequestException when Geoapify cannot be used, so the caller can fall back."""
    key_value = api_key()
    if not key_value:
        raise GeoapifyError("GEOAPIFY_API_KEY is not set")

    groups = [g for g in groups if g in GROUPS]
    bbox = tuple(float(v) for v in bbox)
    cache_key = {"source": "geoapify", "groups": groups, "bbox": [round(v, 5) for v in bbox]}
    path = Path(cache_dir) / slug / "geoapify_places.json"
    wrapper = None if refresh else load_cached(path, cache_key)
    if wrapper is not None:
        log("[geoapify] cache hit")
        return wrapper

    centre = ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
    elements: list[dict] = []
    seen: set[tuple] = set()
    for group in groups:
        categories, keep = GROUPS[group]
        kept = 0
        for category in categories:
            for feature in _request(category, bbox, centre, key_value, get):
                element = to_element(feature)
                if element is None or not keep(element["tags"], element["type"]):
                    continue
                ident = (element["type"], element["id"])
                if ident in seen:
                    continue
                seen.add(ident)
                elements.append(element)
                kept += 1
        log(f"[geoapify] {group}: {kept} places")

    return store(path, cache_key, {"elements": elements}, endpoint=GEOAPIFY_URL)
