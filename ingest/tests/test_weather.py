"""Tests for the trip weather helper."""

from datetime import UTC, datetime, timedelta

import pytest
import requests

from ingest.weather import DayWeather, daily_forecast, is_outdoor

NOW = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)

PAYLOAD = {
    "latitude": 41.89,
    "longitude": 12.48,
    "daily_units": {"precipitation_sum": "mm"},
    "daily": {
        "time": ["2026-11-09", "2026-11-10", "2026-11-11"],
        "weather_code": [3, 63, 1],
        "precipitation_probability_max": [10, 85, 30],
        "precipitation_sum": [0.0, 7.4, 2.5],
        "temperature_2m_max": [18.2, 15.1, 17.0],
        "temperature_2m_min": [10.1, 11.3, 9.0],
    },
}


class _Response:
    def raise_for_status(self):
        pass

    def json(self):
        return PAYLOAD


@pytest.fixture
def calls():
    return []


@pytest.fixture
def fake_get(calls):
    def get(url, params, timeout):
        calls.append(params)
        return _Response()

    return get


def test_forecast_marks_rainy_days(tmp_path, fake_get):
    days = daily_forecast(41.89, 12.48, "2026-11-09", "2026-11-11", tmp_path, get=fake_get, now=NOW)

    assert days["2026-11-09"].rainy is False
    assert days["2026-11-10"].rainy is True  # 85 percent and 7.4 mm
    assert days["2026-11-11"].rainy is True  # only 30 percent, but 2.5 mm expected


def test_dates_past_the_forecast_are_none(tmp_path, fake_get):
    days = daily_forecast(41.89, 12.48, "2026-11-11", "2026-11-12", tmp_path, get=fake_get, now=NOW)

    assert days["2026-11-11"] is not None
    assert days["2026-11-12"] is None


def test_forecast_is_cached_for_a_few_hours(tmp_path, fake_get, calls):
    for hours in (0, 2):
        daily_forecast(
            41.89, 12.48, "2026-11-09", "2026-11-09", tmp_path,
            get=fake_get, now=NOW + timedelta(hours=hours),
        )
    assert len(calls) == 1

    daily_forecast(
        41.89, 12.48, "2026-11-09", "2026-11-09", tmp_path,
        get=fake_get, now=NOW + timedelta(hours=7),
    )
    assert len(calls) == 2


def test_request_asks_for_the_daily_fields(tmp_path, fake_get, calls):
    daily_forecast(41.89, 12.48, "2026-11-09", "2026-11-09", tmp_path, get=fake_get, now=NOW)

    assert "precipitation_probability_max" in calls[0]["daily"]
    assert calls[0]["timezone"] == "auto"


def test_missing_values_do_not_count_as_rain():
    day = DayWeather("2026-11-09", None, None, None, None, None)

    assert day.rainy is False
    assert day.as_dict()["rainy"] is False


@pytest.mark.parametrize(
    "categories, outdoor",
    [(["park"], True), (["landmark", "museum"], True), (["museum", "landmark"], False),
     (["restaurant"], False), (["church"], False), (["viewpoint"], True)],
)
def test_is_outdoor_uses_the_primary_category(categories, outdoor):
    assert is_outdoor({"categories": categories}) is outdoor


def test_a_day_is_summed_up_in_a_few_words():
    from ingest.weather import summary

    def day(code, prob=0, mm=0.0):
        return DayWeather("2026-11-09", code, prob, mm, 18.0, 10.0)

    assert summary(day(63, 85, 7.4)) == "Rain likely"
    assert summary(day(0)) == "Sunny"
    assert summary(day(3)) == "Cloudy"
    assert summary(day(45)) == "Foggy"
    assert summary(day(73)) == "Snow"
    assert summary(day(51, 20, 0.5)) == "Light showers"


def test_the_plan_gets_one_summary_per_forecast_day():
    from ingest.weather import for_plan

    wet = DayWeather("2026-11-10", 63, 85, 7.4, 15.1, 11.3)
    out = for_plan({"2026-11-10": wet, "2026-12-30": None})

    assert out["2026-11-10"] == {"summary": "Rain likely", "rainy": True,
                                 "rain_probability": 85, "temp_max_c": 15.1, "temp_min_c": 11.3}
    assert out["2026-12-30"]["summary"] == "Forecast unavailable", "past the forecast: say so"
    assert not out["2026-12-30"]["rainy"]


def test_missing_weather_is_unavailable_never_dry():
    """Bala's review: a day without a weather type showed "Dry"."""
    from ingest.weather import for_plan, summary

    assert summary(DayWeather("2026-11-09", None, None, None, None, None)) == "Forecast unavailable"
    assert for_plan({"2026-12-30": None, "2026-12-31": None}) == {}, "no forecast at all"


# ---- MET Norway backup (Open-Meteo refuses shared cloud hosts with 429) --------------------


def _met_step(time, symbol, rain_1h=None, rain_6h=None, temp=None, prob=None):
    data = {"instant": {"details": {"air_temperature": temp} if temp is not None else {}}}
    if rain_1h is not None:
        details = {"precipitation_amount": rain_1h}
        if prob is not None:
            details["probability_of_precipitation"] = prob
        data["next_1_hours"] = {"summary": {"symbol_code": symbol}, "details": details}
    if rain_6h is not None:
        data["next_6_hours"] = {
            "summary": {"symbol_code": symbol},
            "details": {"precipitation_amount": rain_6h},
        }
    return {"time": time, "data": data}


MET_PAYLOAD = {
    "properties": {
        "timeseries": [
            # Rome is UTC+1 in November: 23:00Z on the 8th is already the 9th there.
            _met_step("2026-11-08T23:00:00Z", "clearsky_night", rain_1h=0.0, rain_6h=0.0, temp=9.0),
            _met_step("2026-11-09T10:00:00Z", "fair_day", rain_1h=0.0, rain_6h=0.0, temp=18.0),
            # Hourly steps carry the rain while they last; their 6-hour sums must not be added too.
            _met_step("2026-11-10T08:00:00Z", "rain", rain_1h=3.0, rain_6h=9.9, temp=13.0, prob=90),
            _met_step(
                "2026-11-10T09:00:00Z", "lightrainandthunder", rain_1h=1.5, rain_6h=9.9, temp=14.0
            ),
            # Further out MET Norway steps every 6 hours.
            _met_step("2026-11-11T12:00:00Z", "partlycloudy_day", rain_6h=0.4, temp=16.0),
        ]
    }
}


class _Refused:
    def raise_for_status(self):
        raise requests.HTTPError("429 Daily API request limit exceeded")


class _MetAnswer:
    def json(self):
        return MET_PAYLOAD

    def raise_for_status(self):
        pass


def test_met_norway_steps_become_one_row_per_local_day():
    from ingest.weather import _parse, met_no_daily

    days = _parse(met_no_daily(MET_PAYLOAD, lat=41.89, lon=12.48))

    assert list(days) == ["2026-11-09", "2026-11-10", "2026-11-11"]
    assert days["2026-11-09"].weather_code == 1 and days["2026-11-09"].temp_min_c == 9.0
    assert days["2026-11-10"].precipitation_mm == 4.5, "hourly rain, not the 6-hour sums"
    assert days["2026-11-10"].weather_code == 95, "the worst sky of the day: thunder"
    assert days["2026-11-10"].rain_probability == 90 and days["2026-11-10"].rainy
    assert days["2026-11-11"].weather_code == 3 and days["2026-11-11"].precipitation_mm == 0.4
    assert days["2026-11-11"].rain_probability is None, "outside the Nordics: no chance given"


def test_met_norway_days_follow_the_real_time_zone_not_the_longitude():
    """Madrid sits on longitude -3.7 (UTC+0 by the map) but keeps UTC+2 in summer, so
    23:00Z on 1 July is already 2 July there. Guessing from longitude put it on 1 July."""
    from ingest.weather import met_no_daily

    late = {"properties": {"timeseries": [_met_step("2026-07-01T23:00:00Z", "fair_day")]}}
    assert met_no_daily(late, lat=40.42, lon=-3.70)["daily"]["time"] == ["2026-07-02"]
    # Rome in summer is UTC+2, not the UTC+1 its longitude suggests.
    early = {"properties": {"timeseries": [_met_step("2026-07-01T22:30:00Z", "fair_day")]}}
    assert met_no_daily(early, lat=41.89, lon=12.48)["daily"]["time"] == ["2026-07-02"]


def test_local_zone_is_the_named_zone_on_land_and_a_guess_at_sea():
    from datetime import datetime

    from ingest.weather import local_zone

    assert str(local_zone(35.01, 135.77)) == "Asia/Tokyo"
    assert str(local_zone(40.42, -3.70)) == "Europe/Madrid"
    at_sea = local_zone(0.0, -150.0)
    assert at_sea.utcoffset(datetime(2026, 7, 1)).total_seconds() == -10 * 3600


def test_met_norway_answers_when_open_meteo_refuses(tmp_path):
    asked = []

    def get(url, params, timeout, headers=None):
        asked.append((url, headers))
        return _MetAnswer() if "met.no" in url else _Refused()

    days = daily_forecast(41.89, 12.48, "2026-11-10", "2026-11-12", tmp_path, get=get, now=NOW)

    assert days["2026-11-10"].rainy and days["2026-11-12"] is None
    assert "open-meteo" in asked[0][0] and "met.no" in asked[1][0]
    assert asked[1][1]["User-Agent"], "MET Norway's terms ask who is calling"

    # The backup's answer is cached like Open-Meteo's: no third request within a few hours.
    daily_forecast(41.89, 12.48, "2026-11-10", "2026-11-10", tmp_path, get=get, now=NOW)
    assert len(asked) == 2


def test_both_services_down_is_an_error_for_the_caller(tmp_path):
    def get(url, params, timeout, headers=None):
        raise requests.ConnectionError("offline")

    with pytest.raises(requests.RequestException):
        daily_forecast(41.89, 12.48, "2026-11-10", "2026-11-10", tmp_path, get=get, now=NOW)


def test_met_symbols_map_to_the_summary_words():
    from ingest.weather import _met_code

    assert _met_code("clearsky_day") == 0 and _met_code("fair_night") == 1
    assert _met_code("partlycloudy_day") == 3 and _met_code("cloudy") == 3
    assert _met_code("fog") == 45 and _met_code("heavysnowshowers_day") == 71
    assert _met_code("lightsleet") == 66 and _met_code("rainshowers_day") == 61
    assert _met_code("heavyrainandthunder") == 95 and _met_code(None) is None
