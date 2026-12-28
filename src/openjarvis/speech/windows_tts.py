"""Windows built-in offline TTS fallback backend (System.Speech).

Provides zero-dependency local speech synthesis on Windows when cloud TTS
credentials (such as ``ELEVENLABS_API_KEY``) are unavailable or fail.
Text and output paths are passed through temporary files / environment
variables rather than interpolated into PowerShell code.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import List

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

_PS_SYNTH_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "try { "
    "  $synth.SetOutputToWaveFile($env:OJ_TTS_OUTPUT); "
    "  if ($env:OJ_TTS_VOICE) { "
    "    try { $synth.SelectVoice($env:OJ_TTS_VOICE) } catch { "
    "      try { $synth.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {} "
    "    } "
    "  } else { "
    "    try { $synth.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {} "
    "  } "
    "  if ($env:OJ_TTS_RATE) { "
    "    try { $synth.Rate = [int]$env:OJ_TTS_RATE } catch {} "
    "  } "
    "  $text = [System.IO.File]::ReadAllText($env:OJ_TTS_INPUT, [System.Text.Encoding]::UTF8); "
    "  $synth.Speak($text); "
    "} finally { "
    "  $synth.Dispose(); "
    "}"
)

_PS_VOICES_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "try { "
    "  $synth.GetInstalledVoices() | "
    "    Where-Object { $_.Enabled } | "
    "    ForEach-Object { $_.VoiceInfo.Name } "
    "} finally { "
    "  $synth.Dispose(); "
    "}"
)


def _speed_to_sapi_rate(speed: float) -> int:
    """Map multiplier speed (e.g. 1.0) onto SAPI rate range [-10, 10]."""
    delta = round((speed - 1.0) * 10)
    return max(-10, min(10, int(delta)))


@TTSRegistry.register("windows_tts")
class WindowsTTSBackend(TTSBackend):
    """Offline Windows System.Speech TTS fallback backend."""

    backend_id = "windows_tts"

    def _powershell(self) -> str | None:
        if os.name != "nt":
            return None
        return shutil.which("powershell") or shutil.which("pwsh")

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "",
        speed: float = 1.0,
        output_format: str = "wav",
    ) -> TTSResult:
        ps = self._powershell()
        if not ps:
            raise RuntimeError("Windows TTS is only available on Windows.")

        with tempfile.TemporaryDirectory(prefix="jarvis-wintts-") as tmp:
            in_path = Path(tmp) / "input.txt"
            out_path = Path(tmp) / "output.wav"
            in_path.write_text(text, encoding="utf-8")

            env = os.environ.copy()
            env["OJ_TTS_INPUT"] = str(in_path)
            env["OJ_TTS_OUTPUT"] = str(out_path)
            env["OJ_TTS_VOICE"] = voice_id
            env["OJ_TTS_RATE"] = str(_speed_to_sapi_rate(speed))

            completed = subprocess.run(  # noqa: S603
                [ps, "-NoProfile", "-NonInteractive", "-Command", _PS_SYNTH_SCRIPT],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if completed.returncode != 0 or not out_path.is_file():
                err = (completed.stderr or completed.stdout or "").strip()
                raise RuntimeError(f"Windows TTS synthesis failed: {err}")

            audio = out_path.read_bytes()
            sample_rate = 22050
            try:
                with wave.open(str(out_path), "rb") as wf:
                    sample_rate = wf.getframerate()
            except Exception:
                pass

        return TTSResult(
            audio=audio,
            format="wav",
            voice_id=voice_id or "windows-default",
            sample_rate=sample_rate,
            metadata={"backend": "windows_tts"},
        )

    def available_voices(self) -> List[str]:
        ps = self._powershell()
        if not ps:
            return []
        try:
            completed = subprocess.run(  # noqa: S603
                [ps, "-NoProfile", "-NonInteractive", "-Command", _PS_VOICES_SCRIPT],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if completed.returncode != 0:
                return []
            return [line.strip() for line in completed.stdout.splitlines() if line.strip()]
        except Exception:
            logger.debug("Failed to list Windows TTS voices", exc_info=True)
            return []

    def health(self) -> bool:
        return self._powershell() is not None


__all__ = ["WindowsTTSBackend"]
