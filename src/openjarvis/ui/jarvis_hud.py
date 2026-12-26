"""Floating circular golden-amber J.A.R.V.I.S. voice HUD overlay.

Launches without a terminal window via ``pythonw.exe`` with a transparent
chroma-keyed circular silhouette (no square window frame or corners) and
connects directly to OpenJarvis's existing engine, orchestrator agent, memory,
speech-to-text, text-to-speech, and gated tool stack.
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
from pathlib import Path
from typing import Any, List, Optional

from PIL import Image, ImageDraw, ImageEnhance, ImageTk

from openjarvis.cli._tool_names import resolve_tool_names
from openjarvis.cli._voice_chat import VoiceSession, _split_for_speech
from openjarvis.cli.log_config import SanitizingFormatter
from openjarvis.core.config import load_config
from openjarvis.core.events import EventBus
from openjarvis.core.paths import get_config_dir
from openjarvis.core.types import Message, Role
from openjarvis.memory import publish_completed_exchange

logger = logging.getLogger("openjarvis.hud")

# Chroma key color made fully transparent on Windows so only the circle shows.
_CHROMA = "#010203"
_BG = "#040302"
_SURFACE = "#140D06"
_AMBER = "#FFB02E"
_GOLD = "#FFD670"
_ORANGE = "#C96A12"
_DIM = "#5E3A14"
_TEXT = "#FFE6B3"
_MUTED = "#C79A52"
_DANGER = "#FF5A36"
_GREEN = "#8CE99A"

# Compact true circular dimensions floating cleanly above the taskbar.
_WIN_SIZE = 260
_CENTER = _WIN_SIZE // 2
_ORB_SIZE = 216
_OUTER_RING_R = _WIN_SIZE // 2 - 4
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


def _find_orb_asset() -> Optional[Path]:
    """Locate assets/jarvis_orb.jpg relative to the OpenJarvis source tree."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "assets" / "jarvis_orb.jpg"
        if candidate.is_file():
            return candidate
    return None


def _clean_for_speech(text: str) -> str:
    """Strip markdown symbols so spoken replies sound natural."""
    cleaned = re.sub(r"```[\s\S]*?```", " code omitted. ", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"[#*_>~]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _build_orb_frames(asset_path: Optional[Path], size: int) -> List[ImageTk.PhotoImage]:
    """Pre-render pulsing circular orb frames with transparent outer corners."""
    chroma_rgba = (1, 2, 3, 255)
    disc_bg = Image.new("RGBA", (size, size), (4, 3, 2, 255))

    if asset_path is not None and asset_path.is_file():
        src = Image.open(asset_path).convert("RGBA")
        w, h = src.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        src = src.crop((left, top, left + side, top + side)).resize(
            (size, size), Image.Resampling.LANCZOS
        )
    else:
        src = Image.new("RGBA", (size, size), (4, 3, 2, 255))
        draw = ImageDraw.Draw(src)
        cx = cy = size // 2
        for r in range(size // 2 - 12, 8, -5):
            intensity = max(0, min(255, int(255 * (1 - r / (size / 2)))))
            draw.ellipse(
                (cx - r, cy - r, cx + r, cy + r),
                outline=(255, int(170 * intensity / 255), 40, 255),
                width=3,
            )

    # Smooth circular alpha mask so corners are pure chroma key (invisible).
    circle_mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(circle_mask).ellipse((4, 4, size - 4, size - 4), fill=255)

    # Subtle dark bottom band inside the circle for readable caption contrast.
    gradient = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(gradient)
    start_y = int(size * 0.62)
    for y in range(start_y, size):
        alpha = int(175 * ((y - start_y) / max(1, size - start_y)))
        gdraw.line((0, y, size, y), fill=(4, 3, 2, alpha))

    disc = Image.alpha_composite(disc_bg, src)
    disc = Image.alpha_composite(disc, gradient)

    frames: List[ImageTk.PhotoImage] = []
    for i in range(16):
        factor = 0.90 + 0.28 * (0.5 + 0.5 * math.sin(2 * math.pi * i / 16))
        lit = ImageEnhance.Brightness(disc.convert("RGB")).enhance(factor)
        out = Image.new("RGB", (size, size), chroma_rgba[:3])
        out.paste(lit, (0, 0), circle_mask)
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
    """Large always-on-top circular voice assistant overlay."""

    def __init__(self, instance_sock: Optional[socket.socket]) -> None:
        self._instance_sock = instance_sock
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._confirm_lock = threading.Lock()
        self._confirm_event = threading.Event()
        self._confirm_answer = False

        self._state = "INITIALIZING"
        self._caption = "Starting OpenJarvis..."
        self._angle = 0.0
        self._pulse_idx = 0
        self._drag_x = 0
        self._drag_y = 0

        self.root = tk.Tk()
        self.root.title("OpenJarvis")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=_CHROMA)
        try:
            self.root.attributes("-transparentcolor", _CHROMA)
        except tk.TclError:
            # Non-Windows fallback: solid dark background.
            self.root.configure(bg=_BG)

        # Position neatly at bottom-right above the taskbar.
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(16, sw - _WIN_SIZE - 24)
        y = max(16, sh - _WIN_SIZE - 64)
        self.root.geometry(f"{_WIN_SIZE}x{_WIN_SIZE}+{x}+{y}")

        self._build_ui()
        self._bind_events()

        self._orb_frames = _build_orb_frames(_find_orb_asset(), _ORB_SIZE)
        self._orb_img_id = self._canvas.create_image(
            _CENTER, _CENTER, image=self._orb_frames[0]
        )

        self._worker = threading.Thread(target=self._run_assistant_loop, daemon=True)
        self._worker.start()

        self._animate()
        self._poll_events()

    def _build_ui(self) -> None:
        self._canvas = tk.Canvas(
            self.root,
            width=_WIN_SIZE,
            height=_WIN_SIZE,
            bg=_CHROMA,
            highlightthickness=0,
            bd=0,
        )
        self._canvas.pack(fill=tk.BOTH, expand=True)

        # Circular dark backdrop ring drawn behind the orb image so the
        # outer holographic arcs sit cleanly on the transparent desktop.
        self._canvas.create_oval(
            _CENTER - _ORB_SIZE // 2 - 12,
            _CENTER - _ORB_SIZE // 2 - 12,
            _CENTER + _ORB_SIZE // 2 + 12,
            _CENTER + _ORB_SIZE // 2 + 12,
            fill=_BG,
            outline="",
        )

        # Floating top controls tucked neatly along the top arc of the circle.
        self._controls = tk.Frame(self.root, bg=_BG)
        self._controls_win = self._canvas.create_window(
            _CENTER, 24, window=self._controls
        )

        self._mute_btn = tk.Button(
            self._controls,
            text="●",
            command=self._toggle_pause,
            bg=_BG,
            fg=_AMBER,
            activebackground=_BG,
            activeforeground=_GOLD,
            relief=tk.FLAT,
            bd=0,
            font=("Segoe UI", 11),
            cursor="hand2",
        )
        self._mute_btn.pack(side=tk.LEFT, padx=4)

        close_btn = tk.Button(
            self._controls,
            text="×",
            command=self.close,
            bg=_BG,
            fg=_MUTED,
            activebackground=_BG,
            activeforeground=_DANGER,
            relief=tk.FLAT,
            bd=0,
            font=("Segoe UI", 13, "bold"),
            cursor="hand2",
        )
        close_btn.pack(side=tk.LEFT, padx=4)

        # Inline confirmation buttons tucked inside the lower orb arc.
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
            font=("Consolas", 9, "bold"),
            padx=16,
            pady=4,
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
            font=("Consolas", 9, "bold"),
            padx=16,
            pady=4,
            cursor="hand2",
        )
        btn_allow.pack(side=tk.LEFT, padx=8, pady=5)
        btn_deny.pack(side=tk.LEFT, padx=8, pady=5)
        self._confirm_win: Optional[int] = None

    def _bind_events(self) -> None:
        self._canvas.bind("<ButtonPress-1>", self._start_drag)
        self._canvas.bind("<B1-Motion>", self._do_drag)
        self.root.bind("<Escape>", lambda _e: self.close())
        self.root.protocol("WM_DELETE_WINDOW", self.close)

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
        """Thread-safe confirmation prompt rendered inside the circular HUD."""
        with self._confirm_lock:
            self._confirm_event.clear()
            short = prompt if len(prompt) <= 88 else prompt[:85] + "..."
            self._post("confirm", short)
            while not self._confirm_event.wait(timeout=0.1):
                if self._stop.is_set():
                    return False
            return self._confirm_answer

    def _animate(self) -> None:
        if self._stop.is_set():
            return

        c = self._canvas
        c.delete("hud")

        speed = {
            "THINKING": 6.5,
            "SPEAKING": 4.2,
            "LISTENING": 2.4,
            "CONFIRM": 1.2,
            "PAUSED": 0.4,
            "ERROR": 0.5,
        }.get(self._state, 1.8)
        self._angle = (self._angle + speed) % 360

        frame_step = 2 if self._state in ("SPEAKING", "THINKING") else 1
        self._pulse_idx = (self._pulse_idx + frame_step) % (len(self._orb_frames) * 2)
        frame = self._orb_frames[(self._pulse_idx // 2) % len(self._orb_frames)]
        c.itemconfigure(self._orb_img_id, image=frame)

        ring_color = {
            "LISTENING": _GOLD,
            "THINKING": _AMBER,
            "SPEAKING": "#FFE8A3",
            "CONFIRM": _DANGER,
            "PAUSED": _DIM,
            "ERROR": _DANGER,
        }.get(self._state, _AMBER)

        cx = cy = _CENTER

        # Outer thin glowing circular bezel
        r_bezel = _OUTER_RING_R
        c.create_oval(
            cx - r_bezel,
            cy - r_bezel,
            cx + r_bezel,
            cy + r_bezel,
            outline=_DIM,
            width=1,
            tags="hud",
        )

        # Rotating holographic segmented outer arcs
        r_outer = _ORB_SIZE // 2 + 10
        for start_offset, extent, width, color in (
            (0, 62, 2, ring_color),
            (84, 34, 1, _ORANGE),
            (132, 48, 2, ring_color),
            (200, 66, 2, ring_color),
            (286, 36, 1, _ORANGE),
        ):
            c.create_arc(
                cx - r_outer,
                cy - r_outer,
                cx + r_outer,
                cy + r_outer,
                start=self._angle + start_offset,
                extent=extent,
                style=tk.ARC,
                outline=color,
                width=width,
                tags="hud",
            )

        # Counter-rotating inner tactical arcs
        r_inner = _ORB_SIZE // 2 + 6
        for start_offset, extent in ((15, 42), (105, 42), (195, 42), (285, 42)):
            c.create_arc(
                cx - r_inner,
                cy - r_inner,
                cx + r_inner,
                cy + r_inner,
                start=-self._angle * 1.4 + start_offset,
                extent=extent,
                style=tk.ARC,
                outline=_GOLD if self._state in ("LISTENING", "SPEAKING") else _DIM,
                width=2,
                tags="hud",
            )

        # Radial compass ticks around the outer circle
        r_tick_in = _OUTER_RING_R - 5
        r_tick_out = _OUTER_RING_R
        for deg in range(0, 360, 15):
            rad = math.radians(deg + self._angle * 0.25)
            col = _AMBER if deg % 45 == 0 else _DIM
            c.create_line(
                cx + r_tick_in * math.cos(rad),
                cy + r_tick_in * math.sin(rad),
                cx + r_tick_out * math.cos(rad),
                cy + r_tick_out * math.sin(rad),
                fill=col,
                width=2 if deg % 45 == 0 else 1,
                tags="hud",
            )

        # Crisp status & live caption floating cleanly inside the lower circle
        status_color = _DANGER if self._state in ("ERROR", "CONFIRM") else _GOLD
        c.create_text(
            cx,
            _WIN_SIZE - 68,
            text=f"J.A.R.V.I.S. • {self._state}",
            fill=status_color,
            font=("Consolas", 8, "bold"),
            tags="hud",
        )
        c.create_text(
            cx,
            _WIN_SIZE - 46,
            text=self._caption,
            fill=_TEXT,
            width=164,
            justify=tk.CENTER,
            font=("Segoe UI", 7),
            tags="hud",
        )

        # Keep top controls visible above animated rings
        c.tag_raise(self._controls_win)
        if self._confirm_win is not None:
            c.tag_raise(self._confirm_win)

        self.root.after(45, self._animate)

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
                    _CENTER, _WIN_SIZE - 28, window=self._confirm_frame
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
        chunks = _split_for_speech(spoken)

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

    def _run_assistant_loop(self) -> None:
        from openjarvis.agents._stubs import AgentContext
        from openjarvis.speech.voice_io import record_until_silence

        try:
            if os.environ.get("ELEVENLABS_API_KEY") == "<your-elevenlabs-api-key>":
                os.environ.pop("ELEVENLABS_API_KEY", None)

            config = load_config()
            bus = EventBus(record_history=False)
            voice_session = VoiceSession(config)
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

        self._post("state", ("SPEAKING", "Jarvis online. Listening..."))
        self._speak_text("Jarvis online. How can I help you?", voice_session)

        while not self._stop.is_set():
            if self._paused.is_set():
                self._stop.wait(0.2)
                continue

            self._post("state", ("LISTENING", "Listening..."))
            try:
                audio_bytes = record_until_silence()
            except Exception as exc:
                logger.exception("HUD mic recording failed")
                self._post("state", ("ERROR", f"Mic error: {exc}"[:100]))
                self._stop.wait(1.5)
                continue

            if self._stop.is_set() or self._paused.is_set():
                continue

            if len(audio_bytes) <= 44:
                continue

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

            if not user_text:
                continue

            if user_text.lower().rstrip(".!?") in _EXIT_PHRASES:
                self._post("state", ("SPEAKING", "Goodbye."))
                self._speak_text("Goodbye.", voice_session)
                self._post("close", None)
                return

            self._post("state", ("THINKING", user_text))
            history.append(Message(role=Role.USER, content=user_text))

            try:
                if agent is not None:
                    ctx = AgentContext()
                    for msg in history[:-1]:
                        if msg.role != Role.SYSTEM:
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
