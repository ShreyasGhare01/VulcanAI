"""Vulcan's desktop app: python -m vulcan.desktop [--no-update] | install | remove

Opening it:
1. shows a small red splash screen and checks GitHub for updates (vulcan/desktop/updater.py).
   When new code came down, the app starts itself again so everything runs the new version;
2. starts Vulcan's server (or uses the one already running, e.g. started with Windows);
3. shows the HUD in its own window, with the red V icon. The microphone is allowed for Vulcan's
   own pages only; any other link opens in your normal browser.

Closing the window stops the server it started, after memories are saved. `install` adds Vulcan
to the app menu (Linux) or the Start menu (Windows); `remove` takes it out again.

Only the standard library, PySide6 and the updater are imported before the update check, so the
check never runs half old and half new code.
"""

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from vulcan.desktop import launchers
from vulcan.desktop.updater import REPO, update

ICON = Path(__file__).resolve().parent / "assets" / "vulcan.png"
BACKGROUND = "#0a0506"
RED = "#e0242f"
APP_USER_MODEL_ID = "VulcanAI.Vulcan.Desktop"  # Windows: the taskbar shows the V, not Python.

SPLASH_STYLE = f"""
QWidget#splash {{ background: {BACKGROUND}; border: 1px solid #7a1219; }}
QLabel {{ color: #f2d6d8; font-family: monospace; }}
QLabel#title {{ color: {RED}; font-size: 22px; font-weight: bold; letter-spacing: 8px; }}
QLabel#status {{ color: #c9a1a4; font-size: 12px; }}
QProgressBar {{ background: #1a0a0c; border: none; height: 3px; }}
QProgressBar::chunk {{ background: {RED}; }}
"""


class Splash(QWidget):
    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.SplashScreen)
        self.setObjectName("splash")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(SPLASH_STYLE)
        self.setFixedSize(440, 300)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 32, 32, 24)
        logo = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        logo.setPixmap(
            QIcon(str(ICON))
            .pixmap(120, 120)
            .scaled(
                120,
                120,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        title = QLabel("VULCAN", alignment=Qt.AlignmentFlag.AlignCenter)
        title.setObjectName("title")
        self.status = QLabel("Starting…")
        self.status.setObjectName("status")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)
        bar = QProgressBar(textVisible=False)
        bar.setRange(0, 0)  # Busy.
        layout.addWidget(logo)
        layout.addWidget(title)
        layout.addStretch()
        layout.addWidget(self.status)
        layout.addWidget(bar)

    def say(self, text: str) -> None:
        self.status.setText(text)


class Starter(QThread):
    """Update check, then the server, off the UI thread so the splash stays responsive."""

    status = Signal(str)
    relaunch = Signal()
    ready = Signal(object)  # the Backend
    failed = Signal(str)

    def __init__(self, check_updates: bool) -> None:
        super().__init__()
        self.check_updates = check_updates

    def run(self) -> None:
        if self.check_updates:
            result = update(status=self.status.emit)
            self.status.emit(result.message)
            if result.updated and not result.reinstall_failed:
                self.msleep(1200)
                self.relaunch.emit()
                return
        self.status.emit("Starting Vulcan…")
        try:
            # Imported only now: after an update this process has been replaced by a new one.
            from vulcan.desktop.backend import Backend

            backend = Backend()
            backend.start()
        except Exception as exc:  # Bad settings, missing package: show it, don't crash.
            self.failed.emit(f"Vulcan couldn't start: {exc}")
            return
        if backend.process is None:
            self.status.emit("Vulcan is already running. Connecting…")
        if backend.wait_ready():
            self.ready.emit(backend)
        else:
            backend.stop()
            self.failed.emit(
                "Vulcan's server didn't start. The end of its log "
                f"({backend.log_path}):\n\n{backend.log_tail()}"
            )


class HudPage(QWebEnginePage):
    """Keeps the window on Vulcan's own pages and gives only them the microphone."""

    def __init__(self, profile: QWebEngineProfile, parent: QObject) -> None:
        super().__init__(profile, parent)
        self._popups: list[QWebEnginePage] = []
        if hasattr(self, "permissionRequested"):  # Qt 6.8 and later
            self.permissionRequested.connect(self._on_permission)
        else:
            self.featurePermissionRequested.connect(self._on_feature)

    def acceptNavigationRequest(self, url: QUrl | str, _kind: Any, _main_frame: bool) -> bool:
        from vulcan.desktop.backend import is_local_url

        url = QUrl(url)
        if is_local_url(url.toString()):
            return True
        QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _kind: Any) -> QWebEnginePage:
        # window.open (e.g. the Claude button): hand the address to the normal browser.
        popup = QWebEnginePage(self.profile(), self)
        self._popups.append(popup)

        def opened(url: QUrl) -> None:
            if url.isValid() and not url.isEmpty():
                QDesktopServices.openUrl(url)
                self._popups.remove(popup)
                popup.deleteLater()

        popup.urlChanged.connect(opened)
        return popup

    @staticmethod
    def _allowed(origin: QUrl) -> bool:
        from vulcan.desktop.backend import is_local_url

        return is_local_url(origin.toString())

    def _on_permission(self, permission: Any) -> None:
        from PySide6.QtWebEngineCore import QWebEnginePermission

        kinds = QWebEnginePermission.PermissionType
        if permission.permissionType() in (
            kinds.MediaAudioCapture,
            kinds.ClipboardReadWrite,
        ) and self._allowed(permission.origin()):
            permission.grant()
        else:
            permission.deny()

    def _on_feature(self, origin: QUrl, feature: Any) -> None:
        f = QWebEnginePage.Feature
        policy = QWebEnginePage.PermissionPolicy
        ok = feature == f.MediaAudioCapture and self._allowed(origin)
        self.setFeaturePermission(
            origin,
            feature,
            policy.PermissionGrantedByUser if ok else policy.PermissionDeniedByUser,
        )


class MainWindow(QMainWindow):
    def __init__(self, url: str) -> None:
        super().__init__()
        self.setWindowTitle("Vulcan")
        self.setMinimumSize(960, 600)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(int(screen.width() * 0.85), int(screen.height() * 0.85))
        # A profile of its own, kept on disk: the sign-in cookie and the HUD's layout
        # preferences survive a restart (Qt's default profile forgets them).
        # Owned by the app, not the window, so it outlives the page that uses it.
        self.profile = QWebEngineProfile("vulcan", QApplication.instance())
        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        self.view = QWebEngineView(self)
        page = HudPage(self.profile, self.view)
        page.setBackgroundColor(QColor(BACKGROUND))
        self.view.setPage(page)
        self.setCentralWidget(self.view)
        self.setStyleSheet(f"QMainWindow {{ background: {BACKGROUND}; }}")
        QShortcut(QKeySequence("F11"), self, self._toggle_full_screen)
        QShortcut(QKeySequence("Ctrl+R"), self, self.view.reload)
        self.view.load(QUrl(url))

    def _toggle_full_screen(self) -> None:
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        _dark_title_bar(self)


def _dark_title_bar(window: QWidget) -> None:
    """Windows 11: a near-black title bar with a red border, to match the HUD."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(window.winId())
        dwm = ctypes.windll.dwmapi
        for attribute, value in ((20, 1), (34, 0x002F24E0), (35, 0x0006050A)):
            v = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass  # Older Windows: the normal title bar.


def _relaunch() -> None:
    """Starts this app again (the new code) without checking for updates a second time."""
    subprocess.Popen(
        [sys.executable, "-m", "vulcan.desktop", "--no-update"],
        cwd=REPO,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def run_app(check_updates: bool) -> int:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("Vulcan")
    app.setDesktopFileName(launchers.APP_ID)  # Linux: the dock matches vulcan.desktop.
    app.setWindowIcon(QIcon(str(ICON)))

    splash = Splash()
    splash.show()
    state: dict[str, Any] = {}
    starter = Starter(check_updates)
    starter.status.connect(splash.say)

    def relaunch() -> None:
        _relaunch()
        app.quit()

    def ready(backend: Any) -> None:
        state["backend"] = backend
        window = state["window"] = MainWindow(backend.hud_url())
        window.show()
        splash.close()
        if backend.process is not None:
            # The server this app started stopped by itself (a crash): say so.
            watch = state["watch"] = QTimer(window, interval=2000)

            def check() -> None:
                if backend.exited() and window.isVisible():
                    watch.stop()
                    QMessageBox.critical(
                        window,
                        "Vulcan stopped",
                        f"Vulcan's server stopped. Its log:\n{backend.log_path}\n\n"
                        + backend.log_tail(),
                    )
                    window.close()

            watch.timeout.connect(check)
            watch.start()

    def failed(message: str) -> None:
        splash.hide()
        QMessageBox.critical(None, "Vulcan", message)
        app.quit()

    starter.relaunch.connect(relaunch)
    starter.ready.connect(ready)
    starter.failed.connect(failed)
    starter.start()
    code = app.exec()
    starter.wait()
    if "window" in state:
        # The page before its profile, as Qt WebEngine requires.
        shiboken6.delete(state.pop("window"))
    backend = state.get("backend")
    if backend is not None and backend.process is not None:
        splash.say("Saving memories and closing…")
        splash.show()
        app.processEvents()
        backend.stop()
    return int(code)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vulcan.desktop")
    parser.add_argument("command", nargs="?", choices=("install", "remove"))
    parser.add_argument("--no-update", action="store_true", help="skip the update check")
    args = parser.parse_args(argv)
    if args.command == "install":
        path = launchers.install()
        print(
            f"Vulcan is in your {'Start menu' if sys.platform == 'win32' else 'app menu'}: {path}"
        )
        print("Undo it with: python -m vulcan.desktop remove")
        return 0
    if args.command == "remove":
        print("Removed." if launchers.remove() else "It wasn't installed.")
        return 0
    return run_app(check_updates=not args.no_update)
