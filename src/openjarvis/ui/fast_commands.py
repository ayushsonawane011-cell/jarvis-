"""Instant local fast-path command router for OpenJarvis HUD.

Handles common desktop commands (brightness, volume, apps, websites, YouTube/
Google search, time/date, screenshot) locally in <0.15s with zero cloud LLM
wait. Returns ``None`` for anything ambiguous, conversational, or multi-step so
Gemini's orchestrator handles it seamlessly.
"""

from __future__ import annotations

import datetime
import re
from typing import Optional
from urllib.parse import quote_plus

from openjarvis.tools.desktop_control import DesktopControlTool, get_active_site

_APP_MAP = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "browser": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "notepad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "explorer": "explorer",
    "file explorer": "explorer",
    "files": "explorer",
    "my files": "explorer",
    "terminal": "terminal",
    "cmd": "cmd",
    "command prompt": "cmd",
    "powershell": "powershell",
    "vs code": "vscode",
    "vscode": "vscode",
    "code": "vscode",
    "settings": "settings",
    "task manager": "taskmgr",
    "paint": "paint",
    "word": "word",
    "excel": "excel",
    "powerpoint": "powerpoint",
    "outlook": "outlook",
    "microsoft store": "store",
    "store": "store",
}

_SITE_MAP = {
    "youtube": "https://www.youtube.com",
    "you tube": "https://www.youtube.com",
    "whatsapp": "https://web.whatsapp.com",
    "whats app": "https://web.whatsapp.com",
    "what's app": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "git hub": "https://github.com",
    "gmail": "https://mail.google.com",
    "mail": "https://mail.google.com",
    "instagram": "https://www.instagram.com",
    "insta": "https://www.instagram.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "chatgpt": "https://chatgpt.com",
    "chat gpt": "https://chatgpt.com",
    "spotify": "https://open.spotify.com",
    "netflix": "https://www.netflix.com",
}


_SITE_SUBPAGES: dict[str, dict[str, str]] = {
    "instagram": {
        "reels": "https://www.instagram.com/reels/",
        "reel": "https://www.instagram.com/reels/",
        "explore": "https://www.instagram.com/explore/",
        "messages": "https://www.instagram.com/direct/inbox/",
        "dm": "https://www.instagram.com/direct/inbox/",
        "dms": "https://www.instagram.com/direct/inbox/",
        "home": "https://www.instagram.com/",
        "notifications": "https://www.instagram.com/",
    },
    "youtube": {
        "shorts": "https://www.youtube.com/shorts/",
        "short": "https://www.youtube.com/shorts/",
        "subscriptions": "https://www.youtube.com/feed/subscriptions",
        "history": "https://www.youtube.com/feed/history",
        "liked": "https://www.youtube.com/playlist?list=LL",
        "liked videos": "https://www.youtube.com/playlist?list=LL",
        "home": "https://www.youtube.com/",
    },
    "x": {
        "messages": "https://x.com/messages",
        "explore": "https://x.com/explore",
        "notifications": "https://x.com/notifications",
        "home": "https://x.com/home",
    },
    "github": {
        "notifications": "https://github.com/notifications",
        "home": "https://github.com/",
    },
}

_GLOBAL_SUBPAGES: dict[str, tuple[str, str]] = {
    "reels": ("instagram", "https://www.instagram.com/reels/"),
    "reel": ("instagram", "https://www.instagram.com/reels/"),
    "shorts": ("youtube", "https://www.youtube.com/shorts/"),
    "short": ("youtube", "https://www.youtube.com/shorts/"),
}


def _normalize(text: str) -> str:
    cleaned = text.strip().lower()
    # Handle common Whisper mishears of "Jarvis" in Indian-accented English.
    cleaned = re.sub(
        r"^(?:hey\s+|hi\s+|ok\s+|okay\s+|please\s+)?(?:jarvis|jarvish|charvis|jarves|service)[\s,]+",
        "",
        cleaned,
    )
    cleaned = re.sub(r"^please\s+", "", cleaned)
    cleaned = re.sub(r"[.!?]+$", "", cleaned).strip()
    return cleaned


def try_fast_command(user_text: str, dc: DesktopControlTool) -> Optional[str]:
    """Run a known local command immediately; return spoken reply or ``None``."""
    cmd = _normalize(user_text)
    if not cmd:
        return None

    # Ignore compound multi-step commands so the LLM orchestrator handles them.
    if " and " in cmd or " then " in cmd:
        return None

    # --- Time & date ---
    if re.fullmatch(
        r"(?:what(?:'s| is)?(?: the)? )?(?:current )?time(?: is it)?(?: now)?", cmd
    ):
        now = datetime.datetime.now().strftime("%I:%M %p").lstrip("0")
        return f"It's {now}."
    if re.fullmatch(
        r"(?:what(?:'s| is)? )?(?:today'?s |the )?date(?: today)?", cmd
    ):
        today = datetime.datetime.now().strftime("%A, %B %d")
        return f"Today is {today}."

    # --- Brightness ---
    m = re.search(r"brightness\s+(?:to\s+|at\s+)?(\d{1,3})\s*(?:%|percent)?$", cmd)
    if m:
        level = max(0, min(100, int(m.group(1))))
        res = dc.execute(action="set_brightness", level=level)
        return res.content if res.success else res.content
    if re.search(
        r"\b(?:decrease|lower|reduce|dim|down|low)\b.*\bbrightness\b|\bbrightness\s+(?:down|lower|low|less)\b",
        cmd,
    ):
        res = dc.execute(action="brightness_down", amount=15)
        return res.content
    if re.search(
        r"\b(?:increase|raise|brighten|boost|up|high|more)\b.*\bbrightness\b|\bbrightness\s+(?:up|higher|high|more)\b",
        cmd,
    ):
        res = dc.execute(action="brightness_up", amount=15)
        return res.content
    if re.search(r"\b(?:check|get|what(?:'s| is))\b.*\bbrightness\b", cmd):
        res = dc.execute(action="get_brightness")
        return res.content

    # --- Volume ---
    if re.fullmatch(r"(?:mute|unmute|toggle mute)(?: the)?(?: volume| sound| audio)?", cmd):
        res = dc.execute(action="volume_mute")
        return "Toggled mute." if res.success else res.content
    if re.search(r"\b(?:increase|raise|turn up|volume up|louder)\b", cmd) and ("volume" in cmd or "sound" in cmd or "louder" in cmd):
        dc.execute(action="volume_up", amount=5)
        return "Volume up."
    if re.search(r"\b(?:decrease|lower|turn down|volume down|quieter)\b", cmd) and ("volume" in cmd or "sound" in cmd or "quieter" in cmd):
        dc.execute(action="volume_down", amount=5)
        return "Volume down."

    # --- Screenshot ---
    if re.fullmatch(r"(?:take |capture )?(?:a )?screenshot(?: now)?", cmd):
        res = dc.execute(action="screenshot")
        return "Screenshot saved." if res.success else res.content

    # --- Media playback controls ---
    if re.fullmatch(r"(?:pause|resume)(?: the)?(?: video| song| music)?", cmd):
        dc.execute(action="media_key", media="play_pause")
        return "Toggled playback."
    if re.fullmatch(r"(?:stop)(?: the)?(?: video| song| music)", cmd):
        dc.execute(action="media_key", media="stop")
        return "Stopped playback."
    if re.fullmatch(r"(?:next|skip)(?: the)?(?: video| song| track)?", cmd):
        dc.execute(action="media_key", media="next")
        return "Skipping to next."
    if re.fullmatch(r"(?:previous|prev|back)(?: the)?(?: video| song| track)", cmd):
        dc.execute(action="media_key", media="prev")
        return "Going to previous."

    # --- WhatsApp quick voice / video call ---
    m = re.match(
        r"^(?:make\s+(?:a\s+)?)?(video\s+)?(?:voice\s+)?call\s+(.+?)\s+(?:on|via|in)\s+(?:whatsapp|whats app|what's app)$",
        cmd,
    )
    if m:
        is_video = bool(m.group(1))
        contact = m.group(2).strip()
        res = dc.execute(action="whatsapp_call", contact=contact, video=is_video)
        return res.content
    m = re.match(
        r"^(?:whatsapp|whats app|what's app)\s+(video\s+)?(?:voice\s+)?call\s+(.+)$",
        cmd,
    )
    if m:
        is_video = bool(m.group(1))
        contact = m.group(2).strip()
        res = dc.execute(action="whatsapp_call", contact=contact, video=is_video)
        return res.content

    # --- WhatsApp quick open chat (sending messages routes to LLM + confirmation) ---
    m = re.match(
        r"^(?:open|chat(?:\s+with)?)\s+(.+?)\s+(?:on|in)\s+(?:whatsapp|whats app|what's app)$",
        cmd,
    )
    if m:
        res = dc.execute(action="whatsapp_open_chat", contact=m.group(1).strip())
        return res.content

    # --- Window focus / close ---
    m = re.match(r"^(?:switch to|focus|show)\s+(?:the\s+)?(.+)$", cmd)
    if m:
        res = dc.execute(action="focus_window", title=m.group(1).strip())
        if res.success:
            return res.content
    m = re.match(r"^close\s+(?:the\s+)?(.+)$", cmd)
    if m:
        target = m.group(1).strip()
        if target not in ("jarvis", "yourself"):
            res = dc.execute(action="close_app", title=target)
            if res.success:
                return res.content

    # --- Auto-play YouTube video / Google search ---
    m = re.match(r"^play\s+(.+?)(?:\s+(?:on|in)\s+(?:youtube|you tube))?$", cmd)
    if m:
        query = m.group(1).strip()
        if query and query not in ("video", "music", "song"):
            res = dc.execute(action="play_youtube", query=query)
            return res.content
    m = re.match(r"^search\s+(.+?)\s+(?:on|in)\s+(?:youtube|you tube)$", cmd)
    if m:
        query = m.group(1).strip()
        url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
        dc.execute(action="open_url", url=url)
        return f"Searching YouTube for {query}."
    m = re.match(r"^(?:search|google|look up)\s+(.+?)(?:\s+on\s+google)?$", cmd)
    if m and not cmd.startswith("search youtube"):
        query = m.group(1).strip()
        if query and len(query.split()) <= 6 and not cmd.startswith("search for "):
            pass
        if query:
            url = f"https://www.google.com/search?q={quote_plus(query)}"
            dc.execute(action="open_url", url=url)
            return f"Searching Google for {query}."

    # --- Browser in-tab navigation (back, forward, refresh, next/prev reel) ---
    if re.fullmatch(r"(?:go )?back", cmd):
        dc.execute(action="hotkey", keys=["alt", "left"])
        return "Going back."
    if re.fullmatch(r"(?:go )?forward", cmd):
        dc.execute(action="hotkey", keys=["alt", "right"])
        return "Going forward."
    if re.fullmatch(r"(?:refresh|reload)(?: the)?(?: page| tab)?", cmd):
        dc.execute(action="hotkey", keys=["ctrl", "r"])
        return "Refreshed."
    if re.fullmatch(r"(?:next|swipe down|scroll down)(?: reel| short)?", cmd):
        dc.execute(action="press_key", key="down")
        return "Next."
    if re.fullmatch(r"(?:previous|prev|swipe up|scroll up)(?: reel| short)?", cmd):
        dc.execute(action="press_key", key="up")
        return "Previous."

    # --- Same-tab follow-ups (e.g. "open instagram" -> "open reels") ---
    active_site = get_active_site()
    m_sub = re.match(
        r"^(?:open|go to|show|switch to|view)?\s*(?:the\s+)?(reels?|shorts?|explore|messages|dms?|subscriptions|history|liked videos|liked|notifications|home)$",
        cmd,
    )
    if m_sub:
        section = m_sub.group(1).strip()
        if active_site in _SITE_SUBPAGES and section in _SITE_SUBPAGES[active_site]:
            target_url = _SITE_SUBPAGES[active_site][section]
            dc.execute(action="navigate_same_tab", url=target_url)
            return f"Opening {section} in the same tab."
        if section in _GLOBAL_SUBPAGES:
            site_name, target_url = _GLOBAL_SUBPAGES[section]
            dc.execute(action="open_url", url=target_url, same_tab=(active_site == site_name))
            return f"Opening {section}."

    # --- Open app or website ---
    m = re.match(r"^(?:open|launch|start|switch on|turn on)\s+(?:the\s+)?(.+)$", cmd)
    if m:
        target = m.group(1).strip()
        if target in _SITE_MAP:
            dc.execute(action="open_url", url=_SITE_MAP[target])
            return f"Opening {target}."
        if target in _APP_MAP:
            res = dc.execute(action="open_app", app=_APP_MAP[target])
            return f"Opening {target}." if res.success else res.content

    return None


__all__ = ["try_fast_command"]
