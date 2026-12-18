"""Tests for weather from Open-Meteo (vulcan/services/weather.py). No network: the requests
go to a fake."""

from typing import Any

import pytest

from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.services.weather import (
    FORECAST_URL,
    GEOCODE_URL,
    WeatherError,
    WeatherService,
    geocode,
    parse_request,
)


@pytest.mark.parametrize(
    "text,day,place",
    [
        ("What's the weather?", 0, ""),
        ("weather", 0, ""),
        ("how's the weather tomorrow", 1, ""),
        ("weather in London", 0, "london"),
        ("what's the weather like in Pune, India today", 0, "pune, india"),
        ("weather in New York tomorrow", 1, "new york"),
        ("weather forecast for tomorrow", 1, ""),
        ("will it rain tomorrow", 1, ""),
        ("Vulcan, do I need an umbrella?", 0, ""),
        ("how cold is it outside", 0, ""),
        ("what is the temperature", 0, ""),
    ],
)
def test_weather_questions(text: str, day: int, place: str) -> None:
    assert parse_request(text) == {"action": "weather", "day": day, "place": place}


@pytest.mark.parametrize(
    "text",
    [
        "tell me about the weather in my novel",
        "what's the weather like in the book",
        "why does weather change",
        "write a poem about the weather",
    ],
)
def test_other_talk_about_weather_goes_to_the_model(text: str) -> None:
    assert parse_request(text) is None


class FakeOpenMeteo:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = False

    def __call__(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((url, params))
        if self.fail:
            raise WeatherError("I couldn't reach the weather service (Open-Meteo).")
        if url == GEOCODE_URL:
            return {
                "results": [
                    {
                        "name": "Pune",
                        "admin1": "Maharashtra",
                        "country": "India",
                        "country_code": "IN",
                        "latitude": 18.52,
                        "longitude": 73.86,
                    },
                    {
                        "name": "Pune",
                        "admin1": "Somewhere",
                        "country": "Elsewhere",
                        "country_code": "XX",
                        "latitude": 1.0,
                        "longitude": 2.0,
                    },
                ]
            }
        assert url == FORECAST_URL
        return {
            "current": {
                "temperature_2m": 24.4,
                "apparent_temperature": 27.0,
                "weather_code": 2,
                "wind_speed_10m": 8.0,
            },
            "daily": {
                "time": ["2026-12-17", "2026-12-18", "2026-12-19"],
                "weather_code": [61, 0, 3],
                "temperature_2m_max": [29.6, 31.2, 30.0],
                "temperature_2m_min": [17.1, 18.0, 18.5],
                "precipitation_probability_max": [70, 5, 10],
            },
        }


def test_answers_today_and_tomorrow() -> None:
    api = FakeOpenMeteo()
    service = WeatherService(lambda: "Pune, India", get_json=api)
    assert service.answer() == (
        "It's 24°C and partly cloudy in Pune, feels like 27°C. "
        "Today: light rain, high 30°C, low 17°C, 70% chance of rain."
    )
    assert service.answer(day=1) == (
        "Tomorrow in Pune: clear, high 31°C, low 18°C, little chance of rain."
    )
    # One place lookup and one forecast: the second answer came from the cache.
    assert [url for url, _ in api.calls] == [GEOCODE_URL, FORECAST_URL]
    assert api.calls[1][1]["latitude"] == 18.52


def test_brief_line_says_take_an_umbrella() -> None:
    service = WeatherService(lambda: "Pune", get_json=FakeOpenMeteo())
    assert service.brief() == (
        "Weather in Pune today: light rain, high 30°C, low 17°C, 70% chance of rain, "
        "so take an umbrella."
    )


def test_fahrenheit_asks_for_us_units() -> None:
    api = FakeOpenMeteo()
    WeatherService(lambda: "Pune", lambda: "fahrenheit", get_json=api).answer()
    assert api.calls[1][1]["temperature_unit"] == "fahrenheit"
    assert api.calls[1][1]["wind_speed_unit"] == "mph"


def test_off_without_a_location() -> None:
    api = FakeOpenMeteo()
    service = WeatherService(lambda: "", get_json=api)
    assert service.brief() is None
    assert "Settings > System > Weather location" in service.answer()
    assert api.calls == []
    # Asking about a named place still works.
    assert "in Pune" in service.answer(place="pune")


def test_failures_are_replies_not_crashes() -> None:
    api = FakeOpenMeteo()
    api.fail = True
    service = WeatherService(lambda: "Pune", get_json=api)
    assert "couldn't reach" in service.answer()
    assert service.brief() is None


def test_geocode() -> None:
    api = FakeOpenMeteo()
    assert geocode("Pune, Elsewhere", api).latitude == 1.0
    assert geocode("Pune", api).name == "Pune, Maharashtra, India"
    exact = geocode("18.52, 73.86", api)
    assert (exact.latitude, exact.longitude) == (18.52, 73.86)
    with pytest.raises(WeatherError):
        geocode("Nowhere", lambda _u, _p: {})


def test_planner_routes_weather_without_the_model() -> None:
    class Offline:
        def is_online(self) -> bool:
            return False

    decision = Planner(Offline()).make_decision("what's the weather tomorrow")  # type: ignore[arg-type]
    assert decision.decision_type == DecisionType.REMINDERS
    assert decision.arguments == {"action": "weather", "day": 1, "place": ""}
