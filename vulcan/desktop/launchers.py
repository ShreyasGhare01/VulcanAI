"""App menu entries for the desktop app: python -m vulcan.desktop install|remove

- Linux: ~/.local/share/applications/vulcan.desktop (Activities / app grid; pin it to the dock).
- Windows: a Vulcan shortcut in the Start menu (pin it to the taskbar).

Both run this checkout's Python (`pythonw` on Windows, so no console window) with
`-m vulcan.desktop`, and use the red V icon. remove deletes the entry again.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).resolve().parent / "assets"
APP_ID = "vulcan"  # The .desktop file name; the app reports the same id so the dock matches.


def linux_entry_path() -> Path:
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "applications" / f"{APP_ID}.desktop"


def windows_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("APPDATA isn't set: the Start menu folder can't be found.")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Vulcan.lnk"


def gui_python() -> Path:
    """The windowless Python next to this one on Windows (the virtual environment's)."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def desktop_entry(python: Path, repo: Path, icon: Path) -> str:
    def quoted(path: Path) -> str:
        escaped = str(path).replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
        return f'"{escaped}"'

    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Vulcan\n"
        "Comment=Your local AI assistant\n"
        f"Exec={quoted(python)} -m vulcan.desktop\n"
        f"Path={repo}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "StartupNotify=true\n"
        "StartupWMClass=Vulcan\n"
    )


def install() -> Path:
    if sys.platform == "win32":
        path = windows_shortcut_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # WScript.Shell makes .lnk files; the values go in through the environment so no path
        # needs quoting inside the PowerShell script.
        script = (
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:V_LNK); "
            "$s.TargetPath = $env:V_PY; $s.Arguments = '-m vulcan.desktop'; "
            "$s.WorkingDirectory = $env:V_REPO; $s.IconLocation = $env:V_ICON; "
            "$s.Description = 'Vulcan'; $s.Save()"
        )
        env = dict(
            os.environ,
            V_LNK=str(path),
            V_PY=str(gui_python()),
            V_REPO=str(REPO),
            V_ICON=str(ASSETS / "vulcan.ico"),
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return path
    path = linux_entry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(desktop_entry(Path(sys.executable), REPO, ASSETS / "vulcan.png"), "utf-8")
    path.chmod(0o755)
    return path


def remove() -> bool:
    path = windows_shortcut_path() if sys.platform == "win32" else linux_entry_path()
    if not path.exists():
        return False
    path.unlink()
    return True
