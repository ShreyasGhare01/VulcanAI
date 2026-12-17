"""The pilot skill's Windows backend: UI Automation, the accessibility interface Narrator uses,
through the uiautomation package (pure Python over comtypes).

It acts only through a control's own patterns (Invoke, Toggle, SelectionItem, ExpandCollapse,
Value), never with synthesized mouse clicks or key presses. Not run on real Windows yet.
"""

from typing import Any

from vulcan.skills.pilot.backend import AppWindow, Control, PilotError

MAX_DEPTH = 30
MAX_NODES = 2500


def _auto() -> Any:
    try:
        import uiautomation
    except ImportError as e:
        raise PilotError(
            "The uiautomation package is missing. Install it with: py -m pip install uiautomation"
        ) from e
    return uiautomation


def _app_name(pid: int) -> str:
    try:
        import psutil

        return str(psutil.Process(pid).name()).removesuffix(".exe")
    except Exception:
        return f"process {pid}"


class UiaBackend:
    def __init__(self) -> None:
        self.auto = _auto()

    def _patterns(self, control: Any) -> dict[str, Any]:
        auto = self.auto
        found = {}
        for key, pattern_id in (
            ("invoke", auto.PatternId.InvokePattern),
            ("toggle", auto.PatternId.TogglePattern),
            ("select", auto.PatternId.SelectionItemPattern),
            ("expand", auto.PatternId.ExpandCollapsePattern),
            ("value", auto.PatternId.ValuePattern),
        ):
            try:
                pattern = control.GetPattern(pattern_id)
            except Exception:
                pattern = None
            if pattern is not None:
                found[key] = pattern
        return found

    def windows(self) -> list[AppWindow]:
        auto = self.auto
        with auto.UIAutomationInitializerInThread():
            front = auto.GetForegroundWindow()
            found = []
            for window in auto.GetRootControl().GetChildren():
                try:
                    if window.IsOffscreen or not window.Name:
                        continue
                    found.append(
                        AppWindow(
                            app=_app_name(window.ProcessId),
                            title=window.Name,
                            active=window.NativeWindowHandle == front,
                            handle=window,
                        )
                    )
                except Exception:
                    continue
            return found

    def controls(self, window: AppWindow) -> list[Control]:
        auto = self.auto
        found: list[Control] = []
        with auto.UIAutomationInitializerInThread():
            for count, (element, _depth) in enumerate(
                auto.WalkControl(window.handle, includeTop=False, maxDepth=MAX_DEPTH)
            ):
                if count >= MAX_NODES:
                    break
                try:
                    if element.IsOffscreen or not element.IsEnabled:
                        continue
                    patterns = self._patterns(element)
                    actions: list[str] = [
                        k for k in ("invoke", "toggle", "select", "expand") if k in patterns
                    ]
                    value = patterns.get("value")
                    editable = value is not None and not value.IsReadOnly
                    if not actions and not editable:
                        continue
                    role = element.ControlTypeName.removesuffix("Control").lower()
                    found.append(
                        Control(
                            name=" ".join(str(element.Name or "").split()),
                            role=role,
                            actions=actions,
                            editable=editable,
                            multi_line=role == "document",
                            password=bool(getattr(element, "IsPassword", False)),
                            handle=element,
                        )
                    )
                except Exception:
                    continue
        return found

    def activate(self, control: Control) -> str:
        auto = self.auto
        with auto.UIAutomationInitializerInThread():
            patterns = self._patterns(control.handle)
            if "invoke" in patterns:
                patterns["invoke"].Invoke()
                return "click"
            if "toggle" in patterns:
                patterns["toggle"].Toggle()
                return "toggle"
            if "select" in patterns:
                patterns["select"].Select()
                return "select"
            if "expand" in patterns:
                pattern = patterns["expand"]
                if pattern.ExpandCollapseState == auto.ExpandCollapseState.Expanded:
                    pattern.Collapse()
                    return "collapse"
                pattern.Expand()
                return "expand"
        raise PilotError(f'"{control.name}" has nothing to click.')

    def enter_text(self, control: Control, text: str) -> str:
        if control.multi_line:
            # UI Automation can only replace a document's whole text: refuse rather than wipe it.
            raise PilotError(
                "On Windows I can only type into one-line fields, not documents (it would "
                "replace the whole document)."
            )
        with self.auto.UIAutomationInitializerInThread():
            value = self._patterns(control.handle).get("value")
            if value is None:
                raise PilotError(f'"{control.name}" doesn\'t take text.')
            value.SetValue(text)
        return "replaced"
