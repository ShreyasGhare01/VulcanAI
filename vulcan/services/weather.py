"""Weather from Open-Meteo (https://open-meteo.com): free, no account and no API key.

Used two ways, neither with a model call:
- asked in chat: "what's the weather", "weather tomorrow", "will it rain today", "how cold is
  it", "weather in London" (the planner routes these before any model call);
- one line in the morning brief.

Only the place set in Settings > System > Weather location (weather.location) leaves the
computer, as a search for its coordinates, and then the coordinates to get the forecast. It's
off while that setting is empty. Answers are kept for CACHE_SECONDS, so asking twice, or the
brief and a question close together, makes one request.
"""

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vulcan.utils.logging import get_logger
from vulcan.utils.privacy import mask

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT_SECONDS = 6
CACHE_SECONDS = 600

logger = get_logger("weather")

# WMO weather codes (Open-Meteo's weather_code) as words that read well after "it's" / "will be".
WMO_CODES = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "foggy with frost",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "heavy freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "heavy freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "heavy showers",
    85: "snow showers",
    86: "heavy snow showers",
    95: "thunderstorms",
    96: "thunderstorms with hail",
    99: "thunderstorms with heavy hail",
}
WET_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}


class WeatherError(RuntimeError):
    """The weather couldn't be fetched; the message says why, in words for the user."""


# ---------------------------------------------------------------- what's asked

_LEAD = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:vulcan[,:]?\s+)?(?:please\s+|can you\s+|could you\s+)?"
    r"(?:tell me\s+|check\s+)?"
)
_DAY = r"(?P<day>today|tonight|now|right now|tomorrow|this (?:morning|afternoon|evening))"
_PLACE = r"(?:in|for|at)\s+(?P<{}>[a-z][a-z .,'-]{{1,60}}?)"
# "[in <place>] [today|tomorrow] [in <place>]"
_TAIL = rf"(?:\s+{_PLACE.format('place')})?(?:\s+{_DAY})?(?:\s+{_PLACE.format('place2')})?"
WEATHER_PATTERNS = (
    # "what's the weather (like) [in X] [today]", "weather", "weather forecast tomorrow"
    re.compile(
        r"^(?:what(?:'s| is)|how(?:'s| is)|hows|whats|give me|show me|get)?\s*(?:the\s+)?"
        r"(?:weather|forecast|weather forecast|weather report)(?:\s+like)?(?:\s+going to be)?"
        rf"{_TAIL}$"
    ),
    # "what's it like outside", "temperature outside", "how hot/cold is it [outside]"
    re.compile(
        r"^(?:what(?:'s| is) (?:the )?temperature|temperature|how (?:hot|cold|warm) is it"
        rf"|what(?:'s| is) it like)(?:\s+outside)?{_TAIL}$"
    ),
    # "will it rain [today|tomorrow]", "is it going to rain"
    re.compile(
        r"^(?:will it|is it going to|is it gonna|does it look like it(?:'s| is) going to)"
        rf"\s+(?:rain|snow|be (?:hot|cold|sunny|windy))(?:\s+later)?{_TAIL}$"
    ),
    re.compile(rf"^do i need an umbrella{_TAIL}$"),
)


def parse_request(text: str) -> dict[str, Any] | None:
    """{"action": "weather", "day": 0 (today) or 1 (tomorrow), "place": str} for a weather
    question, or None when it isn't one (it goes to the model then)."""
    lowered = text.strip().lower().replace("\u2019", "'")
    lowered = re.sub(r"\s+", " ", _LEAD.sub("", lowered)).rstrip(" ?.!")
    for pattern in WEATHER_PATTERNS:
        m = pattern.fullmatch(lowered)
        if m:
            day = (m.groupdict().get("day") or "").strip()
            groups = m.groupdict()
            place = (groups.get("place") or groups.get("place2") or "").strip(" ,.")
            if place in ("today", "tonight", "tomorrow"):  # "weather forecast for tomorrow"
                day, place = day or place, ""
            if place in ("here", "outside", "my area", "my location"):
                place = ""
            # "the weather in the book", "the weather in my dream": a question for the model.
            if re.match(r"(?:the|my|this|that|your|his|her|our|their|a|an)\b", place):
                return None
            return {
                "action": "weather",
                "day": 1 if day == "tomorrow" else 0,
                "place": place,
            }
    return None


# ---------------------------------------------------------------- fetching


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float


def _get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    full = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(full, headers={"User-Agent": "Vulcan (weather)"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise WeatherError(
            "I couldn't reach the weather service (Open-Meteo). Check the internet connection."
        ) from e
    if not isinstance(data, dict):
        raise WeatherError("The weather service sent something I couldn't read.")
    if data.get("error"):
        raise WeatherError(f"The weather service said: {data.get('reason', 'error')}.")
    return data


def _coordinates(text: str) -> Place | None:
    m = re.fullmatch(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*", text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return Place(f"{lat:.2f}, {lon:.2f}", lat, lon)


def geocode(location: str, get_json: Callable[..., dict[str, Any]] = _get_json) -> Place:
    """The place a location setting means: "Pune", "Pune, India", "Springfield, Illinois" or
    "18.52, 73.86". The part after a comma picks among places with the same name."""
    exact = _coordinates(location)
    if exact is not None:
        return exact
    name, _, hint = location.partition(",")
    name, hint = name.strip(), hint.strip().lower()
    if not name:
        raise WeatherError("The weather location is empty.")
    # The place name leaves the computer, so it goes through the leak guard like any such text.
    data = get_json(
        GEOCODE_URL, {"name": mask(name), "count": 10, "language": "en", "format": "json"}
    )
    results = [r for r in data.get("results") or [] if isinstance(r, dict)]
    if hint:
        matching = [
            r
            for r in results
            if any(hint in str(r.get(k, "")).lower() for k in ("country", "admin1", "country_code"))
        ]
        results = matching or results
    if not results:
        raise WeatherError(
            f"I couldn't find a place called '{location}'. Try a nearby city, or "
            "'latitude, longitude'."
        )
    r = results[0]
    label = ", ".join(str(r[k]) for k in ("name", "admin1", "country") if r.get(k))
    return Place(label, float(r["latitude"]), float(r["longitude"]))


@dataclass
class Forecast:
    place: Place
    units: str
    current: dict[str, Any]
    days: list[dict[str, Any]]  # date, code, high, low, rain (precipitation probability %)


def fetch_forecast(
    place: Place, units: str, get_json: Callable[..., dict[str, Any]] = _get_json
) -> Forecast:
    params: dict[str, Any] = {
        "latitude": place.latitude,
        "longitude": place.longitude,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "auto",
        "forecast_days": 3,
    }
    if units == "fahrenheit":
        params.update(temperature_unit="fahrenheit", wind_speed_unit="mph")
    data = get_json(FORECAST_URL, params)
    daily = data.get("daily") or {}
    days = []
    for i, day in enumerate(daily.get("time") or []):

        def pick(key: str, i: int = i) -> Any:
            values = daily.get(key) or []
            return values[i] if i < len(values) else None

        days.append(
            {
                "date": day,
                "code": pick("weather_code"),
                "high": pick("temperature_2m_max"),
                "low": pick("temperature_2m_min"),
                "rain": pick("precipitation_probability_max"),
            }
        )
    return Forecast(place, units, data.get("current") or {}, days)


# ---------------------------------------------------------------- saying it


def _deg(value: Any, units: str) -> str:
    return f"{round(float(value))}°{'F' if units == 'fahrenheit' else 'C'}"


def _sky(code: Any) -> str:
    try:
        return WMO_CODES.get(int(code), "unsettled")
    except (TypeError, ValueError):
        return "unsettled"


def _day_line(day: dict[str, Any], units: str) -> str:
    parts = [_sky(day.get("code"))]
    if day.get("high") is not None and day.get("low") is not None:
        parts.append(f"high {_deg(day['high'], units)}, low {_deg(day['low'], units)}")
    if day.get("rain") is not None:
        rain = int(day["rain"])
        parts.append(f"{rain}% chance of rain" if rain >= 20 else "little chance of rain")
    return ", ".join(parts)


def say_forecast(f: Forecast, day: int = 0) -> str:
    """Plain sentences (they may be read aloud)."""
    where = f.place.name.split(",")[0]
    if day >= 1:
        if len(f.days) < 2:
            raise WeatherError("The forecast for tomorrow isn't available.")
        return f"Tomorrow in {where}: {_day_line(f.days[1], f.units)}."
    lines = []
    cur = f.current
    if cur.get("temperature_2m") is not None:
        text = f"It's {_deg(cur['temperature_2m'], f.units)} and {_sky(cur.get('weather_code'))} in {where}"
        feels = cur.get("apparent_temperature")
        if feels is not None and abs(float(feels) - float(cur["temperature_2m"])) >= 2:
            text += f", feels like {_deg(feels, f.units)}"
        lines.append(text + ".")
    if f.days:
        lines.append(f"Today: {_day_line(f.days[0], f.units)}.")
    if not lines:
        raise WeatherError("The weather service sent no forecast.")
    return " ".join(lines)


def brief_line(f: Forecast) -> str:
    """One sentence for the morning brief."""
    if not f.days:
        return say_forecast(f)
    where = f.place.name.split(",")[0]
    line = f"Weather in {where} today: {_day_line(f.days[0], f.units)}"
    if f.days[0].get("code") in WET_CODES or (f.days[0].get("rain") or 0) >= 50:
        line += ", so take an umbrella"
    return line + "."


# ---------------------------------------------------------------- the service


class WeatherService:
    """Answers weather questions and gives the brief its line.

    location() and units() read the current settings on every call, so a change in Settings
    applies at once.
    """

    def __init__(
        self,
        location: Callable[[], str],
        units: Callable[[], str] = lambda: "celsius",
        get_json: Callable[..., dict[str, Any]] = _get_json,
        clock: Callable[[], float] = time.time,
    ):
        self.location = location
        self.units = units
        self.get_json = get_json
        self.clock = clock
        self._lock = threading.Lock()
        self._places: dict[str, Place] = {}
        self._forecasts: dict[tuple[str, str], tuple[float, Forecast]] = {}

    @property
    def configured(self) -> bool:
        return bool((self.location() or "").strip())

    def forecast(self, place_text: str = "") -> Forecast:
        text = (place_text or self.location() or "").strip()
        if not text:
            raise WeatherError(
                "I don't know where you are yet. Set your town in Settings > System > "
                "Weather location (for example 'Pune, India')."
            )
        units = self.units() or "celsius"
        key = (text.lower(), units)
        with self._lock:
            cached = self._forecasts.get(key)
            if cached and self.clock() - cached[0] < CACHE_SECONDS:
                return cached[1]
            place = self._places.get(text.lower())
        if place is None:
            place = geocode(text, self.get_json)
        f = fetch_forecast(place, units, self.get_json)
        with self._lock:
            self._places[text.lower()] = place
            self._forecasts[key] = (self.clock(), f)
        return f

    def answer(self, day: int = 0, place: str = "") -> str:
        """The reply to "what's the weather [tomorrow] [in <place>]"."""
        try:
            return say_forecast(self.forecast(place), day)
        except WeatherError as e:
            return str(e)
        except Exception as e:  # A reply, never a crash, for a question about the weather.
            logger.error(f"Weather failed: {e}")
            return "I couldn't get the weather just now."

    def brief(self) -> str | None:
        """The brief's weather sentence, or None when no location is set or it failed."""
        if not self.configured:
            return None
        try:
            return brief_line(self.forecast())
        except Exception as e:
            logger.warning(f"Brief: couldn't get the weather: {e}")
            return None
