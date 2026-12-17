"""Finding, opening and closing apps by the name the user says ("firefox", "opera gx").

- Linux: apps are their .desktop entries (the ones in the app grid, snaps and flatpaks
  included). An app opens with `gio launch` (or `gtk-launch`); it closes by asking its
  processes to quit (SIGTERM, which lets them save), or `flatpak kill` for a flatpak.
- Windows: apps are the Start menu's shortcuts, then Windows' own list of Start apps (Store
  apps included). Closing uses `taskkill` without /F, which asks the windows to close.

Only the user's own processes are touched, never Vulcan or what started it.
"""

import configparser
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import psutil

TIMEOUT_SECONDS = 5.0


class AppError(Exception):
    """In words for the user."""


@dataclass
class App:
    name: str
    # Linux: the .desktop file. Windows: the shortcut, or "shell:AppsFolder\<AppID>".
    target: str
    # What its processes may be called or where their programs live, to close it.
    process_names: set[str] = field(default_factory=set)
    program_dirs: set[str] = field(default_factory=set)
    flatpak_id: str | None = None


def _key(text: str) -> str:
    """ "Opera GX" -> "operagx": compared without case, spaces or punctuation."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def best_match(said: str, apps: Iterable[App]) -> App | None:
    """The app whose name best matches: exactly, then starting with it, then containing it as
    a word. Ties go to the shortest name ("code" -> "Code", not "Code - Insiders")."""
    want = _key(said)
    if not want:
        return None
    words = said.lower().split()
    ranked: list[tuple[int, int, App]] = []
    for app in apps:
        have = _key(app.name)
        if have == want or want in {_key(n) for n in app.process_names}:
            rank = 0
        elif have.startswith(want):
            rank = 1
        elif all(w in app.name.lower().split() for w in words):
            rank = 2
        else:
            continue
        ranked.append((rank, len(app.name), app))
    if not ranked:
        return None
    ranked.sort(key=lambda r: (r[0], r[1]))
    return ranked[0][2]


def _protected_pids() -> set[int]:
    """Vulcan itself and everything that started it (the desktop app, the terminal)."""
    pids = {os.getpid()}
    try:
        for parent in psutil.Process().parents():
            pids.add(parent.pid)
    except psutil.Error:
        pass
    return pids


def matching_processes(app: App) -> list[psutil.Process]:
    """The user's processes that belong to the app, top-level ones only (closing those closes
    their children)."""
    try:
        me = psutil.Process().username()
    except psutil.Error:
        me = None
    protected = _protected_pids()
    names = {n.lower() for n in app.process_names}
    found: dict[int, psutil.Process] = {}
    for proc in psutil.process_iter(["pid", "name", "exe", "username"]):
        info = proc.info
        if info["pid"] in protected or (me and info.get("username") != me):
            continue
        name = (info.get("name") or "").lower()
        exe = info.get("exe") or ""
        stem = name.removesuffix(".exe")
        in_dir = bool(exe) and any(
            os.path.normcase(exe).startswith(os.path.normcase(d) + os.sep) for d in app.program_dirs
        )
        if stem in names or name in names or in_dir:
            found[info["pid"]] = proc
    roots = []
    for proc in found.values():
        try:
            if proc.ppid() not in found:
                roots.append(proc)
        except psutil.Error:
            continue
    return roots


def _start(args: list[str]) -> None:
    """Starts a program that outlives Vulcan, its output discarded."""
    extra: dict[str, object] = {"start_new_session": True}
    if sys.platform == "win32":
        extra = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    subprocess.Popen(  # noqa: S603 - fixed program, arguments from the app's own entry
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **extra,  # type: ignore[call-overload]
    )


# --- Linux ---

_FIELD_CODE = re.compile(r"%[a-zA-Z%]")
# Folders that hold many programs: being in one says nothing about which app a process is.
SHARED_DIRS = {
    "/bin",
    "/sbin",
    "/usr/bin",
    "/usr/sbin",
    "/usr/local/bin",
    "/usr/local/sbin",
    "/usr/games",
    "/usr/lib",
    "/usr/lib64",
    "/usr/libexec",
    "/opt",
    "/snap/bin",
}


def linux_app_dirs() -> list[Path]:
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    extra = [
        "/var/lib/snapd/desktop",
        "/var/lib/flatpak/exports/share",
        str(Path.home() / ".local/share/flatpak/exports/share"),
    ]
    seen: list[Path] = []
    for base in [data_home, *data_dirs, *extra]:
        path = Path(base) / "applications"
        if base and path not in seen:
            seen.append(path)
    return seen


def _exec_program(exec_line: str) -> tuple[str, list[str]]:
    """The program an Exec= line runs, past `env VAR=x`, and its arguments."""
    try:
        parts = shlex.split(_FIELD_CODE.sub("", exec_line))
    except ValueError:
        parts = exec_line.split()
    if parts and os.path.basename(parts[0]) == "env":
        parts = parts[1:]
        while parts and "=" in parts[0] and not parts[0].startswith("-"):
            parts = parts[1:]
    return (parts[0] if parts else ""), parts[1:]


def read_desktop_entry(path: Path) -> App | None:
    parser = configparser.RawConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        parser.read(path, encoding="utf-8")
        entry = parser["Desktop Entry"]
    except (configparser.Error, KeyError, OSError, UnicodeDecodeError):
        return None
    if entry.get("Type", "Application") != "Application":
        return None
    if entry.get("NoDisplay", "").lower() == "true" or entry.get("Hidden", "").lower() == "true":
        return None
    name = entry.get("Name", "").strip()
    if not name:
        return None
    program, args = _exec_program(entry.get("Exec", ""))
    app = App(name=name, target=str(path))
    app.process_names.add(path.stem.split(".")[-1].lower())  # org.gnome.Nautilus -> nautilus
    if wm_class := entry.get("StartupWMClass", "").strip():
        app.process_names.add(wm_class.lower())
    base = os.path.basename(program)
    if base == "flatpak" and "run" in args:
        app.flatpak_id = next((a for a in args if "." in a and not a.startswith("-")), None)
    elif program.startswith("/snap/bin/"):
        snap = base.split(".")[0]
        app.process_names.add(snap)
        app.program_dirs.add(f"/snap/{snap}")
    elif base:
        app.process_names.add(base.lower())
        real = shutil.which(program) or program
        if os.path.isabs(real):
            # /usr/bin/google-chrome -> /opt/google/chrome/: the browser's own folder. Not a
            # shared one like /usr/bin, which holds every program.
            folder = os.path.dirname(os.path.realpath(real))
            if folder not in SHARED_DIRS:
                app.program_dirs.add(folder)
    return app


class LinuxApps:
    def __init__(
        self,
        dirs: Callable[[], list[Path]] = linux_app_dirs,
        start: Callable[[list[str]], None] = _start,
        which: Callable[[str], str | None] = shutil.which,
        default_browser: Callable[[], str | None] | None = None,
    ) -> None:
        self.dirs = dirs
        self.start = start
        self.which = which
        self.default_browser = default_browser or self._default_browser

    def apps(self) -> list[App]:
        found: dict[str, App] = {}
        for folder in self.dirs():
            try:
                files = sorted(folder.glob("*.desktop"))
            except OSError:
                continue
            for path in files:
                # The first folder wins, as in the app grid (a user's copy hides the system's).
                if path.name not in found and (app := read_desktop_entry(path)):
                    found[path.name] = app
        return list(found.values())

    def _default_browser(self) -> str | None:
        if not self.which("xdg-settings"):
            return None
        try:
            said = subprocess.run(
                ["xdg-settings", "get", "default-web-browser"],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
        return said or None

    def find(self, said: str) -> App | None:
        apps = self.apps()
        if _key(said) in ("browser", "webbrowser", "internet"):
            desktop_file = self.default_browser()
            for app in apps:
                if desktop_file and Path(app.target).name == desktop_file:
                    return app
        return best_match(said, apps)

    def open(self, app: App) -> None:
        if self.which("gio"):
            self.start(["gio", "launch", app.target])
        elif self.which("gtk-launch"):
            self.start(["gtk-launch", Path(app.target).name])
        else:
            raise AppError("Neither 'gio' nor 'gtk-launch' is installed.")

    def close(self, app: App) -> int:
        """Asks the app to quit; returns how many processes were asked."""
        if app.flatpak_id and self.which("flatpak"):
            result = subprocess.run(
                ["flatpak", "kill", app.flatpak_id], capture_output=True, check=False
            )
            return 1 if result.returncode == 0 else 0
        processes = matching_processes(app)
        for proc in processes:
            try:
                proc.terminate()  # SIGTERM: the app can save and quit cleanly.
            except psutil.Error:
                pass
        return len(processes)


# --- Windows ---


def windows_start_menu_dirs() -> list[Path]:
    dirs = []
    for var in ("APPDATA", "PROGRAMDATA"):
        if base := os.environ.get(var):
            dirs.append(Path(base) / "Microsoft/Windows/Start Menu/Programs")
    return dirs


def _powershell(script: str) -> str:
    try:
        return subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS * 2,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


class WindowsApps:
    def __init__(
        self,
        dirs: Callable[[], list[Path]] = windows_start_menu_dirs,
        powershell: Callable[[str], str] = _powershell,
        open_file: Callable[[str], None] | None = None,
    ) -> None:
        self.dirs = dirs
        self.powershell = powershell
        self.open_file = open_file or (lambda target: os.startfile(target))  # type: ignore[attr-defined]

    def _shortcuts(self) -> list[App]:
        apps = []
        for folder in self.dirs():
            try:
                links = sorted(folder.rglob("*.lnk"))
            except OSError:
                continue
            for link in links:
                name = link.stem
                if re.search(r"uninstall|readme|help|website", name, re.IGNORECASE):
                    continue
                apps.append(App(name=name, target=str(link), process_names={_key(name)}))
        return apps

    def _start_apps(self) -> list[App]:
        """Windows' own list of Start apps (Store apps too): slower, so only if needed."""
        said = self.powershell('Get-StartApps | ForEach-Object { $_.Name + "`t" + $_.AppID }')
        apps = []
        for line in said.splitlines():
            name, _, app_id = line.strip().partition("\t")
            if name and app_id:
                apps.append(App(name=name, target=f"shell:AppsFolder\\{app_id}"))
        return apps

    def find(self, said: str) -> App | None:
        found = best_match(said, self._shortcuts())
        if found is None:
            found = best_match(said, self._start_apps())
        if found is None and (program := shutil.which(said.replace(" ", ""))):
            found = App(name=said, target=program, process_names={_key(said)})
        return found

    def open(self, app: App) -> None:
        if app.target.startswith("shell:AppsFolder\\"):
            _start(["explorer.exe", app.target])
        else:
            self.open_file(app.target)

    def _program_dir(self, app: App) -> None:
        """Adds the folder of the shortcut's program, so its processes can be found."""
        if not app.target.lower().endswith(".lnk"):
            if os.path.isabs(app.target):
                app.process_names.add(Path(app.target).stem.lower())
            return
        target = self.powershell(
            f"(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(app.target)})"
            ".TargetPath"
        ).strip()
        if target.lower().endswith(".exe"):
            app.process_names.add(Path(target).stem.lower())
            folder = str(Path(target).parent)
            shared = {
                os.environ.get(v, "").lower()
                for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "APPDATA")
            }
            windows = os.environ.get("WINDIR", r"C:\Windows").lower()
            if folder.lower() not in shared and not folder.lower().startswith(windows):
                app.program_dirs.add(folder)

    def close(self, app: App) -> int:
        self._program_dir(app)
        processes = matching_processes(app)
        for proc in processes:
            # Without /F, taskkill asks the windows to close, so the app can save.
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T"], capture_output=True, check=False
            )
        return len(processes)


def for_this_system() -> LinuxApps | WindowsApps:
    if sys.platform == "win32":
        return WindowsApps()
    if sys.platform.startswith("linux"):
        return LinuxApps()
    raise AppError("Opening and closing apps works on Linux and Windows only.")
