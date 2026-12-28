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
    "get_brightness",
    "set_brightness",
    "brightness_up",
    "brightness_down",
    "volume_up",
    "volume_down",
    "volume_mute",
    "delete_file",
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
                "open http/https URLs, get/set/adjust screen brightness, "
                "control system volume, or delete files safely to the Recycle "
                "Bin. Prefer this tool over shell_exec for all desktop tasks, "
                "brightness, volume, and deleting files/photos."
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
                    "level": {
                        "type": "integer",
                        "description": "Target brightness 0-100 for 'set_brightness'.",
                    },
                    "path": {
                        "type": "string",
                        "description": "File path to move to Recycle Bin for 'delete_file'.",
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

    def _get_brightness(self) -> int:
        if os.name != "nt":
            raise RuntimeError("Brightness control is only supported on Windows.")
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            raise RuntimeError("PowerShell not found for brightness control.")
        completed = subprocess.run(  # noqa: S603
            [
                ps,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness)"
                ".CurrentBrightness",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            raise RuntimeError(
                f"Could not read brightness: {(completed.stderr or '').strip()}"
            )
        return int(completed.stdout.strip().splitlines()[0])

    def _set_brightness(self, level: int) -> ToolResult:
        if os.name != "nt":
            return self._error("Brightness control is only supported on Windows.")
        clamped = max(0, min(100, int(level)))
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            return self._error("PowerShell not found for brightness control.")
        env = os.environ.copy()
        env["OJ_BRIGHTNESS"] = str(clamped)
        completed = subprocess.run(  # noqa: S603
            [
                ps,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$m = Get-CimInstance -Namespace root/WMI "
                "-ClassName WmiMonitorBrightnessMethods; "
                "Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
                "-Arguments @{ Timeout = 1; Brightness = [byte]$env:OJ_BRIGHTNESS } | Out-Null",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if completed.returncode != 0:
            return self._error(
                f"Failed to set brightness: {(completed.stderr or completed.stdout).strip()}"
            )
        logger.info("Set screen brightness to %d%%", clamped)
        return self._ok(
            f"Screen brightness set to {clamped}%.",
            action="set_brightness",
            level=clamped,
        )

    def _delete_file_to_recycle_bin(self, raw_path: str) -> ToolResult:
        raw = raw_path.strip()
        if not raw:
            return self._error("Parameter 'path' is required for 'delete_file'.")
        target = Path(raw).expanduser().resolve()
        if not target.exists():
            return self._error(f"File or folder not found: {target}")
        if os.name == "nt":
            ps = shutil.which("powershell") or shutil.which("pwsh")
            if not ps:
                return self._error("PowerShell not found for Recycle Bin deletion.")
            env = os.environ.copy()
            env["OJ_DELETE_PATH"] = str(target)
            cmd = (
                "Add-Type -AssemblyName Microsoft.VisualBasic; "
                "if (Test-Path -LiteralPath $env:OJ_DELETE_PATH -PathType Container) { "
                "  [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory("
                "    $env:OJ_DELETE_PATH, 'OnlyErrorDialogs', 'SendToRecycleBin') "
                "} else { "
                "  [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
                "    $env:OJ_DELETE_PATH, 'OnlyErrorDialogs', 'SendToRecycleBin') "
                "}"
            )
            completed = subprocess.run(  # noqa: S603
                [ps, "-NoProfile", "-NonInteractive", "-Command", cmd],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if completed.returncode != 0:
                return self._error(
                    f"Failed to delete '{target}': {(completed.stderr or completed.stdout).strip()}"
                )
            logger.info("Moved to Recycle Bin: %s", target)
            return self._ok(
                f"Moved '{target.name}' to the Recycle Bin.",
                action="delete_file",
                path=str(target),
                recoverable=True,
            )
        target.unlink()
        return self._ok(f"Deleted '{target.name}'.", action="delete_file", path=str(target))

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
            if action == "get_brightness":
                cur = self._get_brightness()
                return self._ok(f"Current screen brightness is {cur}%.", level=cur)
            if action == "set_brightness":
                return self._set_brightness(_validate_int(params.get("level"), "level"))
            if action in ("brightness_up", "brightness_down"):
                step = (
                    _validate_int(params.get("amount"), "amount")
                    if params.get("amount") is not None
                    else 15
                )
                cur = self._get_brightness()
                target = cur + step if action == "brightness_up" else cur - step
                return self._set_brightness(target)
            if action == "delete_file":
                return self._delete_file_to_recycle_bin(str(params.get("path", "")))

            pag = _import_pyautogui()

            if action == "volume_mute":
                pag.press("volumemute")
                return self._ok("Toggled system mute.", action="volume_mute")
            if action in ("volume_up", "volume_down"):
                steps = (
                    max(1, min(20, _validate_int(params.get("amount"), "amount")))
                    if params.get("amount") is not None
                    else 5
                )
                key = "volumeup" if action == "volume_up" else "volumedown"
                for _ in range(steps):
                    pag.press(key)
                return self._ok(f"Adjusted volume ({action}, {steps} step(s)).")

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
