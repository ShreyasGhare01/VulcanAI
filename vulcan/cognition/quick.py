"""Quick answers: maths, unit conversions, and the time and date, with no model call.

A small model on a CPU is slow and often wrong at arithmetic, so these are worked out exactly
in Python instead:
- maths: "what's 15% of 240", "12 times 7", "calculate (3 + 4) * 2", "2 to the power of 10",
  "square root of 81"
- units: "convert 5 miles to km", "70 f in c", "how many cups in a liter", "3.5 kg in pounds"
- time: "what time is it", "what's the date", "what day is it", "what time is it in Tokyo"

parse_quick() only recognises the words and returns None for anything else, so the message goes
to the model as usual. answer_quick() works out the reply. Nothing leaves the computer.
"""

import ast
import math
import operator
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from vulcan.cognition.instant import normalize

MAX_CHARS = 120
# Keeps "9 ** 9 ** 9" from tying up the CPU.
MAX_EXPONENT = 1000
MAX_RESULT = 1e100

# ---------------------------------------------------------------- maths

_ASK = r"^(?:what(?:'s| is)|whats|how much is|calculate|compute|work out|solve|evaluate)\s+"
_WORDS = (
    (r"\bsquare root of\b|\bsqrt(?: of)?\b", " sqrt "),
    (r"\bto the power of\b|\braised to(?: the power of)?\b|\bpower\b", " ** "),
    (r"\bsquared\b", " ** 2 "),
    (r"\bcubed\b", " ** 3 "),
    (r"\bmultiplied by\b|\btimes\b", " * "),
    (r"\bdivided by\b|\bover\b", " / "),
    (r"\bplus\b|\badd\b", " + "),
    (r"\bminus\b|\bsubtract\b|\btake away\b", " - "),
    (r"\bmod(?:ulo)?\b", " % "),
    (r"(?<=\d)\s*x\s*(?=[\d(])", " * "),
    (r"\u00d7", " * "),
    (r"\u00f7", " / "),
    (r"(?<=\d),(?=\d{3}\b)", ""),  # 1,000 -> 1000
)
# "15% of 240", "15 percent of 240": a share of a number.
_PERCENT_OF = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)\s+of\b")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)")
_EXPRESSION = re.compile(r"^[\d.\s+\-*/%()]+$|^[\d.\s+\-*/%()]*sqrt[\d.\s+\-*/%()sqrt]*$")
_OPERATOR = re.compile(r"[+\-*/%]|sqrt|\*\*")

_BINARY: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _evaluate(node: ast.AST) -> float:
    """Only numbers, + - * / % **, brackets and sqrt(): nothing else is ever run."""
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        value = _evaluate(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise ValueError("That power is too big to work out.")
        result = float(_BINARY[type(node.op)](left, right))
        if math.isnan(result) or abs(result) > MAX_RESULT:
            raise ValueError("That number is too big to work out.")
        return result
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "sqrt"
        and len(node.args) == 1
        and not node.keywords
    ):
        value = _evaluate(node.args[0])
        if value < 0:
            raise ValueError("A negative number has no real square root.")
        return math.sqrt(value)
    raise ValueError("Not a sum I can work out.")


def _to_expression(said: str) -> str | None:
    """The Python expression for a spoken sum, or None if it isn't one."""
    text = re.sub(_ASK, "", said)
    text = re.sub(r"\s*(?:equal|equals|=)\s*$", "", text)
    for pattern, replacement in _WORDS:
        text = re.sub(pattern, replacement, text)
    text = _PERCENT_OF.sub(lambda m: f"({m[1]} / 100) * ", text)
    text = _PERCENT.sub(lambda m: f"({m[1]} / 100)", text)
    text = " ".join(text.split())
    if not text or not _EXPRESSION.fullmatch(text) or not _OPERATOR.search(text):
        return None
    if not re.search(r"\d", text):
        return None
    # sqrt 81 -> sqrt(81); sqrt (3+6) stays a call.
    text = re.sub(r"sqrt\s+(\d+(?:\.\d+)?)", r"sqrt(\1)", text)
    text = re.sub(r"sqrt\s+\(", "sqrt(", text)
    return text


def format_number(value: float) -> str:
    """12.0 -> "12", 0.1 + 0.2 -> "0.3", 1234567 -> "1,234,567"."""
    if value == 0:
        return "0"
    rounded = float(f"{value:.10g}")
    if rounded.is_integer() and abs(rounded) < 1e15:
        return f"{int(rounded):,}"
    if abs(rounded) >= 1e15 or abs(rounded) < 1e-6:
        return f"{rounded:.6g}"
    return f"{rounded:,.10f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- units

# Each unit: (dimension, how many of the dimension's base unit one of it is).
_UNITS: dict[str, tuple[str, float]] = {}
_ALIASES: dict[str, str] = {}


def _unit(dimension: str, factor: float, *names: str) -> None:
    _UNITS[names[0]] = (dimension, factor)
    for name in names:
        _ALIASES[name] = names[0]


# Length, base metre.
_unit("length", 1000.0, "kilometre", "km", "kilometer", "kms", "kilometers", "kilometres")
_unit("length", 1.0, "metre", "m", "meter", "meters", "metres")
_unit("length", 0.01, "centimetre", "cm", "centimeter", "centimeters", "centimetres")
_unit("length", 0.001, "millimetre", "mm", "millimeter", "millimeters", "millimetres")
_unit("length", 1609.344, "mile", "mi", "miles")
_unit("length", 0.9144, "yard", "yd", "yards", "yds")
_unit("length", 0.3048, "foot", "ft", "feet")
_unit("length", 0.0254, "inch", "in", "inches")
_unit("length", 1852.0, "nautical mile", "nmi", "nautical miles")
# Mass, base kilogram.
_unit("mass", 1000.0, "tonne", "t", "tonnes", "metric ton", "metric tons")
_unit("mass", 1.0, "kilogram", "kg", "kilo", "kilos", "kilograms", "kgs")
_unit("mass", 0.001, "gram", "g", "grams", "gm", "gms")
_unit("mass", 1e-6, "milligram", "mg", "milligrams")
_unit("mass", 0.45359237, "pound", "lb", "lbs", "pounds")
_unit("mass", 0.028349523125, "ounce", "oz", "ounces")
_unit("mass", 6.35029318, "stone", "st", "stones")
# Volume, base litre.
_unit("volume", 1.0, "litre", "l", "liter", "liters", "litres", "ltr")
_unit("volume", 0.001, "millilitre", "ml", "milliliter", "milliliters", "millilitres")
_unit("volume", 3.785411784, "gallon", "gal", "gallons", "us gallon", "us gallons")
_unit("volume", 0.946352946, "quart", "qt", "quarts")
_unit("volume", 0.473176473, "pint", "pt", "pints")
_unit("volume", 0.2365882365, "cup", "cups")
_unit("volume", 0.0295735295625, "fluid ounce", "fl oz", "fluid ounces")
_unit("volume", 0.01478676478125, "tablespoon", "tbsp", "tablespoons")
_unit("volume", 0.00492892159375, "teaspoon", "tsp", "teaspoons")
# Speed, base metre per second.
_unit("speed", 1000 / 3600, "km/h", "kph", "kmh", "kmph", "kilometers per hour")
_unit("speed", 1609.344 / 3600, "mph", "miles per hour")
_unit("speed", 1.0, "m/s", "meters per second", "metres per second")
_unit("speed", 1852 / 3600, "knot", "knots", "kn")
# Time, base second.
_unit("time", 1.0, "second", "s", "sec", "secs", "seconds")
_unit("time", 60.0, "minute", "min", "mins", "minutes")
_unit("time", 3600.0, "hour", "h", "hr", "hrs", "hours")
_unit("time", 86400.0, "day", "days")
_unit("time", 604800.0, "week", "weeks", "wk", "wks")
_unit("time", 31557600.0, "year", "years", "yr", "yrs")
# Data, base byte.
_unit("data", 1.0, "byte", "b", "bytes")
_unit("data", 1e3, "kilobyte", "kb", "kilobytes")
_unit("data", 1e6, "megabyte", "mb", "megabytes")
_unit("data", 1e9, "gigabyte", "gb", "gigabytes", "gig", "gigs")
_unit("data", 1e12, "terabyte", "tb", "terabytes")
_unit("data", 1024**3, "gibibyte", "gib", "gibibytes")
# Area, base square metre.
_unit("area", 1.0, "square metre", "m2", "sq m", "square meter", "square meters", "square metres")
_unit("area", 0.09290304, "square foot", "sq ft", "ft2", "square feet")
_unit("area", 4046.8564224, "acre", "acres")
_unit("area", 10000.0, "hectare", "ha", "hectares")
_unit("area", 1e6, "square kilometre", "km2", "sq km", "square kilometer", "square kilometers")
# Temperature: worked out separately.
for _name in ("celsius", "c", "degrees c", "degrees celsius", "centigrade"):
    _ALIASES[_name] = "celsius"
for _name in ("fahrenheit", "f", "degrees f", "degrees fahrenheit"):
    _ALIASES[_name] = "fahrenheit"
for _name in ("kelvin", "k", "kelvins"):
    _ALIASES[_name] = "kelvin"
_TEMPERATURES = {"celsius", "fahrenheit", "kelvin"}

_NUMBER = r"(-?\d+(?:\.\d+)?|a|an|one)"
_UNIT_WORDS = r"([a-z][a-z0-9/ ]*?)"
_CONVERT = (
    # "convert 5 miles to km", "5 miles in km", "what's 5 miles in km"
    re.compile(
        rf"^(?:(?:convert|change)\s+|what(?:'s| is)\s+|how much is\s+|how many\s+is\s+)?"
        rf"{_NUMBER}\s*{_UNIT_WORDS}\s+(?:to|in|into|as)\s+(?:a\s+|an\s+)?{_UNIT_WORDS}$"
    ),
    # "how many cups in a liter", "how many km is 5 miles", "how many feet are in 3 meters"
    re.compile(
        rf"^how (?:many|much)\s+{_UNIT_WORDS}\s+(?:are\s+|is\s+)?(?:in|is|are)\s+(?:there\s+in\s+)?"
        rf"{_NUMBER}\s*{_UNIT_WORDS}$"
    ),
)


def _unit_name(words: str) -> str | None:
    words = words.strip().removeprefix("degrees ").strip() if words not in _ALIASES else words
    for candidate in (words, words.rstrip("s"), f"degrees {words}"):
        if candidate in _ALIASES:
            return _ALIASES[candidate]
    return None


def _number(text: str) -> float:
    return 1.0 if text in ("a", "an", "one") else float(text)


def _temperature(value: float, source: str, target: str) -> float:
    celsius = {
        "celsius": value,
        "fahrenheit": (value - 32) * 5 / 9,
        "kelvin": value - 273.15,
    }[source]
    return {
        "celsius": celsius,
        "fahrenheit": celsius * 9 / 5 + 32,
        "kelvin": celsius + 273.15,
    }[target]


_SYMBOL = {"celsius": "°C", "fahrenheit": "°F", "kelvin": "K"}


def _label(unit: str, value: float) -> str:
    if unit in _SYMBOL:
        return _SYMBOL[unit]
    if abs(value) == 1:
        return unit
    if unit == "foot":
        return "feet"
    if unit == "inch":
        return "inches"
    if unit.startswith("km") or unit.endswith("/s") or unit == "mph":
        return unit
    if unit == "square foot":
        return "square feet"
    return unit + "s"


def _parse_conversion(said: str) -> dict[str, Any] | None:
    for index, pattern in enumerate(_CONVERT):
        m = pattern.fullmatch(said)
        if not m:
            continue
        if index == 0:
            amount, source, target = m[1], m[2], m[3]
        else:
            target, amount, source = m[1], m[2], m[3]
        source_unit, target_unit = _unit_name(source), _unit_name(target)
        if source_unit is None or target_unit is None:
            return None
        return {
            "action": "convert",
            "value": _number(amount),
            "from": source_unit,
            "to": target_unit,
        }
    return None


def convert(value: float, source: str, target: str) -> str:
    if source in _TEMPERATURES or target in _TEMPERATURES:
        if not (source in _TEMPERATURES and target in _TEMPERATURES):
            return "I can only convert a temperature to another temperature."
        result = _temperature(value, source, target)
        return (
            f"{format_number(value)} {_SYMBOL[source]} is "
            f"{format_number(round(result, 2))} {_SYMBOL[target]}."
        )
    source_dimension, source_factor = _UNITS[source]
    target_dimension, target_factor = _UNITS[target]
    if source_dimension != target_dimension:
        return f"I can't convert {source_dimension} to {target_dimension}."
    result = value * source_factor / target_factor
    shown = round(result, 4) if abs(result) >= 0.01 else float(f"{result:.4g}")
    return (
        f"{format_number(value)} {_label(source, value)} is "
        f"{format_number(shown)} {_label(target, shown)}."
    )


# ---------------------------------------------------------------- time and date

_TIME = re.compile(
    r"^(?:what(?:'s| is)\s+the\s+time|whats\s+the\s+time|what\s+time\s+is\s+it|"
    r"what\s+time\s+it\s+is|tell\s+me\s+the\s+time|(?:the\s+)?time\s+(?:now|please)|"
    r"current\s+time)(?:\s+(?:right\s+)?now)?(?:\s+in\s+([a-z][a-z .'-]{1,40}))?$"
)
_DATE = re.compile(
    r"^(?:what(?:'s| is)\s+(?:the\s+date|today's\s+date|the\s+date\s+today|today)|"
    r"whats\s+(?:the\s+date|today's\s+date)|what\s+day\s+is\s+(?:it|today)|"
    r"what\s+date\s+is\s+(?:it|today)|today's\s+date|which\s+day\s+is\s+(?:it|today))"
    r"(?:\s+today)?$"
)
# Names people say that aren't a time zone's own city.
PLACE_ZONES = {
    "india": "Asia/Kolkata",
    "mumbai": "Asia/Kolkata",
    "bombay": "Asia/Kolkata",
    "delhi": "Asia/Kolkata",
    "new delhi": "Asia/Kolkata",
    "pune": "Asia/Kolkata",
    "bangalore": "Asia/Kolkata",
    "bengaluru": "Asia/Kolkata",
    "chennai": "Asia/Kolkata",
    "hyderabad": "Asia/Kolkata",
    "calcutta": "Asia/Kolkata",
    "nyc": "America/New_York",
    "new york city": "America/New_York",
    "boston": "America/New_York",
    "washington": "America/New_York",
    "miami": "America/New_York",
    "san francisco": "America/Los_Angeles",
    "seattle": "America/Los_Angeles",
    "california": "America/Los_Angeles",
    "silicon valley": "America/Los_Angeles",
    "texas": "America/Chicago",
    "dallas": "America/Chicago",
    "houston": "America/Chicago",
    "uk": "Europe/London",
    "england": "Europe/London",
    "britain": "Europe/London",
    "japan": "Asia/Tokyo",
    "china": "Asia/Shanghai",
    "beijing": "Asia/Shanghai",
    "germany": "Europe/Berlin",
    "france": "Europe/Paris",
    "australia": "Australia/Sydney",
    "uae": "Asia/Dubai",
    "abu dhabi": "Asia/Dubai",
    "singapore": "Asia/Singapore",
    "canada": "America/Toronto",
    "korea": "Asia/Seoul",
    "south korea": "Asia/Seoul",
    "russia": "Europe/Moscow",
    "brazil": "America/Sao_Paulo",
    "nepal": "Asia/Kathmandu",
    "pakistan": "Asia/Karachi",
    "sri lanka": "Asia/Colombo",
    "utc": "UTC",
    "gmt": "UTC",
}


def zone_for(place: str) -> str | None:
    """The IANA time zone for a city or country name, or None."""
    place = " ".join(place.lower().replace("the ", "", 1).split()).strip(" .")
    if place in PLACE_ZONES:
        return PLACE_ZONES[place]
    try:
        zones = available_timezones()
    except Exception:
        return None
    for zone in sorted(zones):
        city = zone.rsplit("/", 1)[-1].replace("_", " ").lower()
        if city == place:
            return zone
    return None


def _clock(moment: datetime) -> str:
    """12-hour time, as Shreyas prefers: "5:07 PM"."""
    return moment.strftime("%I:%M %p").lstrip("0")


def time_answer(place: str = "", now: Callable[[], datetime] | None = None) -> str:
    get_now = now or (lambda: datetime.now().astimezone())
    if not place:
        moment = get_now()
        return f"It's {_clock(moment)}, {moment.strftime('%A')}."
    zone = zone_for(place)
    if zone is None:
        return f"I don't know the time zone for {place.title()}. Try a big city nearby."
    try:
        moment = get_now().astimezone(ZoneInfo(zone))
    except ZoneInfoNotFoundError:
        return "This computer has no time zone data. On Windows, run: py -m pip install tzdata"
    here = get_now()
    day = ""
    if moment.date() != here.date():
        day = " tomorrow" if moment.date() > here.date() else " yesterday"
    return f"It's {_clock(moment)}{day} ({moment.strftime('%A')}) in {place.title()}."


def date_answer(now: Callable[[], datetime] | None = None) -> str:
    moment = (now or (lambda: datetime.now().astimezone()))()
    return f"Today is {moment.strftime('%A')}, {moment.day} {moment.strftime('%B %Y')}."


# ---------------------------------------------------------------- entry points


def parse_quick(text: str) -> dict[str, Any] | None:
    """The quick-answer command for text, or None if it isn't one."""
    said = normalize(text)
    if not said or len(text) > MAX_CHARS:
        return None
    if m := _TIME.fullmatch(said):
        return {"action": "time", "place": (m[1] or "").strip()}
    if _DATE.fullmatch(said):
        return {"action": "date"}
    # Units and maths keep the symbols that normalize() drops ("3.5 kg", "km/h", "12 * 7").
    raw = " ".join(text.lower().replace("\u2019", "'").split()).rstrip("?!. ")
    raw = re.sub(r"^(?:(?:hey|ok|okay)\s+)?(?:vulcan[,\s]+)?(?:please\s+|can you\s+)?", "", raw)
    conversion = _parse_conversion(raw.replace(",", ""))
    if conversion is not None:
        return conversion
    # "555-1234" is a phone number, not a sum.
    if re.fullmatch(r"\d+(?:-\d+)+", raw):
        return None
    expression = _to_expression(raw)
    if expression is not None and _OPERATOR.search(expression.lstrip("+- ")):
        return {"action": "math", "expression": expression}
    return None


def answer_quick(command: dict[str, Any], now: Callable[[], datetime] | None = None) -> str:
    action = command.get("action")
    if action == "time":
        return time_answer(str(command.get("place") or ""), now)
    if action == "date":
        return date_answer(now)
    if action == "convert":
        return convert(float(command["value"]), str(command["from"]), str(command["to"]))
    if action == "math":
        expression = str(command.get("expression", ""))
        try:
            result = _evaluate(ast.parse(expression, mode="eval"))
        except ZeroDivisionError:
            return "That divides by zero, so there's no answer."
        except (ValueError, SyntaxError, OverflowError) as e:
            message = str(e) if isinstance(e, ValueError) else "Not a sum I can work out."
            return message
        return f"{format_number(result)}."
    return "I didn't understand that."
