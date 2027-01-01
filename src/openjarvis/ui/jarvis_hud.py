"""Floating 3D Stark Industries Arc Reactor J.A.R.V.I.S. voice HUD overlay.

Renders a real-time 3D perspective-projected triangular Arc Reactor core
(electric cyan-blue & ice-white) with rotating coil wedges, precision radial
dial ticks, counter-rotating 3D tactical rings, depth-sorted floating energy
particles, subtle live CPU/RAM/clock micro-readouts, and a compact text command
box — floating purely in mid-air with zero terminal window. Connects directly
to OpenJarvis's fast-path router, engine, orchestrator agent, memory, STT, TTS,
neural Voice Lock, and desktop automation stack.
"""

from __future__ import annotations

import datetime
import logging
import math
import os
import queue
import re
import socket
import threading
import tkinter as tk
from typing import Any, List, Optional

import psutil
from PIL import Image, ImageTk

from openjarvis.cli._tool_names import resolve_tool_names
from openjarvis.cli._voice_chat import VoiceSession, _split_for_speech
from openjarvis.cli.log_config import SanitizingFormatter
from openjarvis.core.config import load_config
from openjarvis.core.events import EventBus
from openjarvis.core.paths import get_config_dir
from openjarvis.core.types import Message, Role
from openjarvis.memory import publish_completed_exchange
from openjarvis.speech.speaker_verify import SpeakerVerifier, is_human_voice
from openjarvis.tools.desktop_control import DesktopControlTool
from openjarvis.ui.fast_commands import try_fast_command

logger = logging.getLogger("openjarvis.hud")

# Chroma key stays fully transparent on Windows so only the 3D reactor floats.
_CHROMA = "#010203"
_SURFACE = "#04131C"
_CYAN = "#00D8FF"
_ICE = "#D8FAFF"
_DEEP_BLUE = "#0A4C73"
_DIM = "#062A40"
_TEXT = "#D8F6FF"
_MUTED = "#4DA8C7"
_DANGER = "#FF5A36"
_GREEN = "#8CE99A"

# Compact floating 3D Arc Reactor dimensions + sleek command box below.
_WIN_SIZE = 310
_WIN_H = 346
_CENTER = _WIN_SIZE // 2
_REACTOR_R = 92.0
_FOCAL = 360.0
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
    pts: List[tuple[float, float, float, float]] = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(n):
        y = 1.0 - (i / float(n - 1)) * 2.0
        radius = math.sqrt(max(0.0, 1.0 - y * y))
        theta = golden * i
        pts.append((math.cos(theta) * radius, y, math.sin(theta) * radius, i * 0.41))
    return pts


def _build_core_glow_frames(
    size: int, rgb_outer: tuple[int, int, int], rgb_hot: tuple[int, int, int]
) -> List[ImageTk.PhotoImage]:
    """Pre-render floating transparent-edge Arc Reactor energy glow frames."""
    chroma_rgb = (1, 2, 3)
    frames: List[ImageTk.PhotoImage] = []
    core_size = int(size * 0.62)
    half = max(28, core_size // 2)
    hcx = hcy = half / 2.0
    hmax = half / 2.0 - 1.0

    for step in range(12):
        pulse = 0.86 + 0.24 * (0.5 + 0.5 * math.sin(2.0 * math.pi * step / 12.0))
        img = Image.new("RGB", (half, half), chroma_rgb)
        px = img.load()
        for py in range(half):
            dy = (py - hcy) / hmax
            for pxx in range(half):
                dx = (pxx - hcx) / hmax
                dist = math.sqrt(dx * dx + dy * dy)
                if dist > 0.94:
                    continue
                core = math.exp(-((dist / (0.30 * pulse)) ** 2))
                halo = math.exp(-((dist / (0.64 * pulse)) ** 2)) * 0.58
                energy = core + halo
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
        off = (size - core_size) // 2
        out.paste(up, (off, off))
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
    """Floating 3D Stark Industries Arc Reactor voice & text assistant HUD."""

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
        self._caption = "Starting Stark HUD..."
        self._badge = ""
        self._badge_until = 0.0
        self._progress = 0.0
        self._working = False
        self._desktop = DesktopControlTool()
        self._t = 0.0
        self._pulse_idx = 0
        self._frame_count = 0
        self._cpu_pct = 0.0
        self._ram_pct = 0.0
        self._drag_x = 0
        self._drag_y = 0

        # Precompute 3D energy particle cloud
        self._particles = _generate_fibonacci_sphere(76)

        self.root = tk.Tk()
        self.root.title("OpenJarvis")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=_CHROMA)
        try:
            self.root.attributes("-transparentcolor", _CHROMA)
        except tk.TclError:
            self.root.configure(bg=_SURFACE)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(16, sw - _WIN_SIZE - 24)
        y = max(16, sh - _WIN_H - 52)
        self.root.geometry(f"{_WIN_SIZE}x{_WIN_H}+{x}+{y}")

        self._build_ui()
        self._bind_events()

        # Electric cyan-white Arc Reactor glow (primary) & crimson overload (alert)
        self._glow_cyan = _build_core_glow_frames(
            int(_REACTOR_R * 2.2), (0, 175, 255), (218, 250, 255)
        )
        self._glow_alert = _build_core_glow_frames(
            int(_REACTOR_R * 2.2), (210, 48, 20), (255, 198, 128)
        )
        self._glow_img_id = self._canvas.create_image(
            _CENTER, _CENTER, image=self._glow_cyan[0]
        )
        # Backwards-compat attribute used by quick smoke checks
        self._orb_frames = self._glow_cyan
        self._glow_amber = self._glow_cyan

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

        # Compact floating text input box tucked cleanly under the 3D reactor.
        self._input_frame = tk.Frame(
            self.root,
            bg=_SURFACE,
            highlightthickness=1,
            highlightbackground=_DEEP_BLUE,
            highlightcolor=_CYAN,
        )
        self._input_var = tk.StringVar()
        self._entry = tk.Entry(
            self._input_frame,
            textvariable=self._input_var,
            bg=_SURFACE,
            fg=_TEXT,
            insertbackground=_ICE,
            relief=tk.FLAT,
            font=("Segoe UI", 8),
            width=28,
        )
        self._entry.pack(side=tk.LEFT, padx=(7, 2), pady=3)
        self._send_btn = tk.Button(
            self._input_frame,
            text="➤",
            command=self._submit_text,
            bg=_SURFACE,
            fg=_CYAN,
            activebackground=_SURFACE,
            activeforeground=_ICE,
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

        # Floating top controls hover transparently in mid-air.
        self._controls = tk.Frame(self.root, bg=_CHROMA)
        self._controls_win = self._canvas.create_window(
            _CENTER, 20, window=self._controls
        )

        self._mute_btn = tk.Button(
            self._controls,
            text="●",
            command=self._toggle_pause,
            bg=_CHROMA,
            fg=_CYAN,
            activebackground=_CHROMA,
            activeforeground=_ICE,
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

        # Inline confirmation frame (only shown if OPENJARVIS_AUTO_APPROVE=0 or channel_send).
        self._confirm_frame = tk.Frame(
            self.root,
            bg=_SURFACE,
            highlightthickness=1,
            highlightbackground=_CYAN,
        )
        btn_allow = tk.Button(
            self._confirm_frame,
            text="ALLOW",
            command=lambda: self._resolve_confirm(True),
            bg="#0C3522",
            fg=_GREEN,
            activebackground="#175236",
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
            self._mute_btn.configure(fg=_CYAN, text="●")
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
        """Auto-approve safe local actions; always confirm high-stakes actions."""
        lower = prompt.lower()
        high_stakes = any(
            marker in lower
            for marker in (
                "channel_send",
                "whatsapp_send",
                "delete_file",
                "remove-item",
                "rm ",
                "del ",
                "format ",
                "password",
                "payment",
                "checkout",
                "purchase",
            )
        )
        auto = os.environ.get("OPENJARVIS_AUTO_APPROVE", "1").strip().lower()
        if auto not in ("0", "false", "no", "off") and not high_stakes:
            logger.info("Auto-approved safe action: %s", prompt)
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
        width_front: float = 3.2,
        gap_every: int = 0,
        pass_mode: str = "all",
    ) -> None:
        pts: List[tuple[float, float, float]] = []
        for i in range(segments + 1):
            a = 2.0 * math.pi * i / segments
            pts.append(
                _rot_xyz(radius * math.cos(a), 0.0, radius * math.sin(a), rx, ry, rz)
            )
        for i in range(segments):
            if gap_every and (i % gap_every) == 0:
                continue
            p0, p1 = pts[i], pts[i + 1]
            z_mid = (p0[2] + p1[2]) * 0.5
            is_front = z_mid < 0.0
            if (pass_mode == "back" and is_front) or (
                pass_mode == "front" and not is_front
            ):
                continue
            depth = (radius - z_mid) / (2.0 * radius)
            color = _lerp_color(back_rgb, front_rgb, depth)
            sx0, sy0, _ = self._project(*p0)
            sx1, sy1, _ = self._project(*p1)
            w = width_front if is_front else max(1.2, width_front * 0.45)
            c.create_line(
                sx0, sy0, sx1, sy1, fill=color, width=w, capstyle=tk.ROUND, tags="hud"
            )

    def _draw_reactor_triangle(
        self,
        c: tk.Canvas,
        rx: float,
        ry: float,
        rz: float,
        tri_r: float,
        hot_rgb: tuple[int, int, int],
        mid_rgb: tuple[int, int, int],
        back_rgb: tuple[int, int, int],
    ) -> None:
        """Render the signature Stark Industries 3D glowing triangular core."""
        # Outer glowing triangle pointing downward (Stark Mk-VI shape)
        outer_3d = []
        inner_3d = []
        for k in range(3):
            ang = math.radians(90 + k * 120)
            ox = tri_r * math.cos(ang)
            oy = tri_r * math.sin(ang)
            outer_3d.append(_rot_xyz(ox, oy, 0.0, rx, ry, rz))
            inner_3d.append(_rot_xyz(ox * 0.62, oy * 0.62, -6.0, rx, ry, rz))

        outer_2d = [self._project(*p)[:2] for p in outer_3d]
        inner_2d = [self._project(*p)[:2] for p in inner_3d]

        # Back translucent depth triangle
        back_3d = [_rot_xyz(tri_r * 0.92 * math.cos(math.radians(90 + k * 120)),
                            tri_r * 0.92 * math.sin(math.radians(90 + k * 120)),
                            12.0, rx, ry, rz) for k in range(3)]
        back_2d = [self._project(*p)[:2] for p in back_3d]
        c.create_polygon(
            *[v for pt in back_2d for v in pt],
            fill="",
            outline=_lerp_color(back_rgb, mid_rgb, 0.55),
            width=2.5,
            tags="hud",
        )

        # Glowing bevel struts connecting front and back triangle corners (real 3D prism!)
        for k in range(3):
            c.create_line(
                back_2d[k][0], back_2d[k][1], outer_2d[k][0], outer_2d[k][1],
                fill=_lerp_color(back_rgb, mid_rgb, 0.75), width=2.2, capstyle=tk.ROUND, tags="hud"
            )

        # Primary glowing outer triangle edges (thick cyan bloom + ice-white filament)
        c.create_polygon(
            *[v for pt in outer_2d for v in pt],
            fill="",
            outline=_lerp_color(mid_rgb, hot_rgb, 0.45),
            width=6.0,
            tags="hud",
        )
        c.create_polygon(
            *[v for pt in outer_2d for v in pt],
            fill="",
            outline=_lerp_color(mid_rgb, hot_rgb, 0.95),
            width=2.6,
            tags="hud",
        )

        # Inner bright core triangle + central glowing ring
        c.create_polygon(
            *[v for pt in inner_2d for v in pt],
            fill="",
            outline=_lerp_color(mid_rgb, hot_rgb, 0.8),
            width=2.0,
            tags="hud",
        )
        cx, cy, _ = self._project(0.0, 0.0, -5.0)
        core_r = 12.0 + 3.0 * math.sin(self._t * 3.5)
        c.create_oval(
            cx - core_r, cy - core_r, cx + core_r, cy + core_r,
            outline=_lerp_color(mid_rgb, hot_rgb, 0.95),
            fill=_lerp_color(back_rgb, mid_rgb, 0.6),
            width=2.0,
            tags="hud",
        )

    def _draw_turbine_coils(
        self,
        c: tk.Canvas,
        radius: float,
        rx: float,
        ry: float,
        rz: float,
        hot_rgb: tuple[int, int, int],
        mid_rgb: tuple[int, int, int],
        back_rgb: tuple[int, int, int],
    ) -> None:
        """Render the glowing Stark Arc Reactor coil wedges around the core."""
        coils = 10
        for i in range(coils):
            a0 = 2.0 * math.pi * i / coils - 0.14
            a1 = 2.0 * math.pi * i / coils + 0.14
            r_in = radius * 0.62
            r_out = radius * 0.83
            quad_3d = [
                _rot_xyz(r_in * math.cos(a0), r_in * math.sin(a0), 0.0, rx, ry, rz),
                _rot_xyz(r_out * math.cos(a0), r_out * math.sin(a0), 0.0, rx, ry, rz),
                _rot_xyz(r_out * math.cos(a1), r_out * math.sin(a1), 0.0, rx, ry, rz),
                _rot_xyz(r_in * math.cos(a1), r_in * math.sin(a1), 0.0, rx, ry, rz),
            ]
            z_avg = sum(p[2] for p in quad_3d) / 4.0
            depth = max(0.0, min(1.0, (radius - z_avg) / (2.0 * radius)))
            pts = [self._project(*p)[:2] for p in quad_3d]
            fill_col = _lerp_color(mid_rgb, hot_rgb, 0.45 + 0.45 * depth)
            edge_col = _lerp_color(back_rgb, hot_rgb, 0.9)
            c.create_polygon(
                *[v for pt in pts for v in pt],
                fill=fill_col,
                outline=edge_col,
                width=1.0,
                tags="hud",
            )

    def _animate(self) -> None:
        if self._stop.is_set():
            return

        c = self._canvas
        c.delete("hud")
        self._frame_count += 1

        # Refresh lightweight CPU/RAM telemetry every ~1.2s
        if self._frame_count % 30 == 1:
            try:
                self._cpu_pct = psutil.cpu_percent(interval=None)
                self._ram_pct = psutil.virtual_memory().percent
            except Exception:
                pass

        speed = {
            "THINKING": 0.085,
            "SPEAKING": 0.062,
            "LISTENING": 0.032,
            "CONFIRM": 0.022,
            "PAUSED": 0.008,
            "ERROR": 0.012,
        }.get(self._state, 0.024)
        self._t += speed

        is_alert = self._state in ("ERROR", "CONFIRM")
        glow_set = self._glow_alert if is_alert else self._glow_cyan
        pulse_step = 2 if self._state in ("SPEAKING", "THINKING") else 1
        self._pulse_idx = (self._pulse_idx + pulse_step) % (len(glow_set) * 2)
        c.itemconfigure(
            self._glow_img_id,
            image=glow_set[(self._pulse_idx // 2) % len(glow_set)],
        )

        # Stark Arc Reactor palette (electric cyan/ice-white; orange-red on alert)
        if is_alert:
            back_rgb = (68, 18, 8)
            mid_rgb = (232, 82, 24)
            hot_rgb = (255, 204, 146)
            accent_hex = _DANGER
            hi_hex = "#FFCE9E"
        elif self._state == "PAUSED":
            back_rgb = (8, 32, 46)
            mid_rgb = (22, 92, 128)
            hot_rgb = (104, 182, 212)
            accent_hex = _MUTED
            hi_hex = "#8CCBE0"
        else:
            back_rgb = (6, 46, 74)
            mid_rgb = (0, 198, 255)
            hot_rgb = (220, 252, 255)
            accent_hex = _CYAN
            hi_hex = _ICE

        # Gentle 3D gyroscopic tilt so the Arc Reactor reads unmistakably 3D
        tilt_x = 0.28 * math.sin(self._t * 0.65)
        tilt_y = 0.36 * math.cos(self._t * 0.48)
        spin_z = self._t * 0.42

        # ---- 1. Back 3D orbital tactical rings ----
        self._draw_3d_ring(
            c, _REACTOR_R * 1.24, 1.15 + 0.22 * math.sin(self._t * 0.35),
            self._t * 0.7, 0.2, 44, hot_rgb, back_rgb,
            width_front=3.0, gap_every=9, pass_mode="back",
        )
        self._draw_3d_ring(
            c, _REACTOR_R * 1.08, -0.92, -self._t * 0.9, spin_z,
            40, mid_rgb, back_rgb,
            width_front=2.4, gap_every=10, pass_mode="back",
        )

        # ---- 2. Turbine coil wedges + precision Stark radial dial ticks ----
        self._draw_turbine_coils(
            c, _REACTOR_R * 0.94, tilt_x, tilt_y, spin_z, hot_rgb, mid_rgb, back_rgb
        )

        ticks = 60
        for i in range(ticks):
            ang = 2.0 * math.pi * i / ticks - self._t * 0.18
            major = i % 5 == 0
            wave = (
                4.5 if self._state == "SPEAKING" else (2.5 if self._state == "LISTENING" else 0.5)
            ) * (0.5 + 0.5 * math.sin(self._t * 5.0 + i * 0.65))
            r0 = _REACTOR_R * (0.86 if major else 0.90)
            r1 = _REACTOR_R * (1.03 if major else 0.98) + wave
            p0 = _rot_xyz(r0 * math.cos(ang), r0 * math.sin(ang), 0.0, tilt_x, tilt_y, 0.0)
            p1 = _rot_xyz(r1 * math.cos(ang), r1 * math.sin(ang), 0.0, tilt_x, tilt_y, 0.0)
            sx0, sy0, _ = self._project(*p0)
            sx1, sy1, _ = self._project(*p1)
            c.create_line(
                sx0, sy0, sx1, sy1,
                fill=hi_hex if major else accent_hex,
                width=2.0 if major else 1.0,
                capstyle=tk.ROUND,
                tags="hud",
            )

        # ---- 3. 3D Triangular Stark Arc Reactor Prism Core ----
        self._draw_reactor_triangle(
            c, tilt_x, tilt_y, -spin_z * 0.25, _REACTOR_R * 0.54,
            hot_rgb, mid_rgb, back_rgb,
        )

        # ---- 4. Depth-sorted floating holographic energy particles ----
        projected = []
        for ux, uy, uz, phase in self._particles:
            r = _REACTOR_R * (1.08 + 0.06 * math.sin(self._t * 2.8 + phase))
            x, y, z = _rot_xyz(ux * r, uy * r, uz * r, tilt_x + 0.25, self._t * 0.75, 0.0)
            sx, sy, scale = self._project(x, y, z)
            depth = (r - z) / (2.0 * r)
            projected.append((z, sx, sy, depth, scale))
        projected.sort(key=lambda item: item[0], reverse=True)
        for _z, sx, sy, depth, scale in projected:
            col = _lerp_color(back_rgb, hot_rgb, depth)
            dr = max(0.9, (0.9 + 2.0 * depth) * scale)
            c.create_oval(
                sx - dr, sy - dr, sx + dr, sy + dr,
                fill=col, outline="", tags="hud",
            )

        # ---- 5. Front 3D orbital tactical rings ----
        self._draw_3d_ring(
            c, _REACTOR_R * 1.08, -0.92, -self._t * 0.9, spin_z,
            40, mid_rgb, back_rgb,
            width_front=2.4, gap_every=10, pass_mode="front",
        )
        self._draw_3d_ring(
            c, _REACTOR_R * 1.24, 1.15 + 0.22 * math.sin(self._t * 0.35),
            self._t * 0.7, 0.2, 44, hot_rgb, back_rgb,
            width_front=3.0, gap_every=9, pass_mode="front",
        )

        # ---- 6. Stark OS micro-readouts + horizontal audio dot equalizer ----
        now_str = datetime.datetime.now().strftime("%H:%M")
        for dx, dy, txt, anc in (
            (12, _CENTER - 10, f"CPU {self._cpu_pct:.0f}%", tk.W),
            (12, _CENTER + 8, f"RAM {self._ram_pct:.0f}%", tk.W),
            (_WIN_SIZE - 12, _CENTER - 10, now_str, tk.E),
            (_WIN_SIZE - 12, _CENTER + 8, "ONLINE", tk.E),
        ):
            c.create_text(
                dx + 1, dy + 1, text=txt, fill="#000000", anchor=anc,
                font=("Consolas", 7, "bold"), tags="hud",
            )
            c.create_text(
                dx, dy, text=txt, fill=accent_hex, anchor=anc,
                font=("Consolas", 7, "bold"), tags="hud",
            )

        # Sweeping circular progress arc while working on a longer task
        if self._working:
            self._progress = min(92.0, self._progress + 1.4)
            extent = -max(12.0, 3.6 * self._progress)
            pr = _REACTOR_R * 1.15
            c.create_arc(
                _CENTER - pr, _CENTER - pr, _CENTER + pr, _CENTER + pr,
                start=90, extent=extent, style=tk.ARC,
                outline=hi_hex, width=3.0, tags="hud",
            )
            c.create_text(
                _CENTER + 1, _CENTER - _REACTOR_R * 0.86 + 1,
                text=f"{int(self._progress)}%", fill="#000000",
                font=("Consolas", 8, "bold"), tags="hud",
            )
            c.create_text(
                _CENTER, _CENTER - _REACTOR_R * 0.86,
                text=f"{int(self._progress)}%", fill=hi_hex,
                font=("Consolas", 8, "bold"), tags="hud",
            )

        # Horizontal cyan dot-equalizer waveform (inspired by reference video)
        if self._state in ("LISTENING", "SPEAKING", "THINKING"):
            dots = 21
            span = 168.0
            base_y = _WIN_SIZE - 60
            for idx in range(dots):
                dx = _CENTER - span / 2.0 + span * idx / (dots - 1)
                center_weight = 1.0 - abs(idx - (dots - 1) / 2.0) / ((dots - 1) / 2.0)
                amp = (
                    (7.0 if self._state == "SPEAKING" else 4.0)
                    * (0.35 + 0.65 * center_weight)
                    * (0.3 + 0.7 * abs(math.sin(self._t * 4.5 + idx * 0.55)))
                )
                c.create_line(
                    dx, base_y - amp, dx, base_y + amp,
                    fill=hi_hex if center_weight > 0.55 else accent_hex,
                    width=2.6, capstyle=tk.ROUND, tags="hud",
                )

        # Temporary green completion badge (e.g. "✓ SCRIPT SAVED")
        if self._badge and self._frame_count < self._badge_until:
            c.create_text(
                _CENTER + 1, 41, text=self._badge,
                fill="#000000", font=("Consolas", 8, "bold"), tags="hud",
            )
            c.create_text(
                _CENTER, 40, text=self._badge,
                fill=_GREEN, font=("Consolas", 8, "bold"), tags="hud",
            )
        elif self._badge:
            self._badge = ""

        # ---- 7. Crisp floating status & caption ----
        status_text = f"• JARVIS // {self._state}"
        c.create_text(
            _CENTER + 1, _WIN_SIZE - 43, text=status_text,
            fill="#000000", font=("Consolas", 8, "bold"), tags="hud",
        )
        c.create_text(
            _CENTER, _WIN_SIZE - 44, text=status_text,
            fill=hi_hex if not is_alert else _DANGER,
            font=("Consolas", 8, "bold"), tags="hud",
        )
        c.create_text(
            _CENTER + 1, _WIN_SIZE - 26, text=self._caption,
            fill="#000000", width=220, justify=tk.CENTER,
            font=("Segoe UI", 7), tags="hud",
        )
        c.create_text(
            _CENTER, _WIN_SIZE - 27, text=self._caption,
            fill=_TEXT, width=220, justify=tk.CENTER,
            font=("Segoe UI", 7), tags="hud",
        )

        c.tag_raise(self._controls_win)
        c.tag_raise(self._input_win)
        if self._confirm_win is not None:
            c.tag_raise(self._confirm_win)

        self.root.after(40, self._animate)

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
            elif kind == "working":
                self._working = bool(payload)
                if self._working:
                    self._progress = 8.0
                else:
                    self._progress = 100.0
            elif kind == "badge":
                self._badge = str(payload)
                self._badge_until = self._frame_count + 110
            elif kind == "confirm":
                self._state = "CONFIRM"
                self._caption = str(payload)
                self._hide_confirm()
                self._confirm_win = self._canvas.create_window(
                    _CENTER, _WIN_SIZE - 64, window=self._confirm_frame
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

            reply: Optional[str] = None
            try:
                reply = try_fast_command(user_text, self._desktop)
            except Exception as exc:
                logger.debug("Fast command failed, falling back to LLM: %s", exc)

            if reply is None:
                # Instant spoken acknowledgment before longer cloud tasks (like the demo video).
                lower_cmd = user_text.lower()
                is_long = any(
                    k in lower_cmd
                    for k in ("write", "script", "essay", "plan", "create", "draft", "code", "reel", "notes", "summarize", "explain")
                )
                ack = "On it. This one takes a little longer." if is_long else "On it."
                self._post("working", True)
                self._post("state", ("THINKING", ack))
                self._speak_text(ack, voice_session)
                try:
                    if agent is not None:
                        ctx = AgentContext()
                        recent = [m for m in history[:-1] if m.role != Role.SYSTEM][-6:]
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
                finally:
                    self._post("working", False)
                if "saved" in reply.lower() and "opened" in reply.lower():
                    self._post("badge", "● SAVED & OPENED")
                else:
                    self._post("badge", "● DONE")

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

        threading.Thread(
            target=self._run_text_worker,
            args=(engine, agent, model, history, voice_session, bus),
            daemon=True,
        ).start()

        self._post("state", ("SPEAKING", "Ready."))
        self._speak_text("Ready.", voice_session)

        while not self._stop.is_set():
            if (
                self._paused.is_set()
                or self._typing_active.is_set()
                or not self._text_queue.empty()
            ):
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

            is_human, f0_hz = is_human_voice(audio_bytes)
            if not is_human:
                logger.debug("Ignored non-human audio (f0=%.1f Hz)", f0_hz)
                continue

            self._post("state", ("THINKING", "Transcribing..."))
            try:
                tr = stt.transcribe(
                    audio_bytes,
                    format="wav",
                    language=language or "en",
                    hotwords=(
                        "Jarvis, OpenJarvis, YouTube, Chrome, Edge, Notepad, "
                        "Calculator, Explorer, Terminal, VS Code, Settings, WhatsApp"
                    ),
                )
                user_text = tr.text.strip()
            except Exception as exc:
                logger.exception("HUD transcription failed")
                self._post("state", ("ERROR", f"STT error: {exc}"[:100]))
                self._stop.wait(1.0)
                continue

            if not user_text or sum(ch.isalpha() for ch in user_text) < 2:
                continue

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
                    self._speak_text(
                        "Voice doesn't match. Access denied.", voice_session
                    )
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
