"""Tests for reminders, timers and the morning brief (vulcan/services/reminders.py)."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.services.reminders import (
    BriefSources,
    ReminderService,
    build_brief,
    parse_command,
    parse_duration,
    say_duration,
)

# A Thursday afternoon.
NOW = datetime(2026, 12, 17, 14, 0, 0)


def _due(command: dict[str, Any] | None) -> datetime:
    assert command is not None and command["action"] == "add", command
    return datetime.fromtimestamp(command["due"])


@pytest.mark.parametrize(
    "text,seconds",
    [
        ("10 minutes", 600),
        ("1 hour", 3600),
        ("an hour", 3600),
        ("half an hour", 1800),
        ("90 seconds", 90),
        ("1h30m", 5400),
        ("1 hour and 30 minutes", 5400),
        ("an hour and a half", 5400),
        ("2 hrs", 7200),
        ("five mins", 300),
        ("1.5 hours", 5400),
        ("a few minutes", 180),
    ],
)
def test_durations(text: str, seconds: float) -> None:
    assert parse_duration(text) == seconds


def test_say_duration() -> None:
    assert say_duration(60) == "1 minute"
    assert say_duration(5400) == "1 hour 30 minutes"
    assert say_duration(45) == "45 seconds"


@pytest.mark.parametrize(
    "text,expected,task",
    [
        (
            "remind me in 20 minutes to check the oven",
            NOW + timedelta(minutes=20),
            "check the oven",
        ),
        ("Remind me to stretch in an hour", NOW + timedelta(hours=1), "stretch"),
        ("remind me at 5pm to call mum", datetime(2026, 12, 17, 17, 0), "call mum"),
        ("remind me to call mum at 5:30 pm.", datetime(2026, 12, 17, 17, 30), "call mum"),
        # "at 5" at 2 PM: the next 5 o'clock is this afternoon.
        ("remind me at 5 to leave", datetime(2026, 12, 17, 17, 0), "leave"),
        ("remind me at 9 to read", datetime(2026, 12, 17, 21, 0), "read"),
        ("remind me at 17:45 to stop work", datetime(2026, 12, 17, 17, 45), "stop work"),
        # 11 AM has passed: tomorrow.
        ("remind me at 11am to stand up", datetime(2026, 12, 18, 11, 0), "stand up"),
        (
            "remind me tomorrow at 9am to send the report",
            datetime(2026, 12, 18, 9, 0),
            "send the report",
        ),
        ("remind me to send the report tomorrow", datetime(2026, 12, 18, 9, 0), "send the report"),
        (
            "remind me tomorrow at 3 to water the plants",
            datetime(2026, 12, 18, 15, 0),
            "water the plants",
        ),
        (
            "remind me tonight to take out the bins",
            datetime(2026, 12, 17, 20, 0),
            "take out the bins",
        ),
        ("remind me on monday to pay rent", datetime(2026, 12, 21, 9, 0), "pay rent"),
        ("remind me friday evening to book tickets", datetime(2026, 12, 18, 18, 0), "book tickets"),
        ("remind me at noon tomorrow to eat", datetime(2026, 12, 18, 12, 0), "eat"),
        (
            "Vulcan, remind me in 5 minutes that the tea is ready",
            NOW + timedelta(minutes=5),
            "the tea is ready",
        ),
        ("set a reminder for 6pm to go running", datetime(2026, 12, 17, 18, 0), "go running"),
    ],
)
def test_reminders_are_understood(text: str, expected: datetime, task: str) -> None:
    command = parse_command(text, NOW)
    assert _due(command) == expected
    assert command is not None and command["text"] == task and command["kind"] == "reminder"


def test_a_weekday_that_is_today_but_has_passed_means_next_week() -> None:
    assert _due(parse_command("remind me thursday at 9am to plan", NOW)) == datetime(
        2026, 12, 24, 9
    )


@pytest.mark.parametrize(
    "text,seconds,label",
    [
        ("set a timer for 10 minutes", 600, "10 minutes timer"),
        ("set a 25 minute timer for focus", 1500, "focus"),
        ("timer 90 seconds", 90, "1 minute 30 seconds timer"),
        ("start a timer for 1 hour for the bread", 3600, "the bread"),
        ("set a 5-minute timer", 300, "5 minutes timer"),
    ],
)
def test_timers(text: str, seconds: float, label: str) -> None:
    command = parse_command(text, NOW)
    assert _due(command) == NOW + timedelta(seconds=seconds)
    assert command is not None and command["kind"] == "timer" and command["text"] == label


@pytest.mark.parametrize(
    "text,action",
    [
        ("list reminders", "list"),
        ("what are my reminders?", "list"),
        ("my timers", "list"),
        ("cancel reminder 3", "cancel"),
        ("cancel the timer", "cancel"),
        ("cancel all reminders", "cancel"),
        ("snooze", "snooze"),
        ("snooze 5 minutes", "snooze"),
        ("morning brief", "brief"),
        ("Good morning", "brief"),
        ("brief me", "brief"),
        ("remind me to call mum", "help"),
        ("set a timer", "help"),
        ("remind me at 25:00 to do it", "help"),
    ],
)
def test_other_commands(text: str, action: str) -> None:
    command = parse_command(text, NOW)
    assert command is not None and command["action"] == action


@pytest.mark.parametrize(
    "text",
    [
        "remind me what we talked about yesterday",
        "what time is it?",
        "I set a timer earlier but it didn't go off, why?",
        "good morning, how are you today?",
        "tell me about the morning brief feature",
    ],
)
def test_chat_is_left_to_the_model(text: str) -> None:
    assert parse_command(text, NOW) is None


def test_cancel_details() -> None:
    assert parse_command("cancel reminder 3", NOW) == {
        "action": "cancel",
        "kind": "reminder",
        "all": False,
        "id": 3,
    }
    assert parse_command("cancel all timers", NOW) == {
        "action": "cancel",
        "kind": "timer",
        "all": True,
        "id": None,
    }


def test_planner_routes_reminders_without_the_model() -> None:
    class Offline:
        def is_online(self) -> bool:
            return False

    planner = Planner(Offline())  # type: ignore[arg-type]
    decision = planner.make_decision("set a timer for 5 minutes")
    assert decision.decision_type == DecisionType.REMINDERS
    assert decision.arguments["kind"] == "timer"
    assert planner.make_decision("hello").decision_type == DecisionType.MODEL_UNAVAILABLE


# --- the service ---


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Hud:
    """Stands in for the bridge's deliver(): records messages; connected or not."""

    def __init__(self, connected: bool = True) -> None:
        self.connected = connected
        self.messages: list[dict[str, Any]] = []

    def __call__(self, message: dict[str, Any]) -> bool:
        if self.connected:
            self.messages.append(message)
        return self.connected

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.messages if m["type"] == kind]


def _service(
    tmp_path: Path, clock: Clock, brief_time: str = "", sources: BriefSources | None = None
) -> tuple[ReminderService, Hud, list[tuple[str, str]]]:
    shown: list[tuple[str, str]] = []
    service = ReminderService(
        str(tmp_path),
        sources=sources,
        brief_time=lambda: brief_time,
        desktop_notify=lambda title, body: shown.append((title, body)) is None,
        clock=clock,
    )
    hud = Hud()
    service.set_listener(hud)
    return service, hud, shown


def test_a_reminder_goes_off_on_time(tmp_path: Path) -> None:
    clock = Clock(NOW)
    service, hud, shown = _service(tmp_path, clock)
    reply = service.handle(parse_command("remind me in 10 minutes to check the oven", NOW) or {})
    assert (
        reply
        == "Okay, I'll remind you to check the oven at 2:10 PM (in 10 minutes). That's reminder 1."
    )
    assert hud.of("reminders")[-1]["reminders"][0]["text"] == "check the oven"

    clock.now = NOW + timedelta(minutes=9, seconds=59)
    service.tick()
    assert not hud.of("reminder")

    clock.now = NOW + timedelta(minutes=10)
    service.tick()
    fired = hud.of("reminder")
    assert len(fired) == 1 and fired[0]["text"] == "check the oven" and fired[0]["missed"] is False
    assert shown == [("Vulcan: Reminder", "check the oven")]
    assert hud.of("reminders")[-1]["reminders"] == []
    service.tick()
    assert len(hud.of("reminder")) == 1  # only once


def test_reminders_survive_a_restart(tmp_path: Path) -> None:
    clock = Clock(NOW)
    service, _hud, _ = _service(tmp_path, clock)
    service.handle(parse_command("set a timer for 5 minutes", NOW) or {})
    service.handle(parse_command("remind me tomorrow to pay rent", NOW) or {})
    data = json.loads((tmp_path / "reminders.json").read_text(encoding="utf-8"))
    assert len(data["reminders"]) == 2

    again, _hud2, _ = _service(tmp_path, clock)
    assert "1. Timer: 5 minutes timer, at 2:05 PM" in again.handle({"action": "list"})
    assert "2. Reminder: pay rent, tomorrow at 9:00 AM" in again.handle({"action": "list"})


def test_one_that_goes_off_with_no_hud_open_is_shown_as_missed_later(tmp_path: Path) -> None:
    clock = Clock(NOW)
    service, hud, shown = _service(tmp_path, clock)
    hud.connected = False
    service.handle(parse_command("remind me in 1 minute to stretch", NOW) or {})
    clock.now = NOW + timedelta(minutes=2)
    service.tick()
    assert shown  # the desktop still showed it
    assert "You missed 1" in service.handle({"action": "brief"})

    messages = service.on_connect()
    assert [m["type"] for m in messages] == ["reminder"]
    assert messages[0]["missed"] is True
    assert service.on_connect() == []  # shown once
    service.handle(parse_command("set a timer for 5 minutes", NOW + timedelta(minutes=2)) or {})
    assert [m["type"] for m in service.on_connect()] == ["reminders"]


def test_cancel_and_snooze(tmp_path: Path) -> None:
    clock = Clock(NOW)
    service, hud, _ = _service(tmp_path, clock)
    service.handle(parse_command("set a timer for 5 minutes", NOW) or {})
    service.handle(parse_command("set a timer for 10 minutes for tea", NOW) or {})
    reply = service.handle(parse_command("cancel the timer", NOW) or {})
    assert "You have 2 timers" in reply
    assert (
        service.handle(parse_command("cancel timer 1", NOW) or {})
        == "Cancelled timer 1: 5 minutes timer."
    )
    assert service.handle(parse_command("cancel timer 7", NOW) or {}).startswith(
        "There's no timer 7"
    )

    clock.now = NOW + timedelta(minutes=10)
    service.tick()
    assert hud.of("reminder")[-1]["text"] == "tea"
    assert service.hud_action("snooze", 2, 5) == "Snoozed for 5 minutes: tea."
    clock.now = NOW + timedelta(minutes=15)
    service.tick()
    assert [m["text"] for m in hud.of("reminder")] == ["tea", "tea"]
    assert service.handle(parse_command("snooze", NOW) or {}).startswith("Snoozed for 10 minutes")
    assert (
        service.handle(parse_command("cancel all timers", NOW) or {}) == "Cancelled timer 4: tea."
    )


def test_the_brief_says_what_matters(tmp_path: Path) -> None:
    yesterday = datetime(2026, 12, 16, 15, 0).timestamp()
    sources = BriefSources(
        workflows=lambda: [
            {"goal": "Tidy the notes", "status": "review"},
            {"goal": "Build a skill", "status": "running"},
        ],
        life_log=lambda _limit: [
            {
                "timestamp": yesterday,
                "subsystem": "files",
                "action": "Files changed",
                "result": "ok",
            },
            {
                "timestamp": yesterday,
                "subsystem": "capabilities",
                "action": "Ran git",
                "result": "refused",
            },
            {
                "timestamp": NOW.timestamp(),
                "subsystem": "capabilities",
                "action": "Today",
                "result": "ok",
            },
        ],
        model_online=lambda: False,
    )
    morning = datetime(2026, 12, 17, 7, 30)
    service, _hud, _ = _service(tmp_path, Clock(morning), sources=sources)
    service.handle(parse_command("remind me at 5pm to call mum", morning) or {})
    service.handle(parse_command("remind me on monday to pay rent", morning) or {})
    text = build_brief(service.store, sources, morning)
    assert text.startswith("Good morning. It's Thursday, 17 December, 7:30 AM.")
    assert "Today you have 1 reminder: 5:00 PM: call mum." in text
    assert "Next after today: pay rent, Monday at 9:00 AM." in text
    assert "1 workflow needs you: Tidy the notes." in text
    assert "1 workflow is still going." in text
    assert "Yesterday Vulcan logged 2 actions, 1 with changed files" in text
    assert "1 that didn't go through" in text
    assert "Ollama isn't running" in text


def test_the_brief_is_shown_once_a_day_at_its_time(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 12, 17, 7, 29))
    service, hud, _ = _service(tmp_path, clock, brief_time="07:30")
    service.tick()
    assert not hud.of("brief")

    hud.connected = False  # no HUD open at 7:30: it waits
    clock.now = datetime(2026, 12, 17, 7, 30)
    service.tick()
    hud.connected = True
    clock.now = datetime(2026, 12, 17, 8, 15)
    service.tick()
    service.tick()
    assert len(hud.of("brief")) == 1
    assert hud.of("brief")[0]["text"].startswith("Good morning")

    # Not if Vulcan is first opened late at night, and again the next morning.
    clock.now = datetime(2026, 12, 18, 21, 0)
    service.tick()
    assert len(hud.of("brief")) == 1
    clock.now = datetime(2026, 12, 19, 7, 31)
    service.tick()
    assert len(hud.of("brief")) == 2


def test_asking_for_the_brief_counts_as_todays(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 12, 17, 7, 0))
    service, hud, _ = _service(tmp_path, clock, brief_time="07:30")
    assert service.handle({"action": "brief"}).startswith("Good morning")
    clock.now = datetime(2026, 12, 17, 7, 45)
    service.tick()
    assert not hud.of("brief")


def test_a_broken_file_starts_empty(tmp_path: Path) -> None:
    (tmp_path / "reminders.json").write_text("{not json", encoding="utf-8")
    service, _hud, _ = _service(tmp_path, Clock(NOW))
    assert service.handle({"action": "list"}) == "You have no reminders or timers set."


# --- repeating reminders ---


@pytest.mark.parametrize(
    "text,repeat,first,task",
    [
        (
            "remind me every day at 8 to take my pills",
            "daily",
            datetime(2026, 12, 18, 8),
            "take my pills",
        ),
        (
            "remind me to stretch every weekday at 7:30am",
            "weekdays",
            datetime(2026, 12, 18, 7, 30),
            "stretch",
        ),
        (
            "remind me to water the plants every monday and thursday evening",
            "days:0,3",
            datetime(2026, 12, 17, 18),
            "water the plants",
        ),
        ("remind me daily to drink water", "daily", datetime(2026, 12, 18, 9), "drink water"),
        ("set a daily reminder at 9pm to journal", "daily", datetime(2026, 12, 17, 21), "journal"),
        ("remind me every morning to meditate", "daily", datetime(2026, 12, 18, 9), "meditate"),
        (
            "remind me on weekends at 10 to call mum",
            "weekends",
            datetime(2026, 12, 19, 10),
            "call mum",
        ),
        (
            "remind me to take out the trash on tuesdays at 7pm",
            "days:1",
            datetime(2026, 12, 22, 19),
            "take out the trash",
        ),
        (
            "Vulcan, remind me every friday to submit my hours",
            "days:4",
            datetime(2026, 12, 18, 9),
            "submit my hours",
        ),
    ],
)
def test_repeating_reminders_are_understood(
    text: str, repeat: str, first: datetime, task: str
) -> None:
    command = parse_command(text, NOW)
    assert _due(command) == first
    assert command is not None and command["repeat"] == repeat and command["text"] == task


def test_daily_inside_the_task_is_not_a_repeat() -> None:
    command = parse_command("remind me in 10 minutes to check the daily report", NOW)
    assert command is not None and "repeat" not in command
    assert command["text"] == "check the daily report"


def test_every_few_hours_says_what_works() -> None:
    command = parse_command("remind me every 2 hours to drink water", NOW)
    assert command is not None and command["action"] == "help"
    assert "every day" in command["message"]


def test_a_repeating_reminder_goes_off_and_comes_back(tmp_path: Path) -> None:
    clock = Clock(NOW)  # Thursday 2 PM
    service, hud, shown = _service(tmp_path, clock)
    reply = service.handle(parse_command("remind me every weekday at 9am to stand up", NOW) or {})
    assert reply == (
        "Okay, I'll remind you to stand up every weekday at 9:00 AM, starting tomorrow. "
        "That's reminder 1; say 'cancel reminder 1' to stop it."
    )
    assert hud.of("reminders")[-1]["reminders"][0]["repeat"] == "every weekday at 9:00 AM"

    clock.now = datetime(2026, 12, 18, 9, 0)  # Friday
    service.tick()
    fired = hud.of("reminder")
    assert len(fired) == 1 and fired[0]["text"] == "stand up"
    assert shown == [("Vulcan: Reminder", "stand up")]
    # Still set, now for Monday (the weekend is skipped).
    upcoming = service.store.upcoming()
    assert [r.id for r in upcoming] == [1]
    assert datetime.fromtimestamp(upcoming[0].due) == datetime(2026, 12, 21, 9, 0)
    assert "every weekday at 9:00 AM (next Monday at 9:00 AM)" in service.handle({"action": "list"})

    # Snoozing the one that went off doesn't touch the series.
    assert "Snoozed" in service.handle({"action": "snooze", "seconds": 300})
    assert len(service.store.upcoming()) == 2

    assert "Cancelled reminder 1" in service.handle(parse_command("cancel reminder 1", NOW) or {})
    assert [r.repeat for r in service.store.upcoming()] == [""]


def test_a_repeating_reminder_missed_for_days_fires_once(tmp_path: Path) -> None:
    clock = Clock(NOW)
    service, hud, _ = _service(tmp_path, clock)
    hud.connected = False
    service.handle(parse_command("remind me every day at 8pm to lock the door", NOW) or {})
    clock.now = datetime(2026, 12, 21, 10, 0)  # off from Thursday to Monday morning
    service.tick()
    service.tick()
    messages = service.on_connect()
    assert [m["type"] for m in messages] == ["reminders", "reminder"]
    assert messages[1]["missed"] is True
    upcoming = service.store.upcoming()
    assert len(upcoming) == 1
    assert datetime.fromtimestamp(upcoming[0].due) == datetime(2026, 12, 21, 20, 0)


def test_repeating_reminders_survive_a_restart(tmp_path: Path) -> None:
    clock = Clock(NOW)
    service, _hud, _ = _service(tmp_path, clock)
    service.handle(parse_command("remind me every monday at 9 to plan the week", NOW) or {})
    again, _hud2, _ = _service(tmp_path, clock)
    assert again.store.upcoming()[0].repeat == "days:0"


# --- weather in the brief and in chat ---


def test_the_brief_has_the_weather_line(tmp_path: Path) -> None:
    sources = BriefSources(weather=lambda: "Weather in Pune today: clear, high 30°C, low 18°C.")
    service, _hud, _ = _service(tmp_path, Clock(NOW), sources=sources)
    brief = service.handle({"action": "brief"})
    assert brief.split(". ", 2)[2].startswith("Weather in Pune today")


def test_the_brief_skips_weather_that_fails(tmp_path: Path) -> None:
    def broken() -> str | None:
        raise RuntimeError("offline")

    service, _hud, _ = _service(tmp_path, Clock(NOW), sources=BriefSources(weather=broken))
    assert "No reminders for today." in service.handle({"action": "brief"})


def test_weather_questions_go_to_the_weather_answer(tmp_path: Path) -> None:
    asked: list[tuple[int, str]] = []
    service = ReminderService(
        str(tmp_path),
        clock=Clock(NOW),
        weather=lambda day, place: asked.append((day, place)) or "Sunny.",
    )
    assert service.handle({"action": "weather", "day": 1, "place": "london"}) == "Sunny."
    assert asked == [(1, "london")]
    bare = ReminderService(str(tmp_path / "b"), clock=Clock(NOW))
    assert "isn't available" in bare.handle({"action": "weather", "day": 0, "place": ""})
