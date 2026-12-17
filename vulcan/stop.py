"""The global stop key: python -m vulcan.stop [install|remove]

With no argument, tells the running Vulcan to stop: it ends the reply being made, stops
speaking in every open HUD, denies every action waiting for approval and pauses running
workflows (resume them in the Workflows panel). Nothing is undone and nothing is lost.

`install` binds it to Ctrl+Alt+S for the whole desktop, so it works whatever window is in
front:
- GNOME (Ubuntu): a custom keyboard shortcut (Settings > Keyboard > Custom Shortcuts shows it).
- Windows: a "Vulcan Stop" Start menu shortcut with the Ctrl+Alt+S hotkey.
Other desktops: bind any key to the command it prints. `remove` takes the binding away.

The command finds the bridge from Vulcan's config and signs in with the access token in the
workspace (<workspace>/bridge_token), so only programs running as you can press it.
"""

import ast
import os
import shlex
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from vulcan.config import REPO_DIR, load_config

KEY_LABEL = "Ctrl+Alt+S"
GNOME_BINDING = "<Control><Alt>s"
GNOME_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/vulcan-stop/"
TIMEOUT_S = 3.0
# The same as in vulcan/bridge/server.py (a test checks), copied so a key press doesn't wait
# for the bridge's imports (FastAPI, the memory stack): about a second on a laptop.
BIND_HOST = "127.0.0.1"
COOKIE_NAME = "vulcan_token"
TOKEN_FILE = "bridge_token"


def press() -> int:
    """Sends the stop key to the running bridge. 0 when it was received."""
    config = load_config()
    token_path = Path(config.app.workspace_dir) / TOKEN_FILE
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError:
        print("Vulcan isn't running (it has no access token yet).", file=sys.stderr)
        return 1
    request = urllib.request.Request(
        f"http://{BIND_HOST}:{config.bridge.port}/stop?source=key",
        method="POST",
        headers={"Cookie": f"{COOKIE_NAME}={token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            print(f"Stopped: {response.read().decode('utf-8', 'replace')}")
            return 0
    except (urllib.error.URLError, OSError) as e:
        print(f"Couldn't reach Vulcan on port {config.bridge.port}: {e}", file=sys.stderr)
        return 1


# --- the key binding ---


def command_line() -> list[str]:
    """What the key runs: this Python (windowless on Windows) with -m vulcan.stop."""
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    return [str(exe), "-m", "vulcan.stop"]


def parse_gsettings_list(text: str) -> list[str]:
    """gsettings prints a string list as "['/a/', '/b/']", or "@as []" when it's empty."""
    text = text.strip()
    if text.startswith("@as"):
        text = text[3:].strip()
    value = ast.literal_eval(text) if text else []
    return [str(v) for v in value]


def _gsettings(*args: str) -> str:
    result = subprocess.run(
        ["gsettings", *args], capture_output=True, text=True, timeout=10, check=True
    )
    return result.stdout


def windows_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("APPDATA isn't set: the Start menu folder can't be found.")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Vulcan Stop.lnk"


def install() -> str:
    """Binds Ctrl+Alt+S to the stop key. Returns what was done, for the user."""
    cmd = command_line()
    if sys.platform == "win32":
        path = windows_shortcut_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Values go in through the environment so no path needs quoting in the script.
        script = (
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:V_LNK); "
            "$s.TargetPath = $env:V_PY; $s.Arguments = '-m vulcan.stop'; "
            "$s.WorkingDirectory = $env:V_REPO; $s.Hotkey = 'CTRL+ALT+S'; "
            "$s.WindowStyle = 7; $s.Description = 'Stop Vulcan'; $s.Save()"
        )
        env = dict(os.environ, V_LNK=str(path), V_PY=cmd[0], V_REPO=str(REPO_DIR))
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return f"{KEY_LABEL} now stops Vulcan (Start menu shortcut {path})."
    try:
        current = parse_gsettings_list(_gsettings("get", GNOME_SCHEMA, "custom-keybindings"))
    except (OSError, subprocess.SubprocessError, ValueError, SyntaxError):
        return (
            "This desktop has no GNOME keyboard settings. Bind a key yourself to:\n  "
            + shlex.join(cmd)
        )
    if GNOME_PATH not in current:
        current.append(GNOME_PATH)
        _gsettings("set", GNOME_SCHEMA, "custom-keybindings", str(current))
    key_schema = f"{GNOME_SCHEMA}.custom-keybinding:{GNOME_PATH}"
    _gsettings("set", key_schema, "name", "Vulcan: stop")
    _gsettings("set", key_schema, "command", shlex.join(cmd))
    _gsettings("set", key_schema, "binding", GNOME_BINDING)
    return (
        f"{KEY_LABEL} now stops Vulcan (Settings > Keyboard > Custom Shortcuts, "
        "where you can change the key)."
    )


def remove() -> str:
    if sys.platform == "win32":
        path = windows_shortcut_path()
        if not path.exists():
            return "There was no stop key to remove."
        path.unlink()
        return "Removed the stop key."
    try:
        current = parse_gsettings_list(_gsettings("get", GNOME_SCHEMA, "custom-keybindings"))
    except (OSError, subprocess.SubprocessError, ValueError, SyntaxError):
        return "This desktop has no GNOME keyboard settings: remove your own binding there."
    if GNOME_PATH not in current:
        return "There was no stop key to remove."
    current.remove(GNOME_PATH)
    _gsettings("set", GNOME_SCHEMA, "custom-keybindings", str(current))
    _gsettings("reset-recursively", f"{GNOME_SCHEMA}.custom-keybinding:{GNOME_PATH}")
    return "Removed the stop key."


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        return press()
    if args == ["install"]:
        print(install())
        return 0
    if args == ["remove"]:
        print(remove())
        return 0
    print("Usage: python -m vulcan.stop [install|remove]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
