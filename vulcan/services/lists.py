"""Lists: a shopping list, a to-do list, or any list you name, kept on this computer.

Said or typed to Vulcan (the planner routes these before any model call, so they're instant and
work when Ollama is down):
- "add milk and eggs to my shopping list", "put call the bank on my to-do list"
- "remove eggs from my shopping list", "cross milk off my shopping list", "remove item 2 from
  my to-do list"
- "what's on my shopping list", "read my to-do list", "show my packing list"
- "clear my shopping list" (the items are read back, so you can add them again)
- "what lists do I have"

"my list" with no name is the to-do list, and "grocery list" is the shopping list. Lists are kept
in <workspace>/lists.json. Nothing leaves the computer, and nothing is run.
"""

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from vulcan.utils.logging import get_logger

LISTS_FILE = "lists.json"
DEFAULT_LIST = "to-do"
MAX_ITEM_CHARS = 120
MAX_ITEMS = 200
MAX_LISTS = 30
# List names said differently but meaning the same list.
LIST_ALIASES = {
    "": DEFAULT_LIST,
    "todo": DEFAULT_LIST,
    "to do": DEFAULT_LIST,
    "to-do": DEFAULT_LIST,
    "task": DEFAULT_LIST,
    "tasks": DEFAULT_LIST,
    "grocery": "shopping",
    "groceries": "shopping",
    "shop": "shopping",
}

logger = get_logger("lists")

_LIST = r"(?:my|the|our)\s+(?:([a-z][\w' -]{0,30}?)\s+)?list"
_ADD = re.compile(rf"^(?:add|put|stick|write)\s+(.+?)\s+(?:to|on|onto|in)\s+{_LIST}$")
_REMOVE = (
    re.compile(rf"^(?:remove|delete|take|drop|erase)\s+(.+?)\s+(?:from|off|off of)\s+{_LIST}$"),
    re.compile(rf"^(?:cross|check|tick|mark)\s+(.+?)\s+off\s+{_LIST}$"),
)
_SHOW = re.compile(
    rf"^(?:(?:what(?:'s| is)|whats)\s+on|(?:show|read|read out|tell me|open|check)\s+(?:me\s+)?)"
    rf"\s*{_LIST}$|^{_LIST}$"
)
_CLEAR = re.compile(rf"^(?:clear|empty|wipe|reset)\s+(?:out\s+)?{_LIST}$")
_ALL = re.compile(
    r"^(?:what|which)\s+lists\s+(?:do\s+i\s+have|are\s+there)$|^(?:show|list)\s+(?:me\s+)?"
    r"(?:all\s+)?(?:my|the)\s+lists$|^my\s+lists$"
)
_ITEM_NUMBER = re.compile(r"^(?:item|number|no)\s*(\d{1,3})$|^(\d{1,3})$")


def normalize(text: str) -> str:
    """Lowercase, punctuation and courtesy words dropped: "Vulcan, add milk to my list please."
    -> "add milk to my list"."""
    cleaned = text.lower().replace("\u2019", "'")
    cleaned = re.sub(r"[^\w'&+, -]+", " ", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" ,")
    cleaned = re.sub(
        r"^(?:(?:hey|ok|okay)\s+)?(?:vulcan\s*,?\s+)?(?:please\s+|can you\s+|could you\s+)?",
        "",
        cleaned,
    )
    return re.sub(r",?\s+(?:please|for me)$", "", cleaned).strip(" ,")


def list_name(said: str | None) -> str:
    name = " ".join((said or "").split()).strip("' -")
    name = LIST_ALIASES.get(name, name)
    return name or DEFAULT_LIST


# Things said with "and" that are one item.
PAIRS = (
    "salt and pepper",
    "mac and cheese",
    "fish and chips",
    "bread and butter",
    "peanut butter and jelly",
    "rock and roll",
    "salt and vinegar",
)


def split_items(text: str) -> list[str]:
    """ "milk, eggs and bread" -> ["milk", "eggs", "bread"]. "salt and pepper" (PAIRS) stays
    one item."""
    text = text.strip()
    kept = {f"\x00{n}\x00": pair for n, pair in enumerate(PAIRS)}
    for marker, pair in kept.items():
        text = re.sub(rf"\b{pair}\b", marker, text)
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", text)
    for marker, pair in kept.items():
        parts = [p.replace(marker, pair) for p in parts]
    items = [p.strip(" .") for p in parts if p.strip(" .")]
    return [p[:MAX_ITEM_CHARS] for p in items]


def parse_command(text: str) -> dict[str, Any] | None:
    """The list command for text, or None if it isn't one."""
    said = normalize(text)
    if not said or len(said) > 200:
        return None
    if _ALL.fullmatch(said):
        return {"action": "lists"}
    if m := _ADD.fullmatch(said):
        items = split_items(m[1])
        if not items:
            return None
        return {"action": "add", "list": list_name(m[2]), "items": items}
    for pattern in _REMOVE:
        if m := pattern.fullmatch(said):
            return {"action": "remove", "list": list_name(m[2]), "items": split_items(m[1])}
    if m := _CLEAR.fullmatch(said):
        return {"action": "clear", "list": list_name(m[1])}
    if m := _SHOW.fullmatch(said):
        return {"action": "show", "list": list_name(m[1] or m[2])}
    return None


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


class ListService:
    """Keeps the lists in <workspace>/lists.json. Thread-safe: the bridge and the HUD's
    read-only endpoint may use it at the same time."""

    def __init__(self, workspace: str | Path) -> None:
        self.path = Path(workspace) / LISTS_FILE
        self._lock = threading.Lock()

    # ------------------------------------------------------------ storage

    def _load(self) -> dict[str, list[dict[str, str]]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            logger.error(f"Couldn't read {self.path}: {e}")
            return {}
        if not isinstance(data, dict):
            return {}
        lists: dict[str, list[dict[str, str]]] = {}
        for name, items in data.items():
            if isinstance(name, str) and isinstance(items, list):
                lists[name] = [
                    {"text": str(i.get("text", "")), "added": str(i.get("added", ""))}
                    for i in items
                    if isinstance(i, dict) and i.get("text")
                ]
        return lists

    def _save(self, lists: dict[str, list[dict[str, str]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(lists, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    def snapshot(self) -> dict[str, list[str]]:
        """Every list with its items, for the HUD."""
        with self._lock:
            return {name: [i["text"] for i in items] for name, items in self._load().items()}

    # ------------------------------------------------------------ commands

    def handle(self, command: dict[str, Any]) -> str:
        action = command.get("action")
        with self._lock:
            lists = self._load()
            if action == "lists":
                return self._all(lists)
            name = list_name(str(command.get("list") or ""))
            if action == "add":
                return self._add(lists, name, [str(i) for i in command.get("items") or []])
            if action == "remove":
                return self._remove(lists, name, [str(i) for i in command.get("items") or []])
            if action == "show":
                return self._show(lists, name)
            if action == "clear":
                return self._clear(lists, name)
        return "I didn't understand that list command."

    @staticmethod
    def _title(name: str) -> str:
        return f"{name} list"

    def _all(self, lists: dict[str, list[dict[str, str]]]) -> str:
        names = [n for n, items in lists.items() if items]
        if not names:
            return 'You have no lists yet. Say "add milk to my shopping list" to start one.'
        parts = [f"{n} ({len(lists[n])})" for n in names]
        return f"Your lists: {_join(parts)}."

    def _add(self, lists: dict[str, list[dict[str, str]]], name: str, items: list[str]) -> str:
        if name not in lists and len(lists) >= MAX_LISTS:
            return f"You already have {MAX_LISTS} lists; clear one first."
        current = lists.setdefault(name, [])
        known = {i["text"].lower() for i in current}
        added, already = [], []
        for item in items:
            if item.lower() in known:
                already.append(item)
                continue
            if len(current) >= MAX_ITEMS:
                break
            current.append({"text": item, "added": datetime.now().isoformat(timespec="seconds")})
            known.add(item.lower())
            added.append(item)
        if added:
            self._save(lists)
        parts = []
        if added:
            parts.append(f"Added {_join(added)} to your {self._title(name)}.")
        if already:
            parts.append(
                f"{_join(already).capitalize()} {'was' if len(already) == 1 else 'were'} already on it."
            )
        if len(added) + len(already) < len(items):
            parts.append(f"The list is full ({MAX_ITEMS} items).")
        parts.append(f"It has {len(current)} item{'s' if len(current) != 1 else ''}.")
        return " ".join(parts)

    def _find(self, items: list[dict[str, str]], wanted: str) -> int | None:
        """The index of the item meant by wanted: its number, its text, or the one item that
        contains it."""
        if m := _ITEM_NUMBER.fullmatch(wanted.lower()):
            number = int(m[1] or m[2])
            return number - 1 if 1 <= number <= len(items) else None
        lowered = wanted.lower().removeprefix("the ").strip()
        for index, item in enumerate(items):
            if item["text"].lower() == lowered:
                return index
        matches = [i for i, item in enumerate(items) if lowered in item["text"].lower()]
        return matches[0] if len(matches) == 1 else None

    def _remove(self, lists: dict[str, list[dict[str, str]]], name: str, items: list[str]) -> str:
        current = lists.get(name, [])
        if not current:
            return f"Your {self._title(name)} is empty."
        removed, missing = [], []
        # Numbers refer to the list as it was before this message.
        targets = [(w, self._find(current, w)) for w in items]
        for wanted, index in sorted(targets, key=lambda t: -1 if t[1] is None else -t[1]):
            if index is None:
                missing.append(wanted)
                continue
            removed.append(current.pop(index)["text"])
        if removed:
            self._save(lists)
        parts = []
        if removed:
            parts.append(f"Removed {_join(list(reversed(removed)))} from your {self._title(name)}.")
        if missing:
            parts.append(f"I couldn't find {_join(missing)} on it.")
        parts.append(
            f"{len(current)} item{'s' if len(current) != 1 else ''} left."
            if current
            else "It's empty now."
        )
        return " ".join(parts)

    def _show(self, lists: dict[str, list[dict[str, str]]], name: str) -> str:
        items = lists.get(name, [])
        if not items:
            return f"Your {self._title(name)} is empty."
        lines = [f"{n}. {item['text']}" for n, item in enumerate(items, 1)]
        return f"Your {self._title(name)} ({len(items)}):\n" + "\n".join(lines)

    def _clear(self, lists: dict[str, list[dict[str, str]]], name: str) -> str:
        items = lists.get(name, [])
        if not items:
            return f"Your {self._title(name)} was already empty."
        lists[name] = []
        self._save(lists)
        return (
            f"Cleared your {self._title(name)}. It had {_join([i['text'] for i in items])}, "
            "in case you want any of them back."
        )
