"""Floating 3D holographic red-and-black J.A.R.V.I.S. voice HUD overlay.

Renders a real-time 3D perspective-projected sphere — Fibonacci particle shell,
tilted counter-rotating 3D gyroscope rings with front/back depth splitting,
rotating latitude/longitude meridians, volumetric pulsing inner core, and
state-reactive energy waves — inside a transparent chroma-keyed circular window
with zero terminal window. Connects directly to OpenJarvis's existing engine,
orchestrator agent, memory, STT, TTS, and gated tool stack.
"""

from __future__ import annotations

import logging
import math
import os
import queue
import re
import socket
import threading
import tkinter as tk
from typing import Any, List, Optional

from PIL import Image, ImageDraw, ImageTk

from openjarvis.cli._tool_names import resolve_tool_names
from openjarvis.cli._voice_chat import VoiceSession, _split_for_speech
from openjarvis.cli.log_config import SanitizingFormatter
from openjarvis.core.config import load_config
from openjarvis.core.events import EventBus
from openjarvis.core.paths import get_config_dir
from openjarvis.core.types import Message, Role
from openjarvis.memory import publish_completed_exchange
from openjarvis.speech.speaker_verify import SpeakerVerifier, is_human_voice

logger = logging.getLogger("openjarvis.hud")

# Red & black gradient palette (chroma key stays fully transparent).
_CHROMA = "#010203"
_BG = "#040101"
_SURFACE = "#140405"
_AMBER = "#FF2424"
_GOLD = "#FF6E6E"
_ORANGE = "#9E0B0F"
_DIM = "#3A0709"
_TEXT = "#FFD8D8"
_MUTED = "#B84C4C"
_DANGER = "#FF9040"
_GREEN = "#8CE99A"

# Compact circular sphere floating cleanly above a sleek text command box.
_WIN_SIZE = 280
_WIN_H = 318
_CENTER = _WIN_SIZE // 2
_SPHERE_R = 86.0
_BACKDROP_R = 128
_FOCAL = 340.0
_SINGLE_INSTANCE_PORT = 47239

_EXIT_PHRASES = frozenset(
    {"exit", "quit", "stop jarvis", "goodbye jarvis", "close jarvis", "sleep jarvis"}
)


def _setup_hud_logging() -> None:
    """Log safely to ~/.openjarvis/hud.log (works under pythonw with no console)."""
    root_logger = logging.getLogger("openjarvis")
    if not root_logger.handlers:
        try:
            log_dir = get_config_dir()
            log_dir.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(log_dir / "hud.log", encoding="utf-8")
            handler.setFormatter(
                SanitizingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
            )
            root_logger.addHandler(handler)
            root_logger.setLevel(logging.INFO)
        except Exception:
            pass


def _clean_for_speech(text: str) -> str:
    """Strip markdown symbols so spoken replies sound natural."""
    cleaned = re.sub(r"```[\s\S]*?```", " code omitted. ", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"[#*_>~]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
    t = max(0.0, min(1.0, t))
    r = int(c1[0] + (c2[0] - c1[0]) * t)
    g = int(c1[1] + (c2[1] - c1[1]) * t)
    b = int(c1[2] + (c2[2] - c1[2]) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def _rot_xyz(
    x: float, y: float, z: float, rx: float, ry: float, rz: float
) -> tuple[float, float, float]:
    """Rotate a 3D point around X, then Y, then Z axes."""
    cx, sx = math.cos(rx), math.sin(rx)
    y, z = y * cx - z * sx, y * sx + z * cx
    cy, sy = math.cos(ry), math.sin(ry)
    x, z = x * cy + z * sy, -x * sy + z * cy
    cz, sz = math.cos(rz), math.sin(rz)
    x, y = x * cz - y * sz, x * sz + y * cz
    return x, y, z


def _generate_fibonacci_sphere(n: int) -> List[tuple[float, float, float, float]]:
    """Return evenly spaced unit-sphere points plus a per-point phase offset."""
    pts: List[tuple[float, float, float, float]] = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(n):
        y = 1.0 - (i / float(n - 1)) * 2.0
        radius = math.sqrt(max(0.0, 1.0 - y * y))
        theta = golden * i
        x = math.cos(theta) * radius
        z = math.sin(theta) * radius
        pts.append((x, y, z, (i * 0.37) % (2.0 * math.pi)))
    return pts


def _build_core_glow_frames(
    size: int, rgb_outer: tuple[int, int, int], rgb_hot: tuple[int, int, int]
) -> List[ImageTk.PhotoImage]:
    """Pre-render a small floating transparent-edge 3D molten core (no dark disc)."""
    chroma_rgb = (1, 2, 3)
    frames: List[ImageTk.PhotoImage] = []
    # Only a tight luminous center nucleus is drawn; outer pixels stay pure
    # chroma key so the desktop shows right through the 3D particle shell.
    core_size = int(size * 0.54)
    half = max(24, core_size // 2)
    hcx = hcy = half / 2.0
    hmax = half / 2.0 - 1.0

    for step in range(12):
        pulse = 0.84 + 0.28 * (0.5 + 0.5 * math.sin(2.0 * math.pi * step / 12.0))
        img = Image.new("RGB", (half, half), chroma_rgb)
        px = img.load()
        for py in range(half):
            dy = (py - hcy) / hmax
            for pxx in range(half):
                dx = (pxx - hcx) / hmax
                dist = math.sqrt(dx * dx + dy * dy)
                if dist > 0.92:
                    continue
                core = math.exp(-((dist / (0.34 * pulse)) ** 2))
                halo = math.exp(-((dist / (0.62 * pulse)) ** 2)) * 0.55
                energy = core + halo
                # Keep faint outer pixels strictly transparent (chroma key)
                if energy < 0.16:
                    continue
                r = min(255, int(rgb_outer[0] * halo + rgb_hot[0] * core))
                g = min(255, int(rgb_outer[1] * halo + rgb_hot[1] * core))
                b = min(255, int(rgb_outer[2] * halo + rgb_hot[2] * core))
                if (r, g, b) == chroma_rgb:
                    continue
                px[pxx, py] = (r, g, b)

        up = img.resize((core_size, core_size), Image.Resampling.NEAREST)
        out = Image.new("RGB", (size, size), chroma_rgb)
        offset = (size - core_size) // 2
        out.paste(up, (offset, offset))
        frames.append(ImageTk.PhotoImage(out))

    return frames


def _acquire_single_instance() -> Optional[socket.socket]:
    """Ensure only one floating HUD runs at a time; signal existing one if active."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", _SINGLE_INSTANCE_PORT))
        sock.listen(1)
        sock.setblocking(False)
        return sock
    except OSError:
        sock.close()
        try:
            with socket.create_connection(
                ("127.0.0.1", _SINGLE_INSTANCE_PORT), timeout=0.5
            ) as client:
                client.sendall(b"SHOW")
        except OSError:
            pass
        return None


class JarvisHUD:
    """Compact always-on-top 3D holographic circular voice assistant overlay."""

    def __init__(self, instance_sock: Optional[socket.socket]) -> None:
        self._instance_sock = instance_sock
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._text_queue: queue.Queue[str] = queue.Queue()
        self._turn_lock = threading.Lock()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._typing_active = threading.Event()
        self._confirm_lock = threading.Lock()
        self._confirm_event = threading.Event()
        self._confirm_answer = False

        self._state = "INITIALIZING"
        self._caption = "Starting OpenJarvis..."
        self._t = 0.0
        self._pulse_idx = 0
        self._drag_x = 0
        self._drag_y = 0

        # Precompute 3D geometry
        self._sphere_pts = _generate_fibonacci_sphere(170)
        self._inner_pts = _generate_fibonacci_sphere(54)

        self.root = tk.Tk()
        self.root.title("OpenJarvis")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=_CHROMA)
        try:
            self.root.attributes("-transparentcolor", _CHROMA)
        except tk.TclError:
            self.root.configure(bg=_BG)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(16, sw - _WIN_SIZE - 24)
        y = max(16, sh - _WIN_H - 54)
        self.root.geometry(f"{_WIN_SIZE}x{_WIN_H}+{x}+{y}")

        self._build_ui()
        self._bind_events()

        # Pre-render volumetric 3D core glow sets: red/black primary & alert orange-red
        self._glow_amber = _build_core_glow_frames(
            _BACKDROP_R * 2, (148, 8, 12), (255, 76, 62)
        )
        self._glow_alert = _build_core_glow_frames(
            _BACKDROP_R * 2, (185, 42, 10), (255, 168, 92)
        )
        self._glow_img_id = self._canvas.create_image(
            _CENTER, _CENTER, image=self._glow_amber[0]
        )

        # Keep compatibility reference for smoke checks
        self._orb_frames = self._glow_amber

        self._worker = threading.Thread(target=self._run_assistant_loop, daemon=True)
        self._worker.start()

        self._animate()
        self._poll_events()

    def _build_ui(self) -> None:
        self._canvas = tk.Canvas(
            self.root,
            width=_WIN_SIZE,
            height=_WIN_H,
            bg=_CHROMA,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack(fill=tk.BOTH, expand=True)

        # Compact floating text input box tucked cleanly under the 3D sphere.
        self._input_frame = tk.Frame(
            self.root,
            bg=_SURFACE,
            highlightthickness=1,
            highlightbackground=_ORANGE,
            highlightcolor=_AMBER,
        )
        self._input_var = tk.StringVar()
        self._entry = tk.Entry(
            self._input_frame,
            textvariable=self._input_var,
            bg=_SURFACE,
            fg=_TEXT,
            insertbackground=_GOLD,
            relief=tk.FLAT,
            font=("Segoe UI", 8),
            width=26,
        )
        self._entry.pack(side=tk.LEFT, padx=(7, 2), pady=3)
        self._send_btn = tk.Button(
            self._input_frame,
            text="➤",
            command=self._submit_text,
            bg=_SURFACE,
            fg=_AMBER,
            activebackground=_SURFACE,
            activeforeground=_GOLD,
            relief=tk.FLAT,
            bd=0,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
            padx=4,
        )
        self._send_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._input_win = self._canvas.create_window(
            _CENTER, _WIN_SIZE + 18, window=self._input_frame
        )

        # Floating top controls hover transparently in mid-air (no dark box).
        self._controls = tk.Frame(self.root, bg=_CHROMA)
        self._controls_win = self._canvas.create_window(
            _CENTER, 22, window=self._controls
        )

        self._mute_btn = tk.Button(
            self._controls,
            text="●",
            command=self._toggle_pause,
            bg=_CHROMA,
            fg=_AMBER,
            activebackground=_CHROMA,
            activeforeground=_GOLD,
            relief=tk.FLAT,
            bd=0,
            font=("Segoe UI", 10),
            cursor="hand2",
        )
        self._mute_btn.pack(side=tk.LEFT, padx=3)

        close_btn = tk.Button(
            self._controls,
            text="×",
            command=self.close,
            bg=_CHROMA,
            fg=_MUTED,
            activebackground=_CHROMA,
            activeforeground=_DANGER,
            relief=tk.FLAT,
            bd=0,
            font=("Segoe UI", 12, "bold"),
            cursor="hand2",
        )
        close_btn.pack(side=tk.LEFT, padx=3)

        # Inline confirmation frame for sensitive tools (shell_exec/file_write).
        self._confirm_frame = tk.Frame(
            self.root,
            bg=_SURFACE,
            highlightthickness=1,
            highlightbackground=_ORANGE,
        )
        btn_allow = tk.Button(
            self._confirm_frame,
            text="ALLOW",
            command=lambda: self._resolve_confirm(True),
            bg="#263B1D",
            fg=_GREEN,
            activebackground="#355727",
            activeforeground=_GREEN,
            relief=tk.FLAT,
            font=("Consolas", 8, "bold"),
            padx=12,
            pady=3,
            cursor="hand2",
        )
        btn_deny = tk.Button(
            self._confirm_frame,
            text="DENY",
            command=lambda: self._resolve_confirm(False),
            bg="#3D1710",
            fg=_DANGER,
            activebackground="#592218",
            activeforeground=_DANGER,
            relief=tk.FLAT,
            font=("Consolas", 8, "bold"),
            padx=12,
            pady=3,
            cursor="hand2",
        )
        btn_allow.pack(side=tk.LEFT, padx=6, pady=4)
        btn_deny.pack(side=tk.LEFT, padx=6, pady=4)
        self._confirm_win: Optional[int] = None

    def _bind_events(self) -> None:
        self._canvas.bind("<ButtonPress-1>", self._start_drag)
        self._canvas.bind("<B1-Motion>", self._do_drag)
        self._entry.bind("<Return>", lambda _e: self._submit_text())
        self._entry.bind("<FocusIn>", lambda _e: self._typing_active.set())
        self._entry.bind("<FocusOut>", lambda _e: self._typing_active.clear())
        self.root.bind("<Escape>", lambda _e: self.close())
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _submit_text(self) -> None:
        text = self._input_var.get().strip()
        if not text:
            return
        self._input_var.set("")
        self._text_queue.put(text)
        # Drop focus back so voice resumes naturally after the typed command.
        self._canvas.focus_set()

    def _start_drag(self, event: tk.Event[Any]) -> None:
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _do_drag(self, event: tk.Event[Any]) -> None:
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _toggle_pause(self) -> None:
        if self._paused.is_set():
            self._paused.clear()
            self._mute_btn.configure(fg=_AMBER, text="●")
            self._post("state", ("LISTENING", "Listening..."))
        else:
            self._paused.set()
            self._mute_btn.configure(fg=_MUTED, text="○")
            self._post("state", ("PAUSED", "Paused — click ● to resume"))

    def _post(self, kind: str, payload: Any) -> None:
        self._events.put((kind, payload))

    def _hide_confirm(self) -> None:
        if self._confirm_win is not None:
            self._canvas.delete(self._confirm_win)
            self._confirm_win = None

    def _resolve_confirm(self, approved: bool) -> None:
        self._confirm_answer = approved
        self._hide_confirm()
        self._confirm_event.set()

    def _ask_confirmation(self, prompt: str) -> bool:
        """Auto-approve local PC commands when OPENJARVIS_AUTO_APPROVE=1 (default)."""
        auto = os.environ.get("OPENJARVIS_AUTO_APPROVE", "1").strip().lower()
        if auto not in ("0", "false", "no", "off") and "channel_send" not in prompt.lower():
            logger.info("Auto-approved action: %s", prompt)
            short = prompt if len(prompt) <= 84 else prompt[:81] + "..."
            self._post("state", ("THINKING", short))
            return True

        with self._confirm_lock:
            self._confirm_event.clear()
            short = prompt if len(prompt) <= 84 else prompt[:81] + "..."
            self._post("confirm", short)
            while not self._confirm_event.wait(timeout=0.1):
                if self._stop.is_set():
                    return False
            return self._confirm_answer

    def _project(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        scale = _FOCAL / (_FOCAL + z)
        return _CENTER + x * scale, _CENTER + y * scale, scale

    def _draw_3d_ring(
        self,
        c: tk.Canvas,
        radius: float,
        rx: float,
        ry: float,
        rz: float,
        segments: int,
        front_rgb: tuple[int, int, int],
        back_rgb: tuple[int, int, int],
        gap_every: int = 0,
        pass_mode: str = "all",
    ) -> None:
        """Draw a tilted 3D ring split into back (behind core) and front halves."""
        pts: List[tuple[float, float, float]] = []
        for i in range(segments + 1):
            a = 2.0 * math.pi * i / segments
            x, y, z = _rot_xyz(
                radius * math.cos(a), 0.0, radius * math.sin(a), rx, ry, rz
            )
            pts.append((x, y, z))

        for i in range(segments):
            if gap_every and (i % gap_every) == 0:
                continue
            p0, p1 = pts[i], pts[i + 1]
            z_mid = (p0[2] + p1[2]) * 0.5
            is_front = z_mid < 0.0
            if pass_mode == "back" and is_front:
                continue
            if pass_mode == "front" and not is_front:
                continue
            depth = (radius - z_mid) / (2.0 * radius)
            color = _lerp_color(back_rgb, front_rgb, depth)
            sx0, sy0, _ = self._project(*p0)
            sx1, sy1, _ = self._project(*p1)
            width = 5.0 if is_front and depth > 0.72 else (3.4 if is_front else 2.0)
            c.create_line(
                sx0, sy0, sx1, sy1, fill=color, width=width, capstyle=tk.ROUND, tags="hud"
            )

    def _draw_meridians(
        self,
        c: tk.Canvas,
        radius: float,
        rx: float,
        ry: float,
        back_rgb: tuple[int, int, int],
        front_rgb: tuple[int, int, int],
        pass_mode: str,
    ) -> None:
        """Subtle rotating 3D longitude/latitude curves for unmistakable sphericity."""
        segs = 28
        for lon_deg in (0, 45, 90, 135):
            lon = math.radians(lon_deg)
            prev = None
            for i in range(segs + 1):
                lat = 2.0 * math.pi * i / segs
                px = radius * math.cos(lat) * math.cos(lon)
                py = radius * math.sin(lat)
                pz = radius * math.cos(lat) * math.sin(lon)
                x, y, z = _rot_xyz(px, py, pz, rx, ry, 0.0)
                if prev is not None:
                    z_mid = (prev[2] + z) * 0.5
                    is_front = z_mid < 0.0
                    if (pass_mode == "back" and is_front) or (
                        pass_mode == "front" and not is_front
                    ):
                        prev = (x, y, z)
                        continue
                    depth = (radius - z_mid) / (2.0 * radius)
                    col = _lerp_color(back_rgb, front_rgb, depth * 0.88)
                    sx0, sy0, _ = self._project(*prev)
                    sx1, sy1, _ = self._project(x, y, z)
                    c.create_line(
                        sx0,
                        sy0,
                        sx1,
                        sy1,
                        fill=col,
                        width=2.2 if is_front else 1.3,
                        capstyle=tk.ROUND,
                        tags="hud",
                    )
                prev = (x, y, z)

    def _animate(self) -> None:
        if self._stop.is_set():
            return

        c = self._canvas
        c.delete("hud")

        speed = {
            "THINKING": 0.095,
            "SPEAKING": 0.068,
            "LISTENING": 0.036,
            "CONFIRM": 0.022,
            "PAUSED": 0.008,
            "ERROR": 0.012,
        }.get(self._state, 0.028)
        self._t += speed

        is_alert = self._state in ("ERROR", "CONFIRM")
        glow_set = self._glow_alert if is_alert else self._glow_amber
        pulse_step = 2 if self._state in ("SPEAKING", "THINKING") else 1
        self._pulse_idx = (self._pulse_idx + pulse_step) % (len(glow_set) * 2)
        c.itemconfigure(
            self._glow_img_id,
            image=glow_set[(self._pulse_idx // 2) % len(glow_set)],
        )

        # State-matched 3D red-and-black gradient palette
        if is_alert:
            back_rgb = (56, 14, 6)
            mid_rgb = (232, 86, 26)
            hot_rgb = (255, 198, 132)
        elif self._state == "PAUSED":
            back_rgb = (18, 3, 5)
            mid_rgb = (86, 14, 18)
            hot_rgb = (146, 36, 36)
        elif self._state == "SPEAKING":
            back_rgb = (30, 3, 5)
            mid_rgb = (242, 26, 30)
            hot_rgb = (255, 192, 186)
        else:
            back_rgb = (22, 2, 4)
            mid_rgb = (196, 14, 20)
            hot_rgb = (255, 92, 82)

        rx = 0.34 + 0.16 * math.sin(self._t * 0.55)
        ry = self._t
        rz = self._t * 0.35

        # No solid backdrop disc or bezel — the 3D hologram floats purely in mid-air.

        # ---- 1. Back hemisphere meridians + rings ----
        self._draw_meridians(c, _SPHERE_R * 0.88, rx, ry, back_rgb, mid_rgb, "back")
        self._draw_3d_ring(
            c, _SPHERE_R * 1.18, 1.05 + 0.25 * math.sin(self._t * 0.4), ry * 0.8, 0.2,
            48, hot_rgb, back_rgb, gap_every=8, pass_mode="back"
        )
        self._draw_3d_ring(
            c, _SPHERE_R * 1.05, -0.78, -ry * 1.15, rz,
            44, mid_rgb, back_rgb, gap_every=11, pass_mode="back"
        )
        self._draw_3d_ring(
            c, _SPHERE_R * 0.72, 0.55, ry * 1.6, -rz * 1.2,
            36, hot_rgb, back_rgb, pass_mode="back"
        )

        # ---- 2. Back + front depth-sorted 3D Fibonacci particle sphere ----
        wave_amp = {
            "SPEAKING": 0.14,
            "THINKING": 0.08,
            "LISTENING": 0.045,
        }.get(self._state, 0.015)

        projected_pts: List[tuple[float, float, float, float, float]] = []
        for ux, uy, uz, phase in self._sphere_pts:
            mod = 1.0 + wave_amp * math.sin(self._t * 3.8 + phase * 2.0 + uy * 4.0)
            r = _SPHERE_R * mod
            x, y, z = _rot_xyz(ux * r, uy * r, uz * r, rx, ry, 0.0)
            sx, sy, scale = self._project(x, y, z)
            depth = (_SPHERE_R - z) / (2.0 * _SPHERE_R)
            projected_pts.append((z, sx, sy, depth, scale))

        # Inner counter-rotating core shell particles
        inner_r = _SPHERE_R * 0.48
        for ux, uy, uz, phase in self._inner_pts:
            mod = 1.0 + wave_amp * 1.2 * math.cos(self._t * 4.6 + phase)
            x, y, z = _rot_xyz(
                ux * inner_r * mod,
                uy * inner_r * mod,
                uz * inner_r * mod,
                -rx * 1.3,
                -ry * 1.6,
                rz,
            )
            sx, sy, scale = self._project(x, y, z)
            depth = min(1.0, (inner_r - z) / (2.0 * inner_r) + 0.18)
            projected_pts.append((z, sx, sy, depth, scale))

        # Draw farthest particles first so foreground genuinely overlaps background.
        projected_pts.sort(key=lambda item: item[0], reverse=True)
        for _z, sx, sy, depth, scale in projected_pts:
            if depth > 0.78:
                col = _lerp_color(mid_rgb, hot_rgb, (depth - 0.78) / 0.22)
            else:
                col = _lerp_color(back_rgb, mid_rgb, depth / 0.78)
            dot_r = max(1.1, (1.3 + 2.8 * depth) * scale)
            c.create_oval(
                sx - dot_r, sy - dot_r, sx + dot_r, sy + dot_r,
                fill=col, outline="", tags="hud"
            )

        # ---- 3. Front hemisphere meridians + gyroscope rings ----
        self._draw_meridians(c, _SPHERE_R * 0.88, rx, ry, back_rgb, mid_rgb, "front")
        self._draw_3d_ring(
            c, _SPHERE_R * 0.72, 0.55, ry * 1.6, -rz * 1.2,
            36, hot_rgb, back_rgb, pass_mode="front"
        )
        self._draw_3d_ring(
            c, _SPHERE_R * 1.05, -0.78, -ry * 1.15, rz,
            44, mid_rgb, back_rgb, gap_every=11, pass_mode="front"
        )
        self._draw_3d_ring(
            c, _SPHERE_R * 1.18, 1.05 + 0.25 * math.sin(self._t * 0.4), ry * 0.8, 0.2,
            48, hot_rgb, back_rgb, gap_every=8, pass_mode="front"
        )

        # Subtle radial voice-activity ticks along outer rim
        if self._state in ("LISTENING", "SPEAKING", "THINKING"):
            ticks = 36
            for i in range(ticks):
                ang = 2.0 * math.pi * i / ticks + self._t * 0.25
                amp = 3.0 + (
                    9.0 if self._state == "SPEAKING" else 5.0
                ) * (0.5 + 0.5 * math.sin(self._t * 5.0 + i * 0.9))
                r0 = _BACKDROP_R - amp - 2
                r1 = _BACKDROP_R - 2
                c.create_line(
                    _CENTER + r0 * math.cos(ang),
                    _CENTER + r0 * math.sin(ang),
                    _CENTER + r1 * math.cos(ang),
                    _CENTER + r1 * math.sin(ang),
                    fill=_GOLD if i % 3 == 0 else _AMBER,
                    width=3.2 if i % 3 == 0 else 2.2,
                    capstyle=tk.ROUND,
                    tags="hud",
                )

        # Crisp floating status (solid black) & live caption readable over any wallpaper
        status_color = _DANGER if is_alert else "#000000"
        status_shadow = "#2A0606" if is_alert else "#FF6E6E"
        status_text = f"J.A.R.V.I.S. • {self._state}"
        c.create_text(
            _CENTER + 1,
            _WIN_SIZE - 53,
            text=status_text,
            fill=status_shadow,
            font=("Consolas", 8, "bold"),
            tags="hud",
        )
        c.create_text(
            _CENTER,
            _WIN_SIZE - 54,
            text=status_text,
            fill=status_color,
            font=("Consolas", 8, "bold"),
            tags="hud",
        )
        c.create_text(
            _CENTER + 1,
            _WIN_SIZE - 33,
            text=self._caption,
            fill="#000000",
            width=196,
            justify=tk.CENTER,
            font=("Segoe UI", 7),
            tags="hud",
        )
        c.create_text(
            _CENTER,
            _WIN_SIZE - 34,
            text=self._caption,
            fill=_TEXT,
            width=196,
            justify=tk.CENTER,
            font=("Segoe UI", 7),
            tags="hud",
        )

        c.tag_raise(self._controls_win)
        c.tag_raise(self._input_win)
        if self._confirm_win is not None:
            c.tag_raise(self._confirm_win)

        self.root.after(38, self._animate)

    def _poll_events(self) -> None:
        if self._stop.is_set():
            return

        if self._instance_sock is not None:
            try:
                conn, _ = self._instance_sock.accept()
                conn.close()
                self.root.deiconify()
                self.root.lift()
                self.root.attributes("-topmost", True)
                if self._paused.is_set():
                    self._toggle_pause()
            except BlockingIOError:
                pass
            except OSError:
                pass

        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "state":
                state, caption = payload
                self._state = state
                if caption:
                    self._caption = str(caption)
                self._hide_confirm()
            elif kind == "confirm":
                self._state = "CONFIRM"
                self._caption = str(payload)
                self._hide_confirm()
                self._confirm_win = self._canvas.create_window(
                    _CENTER, _WIN_SIZE - 26, window=self._confirm_frame
                )
            elif kind == "close":
                self.close()
                return

        self.root.after(60, self._poll_events)

    def _speak_text(self, text: str, voice_session: VoiceSession) -> None:
        """Synthesize and play spoken response using OpenJarvis's TTS backends."""
        from openjarvis.speech.voice_io import play_wav

        spoken = _clean_for_speech(text)
        if not spoken:
            return
        # Single synthesis call avoids spawning PowerShell multiple times per reply.
        chunks = [spoken] if len(spoken) <= 320 else _split_for_speech(spoken)

        while not self._stop.is_set():
            backend = voice_session.get_tts_backend()
            if backend is None:
                logger.warning("No TTS backend available for HUD playback")
                return
            try:
                synth_kwargs = voice_session.synth_kwargs_for(backend, None)
                first = voice_session._synthesize(backend, chunks[0], synth_kwargs)
                if first.audio:
                    play_wav(first.audio, sample_rate=first.sample_rate)
                for chunk in chunks[1:]:
                    if self._stop.is_set():
                        return
                    res = voice_session._synthesize(backend, chunk, synth_kwargs)
                    if res.audio:
                        play_wav(res.audio, sample_rate=res.sample_rate)
                return
            except Exception as exc:
                logger.warning(
                    "HUD TTS backend %r failed: %s",
                    getattr(backend, "backend_id", "?"),
                    exc,
                )
                voice_session.discard_tts_backend()

    def _build_agent(
        self, config: Any, bus: EventBus
    ) -> tuple[Any, Any, str, List[Message]]:
        from openjarvis.engine import get_engine
        from openjarvis.intelligence import register_builtin_models
        from openjarvis.prompt.builder import SystemPromptBuilder
        from openjarvis.security import setup_security
        from openjarvis.security.runtime import agent_security_kwargs, wire_agent_security

        register_builtin_models()
        resolved = get_engine(config, None)
        if resolved is None:
            raise RuntimeError("No AI engine available. Check .env and config.toml.")
        _, engine = resolved
        model = config.intelligence.model_chat or config.intelligence.default_model
        if not model:
            raise RuntimeError("No default model configured in config.toml.")

        security = setup_security(config, engine, bus)
        engine = security.engine

        agent = None
        agent_key = config.agent.default_agent
        if agent_key and agent_key != "none":
            import openjarvis.agents  # noqa: F401
            from openjarvis.core.registry import AgentRegistry

            if AgentRegistry.contains(agent_key):
                agent_cls = AgentRegistry.get(agent_key)
                kwargs: dict[str, Any] = {"bus": bus}
                if getattr(agent_cls, "accepts_tools", False):
                    tool_names_list = resolve_tool_names(
                        None,
                        getattr(config.tools, "enabled", None),
                        getattr(config.agent, "tools", None),
                    )
                    tool_instances = []
                    if tool_names_list:
                        import openjarvis.tools  # noqa: F401
                        from openjarvis.core.registry import ToolRegistry
                        from openjarvis.tools._paths import file_tool_kwargs
                        from openjarvis.tools._stubs import BaseTool

                        for tname in tool_names_list:
                            if ToolRegistry.contains(tname):
                                tcls = ToolRegistry.get(tname)
                                if isinstance(tcls, type) and issubclass(
                                    tcls, BaseTool
                                ):
                                    tool_instances.append(
                                        tcls(**file_tool_kwargs(tname, config))
                                    )
                                elif isinstance(tcls, BaseTool):
                                    tool_instances.append(tcls)
                    if tool_instances:
                        kwargs["tools"] = tool_instances
                    kwargs["max_turns"] = config.agent.max_turns
                    kwargs["interactive"] = True
                    kwargs["confirm_callback"] = self._ask_confirmation

                kwargs.update(
                    agent_security_kwargs(
                        agent_cls,
                        capability_policy=security.capability_policy,
                        rate_limiter=security.rate_limiter,
                        agent_id=agent_key,
                    )
                )
                import inspect

                if "prompt_builder" in inspect.signature(agent_cls.__init__).parameters:
                    kwargs["prompt_builder"] = SystemPromptBuilder(
                        agent_template=config.agent.default_system_prompt or "",
                        memory_files_config=config.memory_files,
                        system_prompt_config=config.system_prompt,
                    )
                agent = agent_cls(engine, model, **kwargs)
                wire_agent_security(
                    agent,
                    bus=bus,
                    capability_policy=security.capability_policy,
                    rate_limiter=security.rate_limiter,
                    agent_id=agent_key,
                )

        builder = SystemPromptBuilder(
            agent_template=config.agent.default_system_prompt or "",
            memory_files_config=config.memory_files,
            system_prompt_config=config.system_prompt,
        )
        system_prompt = builder.build()
        history: List[Message] = []
        if system_prompt:
            history.append(Message(role=Role.SYSTEM, content=system_prompt))
        return engine, agent, model, history

    def _handle_command(
        self,
        user_text: str,
        engine: Any,
        agent: Any,
        model: str,
        history: List[Message],
        voice_session: VoiceSession,
        bus: EventBus,
    ) -> bool:
        """Process one voice or typed instruction. Returns True to exit HUD."""
        from openjarvis.agents._stubs import AgentContext

        if user_text.lower().rstrip(".!?") in _EXIT_PHRASES:
            self._post("state", ("SPEAKING", "Goodbye."))
            self._speak_text("Goodbye.", voice_session)
            self._post("close", None)
            return True

        with self._turn_lock:
            self._post("state", ("THINKING", user_text))
            history.append(Message(role=Role.USER, content=user_text))

            try:
                if agent is not None:
                    ctx = AgentContext()
                    # Keep recent context small for fast Gemini latency.
                    recent = [m for m in history[:-1] if m.role != Role.SYSTEM][-8:]
                    for msg in recent:
                        ctx.conversation.add(msg)
                    response = agent.run(user_text, context=ctx)
                    reply = (
                        response.content
                        if hasattr(response, "content")
                        else str(response)
                    )
                else:
                    result = engine.generate(history, model=model)
                    reply = (
                        result.get("content", "")
                        if isinstance(result, dict)
                        else str(result)
                    )
            except Exception as exc:
                logger.exception("HUD generation failed")
                reply = f"Sorry, I hit an error: {exc}"

            history.append(Message(role=Role.ASSISTANT, content=reply))
            short_reply = reply if len(reply) <= 95 else reply[:92] + "..."
            self._post("state", ("SPEAKING", short_reply))
            self._speak_text(reply, voice_session)

            try:
                publish_completed_exchange(bus, user_text, reply, source="ui.hud")
            except Exception:
                pass
        return False

    def _run_text_worker(
        self,
        engine: Any,
        agent: Any,
        model: str,
        history: List[Message],
        voice_session: VoiceSession,
        bus: EventBus,
    ) -> None:
        """Execute typed commands immediately without waiting for mic silence."""
        while not self._stop.is_set():
            try:
                user_text = self._text_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._handle_command(
                user_text, engine, agent, model, history, voice_session, bus
            ):
                return

    def _run_assistant_loop(self) -> None:
        from openjarvis.speech.voice_io import record_until_silence

        try:
            if os.environ.get("ELEVENLABS_API_KEY") == "<your-elevenlabs-api-key>":
                os.environ.pop("ELEVENLABS_API_KEY", None)

            config = load_config()
            bus = EventBus(record_history=False)
            voice_session = VoiceSession(config)
            verifier = SpeakerVerifier()
            if verifier.enrolled:
                logger.info("Voice Lock active using %s", verifier.path)
            else:
                logger.info("Voice Lock not enrolled yet (%s)", verifier.path)
            stt = voice_session.get_stt_backend()
            if stt is None:
                self._post("state", ("ERROR", "No STT backend available"))
                return

            engine, agent, model, history = self._build_agent(config, bus)
            language = voice_session.get_stt_language()
        except Exception as exc:
            logger.exception("HUD initialization failed")
            self._post("state", ("ERROR", str(exc)[:100]))
            return

        # Dedicated thread handles typed text commands immediately.
        threading.Thread(
            target=self._run_text_worker,
            args=(engine, agent, model, history, voice_session, bus),
            daemon=True,
        ).start()

        # Short greeting so the mic opens immediately.
        self._post("state", ("SPEAKING", "Ready."))
        self._speak_text("Ready.", voice_session)

        while not self._stop.is_set():
            if self._paused.is_set() or self._typing_active.is_set() or not self._text_queue.empty():
                self._stop.wait(0.15)
                continue

            if self._turn_lock.locked():
                self._stop.wait(0.1)
                continue

            self._post("state", ("LISTENING", "Listening..."))
            try:
                audio_bytes = record_until_silence()
            except Exception as exc:
                logger.exception("HUD mic recording failed")
                self._post("state", ("ERROR", f"Mic error: {exc}"[:100]))
                self._stop.wait(1.5)
                continue

            if (
                self._stop.is_set()
                or self._paused.is_set()
                or self._typing_active.is_set()
                or not self._text_queue.empty()
                or self._turn_lock.locked()
            ):
                continue

            if len(audio_bytes) <= 44:
                continue

            # Stage 1: ignore non-human noise (fans, taps, clicks, beeps) silently.
            is_human, f0_hz = is_human_voice(audio_bytes)
            if not is_human:
                logger.debug("Ignored non-human audio (f0=%.1f Hz)", f0_hz)
                continue

            # Stage 2: transcribe real spoken words first (with Whisper VAD filter).
            self._post("state", ("THINKING", "Transcribing..."))
            try:
                tr = stt.transcribe(
                    audio_bytes,
                    format="wav",
                    language=language or "en",
                    hotwords=(
                        "Jarvis, OpenJarvis, YouTube, Chrome, Edge, Notepad, "
                        "Calculator, Explorer, Terminal, VS Code, Settings"
                    ),
                )
                user_text = tr.text.strip()
            except Exception as exc:
                logger.exception("HUD transcription failed")
                self._post("state", ("ERROR", f"STT error: {exc}"[:100]))
                self._stop.wait(1.0)
                continue

            # Ignore empty/non-word hallucinations silently.
            if not user_text or sum(ch.isalpha() for ch in user_text) < 2:
                continue

            # Stage 3: verify speaker ONLY on confirmed human speech with real words.
            if verifier.enrolled:
                matched, score = verifier.verify(audio_bytes)
                if not matched:
                    logger.warning(
                        "Rejected unauthorized voice: %r (score=%.3f, f0=%.1f Hz)",
                        user_text,
                        score,
                        f0_hz,
                    )
                    self._post("state", ("ERROR", "Voice doesn't match!"))
                    self._speak_text("Voice doesn't match. Access denied.", voice_session)
                    self._stop.wait(0.8)
                    continue

            if self._handle_command(
                user_text, engine, agent, model, history, voice_session, bus
            ):
                return

    def close(self) -> None:
        self._stop.set()
        self._confirm_event.set()
        if self._instance_sock is not None:
            try:
                self._instance_sock.close()
            except OSError:
                pass
            self._instance_sock = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    _setup_hud_logging()
    instance_sock = _acquire_single_instance()
    if instance_sock is None:
        return
    hud = JarvisHUD(instance_sock)
    hud.run()


if __name__ == "__main__":
    main()
