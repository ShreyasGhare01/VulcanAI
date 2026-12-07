"""Vulcan Entrypoint and Boot Composition Script."""

import sys

from PySide6.QtWidgets import QApplication

from vulcan.app import build_core
from vulcan.ui.controller import UIController
from vulcan.ui.main_window import VulcanMainWindow


def main() -> int:
    # Boot config, inference, memory and the cognitive loop (shared with the bridge server).
    core = build_core()

    # Build presentation layer with explicit Constructor Injection (No locator calls inside UI)
    app = QApplication(sys.argv)
    controller = UIController(
        config=core.config,
        registry=core.registry,
        inference=core.inference_provider,
        cognitive_router=core.router,
    )
    window = VulcanMainWindow(controller)
    window.show()

    exit_code = int(app.exec())
    core.shutdown()  # Let in-flight memory extraction finish before exiting.
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
