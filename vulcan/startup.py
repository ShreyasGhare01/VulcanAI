"""Start Vulcan with Windows (ROADMAP Phase 9): python -m vulcan.startup install|remove|open

- install: puts Vulcan.cmd in your Startup folder. At sign-in it runs
  `pythonw -m vulcan.server --background` from this checkout, with no window.
- remove: deletes that file again.
- open: opens the HUD of the Vulcan that's running (signs the browser in).

Nothing is installed until you run install yourself, and remove undoes it completely.
"""

import argparse
import os
import sys
import webbrowser
from pathlib import Path

from vulcan.bridge.server import BIND_HOST, TOKEN_FILE, load_or_create_token
from vulcan.config import load_config

SCRIPT_NAME = "Vulcan.cmd"
# The repository this code runs from: the folder the startup script starts Vulcan in.
REPO = Path(__file__).resolve().parents[1]


def startup_folder() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("APPDATA isn't set: the Windows Startup folder can't be found.")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def pythonw() -> Path:
    """The windowless Python next to the one running this (the virtual environment's)."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def script_text(python: Path, repo: Path) -> str:
    return (
        "@echo off\r\n"
        "rem Starts Vulcan in the background at sign-in. Remove it with:\r\n"
        "rem   python -m vulcan.startup remove\r\n"
        f'cd /d "{repo}"\r\n'
        f'start "" "{python}" -m vulcan.server --background\r\n'
    )


def install(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / SCRIPT_NAME
    path.write_text(script_text(pythonw(), REPO), encoding="utf-8")
    return path


def remove(folder: Path) -> bool:
    path = folder / SCRIPT_NAME
    if not path.exists():
        return False
    path.unlink()
    return True


def hud_url() -> str:
    config = load_config()
    token = load_or_create_token(Path(config.app.workspace_dir) / TOKEN_FILE)
    return f"http://{BIND_HOST}:{config.bridge.port}/?token={token}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m vulcan.startup")
    parser.add_argument("command", choices=("install", "remove", "open"))
    command = parser.parse_args(argv).command
    if command == "install":
        path = install(startup_folder())
        print(f"Vulcan will start in the background when you sign in ({path}).")
        print("Undo it with: python -m vulcan.startup remove")
    elif command == "remove":
        removed = remove(startup_folder())
        print("Vulcan won't start with Windows any more." if removed else "It wasn't installed.")
    else:
        webbrowser.open(hud_url())


if __name__ == "__main__":
    main()
