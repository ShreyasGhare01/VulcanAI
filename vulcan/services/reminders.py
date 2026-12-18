"""Reminders, timers and the morning brief: local, no model call, nothing leaves the computer.

Said or typed to Vulcan (the planner routes these before any model call, so they also work
when Ollama is down):
- "remind me in 20 minutes to check the oven", "remind me at 5pm to call mum",
  "remind me tomorrow at 9 to send the report", "remind me to stretch in an hour"
- repeating: "remind me every day at 8 to take my pills", "every weekday at 7:30am to ...",
  "remind me to water the plants every monday and thursday evening", "remind me daily to ..."
- "set a timer for 10 minutes", "set a 25 minute timer for focus", "timer 90 seconds"
- "list reminders" / "my timers", "cancel reminder 3", "cancel all timers", "snooze 5 minutes"
- "morning brief", "brief me", "good morning"

Reminders are kept in <workspace>/reminders.json, so they survive a restart. ReminderService
checks them every second on its own thread. When one is due it goes to the HUD (a chat line,
a toast, a chime and, if replies are read aloud, Vulcan says it) and to the desktop's own
notifications (notify-send on Linux, a toast on Windows). One that comes due while no HUD is
open waits and is shown, as missed, when a HUD connects.

The morning brief is built from what Vulcan already has (the date, today's reminders, work
waiting for review, yesterday's Life Log). It is shown once a day, in the first HUD that is
open at or after brief.time (HUD Settings > System), up to BRIEF_WINDOW_HOURS later.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from vulcan.utils.logging import get_logger

REMINDERS_FILE = "reminders.json"
# How late after brief.time the brief is still shown when a HUD first opens that day.
BRIEF_WINDOW_HOURS = 12
# How often the brief is tried again while it's due and no HUD is open (it reads the Life Log).
BRIEF_RETRY_SECONDS = 15
DEFAULT_SNOOZE_MINUTES = 10
# Times without a clock time: "remind me tomorrow to ..." is at 9 AM.
PART_OF_DAY = {"morning": 9, "afternoon": 15, "evening": 18, "night": 20, "tonight": 20}
DEFAULT_HOUR = 9
ICON = Path(__file__).resolve().parent.parent / "desktop" / "assets" / "vulcan.png"

logger = get_logger("reminders")

# ---------------------------------------------------------------- parsing

NUMBER_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "fifty": 50,
    "sixty": 60,
    "ninety": 90,
    "a couple of": 2,
    "a few": 3,
}
UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}
_NUM = (
    r"(?:\d+(?:\.\d+)?|"
    + "|".join(re.escape(w) for w in sorted(NUMBER_WORDS, key=len, reverse=True))
    + r")"
)
_UNIT = r"(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|hr|h)"
_DUR_PART = rf"(?:{_NUM}\s*-?\s*{_UNIT}|half\s+an?\s+hour|(?:and\s+)?a\s+half)"
DURATION = rf"{_DUR_PART}(?:\s*(?:,|and)?\s*{_DUR_PART})*"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_CLOCK = r"(?:noon|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm)?)"
_CLOCK_AMPM = r"(?:noon|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm))"
_DAY = (
    r"(?:today|tonight|tomorrow(?:\s+(?:morning|afternoon|evening|night))?"
    r"|this\s+(?:morning|afternoon|evening)"
    r"|(?:on\s+|next\s+)?(?:"
    + "|".join(WEEKDAYS)
    + r")(?:\s+(?:morning|afternoon|evening|night))?)"
)
# Phrases that say when, in the order they are tried at each end of the reminder's text.
WHEN_PATTERNS = (
    ("in", rf"(?:in|after|for)\s+(?P<v>{DURATION})"),
    ("at", rf"(?:at|by|for|@)\s+(?P<v>{_CLOCK})"),
    ("at", rf"(?P<v>{_CLOCK_AMPM})"),
    ("day", rf"(?P<v>{_DAY})"),
)
# Repeating reminders. "every <day word>" is taken anywhere in the text; the bare words
# ("daily", "on weekdays", "on mondays") only at either end, so "check the daily report" stays
# part of what to be reminded of.
_WEEKDAY = "|".join(WEEKDAYS)
_EVERY = re.compile(
    rf"\b(?:every|each)\s+(?:single\s+)?(?P<v>day|morning|afternoon|evening|night|week\s*day"
    rf"|weekend(?:\s+day)?|(?:{_WEEKDAY})(?:\s*(?:,\s*and|,|and|&)\s*(?:{_WEEKDAY}))*)s?"
    r"(?:\s+(?P<part>morning|afternoon|evening|night))?\b",
    re.IGNORECASE,
)
_BARE_REPEAT = (
    rf"(?P<v>daily|(?:on\s+)?(?:weekdays|weekends)|on\s+(?:{_WEEKDAY})s"
    rf"(?:\s*(?:,|and|&)\s*(?:{_WEEKDAY})s)*)"
)
_EVERY_INTERVAL = re.compile(r"\bevery\s+(?:\d+|few|couple|other|hour|minute|half)", re.I)
LEADING_PREFIX = re.compile(
    r"^(?:(?:hey\s+|ok\s+|okay\s+)?vulcan[,:]?\s+)?(?:please\s+|can you\s+|could you\s+)?",
    re.IGNORECASE,
)


class ReminderParseError(ValueError):
    """A reminder command Vulcan recognised but couldn't make sense of; the message says how."""


def _number(word: str) -> float:
    word = word.strip().lower()
    return float(NUMBER_WORDS[word]) if word in NUMBER_WORDS else float(word)


def parse_duration(text: str) -> float | None:
    """Seconds in "10 minutes", "1h30m", "an hour and a half", "half an hour"; None if none."""
    text = text.lower().replace("-", " ")
    if not re.fullmatch(rf"\s*{DURATION}\s*", text):
        return None
    total = 0.0
    last_unit = 0
    for m in re.finditer(rf"half\s+an?\s+hour|a\s+half|({_NUM})\s*({_UNIT})", text):
        if m.group(0).startswith("half"):
            total += 1800
        elif m.group(1) is None:  # "... and a half": half of the unit before it
            total += last_unit / 2
        else:
            last_unit = UNIT_SECONDS[m.group(2)[0]]
            total += _number(m.group(1)) * last_unit
    return total if total > 0 else None


def say_duration(seconds: float) -> str:
    """60 -> "1 minute", 5400 -> "1 hour 30 minutes", 45 -> "45 seconds"."""
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    for value, unit in ((hours, "hour"), (minutes, "minute"), (secs, "second")):
        if value:
            parts.append(f"{value} {unit}{'' if value == 1 else 's'}")
    return " ".join(parts) or "0 seconds"


def say_time(when: datetime, now: datetime) -> str:
    """ "at 5:30 PM", "tomorrow at 9:00 AM", "Monday at 9:00 AM" or "on 3 Jan at 9:00 AM"."""
    clock = when.strftime("%I:%M %p").lstrip("0")
    days = (when.date() - now.date()).days
    if days == 0:
        return f"at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if 1 < days < 7:
        return f"{when.strftime('%A')} at {clock}"
    return f"on {when.day} {when.strftime('%b')} at {clock}"


def _clock(text: str) -> tuple[int, int, str | None]:
    """(hour, minute, "am"/"pm"/None) from "5", "5:30", "5pm", "17:30", "noon"."""
    text = text.strip().lower()
    if text == "noon":
        return 12, 0, "pm"
    if text == "midnight":
        return 0, 0, "am"
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text)
    if not m:
        raise ReminderParseError(f"I couldn't read the time '{text}'.")
    hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if minute > 59 or hour > 23 or (ampm and not 1 <= hour <= 12):
        raise ReminderParseError(f"'{text}' isn't a time of day.")
    return hour, minute, ampm


def _resolve(when: dict[str, str], now: datetime) -> datetime:
    """The moment that "in 10 minutes", "at 5", "tomorrow at 9am" or "friday evening" means."""
    if "in" in when:
        seconds = parse_duration(when["in"])
        if seconds is None:
            raise ReminderParseError(f"I couldn't read '{when['in']}' as a length of time.")
        return now + timedelta(seconds=seconds)

    day_text = when.get("day", "").lower()
    part = next((p for p in PART_OF_DAY if p in day_text), None)
    if day_text.startswith("tonight"):
        part = "tonight"
    # Which day: None means "the next time it's that time".
    day: date | None = None
    if day_text.startswith("today") or day_text.startswith("this ") or part == "tonight":
        day = now.date()
    elif day_text.startswith("tomorrow"):
        day = now.date() + timedelta(days=1)
    else:
        for i, name in enumerate(WEEKDAYS):
            if name in day_text:
                ahead = (i - now.weekday()) % 7
                if ahead == 0 and day_text.startswith("next"):
                    ahead = 7
                day = now.date() + timedelta(days=ahead)
                break

    if "at" in when:
        hour, minute, ampm = _clock(when["at"])
        hours = [hour]
        if ampm == "pm" and hour != 12:
            hours = [hour + 12]
        elif ampm == "am" and hour == 12:
            hours = [0]
        elif ampm is None and 1 <= hour <= 12:
            # "at 5": in the afternoon if the day part says so, else whichever comes next.
            if part in ("afternoon", "evening", "night", "tonight"):
                hours = [hour % 12 + 12]
            elif part == "morning":
                hours = [hour % 12]
            elif day is not None and day != now.date():
                hours = [hour % 12 if hour >= 7 else hour % 12 + 12]
            else:
                hours = [hour % 12, hour % 12 + 12]
    elif part is not None:
        hours, minute = [PART_OF_DAY[part]], 0
    elif day is not None:
        hours, minute = [DEFAULT_HOUR], 0
    else:
        raise ReminderParseError("I couldn't tell when.")

    days = [day] if day is not None else [now.date(), now.date() + timedelta(days=1)]
    for d in days:
        for h in sorted(hours):
            candidate = datetime(d.year, d.month, d.day, h, minute)
            if candidate > now:
                return candidate
    # A time on a fixed day that has passed ("today at 8am" at noon; "friday" when it's
    # Friday evening): a weekday means next week, otherwise say so.
    if day is not None and any(name in day_text for name in WEEKDAYS):
        d = day + timedelta(days=7)
        return datetime(d.year, d.month, d.day, sorted(hours)[0], minute)
    raise ReminderParseError("That time has already passed today.")


def _repeat_spec(words: str) -> str:
    """ "daily", "weekdays", "weekends" or "days:0,3" (Monday is 0) for "day", "weekday",
    "monday and thursday", ..."""
    words = words.lower()
    if words in ("day", "morning", "afternoon", "evening", "night", "daily"):
        return "daily"
    if "weekend" in words:
        return "weekends"
    if re.sub(r"\s+", "", words).startswith("weekday"):
        return "weekdays"
    days = sorted({i for i, name in enumerate(WEEKDAYS) if name in words})
    return "days:" + ",".join(str(d) for d in days)


def repeat_days(spec: str) -> set[int]:
    """The weekdays (Monday is 0) a repeat spec goes off on."""
    if spec == "weekdays":
        return {0, 1, 2, 3, 4}
    if spec == "weekends":
        return {5, 6}
    if spec.startswith("days:"):
        return {int(d) for d in spec[5:].split(",") if d.strip().isdigit()}
    return set(range(7))


def next_occurrence(spec: str, hour: int, minute: int, after: datetime) -> datetime:
    """The first time after `after` that a repeating reminder at hour:minute goes off."""
    days = repeat_days(spec) or set(range(7))
    for i in range(8):
        d = after.date() + timedelta(days=i)
        if d.weekday() in days:
            candidate = datetime(d.year, d.month, d.day, hour, minute)
            if candidate > after:
                return candidate
    raise ReminderParseError("I couldn't work out when that repeats.")


def say_repeat(spec: str, when: datetime) -> str:
    """ "every day at 8:00 AM", "every weekday at 7:30 AM", "every Monday and Thursday at ..." """
    clock = when.strftime("%I:%M %p").lstrip("0")
    if spec == "daily":
        return f"every day at {clock}"
    if spec in ("weekdays", "weekends"):
        return f"every {spec[:-1]} at {clock}"
    names = [WEEKDAYS[d].capitalize() for d in sorted(repeat_days(spec))]
    days = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"every {days} at {clock}"


def _split_repeat(rest: str) -> tuple[str, str, str | None]:
    """Takes a repeat phrase out of rest; returns (what's left, spec or "", part of day)."""
    m = _EVERY.search(rest)
    if m:
        words = m.group("v")
        part = m.group("part") or (words.lower() if words.lower() in PART_OF_DAY else None)
        rest = (rest[: m.start()] + " " + rest[m.end() :]).strip()
        return re.sub(r"\s+", " ", rest), _repeat_spec(words), part
    start = re.match(rf"^\s*,?\s*{_BARE_REPEAT}\b\s*,?", rest, re.IGNORECASE)
    end = re.search(rf"\s*,?\s*\b{_BARE_REPEAT}\s*[.!?]*$", rest, re.IGNORECASE)
    m = start or end
    if m is None:
        return rest, "", None
    words = re.sub(r"^on\s+", "", m.group("v").lower())
    rest = rest[: m.start()] + rest[m.end() :] if m is end else rest[m.end() :]
    return rest.strip(), _repeat_spec(words), None


def _first_repeat(spec: str, when: dict[str, str], part: str | None, now: datetime) -> datetime:
    """When a repeating reminder first goes off: the next matching day at its time."""
    if "in" in when:
        raise ReminderParseError("A repeating reminder needs a time of day, not 'in ...'.")
    day_text = when.get("day", "").lower()
    part = part or next((p for p in PART_OF_DAY if p in day_text), None)
    if "at" in when:
        hour, minute, ampm = _clock(when["at"])
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        elif ampm is None and 1 <= hour <= 12:
            if part in ("afternoon", "evening", "night", "tonight"):
                hour = hour % 12 + 12
            elif part != "morning":
                # "every day at 8" is 8 AM; "every day at 5" is 5 PM.
                hour = hour % 12 if hour >= 7 else hour % 12 + 12
    else:
        hour, minute = PART_OF_DAY.get(part or "", DEFAULT_HOUR), 0
    return next_occurrence(spec, hour, minute, now)


def _split_when(rest: str) -> tuple[str, dict[str, str]]:
    """Takes the "when" phrases off both ends of rest; returns (what's left, the phrases)."""
    when: dict[str, str] = {}
    changed = True
    while changed and rest:
        changed = False
        for key, pattern in WHEN_PATTERNS:
            if key in when:
                continue
            start = re.match(rf"^\s*,?\s*{pattern}\b\s*,?", rest, re.IGNORECASE)
            end = re.search(rf"\s*,?\s*\b{pattern}\s*[.!?]*$", rest, re.IGNORECASE)
            m = start or end
            if m is None:
                continue
            when[key] = m.group("v")
            rest = rest[: m.start()] + rest[m.end() :] if m is end else rest[m.end() :]
            changed = True
    return rest.strip(" ,.!?"), when


def parse_command(text: str, now: datetime | None = None) -> dict[str, Any] | None:
    """What a message asks of reminders, or None when it isn't about them (it goes to the
    model then). The dict has an "action": add, list, cancel, snooze, brief or help (help
    carries a "message" saying how to phrase it)."""
    now = now or datetime.now()
    cleaned = LEADING_PREFIX.sub("", text.strip()).replace("\u2019", "'")
    lowered = cleaned.lower().rstrip(" .!?")
    lowered = re.sub(r"\s+", " ", lowered)

    if re.fullmatch(
        r"(?:give me |show me |what's |whats |what is )?(?:my |the |a |today's )?"
        r"(?:morning|daily) (?:brief|briefing|update)|brief me|good morning(?:,? vulcan)?",
        lowered,
    ):
        return {"action": "brief"}

    if re.fullmatch(
        r"(?:list|show|show me|read|read me|what are|what're|tell me)?\s*"
        r"(?:all\s+)?(?:my|the)?\s*(?:upcoming |active )?(?:reminders|timers|reminders and timers)"
        r"|do i have any (?:reminders|timers)|any (?:reminders|timers)",
        lowered,
    ):
        return {"action": "list"}

    m = re.fullmatch(
        r"(?:cancel|delete|remove|stop|clear|dismiss)\s+(?:the\s+|my\s+)?(all\s+)?(?:(?:my|the)\s+)?"
        r"(reminder|reminders|timer|timers)(?:\s+(?:number\s+|no\.?\s*|#)?(\d+))?",
        lowered,
    )
    if m:
        kind = "timer" if m.group(2).startswith("timer") else "reminder"
        return {
            "action": "cancel",
            "kind": kind,
            "all": bool(m.group(1)) or m.group(2).endswith("s"),
            "id": int(m.group(3)) if m.group(3) else None,
        }

    m = re.fullmatch(
        rf"snooze(?: it| that| the (?:reminder|timer))?(?: (?:for )?({DURATION}))?", lowered
    )
    if m:
        seconds = parse_duration(m.group(1)) if m.group(1) else DEFAULT_SNOOZE_MINUTES * 60
        return {"action": "snooze", "seconds": seconds}

    # Timers: "set a timer for 10 minutes", "set a 25 minute timer for focus", "timer 90 seconds".
    m = re.fullmatch(
        rf"(?:(?:set|start|make|put on|give me)\s+)?(?:a\s+|an\s+|the\s+)?(?:(?P<d1>{DURATION})\s+)?"
        rf"timer(?:\s+(?:for|of|on)?\s*(?P<d2>{DURATION}))?"
        rf"(?:\s+(?:for|called|named|labelled|labeled|to)\s+(?P<label>.+))?",
        lowered.replace("-", " "),
    )
    if m:
        duration = m.group("d1") or m.group("d2")
        if not duration:
            return {
                "action": "help",
                "message": "How long? Say, for example, 'set a timer for 10 minutes'.",
            }
        seconds = parse_duration(duration)
        if seconds is None:
            return {
                "action": "help",
                "message": f"I couldn't read '{duration}' as a length of time.",
            }
        label = (m.group("label") or "").strip()
        return {
            "action": "add",
            "kind": "timer",
            "text": label or f"{say_duration(seconds)} timer",
            "due": (now + timedelta(seconds=seconds)).timestamp(),
            "seconds": seconds,
        }

    # Reminders: "remind me [when] to <what> [when]".
    m = re.match(
        r"(?:set (?:a|an) (?P<daily>daily |repeating |recurring )?reminder|remind me)\b"
        r"[\s,:]*(?P<rest>.*)$",
        cleaned,
        re.IGNORECASE,
    )
    if not m:
        return None
    rest, repeat, part = _split_repeat(m.group("rest"))
    if not repeat and (m.group("daily") or "").strip().lower() == "daily":
        repeat = "daily"
    if not repeat and _EVERY_INTERVAL.search(rest):
        return {
            "action": "help",
            "message": "I can repeat a reminder every day, on weekdays, at weekends or on "
            "chosen days, such as 'remind me every weekday at 8am to stretch'. Not every few "
            "hours or minutes yet.",
        }
    rest, when = _split_when(rest)
    if not repeat:
        rest, repeat, part = _split_repeat(rest)
    task = re.sub(r"^(?:to|that|about)\s+", "", rest, flags=re.IGNORECASE).strip(" ,.")
    if repeat:
        if not task:
            return {
                "action": "help",
                "message": "What should I remind you about? Say 'remind me every day at 8 "
                "to ...'.",
            }
        try:
            first = _first_repeat(repeat, when, part, now)
        except ReminderParseError as e:
            return {
                "action": "help",
                "message": f"{e} Say, for example, 'remind me every day at 8am to {task}'.",
            }
        return {
            "action": "add",
            "kind": "reminder",
            "text": task,
            "due": first.timestamp(),
            "repeat": repeat,
        }
    if not when:
        # "remind me what we talked about" is a question for the model, not a reminder.
        if re.match(r"^(?:to|that|about)\b", rest, re.IGNORECASE) or not rest:
            return {
                "action": "help",
                "message": "When should I remind you? Say, for example, 'remind me in 20 minutes "
                "to check the oven' or 'remind me at 5pm to call mum'.",
            }
        return None
    if not task:
        return {
            "action": "help",
            "message": "What should I remind you about? Say 'remind me in 10 minutes to ...'.",
        }
    try:
        due = _resolve(when, now)
    except ReminderParseError as e:
        return {
            "action": "help",
            "message": f"{e} Say, for example, 'remind me at 5:30pm to {task}' "
            f"or 'remind me in 2 hours to {task}'.",
        }
    return {"action": "add", "kind": "reminder", "text": task, "due": due.timestamp()}


# ---------------------------------------------------------------- storage


@dataclass
class Reminder:
    id: int
    kind: str  # reminder | timer
    text: str
    due: float  # epoch seconds
    created: float
    fired_at: float | None = None  # set when it came due; it is removed once a HUD has shown it
    # "" for once; "daily", "weekdays", "weekends" or "days:0,3" for a repeating reminder.
    # When one comes due it moves on to its next time, and a one-off copy is what goes off.
    repeat: str = ""


class ReminderStore:
    """<workspace>/reminders.json: the reminders, the next id and the day the brief was shown."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self.items: list[Reminder] = []
        self.next_id = 1
        self.brief_day = ""
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            logger.error(f"Couldn't read {self.path}, starting with no reminders: {e}")
            return
        for raw in data.get("reminders", []):
            try:
                self.items.append(Reminder(**raw))
            except TypeError:
                logger.warning(f"Skipped a reminder that couldn't be read: {raw!r}")
        self.next_id = max([int(data.get("next_id", 1))] + [r.id + 1 for r in self.items])
        self.brief_day = str(data.get("brief_day", ""))

    def save(self) -> None:
        with self._lock:
            data = {
                "next_id": self.next_id,
                "brief_day": self.brief_day,
                "reminders": [asdict(r) for r in self.items],
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def add(self, kind: str, text: str, due: float, repeat: str = "") -> Reminder:
        with self._lock:
            r = Reminder(self.next_id, kind, text, due, time.time(), repeat=repeat)
            self.next_id += 1
            self.items.append(r)
            self.save()
            return r

    def remove(self, ids: set[int]) -> list[Reminder]:
        with self._lock:
            gone = [r for r in self.items if r.id in ids]
            if gone:
                self.items = [r for r in self.items if r.id not in ids]
                self.save()
            return gone

    def upcoming(self) -> list[Reminder]:
        with self._lock:
            return sorted((r for r in self.items if r.fired_at is None), key=lambda r: r.due)

    def missed(self) -> list[Reminder]:
        with self._lock:
            return sorted((r for r in self.items if r.fired_at is not None), key=lambda r: r.due)

    def take_due(self, now: float) -> list[Reminder]:
        """Marks the reminders that are due as fired and returns them. A repeating one stays,
        moved on to its next time, and a one-off copy of it (with a new id) is what fires: one
        copy however many times it came due while Vulcan was off."""
        with self._lock:
            due = [r for r in self.items if r.fired_at is None and r.due <= now]
            fired = []
            for r in due:
                if not r.repeat:
                    r.fired_at = now
                    fired.append(r)
                    continue
                copy = Reminder(self.next_id, r.kind, r.text, r.due, now, fired_at=now)
                self.next_id += 1
                self.items.append(copy)
                fired.append(copy)
                at = datetime.fromtimestamp(r.due)
                after = max(datetime.fromtimestamp(now), at)
                r.due = next_occurrence(r.repeat, at.hour, at.minute, after).timestamp()
            if fired:
                self.save()
            return fired


# ---------------------------------------------------------------- desktop notifications


def notify_desktop(title: str, body: str) -> bool:
    """Shows a notification from the desktop itself, so a reminder is seen even when the HUD
    is behind other windows. notify-send on Linux (libnotify, on Ubuntu by default), a
    PowerShell toast on Windows. Best effort: False if it couldn't be shown."""
    try:
        if sys.platform.startswith("linux"):
            exe = shutil.which("notify-send")
            if exe is None:
                return False
            args = [exe, "--app-name=Vulcan", "--urgency=critical"]
            if ICON.exists():
                args.append(f"--icon={ICON}")
            subprocess.Popen(
                [*args, title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            return True
        if sys.platform == "win32":
            # The text goes in environment variables, never into the script, and is XML-escaped
            # there, so nothing in a reminder can change what the script does.
            script = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications,"
                " ContentType=WindowsRuntime] > $null;"
                "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument,"
                " ContentType=WindowsRuntime] > $null;"
                "$t = [Security.SecurityElement]::Escape($env:VULCAN_TOAST_TITLE);"
                "$b = [Security.SecurityElement]::Escape($env:VULCAN_TOAST_BODY);"
                "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
                "$x.LoadXml(\"<toast scenario='reminder'><visual><binding template='ToastGeneric'>"
                "<text>$t</text><text>$b</text></binding></visual><actions>"
                "<action content='Dismiss' arguments='dismiss' activationType='system'/>"
                '</actions></toast>");'
                "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)"
                ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
            )
            env = {**os.environ, "VULCAN_TOAST_TITLE": title, "VULCAN_TOAST_BODY": body}
            subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return True
    except OSError as e:
        logger.warning(f"Couldn't show a desktop notification: {e}")
    return False


# ---------------------------------------------------------------- the brief


@dataclass
class BriefSources:
    """Where the brief's facts come from; each returns plain data and may fail (skipped)."""

    workflows: Callable[[], list[dict[str, Any]]] = lambda: []
    life_log: Callable[[int], list[dict[str, Any]]] = lambda _limit: []
    model_online: Callable[[], bool] | None = None
    # One sentence about today's weather, or None (no location set, or it couldn't be fetched).
    weather: Callable[[], str | None] = lambda: None


def _greeting(now: datetime) -> str:
    if now.hour < 12:
        return "Good morning"
    if now.hour < 18:
        return "Good afternoon"
    return "Good evening"


def build_brief(store: ReminderStore, sources: BriefSources, now: datetime | None = None) -> str:
    """The morning brief as plain sentences (it may be read aloud). No model call."""
    now = now or datetime.now()
    clock = now.strftime("%I:%M %p").lstrip("0")
    lines = [
        f"{_greeting(now)}. It's {now.strftime('%A')}, {now.day} {now.strftime('%B')}, {clock}."
    ]
    try:
        weather = sources.weather()
        if weather:
            lines.append(weather)
    except Exception as e:
        logger.warning(f"Brief: couldn't get the weather: {e}")

    end_of_day = datetime(now.year, now.month, now.day) + timedelta(days=1)
    today = [r for r in store.upcoming() if r.due < end_of_day.timestamp()]
    later = [r for r in store.upcoming() if r.due >= end_of_day.timestamp()]
    if today:
        items = "; ".join(
            f"{datetime.fromtimestamp(r.due).strftime('%I:%M %p').lstrip('0')}: {r.text}"
            for r in today[:6]
        )
        lines.append(
            f"Today you have {len(today)} reminder{'s' if len(today) != 1 else ''}: {items}."
        )
    else:
        lines.append("No reminders for today.")
    if later:
        nxt = later[0]
        lines.append(
            f"Next after today: {nxt.text}, {say_time(datetime.fromtimestamp(nxt.due), now)}."
        )
    missed = store.missed()
    if missed:
        lines.append(
            f"You missed {len(missed)} while Vulcan wasn't open: "
            + "; ".join(r.text for r in missed[:3])
            + "."
        )

    try:
        flows = sources.workflows()
        need = [w for w in flows if w.get("status") in ("review", "failed")]
        running = [w for w in flows if w.get("status") in ("running", "paused")]
        if need:
            lines.append(
                f"{len(need)} workflow{'s' if len(need) != 1 else ''} need{'' if len(need) != 1 else 's'} you: "
                + "; ".join(str(w.get("goal", "")) for w in need[:3])
                + "."
            )
        if running:
            lines.append(
                f"{len(running)} workflow{'s are' if len(running) != 1 else ' is'} still going."
            )
    except Exception as e:
        logger.warning(f"Brief: couldn't read workflows: {e}")

    try:
        start = datetime(now.year, now.month, now.day) - timedelta(days=1)
        entries = [
            e
            for e in sources.life_log(300)
            if start.timestamp() <= float(e.get("timestamp", 0)) < start.timestamp() + 86400
            and e.get("subsystem") != "reminders"
        ]
        if entries:
            files = sum(1 for e in entries if e.get("subsystem") == "files")
            failed = sum(1 for e in entries if e.get("result") not in ("ok", "success"))
            text = (
                f"Yesterday Vulcan logged {len(entries)} action{'s' if len(entries) != 1 else ''}"
            )
            extra = []
            if files:
                extra.append(f"{files} with changed files in watched folders")
            if failed:
                extra.append(f"{failed} that didn't go through")
            lines.append(text + (f", {' and '.join(extra)}." if extra else "."))
    except Exception as e:
        logger.warning(f"Brief: couldn't read the Life Log: {e}")

    if sources.model_online is not None:
        try:
            if not sources.model_online():
                lines.append(
                    "Heads up: Ollama isn't running, so chat replies will fail until it is."
                )
        except Exception:
            pass
    return " ".join(lines)


# ---------------------------------------------------------------- the service


def _no_record(*_args: Any, **_kwargs: Any) -> None:
    """Records nothing (a ReminderService without a Life Log)."""


def _reminder_payload(r: Reminder, missed: bool = False) -> dict[str, Any]:
    return {
        "type": "reminder",
        "reminder_id": r.id,
        "kind": r.kind,
        "text": r.text,
        "due": r.due,
        "missed": missed,
    }


class ReminderService:
    """Keeps the reminders, fires them on time and shows the brief once a day.

    listener(message) sends a message to every open HUD and returns False when none is open
    (the bridge's deliver). brief_time() gives the current brief.time setting ("HH:MM", ""
    for off), read on every check so a change in Settings applies at once.
    """

    def __init__(
        self,
        workspace_dir: str,
        sources: BriefSources | None = None,
        brief_time: Callable[[], str] = lambda: "",
        record: Callable[..., None] | None = None,
        desktop_notify: Callable[[str, str], bool] = notify_desktop,
        clock: Callable[[], datetime] = datetime.now,
        weather: Callable[[int, str], str] | None = None,
    ):
        self.store = ReminderStore(Path(workspace_dir) / REMINDERS_FILE)
        # Answers "what's the weather" (WeatherService.answer(day, place)); None: not set up.
        self.weather = weather
        self.sources = sources or BriefSources()
        self.brief_time = brief_time
        self.record = record or _no_record
        self.desktop_notify = desktop_notify
        self.clock = clock
        self._listener: Callable[[dict[str, Any]], bool] = lambda _m: False
        # Reminders that went off lately, by id, so the HUD's Snooze and "snooze" still work
        # after the HUD has shown them (which removes them from the store).
        self._recent: dict[int, Reminder] = {}
        self._last_fired: Reminder | None = None
        # With no HUD open when the brief is due, it's tried again at most this often.
        self._brief_retry_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- wiring ---

    def set_listener(self, listener: Callable[[dict[str, Any]], bool]) -> None:
        self._listener = listener

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="reminders", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.tick()
            except Exception as e:  # The loop must keep running for the next reminder.
                logger.error(f"Reminder check failed: {e}")

    # --- what the HUD sees ---

    def snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "reminder_id": r.id,
                "kind": r.kind,
                "text": r.text,
                "due": r.due,
                "repeat": say_repeat(r.repeat, datetime.fromtimestamp(r.due)) if r.repeat else "",
            }
            for r in self.store.upcoming()
        ]

    def _changed(self) -> None:
        self._listener({"type": "reminders", "reminders": self.snapshot()})

    def on_connect(self) -> list[dict[str, Any]]:
        """Messages for a HUD that just connected: the list (when there is one; a HUD starts
        with none), then reminders it missed. The missed ones count as shown once sent."""
        upcoming = self.snapshot()
        messages: list[dict[str, Any]] = (
            [{"type": "reminders", "reminders": upcoming}] if upcoming else []
        )
        missed = self.store.missed()
        messages += [_reminder_payload(r, missed=True) for r in missed]
        if missed:
            self.store.remove({r.id for r in missed})
        return messages

    # --- the clock ---

    def tick(self) -> None:
        """Fires what's due and shows the brief when it's time. Called every second."""
        now = self.clock()
        due = self.store.take_due(now.timestamp())
        for r in due:
            label = "Timer done" if r.kind == "timer" else "Reminder"
            self.desktop_notify(f"Vulcan: {label}", r.text)
            self._last_fired = self._recent[r.id] = r
            if len(self._recent) > 20:
                self._recent.pop(next(iter(self._recent)))
            self.record("reminders", f"{label}: {r.text}", "ok", f"{label} went off: {r.text}")
            if self._listener(_reminder_payload(r)):
                self.store.remove({r.id})
        if due:
            self._changed()
        self._maybe_brief(now)

    def brief_due(self, now: datetime) -> bool:
        raw = (self.brief_time() or "").strip()
        if not raw or self.store.brief_day == now.date().isoformat():
            return False
        try:
            hour, minute = (int(x) for x in raw.split(":"))
        except ValueError:
            return False
        at = datetime(now.year, now.month, now.day, hour, minute)
        return at <= now < at + timedelta(hours=BRIEF_WINDOW_HOURS)

    def _maybe_brief(self, now: datetime) -> None:
        if not self.brief_due(now) or now.timestamp() < self._brief_retry_at:
            return
        self._brief_retry_at = now.timestamp() + BRIEF_RETRY_SECONDS
        text = build_brief(self.store, self.sources, now)
        if self._listener({"type": "brief", "text": text, "scheduled": True}):
            self.store.brief_day = now.date().isoformat()
            self.store.save()
            self.desktop_notify("Vulcan: morning brief", text.split(". ", 1)[-1][:200])
            self.record("reminders", "Morning brief shown", "ok", text)

    # --- commands (from the planner, and the HUD's buttons) ---

    def handle(self, command: dict[str, Any]) -> str:
        """Carries out a parsed command and returns Vulcan's reply."""
        action = command.get("action")
        now = self.clock()
        if action == "help":
            return str(command.get("message", ""))
        if action == "weather":
            if self.weather is None:
                return "Weather isn't available here."
            return self.weather(int(command.get("day") or 0), str(command.get("place") or ""))
        if action == "brief":
            text = build_brief(self.store, self.sources, now)
            # Asked for today: the scheduled one isn't shown again.
            self.store.brief_day = now.date().isoformat()
            self.store.save()
            return text
        if action == "add":
            repeat = str(command.get("repeat") or "")
            r = self.store.add(command["kind"], command["text"], float(command["due"]), repeat)
            self._changed()
            when = datetime.fromtimestamp(r.due)
            self.record(
                "reminders", f"Set {r.kind} {r.id}: {r.text}", "ok", f"Due {when.isoformat()}"
            )
            if repeat:
                days = (when.date() - now.date()).days
                start = "today" if days == 0 else "tomorrow" if days == 1 else when.strftime("%A")
                return (
                    f"Okay, I'll remind you to {r.text} {say_repeat(repeat, when)}, starting "
                    f"{start}. That's reminder {r.id}; say 'cancel reminder {r.id}' to stop it."
                )
            if r.kind == "timer":
                length = say_duration(command.get("seconds", r.due - now.timestamp()))
                return f"Timer {r.id} set for {length}. It goes off {say_time(when, now)}."
            left = max(0.0, r.due - now.timestamp())
            # "in 1 hour 32 minutes", not "... 13 seconds": seconds only under a minute.
            in_text = say_duration(left if left < 60 else round(left / 60) * 60)
            return f"Okay, I'll remind you to {r.text} {say_time(when, now)} (in {in_text}). That's reminder {r.id}."
        if action == "list":
            items = self.store.upcoming()
            if not items:
                return "You have no reminders or timers set."
            parts = [
                f"{r.id}. {'Timer' if r.kind == 'timer' else 'Reminder'}: {r.text}, "
                + (
                    f"{say_repeat(r.repeat, datetime.fromtimestamp(r.due))} (next "
                    f"{say_time(datetime.fromtimestamp(r.due), now)})"
                    if r.repeat
                    else say_time(datetime.fromtimestamp(r.due), now)
                )
                for r in items
            ]
            return f"You have {len(items)}:\n" + "\n".join(parts)
        if action == "cancel":
            return self.cancel(command.get("kind"), command.get("id"), bool(command.get("all")))
        if action == "snooze":
            return self.snooze(None, float(command.get("seconds") or DEFAULT_SNOOZE_MINUTES * 60))
        return "I didn't understand that reminder command."

    def cancel(self, kind: str | None, rid: int | None, everything: bool = False) -> str:
        items = [r for r in self.store.upcoming() if kind is None or r.kind == kind]
        noun = kind or "reminder"
        if rid is not None:
            gone = self.store.remove({rid})
            if not gone:
                return f"There's no {noun} {rid}. Say 'list reminders' to see them."
            self._changed()
            return f"Cancelled {gone[0].kind} {rid}: {gone[0].text}."
        if not items:
            return f"You have no {noun}s set."
        if len(items) > 1 and not everything:
            listed = "; ".join(f"{r.id}: {r.text}" for r in items)
            return f"You have {len(items)} {noun}s ({listed}). Say 'cancel {noun} <number>' or 'cancel all {noun}s'."
        self.store.remove({r.id for r in items})
        self._changed()
        if len(items) == 1:
            return f"Cancelled {items[0].kind} {items[0].id}: {items[0].text}."
        return f"Cancelled {len(items)} {noun}s."

    def snooze(self, rid: int | None, seconds: float) -> str:
        """Sets the last reminder that went off (or the one with id rid) again, seconds from now."""
        source = self._last_fired if rid is None else self._recent.get(rid)
        if rid is not None and source is None:
            source = next((r for r in self.store.missed() if r.id == rid), None)
        if source is None:
            return "There's nothing to snooze yet."
        self.store.remove({source.id})
        due = self.clock().timestamp() + seconds
        r = self.store.add(source.kind, source.text, due)
        self._changed()
        return f"Snoozed for {say_duration(seconds)}: {r.text}."

    def hud_action(self, action: str, rid: int, minutes: float | None = None) -> str:
        """The HUD's buttons: cancel a reminder, or snooze one that just went off."""
        if action == "cancel":
            return self.cancel(None, rid)
        if action == "snooze":
            return self.snooze(rid, (minutes or DEFAULT_SNOOZE_MINUTES) * 60)
        raise ValueError(f"Unknown reminder action: {action!r}")
