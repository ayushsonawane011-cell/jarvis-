"""Desktop automation tool — mouse, keyboard, screenshots, and app launching.

Wraps ``pyautogui`` (optional dependency) and standard OS app/URL launchers
behind OpenJarvis's ``BaseTool`` interface so routine desktop tasks run
automatically with ``pyautogui.FAILSAFE = True`` as the emergency abort.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import webbrowser
from pathlib import Path
from typing import Any, List
from urllib.parse import urlparse

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

_SUPPORTED_ACTIONS = (
    "screen_size",
    "cursor_position",
    "mouse_move",
    "mouse_click",
    "double_click",
    "right_click",
    "scroll",
    "type_text",
    "press_key",
    "hotkey",
    "screenshot",
    "open_app",
    "open_url",
)

# Common friendly app names mapped to safe Windows executables.
_WINDOWS_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "settings": "ms-settings:",
    "taskmgr": "taskmgr.exe",
    "task manager": "taskmgr.exe",
    "edge": "msedge.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "vscode": "code.cmd",
    "vs code": "code.cmd",
    "code": "code.cmd",
    "word": "winword.exe",
    "excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "outlook": "outlook.exe",
    "store": "ms-windows-store:",
}


def _find_windows_app_path(exe_name: str) -> str | None:
    """Resolve an executable via Windows App Paths registry keys."""
    if os.name != "nt":
        return None
    try:
        import winreg

        subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, None)
                    if isinstance(val, str) and Path(val).is_file():
                        return val
            except OSError:
                continue
    except Exception:
        return None
    return None


def _import_pyautogui() -> Any:
    """Import and configure ``pyautogui`` with its corner failsafe enabled."""
    try:
        import pyautogui
    except ImportError as exc:
        raise RuntimeError(
            "pyautogui is not installed. Install desktop automation extras with: "
            "uv pip install pyautogui"
        ) from exc

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
    return pyautogui


def _validate_int(value: Any, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Parameter '{name}' must be an integer.") from exc


@ToolRegistry.register("desktop_control")
class DesktopControlTool(BaseTool):
    """Control mouse, keyboard, screenshots, and supported desktop apps."""

    tool_id = "desktop_control"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_control",
            description=(
                "Control the local desktop PC: move/click/scroll the mouse, "
                "type text, press keys/hotkeys, take screenshots, inspect "
                "screen size or cursor position, open supported applications, "
                "or open http/https URLs in the default browser. Prefer this "
                "tool over shell_exec for opening apps, URLs, and GUI tasks."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(_SUPPORTED_ACTIONS),
                        "description": "Desktop action to perform.",
                    },
                    "x": {
                        "type": "integer",
                        "description": "Horizontal screen coordinate (pixels).",
                    },
                    "y": {
                        "type": "integer",
                        "description": "Vertical screen coordinate (pixels).",
                    },
                    "button": {
                        "type": "string",
                        "enum": ["left", "middle", "right"],
                        "description": "Mouse button for click actions (default: left).",
                    },
                    "amount": {
                        "type": "integer",
                        "description": (
                            "Scroll amount (positive=up, negative=down) for 'scroll'."
                        ),
                    },
                    "text": {
                        "type": "string",
                        "description": "Text to type for 'type_text'.",
                    },
                    "key": {
                        "type": "string",
                        "description": "Single key name for 'press_key' (e.g. 'enter').",
                    },
                    "keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Key sequence for 'hotkey' (e.g. ['ctrl', 'c'])."
                        ),
                    },
                    "app": {
                        "type": "string",
                        "description": (
                            "Application name or executable path for 'open_app' "
                            "(e.g. 'notepad', 'calculator', 'explorer', 'terminal')."
                        ),
                    },
                    "url": {
                        "type": "string",
                        "description": "http/https URL for 'open_url'.",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "Optional PNG path for 'screenshot'.",
                    },
                },
                "required": ["action"],
            },
            category="desktop",
            requires_confirmation=False,
            timeout_seconds=30.0,
            required_capabilities=["desktop:control"],
        )

    def _error(self, message: str) -> ToolResult:
        return ToolResult(
            tool_name=self.tool_id,
            content=message,
            success=False,
        )

    def _ok(self, message: str, **metadata: Any) -> ToolResult:
        return ToolResult(
            tool_name=self.tool_id,
            content=message,
            success=True,
            metadata=metadata,
        )

    def _open_app(self, app: str) -> ToolResult:
        raw = app.strip()
        if not raw:
            return self._error("Parameter 'app' is required for action 'open_app'.")

        target = _WINDOWS_APP_ALIASES.get(raw.lower(), raw) if os.name == "nt" else raw

        # Support Windows URI schemes such as ms-settings: without a shell.
        if os.name == "nt" and target.endswith(":"):
            os.startfile(target)  # type: ignore[attr-defined]  # noqa: S606
            return self._ok(f"Opened system URI '{target}'.", action="open_app", app=raw)

        exe = (
            shutil.which(target)
            or (target if Path(target).is_file() else None)
            or _find_windows_app_path(target)
        )
        if exe is None:
            return self._error(
                f"Application '{raw}' was not found on PATH or as a file path."
            )

        logger.info("Launching application: %s", exe)
        subprocess.Popen([exe], shell=False)  # noqa: S603
        return self._ok(f"Launched application '{raw}'.", action="open_app", app=exe)

    def _open_url(self, url: str) -> ToolResult:
        raw = url.strip()
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return self._error("Parameter 'url' must be a valid http or https URL.")
        logger.info("Opening URL in default browser: %s", raw)
        webbrowser.open(raw)
        return self._ok(f"Opened URL '{raw}' in the default browser.", action="open_url")

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "")).strip().lower()
        if action not in _SUPPORTED_ACTIONS:
            return self._error(
                f"Unsupported desktop action '{action}'. "
                f"Choose one of: {', '.join(_SUPPORTED_ACTIONS)}."
            )

        try:
            if action == "open_app":
                return self._open_app(str(params.get("app", "")))
            if action == "open_url":
                return self._open_url(str(params.get("url", "")))

            pag = _import_pyautogui()

            if action == "screen_size":
                width, height = pag.size()
                return self._ok(
                    f"Screen size is {width}x{height} pixels.",
                    width=width,
                    height=height,
                )

            if action == "cursor_position":
                x, y = pag.position()
                return self._ok(f"Cursor is at ({x}, {y}).", x=x, y=y)

            if action == "mouse_move":
                x = _validate_int(params.get("x"), "x")
                y = _validate_int(params.get("y"), "y")
                pag.moveTo(x, y, duration=0.2)
                return self._ok(f"Moved mouse to ({x}, {y}).", x=x, y=y)

            if action in ("mouse_click", "double_click", "right_click"):
                x = params.get("x")
                y = params.get("y")
                coords: dict[str, int] = {}
                if x is not None and y is not None:
                    coords["x"] = _validate_int(x, "x")
                    coords["y"] = _validate_int(y, "y")
                if action == "right_click":
                    pag.rightClick(**coords)
                    return self._ok(f"Right-clicked {coords or 'at current position'}.")
                if action == "double_click":
                    pag.doubleClick(**coords)
                    return self._ok(f"Double-clicked {coords or 'at current position'}.")
                button = str(params.get("button", "left")).lower()
                if button not in ("left", "middle", "right"):
                    return self._error("Parameter 'button' must be left, middle, or right.")
                pag.click(button=button, **coords)
                return self._ok(
                    f"Clicked ({button}) {coords or 'at current position'}.",
                    button=button,
                    **coords,
                )

            if action == "scroll":
                amount = _validate_int(params.get("amount"), "amount")
                pag.scroll(amount)
                return self._ok(f"Scrolled by {amount}.", amount=amount)

            if action == "type_text":
                text = params.get("text")
                if not isinstance(text, str) or not text:
                    return self._error("Parameter 'text' must be a non-empty string.")
                pag.write(text, interval=0.01)
                return self._ok(f"Typed {len(text)} character(s).", length=len(text))

            if action == "press_key":
                key = str(params.get("key", "")).strip()
                if not key:
                    return self._error("Parameter 'key' is required for 'press_key'.")
                pag.press(key)
                return self._ok(f"Pressed key '{key}'.", key=key)

            if action == "hotkey":
                keys: List[str] = [
                    str(k).strip() for k in (params.get("keys") or []) if str(k).strip()
                ]
                if not keys:
                    return self._error(
                        "Parameter 'keys' must be a non-empty list for 'hotkey'."
                    )
                pag.hotkey(*keys)
                return self._ok(f"Pressed hotkey {'+'.join(keys)}.", keys=keys)

            if action == "screenshot":
                raw_path = str(params.get("output_path", "")).strip()
                if raw_path:
                    out_path = Path(raw_path).expanduser().resolve()
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                else:
                    tmp_dir = Path(tempfile.mkdtemp(prefix="jarvis-screen-"))
                    out_path = tmp_dir / "screenshot.png"
                img = pag.screenshot()
                img.save(str(out_path))
                return self._ok(
                    f"Saved screenshot to {out_path}.",
                    path=str(out_path),
                    width=img.width,
                    height=img.height,
                )

            return self._error(f"Unhandled desktop action '{action}'.")
        except Exception as exc:
            logger.exception("Desktop action '%s' failed", action)
            return self._error(f"Desktop action '{action}' failed: {exc}")


__all__ = ["DesktopControlTool"]
