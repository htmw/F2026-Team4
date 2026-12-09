"""Tests for Overpass query building, retries, and caching."""

from pathlib import Path

import pytest
import requests

from ingest.cache import load_cached
from ingest.overpass import (
    BACKOFFS,
    CONNECT_TIMEOUT,
    ENDPOINTS,
    GROUPS,
    REQUEST_TIMEOUT,
    build_query,
    fetch_group,
    fetch_overpass,
)

BBOX = (38.70, -9.20, 38.80, -9.10)


class FakeResponse:
    """Small fake HTTP response for tests."""

    def __init__(self, payload=None, error=None):
        self.payload = payload or {"elements": []}
        self.error = error

    def raise_for_status(self):
        if self.error:
            raise self.error

    def json(self):
        return self.payload


def test_build_query_formats_bounding_box():
    query = build_query(GROUPS["sights"], BBOX)

    assert "[out:json][timeout:120];" in query
    assert "38.700000,-9.200000,38.800000,-9.100000" in query
    assert '"tourism"' in query


def test_fetch_overpass_returns_successful_payload():
    calls = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append((url, data, timeout))
        return FakeResponse({"elements": [{"id": 123}]})

    payload, endpoint = fetch_overpass(
        "test query",
        "test",
        post=fake_post,
        sleep=lambda _: None,
        log=lambda _: None,
    )

    assert payload == {"elements": [{"id": 123}]}
    assert endpoint == ENDPOINTS[0]
    assert len(calls) == 1
    assert calls[0][1] == {"data": "test query"}
    assert calls[0][2] == REQUEST_TIMEOUT


def test_an_unreachable_main_server_goes_straight_to_a_backup():
    """On Render the main server is "Network is unreachable": no retries, no pauses."""
    calls = []
    sleeps = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append((url, timeout))
        if url == ENDPOINTS[0]:
            raise requests.ConnectionError("[Errno 101] Network is unreachable")
        return FakeResponse({"elements": [{"id": 7}]})

    payload, endpoint = fetch_overpass(
        "test query", "test", post=fake_post, sleep=sleeps.append, log=lambda _: None
    )

    assert payload == {"elements": [{"id": 7}]}
    assert endpoint == ENDPOINTS[1]
    assert calls == [
        (ENDPOINTS[0], REQUEST_TIMEOUT),
        (ENDPOINTS[1], (CONNECT_TIMEOUT, REQUEST_TIMEOUT)),
    ]
    assert sleeps == []


def test_a_busy_main_server_is_asked_again_before_any_backup():
    calls = []
    sleeps = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append(url)
        if len(calls) == 1:
            response = requests.Response()
            response.status_code = 502
            return FakeResponse(error=requests.HTTPError("502 Bad Gateway", response=response))
        return FakeResponse({"elements": []})

    payload, endpoint = fetch_overpass(
        "test query", "test", post=fake_post, sleep=sleeps.append, log=lambda _: None
    )

    assert endpoint == ENDPOINTS[0]
    assert calls == [ENDPOINTS[0], ENDPOINTS[0]]
    assert sleeps == [BACKOFFS[0]]


def test_every_server_unreachable_fails_with_the_reason():
    calls = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append(url)
        raise requests.ConnectionError("Network is unreachable")

    with pytest.raises(RuntimeError, match="exhausted all attempts: Network is unreachable"):
        fetch_overpass("q", "test", post=fake_post, sleep=lambda _: None, log=lambda _: None)
    assert calls == ENDPOINTS, "each server once, none asked twice"


class BlockedPage:
    """HTTP 200 with a web page instead of JSON, as Overpass answered Render for Lyon."""

    def raise_for_status(self):
        pass

    def json(self):
        raise requests.JSONDecodeError("Expecting value", "<html>blocked</html>", 0)


def test_a_web_page_instead_of_data_goes_straight_to_a_backup():
    calls = []
    sleeps = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append(url)
        if url == ENDPOINTS[0]:
            return BlockedPage()
        return FakeResponse({"elements": [{"id": 9}]})

    payload, endpoint = fetch_overpass(
        "q", "test", post=fake_post, sleep=sleeps.append, log=lambda _: None
    )

    assert payload == {"elements": [{"id": 9}]}
    assert calls == ENDPOINTS[:2], "the blocked server is not asked again"
    assert sleeps == []


def test_only_web_pages_everywhere_fails_with_a_clear_reason():
    def fake_post(url, *, data, timeout, headers=None):
        return BlockedPage()

    with pytest.raises(RuntimeError, match="did not answer with Overpass data"):
        fetch_overpass("q", "test", post=fake_post, sleep=lambda _: None, log=lambda _: None)


def test_the_server_list_can_be_replaced_without_a_code_change(monkeypatch):
    import importlib

    import ingest.overpass as overpass

    monkeypatch.setenv("WANDERWISE_OVERPASS_URLS", " https://a.example/api , https://b.example/api")
    try:
        assert importlib.reload(overpass).ENDPOINTS == [
            "https://a.example/api",
            "https://b.example/api",
        ]
    finally:
        monkeypatch.delenv("WANDERWISE_OVERPASS_URLS")
        importlib.reload(overpass)


def test_fetch_overpass_rejects_invalid_payload():
    def fake_post(url, *, data, timeout, headers=None):
        return FakeResponse({"unexpected": []})

    with pytest.raises(RuntimeError, match="exhausted all attempts"):
        fetch_overpass(
            "test query",
            "test",
            post=fake_post,
            sleep=lambda _: None,
            log=lambda _: None,
        )


def test_fetch_overpass_rejects_timeout_remark():
    def fake_post(url, *, data, timeout, headers=None):
        return FakeResponse(
            {
                "elements": [],
                "remark": "runtime error: Query timed out",
            }
        )

    with pytest.raises(RuntimeError, match="exhausted all attempts"):
        fetch_overpass(
            "test query",
            "test",
            post=fake_post,
            sleep=lambda _: None,
            log=lambda _: None,
        )


def test_fetch_overpass_rejects_partial_elements_with_remark():
    def fake_post(url, *, data, timeout, headers=None):
        return FakeResponse(
            {
                "elements": [{"id": 123}],
                "remark": "runtime error: Query timed out",
            }
        )

    with pytest.raises(RuntimeError, match="exhausted all attempts"):
        fetch_overpass(
            "test query",
            "test",
            post=fake_post,
            sleep=lambda _: None,
            log=lambda _: None,
        )


def test_fetch_group_caches_successful_response(tmp_path: Path):
    calls = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append(url)
        return FakeResponse({"elements": [{"id": 456}]})

    first = fetch_group(
        "sights",
        BBOX,
        tmp_path,
        "lisbon",
        post=fake_post,
        sleep=lambda _: None,
        log=lambda _: None,
    )

    second = fetch_group(
        "sights",
        BBOX,
        tmp_path,
        "lisbon",
        post=lambda *args, **kwargs: pytest.fail("Cache should prevent another request"),
        sleep=lambda _: None,
        log=lambda _: None,
    )

    assert first == second
    assert first["payload"] == {"elements": [{"id": 456}]}
    assert len(calls) == 1

    cache_path = tmp_path / "lisbon" / "overpass_sights.json"
    assert load_cached(cache_path, first["key"]) == first


def test_fetch_group_does_not_cache_runtime_error(tmp_path: Path):
    def fake_post(url, *, data, timeout, headers=None):
        return FakeResponse(
            {
                "elements": [{"id": 123}],
                "remark": "runtime error: Query timed out",
            }
        )

    with pytest.raises(RuntimeError, match="exhausted all attempts"):
        fetch_group(
            "sights",
            BBOX,
            tmp_path,
            "lisbon",
            post=fake_post,
            sleep=lambda _: None,
            log=lambda _: None,
        )

    cache_path = tmp_path / "lisbon" / "overpass_sights.json"
    assert not cache_path.exists()


def test_fetch_group_refresh_bypasses_cache(tmp_path: Path):
    calls = []

    def fake_post(url, *, data, timeout, headers=None):
        calls.append(url)
        return FakeResponse({"elements": [{"id": len(calls)}]})

    fetch_group(
        "sights",
        BBOX,
        tmp_path,
        "lisbon",
        post=fake_post,
        sleep=lambda _: None,
        log=lambda _: None,
    )

    refreshed = fetch_group(
        "sights",
        BBOX,
        tmp_path,
        "lisbon",
        refresh=True,
        post=fake_post,
        sleep=lambda _: None,
        log=lambda _: None,
    )

    assert len(calls) == 2
    assert refreshed["payload"] == {"elements": [{"id": 2}]}


def test_fetch_overpass_does_not_retry_permanent_http_400():
    calls = []
    sleeps = []

    response = requests.Response()
    response.status_code = 400
    error = requests.HTTPError("400 Client Error", response=response)

    def fake_post(url, *, data, timeout, headers=None):
        calls.append(url)
        raise error

    with pytest.raises(RuntimeError, match="non-retryable HTTP error 400"):
        fetch_overpass(
            "test query",
            "test",
            post=fake_post,
            sleep=sleeps.append,
            log=lambda _: None,
        )

    assert len(calls) == 1
    assert sleeps == []
