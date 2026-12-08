"""Daily weather for a trip and which places are outdoors, for the what-if-it-rains flow.

Forecasts come from Open-Meteo (free, no API key, about 16 days ahead). Open-Meteo's free
tier limits requests per IP address, and a shared cloud host (Render's free plan) can use
the day's allowance up before we ask, so when Open-Meteo refuses or is down, MET Norway
(api.met.no, also free and keyless, about 9 days ahead) answers instead. A date further out
than the forecast gets None, meaning no forecast yet, never a guess. Responses are cached on
disk for a few hours, because forecasts change and the demo should not depend on the network
twice for the same question.

The planner decides what to do with a rainy day. This module only answers two questions:
is this date likely to be wet, and is this place outdoors.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from .cache import write_json
from .geocode import USER_AGENT

log = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
DAILY_FIELDS = (
    "weather_code",
    "precipitation_probability_max",
    "precipitation_sum",
    "temperature_2m_max",
    "temperature_2m_min",
)
FORECAST_DAYS = 16

# The backup forecast. MET Norway's terms ask for an identifying User-Agent.
MET_NO_URL = "https://api.met.no/weatherapi/locationforecast/2.0/complete"

# MET Norway names the sky ("lightrain_day"); the rest of this module speaks WMO weather
# codes, as Open-Meteo does. Checked in order, so "lightrainandthunder" counts as thunder.
MET_SYMBOL_CODES = (
    ("thunder", 95),
    ("snow", 71),
    ("sleet", 66),
    ("rain", 61),
    ("fog", 45),
    ("cloudy", 3),  # "cloudy" and "partlycloudy" both end up Cloudy
    ("fair", 1),
    ("clearsky", 0),
)
CACHE_HOURS = 6

# A day counts as rainy when rain is likely or when a real amount is expected.
RAIN_PROBABILITY = 60
RAIN_MM = 2.0

# Where a visit mostly happens, by primary category. Mixed places (a castle with ramparts,
# a covered market) are filed under where most of the visit is spent.
OUTDOOR_CATEGORIES = {
    "park",
    "garden",
    "beach",
    "viewpoint",
    "monument",
    "landmark",
    "neighborhood",
    "market",
    "day_trip",
}


@dataclass(frozen=True)
class DayWeather:
    date: str
    weather_code: int | None
    rain_probability: int | None  # percent
    precipitation_mm: float | None
    temp_max_c: float | None
    temp_min_c: float | None

    @property
    def rainy(self) -> bool:
        likely = self.rain_probability is not None and self.rain_probability >= RAIN_PROBABILITY
        wet = self.precipitation_mm is not None and self.precipitation_mm >= RAIN_MM
        return likely or wet

    def as_dict(self) -> dict:
        return {**asdict(self), "rainy": self.rainy}


def summary(day: DayWeather) -> str:
    """A few words for the traveler: "Rain likely", "Sunny", "Cloudy"... (WMO weather codes)."""
    if day.rainy:
        return "Rain likely"
    code = day.weather_code
    if code is None:
        return "Forecast unavailable"  # no weather type for the day: say so, never guess
    if code <= 1:
        return "Sunny"
    if code <= 3:
        return "Cloudy"
    if code in (45, 48):
        return "Foggy"
    if 71 <= code <= 77 or code in (85, 86):
        return "Snow"
    if code >= 95:
        return "Thunderstorms"
    return "Light showers" if code >= 51 else "Forecast unavailable"


UNAVAILABLE = {
    "summary": "Forecast unavailable",
    "rainy": False,
    "rain_probability": None,
    "temp_max_c": None,
    "temp_min_c": None,
}


def for_plan(forecast: dict[str, DayWeather | None]) -> dict[str, dict]:
    """{date: what a day in the itinerary shows}.

    A trip day past the end of the forecast says "Forecast unavailable" rather than nothing,
    as long as some day of the trip has a forecast. With none at all (a trip months away),
    no day gets a weather line.
    """
    if all(day is None for day in forecast.values()):
        return {}
    out = {}
    for d, day in forecast.items():
        if day is None:
            out[d] = dict(UNAVAILABLE)
            continue
        out[d] = {
            "summary": summary(day),
            "rainy": day.rainy,
            "rain_probability": day.rain_probability,
            "temp_max_c": day.temp_max_c,
            "temp_min_c": day.temp_min_c,
        }
    return out


def is_outdoor(place: dict) -> bool:
    """True when the visit happens mostly outside, judged by the primary category."""
    return place["categories"][0] in OUTDOOR_CATEGORIES


def _dates(start: str, end: str) -> list[str]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < first:
        raise ValueError("end date before start date")
    return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]


def _cache_path(cache_dir: Path, lat: float, lon: float) -> Path:
    return Path(cache_dir) / "weather" / f"{lat:.2f}_{lon:.2f}.json"


def _read_cache(path: Path, now: datetime) -> dict | None:
    if not path.exists():
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        fetched = datetime.fromisoformat(cached["fetched_at"])
    except (OSError, ValueError, KeyError):
        return None
    if now - fetched > timedelta(hours=CACHE_HOURS):
        return None
    return cached["payload"]


def _fetch(lat: float, lon: float, get) -> dict:
    resp = get(
        OPEN_METEO_URL,
        params={
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "daily": ",".join(DAILY_FIELDS),
            "timezone": "auto",
            "forecast_days": FORECAST_DAYS,
        },
        timeout=20,
    )
    resp.raise_for_status()
    payload = resp.json()
    if "daily" not in payload or "time" not in payload["daily"]:
        raise RuntimeError("unexpected Open-Meteo response: no daily block")
    return payload


def _fetch_any(lat: float, lon: float, get) -> dict:
    """Open-Meteo first; MET Norway when Open-Meteo refuses (429), fails or answers oddly."""
    try:
        return _fetch(lat, lon, get)
    except (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError) as err:
        log.warning("Open-Meteo forecast failed (%s); asking MET Norway instead", err)
    return _fetch_met_no(lat, lon, get)


def _fetch_met_no(lat: float, lon: float, get) -> dict:
    resp = get(
        MET_NO_URL,
        # MET Norway asks for at most 4 decimals; fewer also lets its cache answer.
        params={"lat": round(lat, 4), "lon": round(lon, 4)},
        headers={"User-Agent": USER_AGENT},
        timeout=20,
    )
    resp.raise_for_status()
    return met_no_daily(resp.json(), lat, lon)


def _met_code(symbol: str | None) -> int | None:
    if not symbol:
        return None
    for word, code in MET_SYMBOL_CODES:
        if word in symbol:
            return code
    return None


@cache
def _zone_finder():
    from timezonefinder import TimezoneFinder

    return TimezoneFinder()


def local_zone(lat: float, lon: float) -> tzinfo:
    """The place's real time zone (Europe/Madrid, Asia/Tokyo, ...), found offline from its
    coordinates, so summer time and zones that do not follow longitude (Spain, China) come
    out right. Only out at sea, where there is no zone, is it guessed from the longitude.
    """
    name = _zone_finder().timezone_at(lat=lat, lng=lon)
    if name:
        return ZoneInfo(name)
    return timezone(timedelta(hours=round(lon / 15)))


def met_no_daily(payload: dict, lat: float, lon: float) -> dict:
    """MET Norway's hourly and 6-hourly steps, as one Open-Meteo style row per local day.

    MET Norway answers in UTC; each step is moved to the place's own time zone before it
    is sorted into a day.
    Rain is summed from the hourly steps while they last, then from the 6-hour ones, so no
    hour is counted twice. The day's sky is its worst step (a WMO code is higher the
    wetter it is), the same way Open-Meteo picks a daily weather code.
    """
    steps = payload["properties"]["timeseries"]
    zone = local_zone(lat, lon)
    days: dict[str, dict] = defaultdict(
        lambda: {"codes": [], "probs": [], "rain": 0.0, "temps": [], "has_rain": False}
    )
    for step in steps:
        when = datetime.fromisoformat(step["time"].replace("Z", "+00:00")).astimezone(zone)
        day = days[when.date().isoformat()]
        data = step.get("data", {})
        temp = data.get("instant", {}).get("details", {}).get("air_temperature")
        if temp is not None:
            day["temps"].append(temp)
        for span in ("next_1_hours", "next_6_hours", "next_12_hours"):
            block = data.get(span) or {}
            code = _met_code(block.get("summary", {}).get("symbol_code"))
            if code is not None:
                day["codes"].append(code)
            details = block.get("details", {})
            if details.get("probability_of_precipitation") is not None:
                day["probs"].append(details["probability_of_precipitation"])
            if span == "next_6_hours":
                for key in ("air_temperature_max", "air_temperature_min"):
                    if details.get(key) is not None:
                        day["temps"].append(details[key])
        hourly = (data.get("next_1_hours") or {}).get("details", {})
        six = (data.get("next_6_hours") or {}).get("details", {})
        if hourly.get("precipitation_amount") is not None:
            day["rain"] += hourly["precipitation_amount"]
            day["has_rain"] = True
        elif six.get("precipitation_amount") is not None:
            day["rain"] += six["precipitation_amount"]
            day["has_rain"] = True

    dates = sorted(days)
    if not dates:
        raise RuntimeError("unexpected MET Norway response: no forecast steps")

    def pick(fn, key):
        return [fn(days[d][key]) if days[d][key] else None for d in dates]

    return {
        "source": "met.no",
        "daily": {
            "time": dates,
            "weather_code": pick(max, "codes"),
            "precipitation_probability_max": [
                round(v) if v is not None else None for v in pick(max, "probs")
            ],
            "precipitation_sum": [
                round(days[d]["rain"], 1) if days[d]["has_rain"] else None for d in dates
            ],
            "temperature_2m_max": pick(max, "temps"),
            "temperature_2m_min": pick(min, "temps"),
        },
    }


def _parse(payload: dict) -> dict[str, DayWeather]:
    daily = payload["daily"]

    def column(name):
        return daily.get(name) or [None] * len(daily["time"])

    rows = zip(
        daily["time"],
        column("weather_code"),
        column("precipitation_probability_max"),
        column("precipitation_sum"),
        column("temperature_2m_max"),
        column("temperature_2m_min"),
        strict=True,
    )
    return {d: DayWeather(d, *values) for d, *values in rows}


def daily_forecast(
    lat: float,
    lon: float,
    start: str,
    end: str,
    cache_dir: Path,
    *,
    get=requests.get,
    now: datetime | None = None,
) -> dict[str, DayWeather | None]:
    """{date: DayWeather or None} for every trip date. None means no forecast that far out."""
    now = now or datetime.now(UTC)
    path = _cache_path(cache_dir, lat, lon)
    payload = _read_cache(path, now)
    if payload is None:
        payload = _fetch_any(lat, lon, get)
        write_json(path, {"fetched_at": now.isoformat(), "payload": payload})
    by_date = _parse(payload)
    return {d: by_date.get(d) for d in _dates(start, end)}
