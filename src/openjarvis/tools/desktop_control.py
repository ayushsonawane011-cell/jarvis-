"""Desktop automation tool — mouse, keyboard, screenshots, and app launching.

Wraps ``pyautogui`` (optional dependency) and standard OS app/URL launchers
behind OpenJarvis's ``BaseTool`` interface so routine desktop tasks run
automatically with ``pyautogui.FAILSAFE = True`` as the emergency abort.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, List
from urllib.parse import quote_plus, urlparse

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

# Remember the most recently opened website across calls/instances so follow-up
# commands like "open reels" navigate inside the SAME open browser tab.
_ACTIVE_SITE: str = ""
_BROWSER_KEYWORDS = ("chrome", "edge", "brave", "firefox", "opera")

_SITE_HOSTS = {
    "instagram": "instagram.com",
    "youtube": "youtube.com",
    "whatsapp": "web.whatsapp.com",
    "google": "google.com",
    "github": "github.com",
    "gmail": "mail.google.com",
    "reddit": "reddit.com",
    "x": "x.com",
    "spotify": "open.spotify.com",
    "netflix": "netflix.com",
}


def _detect_site_from_url(url: str) -> str:
    host = urlparse(url).netloc.lower()
    for name, domain in _SITE_HOSTS.items():
        if domain in host:
            return name
    return ""


def get_active_site() -> str:
    return _ACTIVE_SITE


def set_active_site(site: str) -> None:
    global _ACTIVE_SITE
    _ACTIVE_SITE = site.strip().lower()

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
    "list_windows",
    "focus_window",
    "close_app",
    "play_youtube",
    "media_key",
    "whatsapp_send",
    "whatsapp_open_chat",
    "whatsapp_call",
    "write_and_open",
    "navigate_same_tab",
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
    "whatsapp": "whatsapp:",
    "spotify": "spotify:",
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
                "screen size or cursor position, list/focus/close open app "
                "windows, open apps/URLs, auto-play YouTube videos "
                "(play_youtube), press media playback keys (media_key), "
                "send/open WhatsApp chats (whatsapp_send, whatsapp_open_chat), "
                "place WhatsApp Desktop voice or video calls (whatsapp_call), "
                "save a script/note/draft and open it immediately in Notepad "
                "(write_and_open), navigate inside the current browser tab "
                "without opening a new tab (navigate_same_tab or open_url with "
                "same_tab=true), control brightness and volume, or delete "
                "files to the Recycle Bin. Always use same_tab=true or "
                "navigate_same_tab when continuing on an already open site "
                "(e.g. after opening Instagram, open reels in the same tab)."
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
                    "title": {
                        "type": "string",
                        "description": "Window title keyword for 'focus_window' or 'close_app'.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Video/song title to auto-play on YouTube for 'play_youtube'.",
                    },
                    "media": {
                        "type": "string",
                        "enum": ["play_pause", "next", "prev", "stop"],
                        "description": "Playback key for 'media_key'.",
                    },
                    "contact": {
                        "type": "string",
                        "description": "Contact or group name for 'whatsapp_send' / 'whatsapp_open_chat'.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Message text to send for 'whatsapp_send'.",
                    },
                    "filename": {
                        "type": "string",
                        "description": "File name for 'write_and_open' (e.g. 'intro_reel.txt').",
                    },
                    "content": {
                        "type": "string",
                        "description": "Text content to write and open in Notepad for 'write_and_open'.",
                    },
                    "same_tab": {
                        "type": "boolean",
                        "description": (
                            "If true, navigate inside the already-open browser tab "
                            "(Ctrl+L) instead of opening a new tab."
                        ),
                    },
                    "video": {
                        "type": "boolean",
                        "description": "If true, place a video call for 'whatsapp_call' (default: voice call).",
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

    def _find_browser_window(self) -> Any:
        import pygetwindow as gw

        active_site = get_active_site()
        windows = list(gw.getAllWindows())
        # Prefer a browser window whose title already mentions the active site.
        if active_site:
            for win in windows:
                title = (win.title or "").lower()
                if active_site in title and any(b in title for b in _BROWSER_KEYWORDS):
                    return win
        for win in windows:
            title = (win.title or "").lower()
            if any(b in title for b in _BROWSER_KEYWORDS):
                return win
        return None

    def _navigate_same_tab(self, url: str) -> ToolResult:
        """Navigate the active browser tab via Ctrl+L (never opens a new tab)."""
        raw = url.strip()
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return self._error("Parameter 'url' must be a valid http or https URL.")

        site = _detect_site_from_url(raw)
        if site:
            set_active_site(site)

        win = self._find_browser_window()
        if win is None:
            webbrowser.open(raw)
            logger.info("No browser window open; launched new tab: %s", raw)
            return self._ok(
                f"Opened {raw} in browser.", action="navigate_same_tab", url=raw
            )

        import pyperclip

        pag = _import_pyautogui()
        try:
            if getattr(win, "isMinimized", False):
                win.restore()
            win.activate()
            time.sleep(0.35)
        except Exception:
            pass

        pag.hotkey("ctrl", "l")
        time.sleep(0.18)
        pyperclip.copy(raw)
        pag.hotkey("ctrl", "v")
        time.sleep(0.12)
        pag.press("enter")
        logger.info("Navigated current tab to %s", raw)
        return self._ok(
            f"Navigated same tab to {raw}.",
            action="navigate_same_tab",
            url=raw,
            same_tab=True,
        )

    def _open_url(self, url: str, *, same_tab: bool = False) -> ToolResult:
        raw = url.strip()
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return self._error("Parameter 'url' must be a valid http or https URL.")

        site = _detect_site_from_url(raw)
        # If the caller explicitly asked for same_tab, OR we are already on the
        # same site (e.g. Instagram -> Instagram Reels), reuse the current tab!
        if same_tab or (site and site == get_active_site()):
            return self._navigate_same_tab(raw)

        if site:
            set_active_site(site)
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

    def _list_windows(self) -> List[str]:
        import pygetwindow as gw

        titles = []
        seen = set()
        for win in gw.getAllWindows():
            t = (win.title or "").strip()
            if t and t not in seen:
                seen.add(t)
                titles.append(t)
        return titles

    def _find_window(self, keyword: str) -> Any:
        import pygetwindow as gw

        needle = keyword.strip().lower()
        if not needle:
            return None
        matches = [
            w for w in gw.getAllWindows() if needle in (w.title or "").lower()
        ]
        return matches[0] if matches else None

    def _focus_window(self, title: str) -> ToolResult:
        raw = title.strip()
        if not raw:
            return self._error("Parameter 'title' is required for 'focus_window'.")
        win = self._find_window(raw)
        if win is None:
            return self._error(f"No open window matching '{raw}'.")
        try:
            if getattr(win, "isMinimized", False):
                win.restore()
            win.activate()
        except Exception as exc:
            return self._error(f"Could not focus '{win.title}': {exc}")
        logger.info("Focused window: %s", win.title)
        return self._ok(f"Switched to '{win.title}'.", action="focus_window", title=win.title)

    def _close_app(self, title: str) -> ToolResult:
        raw = title.strip()
        if not raw:
            return self._error("Parameter 'title' or 'app' is required for 'close_app'.")
        win = self._find_window(raw)
        if win is None:
            return self._error(f"No open window matching '{raw}'.")
        win_title = win.title
        try:
            win.close()
        except Exception as exc:
            return self._error(f"Could not close '{win_title}': {exc}")
        logger.info("Closed window: %s", win_title)
        return self._ok(f"Closed '{win_title}'.", action="close_app", title=win_title)

    def _play_youtube(self, query: str) -> ToolResult:
        raw = query.strip()
        if not raw:
            return self._error("Parameter 'query' is required for 'play_youtube'.")
        search_url = f"https://www.youtube.com/results?search_query={quote_plus(raw)}"
        video_url = search_url
        try:
            req = urllib.request.Request(
                search_url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
                    )
                },
            )
            with urllib.request.urlopen(req, timeout=6) as resp:  # noqa: S310
                html = resp.read().decode("utf-8", errors="ignore")
            m = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
            if m:
                video_url = f"https://www.youtube.com/watch?v={m.group(1)}"
        except Exception as exc:
            logger.debug("YouTube videoId lookup failed, falling back to search: %s", exc)

        if get_active_site() == "youtube":
            self._navigate_same_tab(video_url)
        else:
            set_active_site("youtube")
            webbrowser.open(video_url)
        logger.info("Playing YouTube video for %r: %s", raw, video_url)
        return self._ok(
            f"Playing {raw} on YouTube."
            if "watch?v=" in video_url
            else f"Opened YouTube search for {raw}.",
            action="play_youtube",
            url=video_url,
        )

    def _whatsapp_open_and_navigate(self, contact: str, *, prefer_desktop: bool = False) -> tuple[bool, str]:
        import pyperclip

        pag = _import_pyautogui()
        win = self._find_window("whatsapp")
        if win is not None:
            try:
                if getattr(win, "isMinimized", False):
                    win.restore()
                win.activate()
                time.sleep(0.5)
            except Exception:
                pass
        elif prefer_desktop and os.name == "nt":
            os.startfile("whatsapp:")  # type: ignore[attr-defined]  # noqa: S606
            for _ in range(16):
                time.sleep(0.5)
                win = self._find_window("whatsapp")
                if win is not None:
                    try:
                        win.activate()
                    except Exception:
                        pass
                    time.sleep(0.8)
                    break
        else:
            webbrowser.open("https://web.whatsapp.com")
            time.sleep(5.0)

        # Ctrl+F focuses Search in WhatsApp Desktop; Ctrl+Alt+/ also works on Web.
        if prefer_desktop:
            pag.hotkey("ctrl", "f")
        else:
            pag.hotkey("ctrl", "alt", "/")
        time.sleep(0.35)
        pag.hotkey("ctrl", "a")
        pyperclip.copy(contact)
        pag.hotkey("ctrl", "v")
        time.sleep(0.9)
        pag.press("down")
        time.sleep(0.15)
        pag.press("enter")
        time.sleep(0.55)
        return True, contact

    def _click_whatsapp_call_button(self, *, video: bool = False) -> bool:
        """Click WhatsApp Desktop's Voice/Video call button via Windows UIA."""
        if os.name != "nt":
            return False
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            return False
        env = os.environ.copy()
        env["OJ_WA_CALL_NAME"] = "Video call" if video else "Voice call"
        script = (
            "Add-Type -AssemblyName UIAutomationClient; "
            "$root = [System.Windows.Automation.AutomationElement]::RootElement; "
            "$waCond = New-Object System.Windows.Automation.PropertyCondition("
            "  [System.Windows.Automation.AutomationElement]::NameProperty, 'WhatsApp'); "
            "$wa = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $waCond); "
            "if (-not $wa) { exit 2 } "
            "$btnCond = New-Object System.Windows.Automation.AndCondition("
            "  (New-Object System.Windows.Automation.PropertyCondition("
            "    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,"
            "    [System.Windows.Automation.ControlType]::Button)), "
            "  (New-Object System.Windows.Automation.PropertyCondition("
            "    [System.Windows.Automation.AutomationElement]::NameProperty,"
            "    $env:OJ_WA_CALL_NAME))); "
            "$btn = $wa.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $btnCond); "
            "if (-not $btn) { exit 3 } "
            "$inv = $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern); "
            "$inv.Invoke(); "
            "Write-Output 'CALLED'"
        )
        try:
            res = subprocess.run(  # noqa: S603
                [ps, "-NoProfile", "-NonInteractive", "-Command", script],
                env=env,
                capture_output=True,
                text=True,
                timeout=12,
            )
            return res.returncode == 0 and "CALLED" in (res.stdout or "")
        except Exception as exc:
            logger.debug("UIA WhatsApp call button lookup failed: %s", exc)
            return False

    def _whatsapp_call(self, contact: str, *, video: bool = False) -> ToolResult:
        raw_contact = contact.strip()
        if not raw_contact:
            return self._error("Parameter 'contact' is required for 'whatsapp_call'.")
        if os.name != "nt":
            return self._error("WhatsApp voice calls require WhatsApp Desktop on Windows.")

        self._whatsapp_open_and_navigate(raw_contact, prefer_desktop=True)
        kind = "video" if video else "voice"
        if self._click_whatsapp_call_button(video=video):
            logger.info("Initiated WhatsApp %s call to %r via UIA", kind, raw_contact)
            return self._ok(
                f"Calling {raw_contact} on WhatsApp ({kind} call).",
                action="whatsapp_call",
                contact=raw_contact,
                video=video,
            )

        # Fallback: click the standard top-right call icon inside the WhatsApp window.
        win = self._find_window("whatsapp")
        if win is not None:
            try:
                pag = _import_pyautogui()
                x_offset = 172 if video else 128
                click_x = win.left + win.width - x_offset
                click_y = win.top + 66
                pag.click(click_x, click_y)
                logger.info(
                    "Clicked fallback WhatsApp %s call coords (%d, %d) for %r",
                    kind,
                    click_x,
                    click_y,
                    raw_contact,
                )
                return self._ok(
                    f"Opened {raw_contact}'s chat and clicked the {kind} call button on WhatsApp.",
                    action="whatsapp_call",
                    contact=raw_contact,
                    video=video,
                    fallback_click=True,
                )
            except Exception as exc:
                logger.debug("Fallback WhatsApp call click failed: %s", exc)

        return self._error(
            f"Opened WhatsApp chat for {raw_contact}, but could not locate the {kind} call button."
        )

    def _whatsapp_send(self, contact: str, message: str = "") -> ToolResult:
        raw_contact = contact.strip()
        if not raw_contact:
            return self._error("Parameter 'contact' is required for WhatsApp actions.")
        import pyperclip

        pag = _import_pyautogui()
        self._whatsapp_open_and_navigate(raw_contact)
        if message.strip():
            pyperclip.copy(message.strip())
            pag.hotkey("ctrl", "v")
            time.sleep(0.2)
            pag.press("enter")
            logger.info("Sent WhatsApp message to %r", raw_contact)
            return self._ok(
                f"Sent WhatsApp message to {raw_contact}.",
                action="whatsapp_send",
                contact=raw_contact,
            )
        logger.info("Opened WhatsApp chat for %r", raw_contact)
        return self._ok(
            f"Opened WhatsApp chat with {raw_contact}.",
            action="whatsapp_open_chat",
            contact=raw_contact,
        )

    def _write_and_open(self, filename: str, content: str) -> ToolResult:
        if not content.strip():
            return self._error("Parameter 'content' is required for 'write_and_open'.")
        raw_name = (filename or "jarvis_note.txt").strip()
        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", Path(raw_name).name).strip(" ._")
        if not safe_name:
            safe_name = "jarvis_note.txt"
        if "." not in safe_name:
            safe_name += ".txt"

        onedrive_desktop = Path.home() / "OneDrive" / "Desktop"
        desktop_dir = onedrive_desktop if onedrive_desktop.is_dir() else (Path.home() / "Desktop")
        notes_dir = desktop_dir / "Jarvis_Notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        out_path = notes_dir / safe_name
        out_path.write_text(content, encoding="utf-8")

        if os.name == "nt":
            subprocess.Popen(["notepad.exe", str(out_path)], shell=False)  # noqa: S603
        logger.info("Saved and opened note: %s", out_path)
        return self._ok(
            f"Saved {safe_name} and opened it on your screen.",
            action="write_and_open",
            path=str(out_path),
            filename=safe_name,
        )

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
                return self._open_url(
                    str(params.get("url", "")),
                    same_tab=bool(params.get("same_tab", False)),
                )
            if action == "navigate_same_tab":
                return self._navigate_same_tab(str(params.get("url", "")))
            if action == "list_windows":
                wins = self._list_windows()
                return self._ok(
                    f"Open windows ({len(wins)}): " + ", ".join(wins[:20]),
                    windows=wins,
                )
            if action == "focus_window":
                return self._focus_window(
                    str(params.get("title") or params.get("app") or "")
                )
            if action == "close_app":
                return self._close_app(
                    str(params.get("title") or params.get("app") or "")
                )
            if action == "play_youtube":
                return self._play_youtube(str(params.get("query") or params.get("text") or ""))
            if action == "whatsapp_open_chat":
                return self._whatsapp_send(str(params.get("contact", "")), "")
            if action == "whatsapp_send":
                return self._whatsapp_send(
                    str(params.get("contact", "")), str(params.get("message", ""))
                )
            if action == "whatsapp_call":
                return self._whatsapp_call(
                    str(params.get("contact", "")),
                    video=bool(params.get("video", False)),
                )
            if action == "write_and_open":
                return self._write_and_open(
                    str(params.get("filename", "")),
                    str(params.get("content", "")),
                )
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

            if action == "media_key":
                key_map = {
                    "play_pause": "playpause",
                    "next": "nexttrack",
                    "prev": "prevtrack",
                    "stop": "stop",
                }
                media = str(params.get("media", "play_pause")).lower()
                if media not in key_map:
                    return self._error(
                        "Parameter 'media' must be play_pause, next, prev, or stop."
                    )
                pag.press(key_map[media])
                return self._ok(f"Pressed media key {media}.", action="media_key", media=media)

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
