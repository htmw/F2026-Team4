"""Fetch POIs from Overpass for a bounding box. Raw responses cached per city+group+bbox."""

from __future__ import annotations

import os
import time
from pathlib import Path

import requests

from .cache import load_cached, store

# The main server first. In October 2026 it was the only one that answered from a laptop,
# but on Render (December 2026) it cannot be reached at all ("Network is unreachable"), so
# the public mirrors follow as backups. Each backup gets one try and at most
# CONNECT_TIMEOUT seconds to accept the connection, so a dead mirror costs seconds, not
# minutes. WANDERWISE_OVERPASS_URLS (comma separated) replaces the whole list, so a server
# that works can be put first without a code change.
DEFAULT_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
ENDPOINTS = [
    url.strip() for url in os.environ.get("WANDERWISE_OVERPASS_URLS", "").split(",") if url.strip()
] or DEFAULT_ENDPOINTS
CONNECT_TIMEOUT = 15
REQUEST_TIMEOUT = 180
MAX_ATTEMPTS = 3
# 120 s matches the query's own [timeout:120]: a big city such as New York needs it, a
# smaller one answers in seconds.
LIVE_TIMEOUT = 120
BACKOFFS = [5, 15, 45]
HEADERS = {
    "User-Agent": "Wanderwise-Travel-Recommender/1.0 (OpenStreetMap data ingestion)",
}

# Query groups. Nothing here depends on a city: the bbox is the only variable.
# Squares, fountains and neighbourhoods are only fetched when they carry a wikidata tag.
# Without that filter every small piazza and housing estate in a city comes back. Suburbs
# are left out: in OSM they are whole residential districts, not a place to walk around.
GROUPS = {
    "sights": 'nwr["tourism"~"^(attraction|museum|gallery|viewpoint)$"]["name"]({bbox});',
    "historic": 'nwr["historic"]["name"]({bbox});',
    "worship": (
        'nwr["amenity"="place_of_worship"]'
        '["building"~"^(church|cathedral|chapel|basilica)$"]["name"]({bbox});\n'
        '  nwr["amenity"="place_of_worship"]["religion"="christian"]["name"]({bbox});\n'
        # Temples, mosques, gurdwaras, synagogues: only the famous ones, or Mumbai alone
        # would bring thousands of street shrines.
        '  nwr["amenity"="place_of_worship"]["name"]["wikidata"]({bbox});'
    ),
    "nature": (
        'nwr["leisure"~"^(park|garden)$"]["name"]({bbox});\n'
        '  nwr["natural"="beach"]["name"]({bbox});'
    ),
    "food": (
        'nwr["amenity"~"^(restaurant|cafe|marketplace)$"]["name"]({bbox});\n'
        '  nwr["shop"="bakery"]["name"]({bbox});'
    ),
    "nightlife": 'nwr["amenity"~"^(bar|pub|nightclub)$"]["name"]({bbox});',
    "shopping": 'nwr["shop"~"^(mall|department_store|souvenir|gift|antiques)$"]["name"]({bbox});',
    "public_spaces": (
        'nwr["place"="square"]["name"]["wikidata"]({bbox});\n'
        '  nwr["amenity"="fountain"]["name"]["wikidata"]({bbox});'
    ),
    "neighborhoods": 'nwr["place"~"^(neighbourhood|quarter)$"]["name"]["wikidata"]({bbox});',
    # Bus stops and stations, named or not: not places to visit, but how far each place is
    # from public transport (matrix.stop_walk_minutes). Nodes only, which is how OSM maps a
    # stop; a station mapped as an area also has a node for its entrance or platform.
    "transit_stops": (
        'node["highway"="bus_stop"]({bbox});\n'
        '  node["railway"~"^(station|halt|tram_stop|subway_entrance)$"]({bbox});\n'
        '  node["public_transport"="station"]({bbox});'
    ),
}


class QueryTooHeavy(RuntimeError):
    """Overpass gave up on the query itself (504). The same area will not get through, a
    smaller one may."""


def bbox_string(bbox) -> str:
    """Format a bounding box in Overpass order: south, west, north, east."""
    return ",".join(f"{v:.6f}" for v in bbox)


def build_query(template: str, bbox) -> str:
    """Build an Overpass QL query for the requested bounding box."""
    return (
        f"[out:json][timeout:120];\n(\n  {template.format(bbox=bbox_string(bbox))}\n);\nout center;"
    )


def fetch_overpass(
    query: str,
    label: str,
    *,
    post=requests.post,
    sleep=time.sleep,
    log=print,
    timeout=REQUEST_TIMEOUT,
    attempts=MAX_ATTEMPTS,
    endpoints=None,
):
    """POST a query, trying the main server first and then each backup.

    The main server gets `attempts` tries, because it is often busy for a moment (502, 429,
    a slow answer) and fine a few seconds later. A server that cannot be connected to at
    all is not asked again: the next one is tried at once. Each backup gets one try.
    """
    endpoints = list(ENDPOINTS if endpoints is None else endpoints)
    last_err: Exception | None = None

    for index, endpoint in enumerate(endpoints):
        tries = attempts if index == 0 else 1
        # A backup must accept the connection quickly; the query itself may take long.
        wait = timeout if index == 0 else (CONNECT_TIMEOUT, timeout)
        for attempt in range(1, tries + 1):
            try:
                log(f"  [{label}] attempt {attempt}/{tries} -> {endpoint}")
                resp = post(
                    endpoint,
                    data={"data": query},
                    headers=HEADERS,
                    timeout=wait,
                )
                resp.raise_for_status()
                payload = resp.json()

                # Overpass can return HTTP 200 with a remark describing a query failure.
                if (
                    not isinstance(payload, dict)
                    or "elements" not in payload
                    or "remark" in payload
                ):
                    raise RuntimeError(
                        "unexpected Overpass payload: "
                        f"{list(payload) if isinstance(payload, dict) else type(payload).__name__}"
                    )

                log(f"  [{label}] OK ({len(payload['elements'])} elements)")
                return payload, endpoint

            except requests.HTTPError as exc:
                last_err = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                log(f"  [{label}] HTTP failure via {endpoint}: {exc}")

                # Asking again for the same too-heavy query only makes the traveler wait.
                if status == 504:
                    raise QueryTooHeavy(f"[{label}] Overpass gave up on the query: {exc}") from exc

                # Permanent client errors, such as HTTP 400, won't improve by retrying
                # the same query against another endpoint. Rate limiting (429) and server
                # errors (5xx) may be temporary.
                if status != 429 and (status is None or status < 500):
                    raise RuntimeError(
                        f"[{label}] non-retryable HTTP error {status}: {exc}"
                    ) from exc

            except (requests.ConnectionError, requests.ConnectTimeout) as exc:
                # No connection at all (refused, unreachable, no answer to connect): asking
                # the same server again will not help, the next server might.
                last_err = exc
                log(f"  [{label}] cannot connect to {endpoint}: {exc}")
                break

            except ValueError as exc:
                # The answer is not JSON at all: a web page saying the server is overloaded
                # or has blocked us (seen on Render, December 2026). It will say the same
                # again, so the next server is asked at once.
                last_err = RuntimeError(f"{endpoint} did not answer with Overpass data")
                log(f"  [{label}] not Overpass data from {endpoint}: {exc}")
                break

            except requests.Timeout as exc:
                last_err = exc
                log(f"  [{label}] no answer in time from {endpoint}: {exc}")

            except RuntimeError as exc:
                last_err = exc
                log(f"  [{label}] invalid Overpass response via {endpoint}: {exc}")

            if attempt < tries:
                delay = BACKOFFS[min(attempt - 1, len(BACKOFFS) - 1)]
                log(f"  [{label}] retrying after {delay}s")
                sleep(delay)

    raise RuntimeError(f"[{label}] exhausted all attempts: {last_err}")


def fetch_group(
    group: str,
    bbox,
    cache_dir: Path,
    slug: str,
    *,
    refresh: bool = False,
    post=requests.post,
    sleep=time.sleep,
    log=print,
) -> dict:
    """Return the cache wrapper {key, fetched_at, endpoint, payload} for one query group."""
    query = build_query(GROUPS[group], bbox)
    key = {"group": group, "bbox": [round(v, 5) for v in bbox], "query": query}
    path = Path(cache_dir) / slug / f"overpass_{group}.json"
    wrapper = None if refresh else load_cached(path, key)

    if wrapper is not None:
        log(f"[{group}] cache hit")
        return wrapper

    payload, endpoint = fetch_overpass(query, group, post=post, sleep=sleep, log=log)
    wrapper = store(path, key, payload, endpoint=endpoint)
    sleep(2)  # Be polite to the public API.
    return wrapper


def fetch_combined(
    groups,
    bbox,
    cache_dir: Path,
    slug: str,
    *,
    refresh: bool = False,
    post=requests.post,
    sleep=time.sleep,
    log=print,
) -> dict:
    """Like fetch_group, but every group in one request. The live fetch uses it so the
    traveler waits for one query, not nine with a pause between each."""
    groups = list(groups)
    query = build_query("\n  ".join(GROUPS[g] for g in groups), bbox)
    key = {"groups": groups, "bbox": [round(v, 5) for v in bbox], "query": query}
    path = Path(cache_dir) / slug / "overpass_combined.json"
    wrapper = None if refresh else load_cached(path, key)

    if wrapper is not None:
        log("[combined] cache hit")
        return wrapper

    # The main server is often busy for a moment (502) and fine a few seconds later, so it
    # gets three tries with 5 s and 15 s pauses between them.
    payload, endpoint = fetch_overpass(
        query, "combined", post=post, sleep=sleep, log=log, timeout=LIVE_TIMEOUT, attempts=3
    )
    return store(path, key, payload, endpoint=endpoint)
