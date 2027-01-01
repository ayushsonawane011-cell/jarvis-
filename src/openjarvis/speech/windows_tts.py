"""Windows built-in offline TTS fallback backend (System.Speech).

Keeps a single warm background PowerShell ``SpeechSynthesizer`` process alive
so repeated spoken replies skip the ~0.5–1.0s PowerShell startup overhead.
Defaults to a female voice (``Microsoft Zira Desktop``) when installed.
"""

from __future__ import annotations

import atexit
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import List, Optional

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

_PS_WORKER_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
    "while (($line = [Console]::In.ReadLine()) -ne $null) { "
    "  if ($line -eq '__EXIT__') { break } "
    "  try { "
    "    $parts = $line -split \"`t\", 4; "
    "    if ($parts.Length -lt 4) { [Console]::Out.WriteLine('ERR|bad args'); [Console]::Out.Flush(); continue } "
    "    $inPath = $parts[0]; $outPath = $parts[1]; $voice = $parts[2]; $rate = [int]$parts[3]; "
    "    $synth.SetOutputToWaveFile($outPath); "
    "    if ($voice) { "
    "      try { $synth.SelectVoice($voice) } catch { "
    "        try { $synth.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {} "
    "      } "
    "    } else { "
    "      try { $synth.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {} "
    "    } "
    "    try { $synth.Rate = $rate } catch {} "
    "    $text = [System.IO.File]::ReadAllText($inPath, [System.Text.Encoding]::UTF8); "
    "    $synth.Speak($text); "
    "    $synth.SetOutputToNull(); "
    "    [Console]::Out.WriteLine('OK'); "
    "    [Console]::Out.Flush(); "
    "  } catch { "
    "    try { $synth.SetOutputToNull() } catch {} "
    "    [Console]::Out.WriteLine('ERR|' + $_.Exception.Message); "
    "    [Console]::Out.Flush(); "
    "  } "
    "} "
    "$synth.Dispose();"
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


class _WarmTTSWorker:
    """Single reusable PowerShell SpeechSynthesizer process."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.Lock()
        atexit.register(self.close)

    def _ensure(self, ps_path: str) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            creation_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            )
            self._proc = subprocess.Popen(  # noqa: S603
                [
                    ps_path,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _PS_WORKER_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
                creationflags=creation_flags,
            )
        return self._proc

    def synthesize(
        self, ps_path: str, in_path: Path, out_path: Path, voice: str, rate: int
    ) -> None:
        safe_voice = voice.replace("\t", " ").replace("\n", " ").replace("\r", " ")
        cmd = f"{in_path}\t{out_path}\t{safe_voice}\t{rate}\n"
        with self._lock:
            proc = self._ensure(ps_path)
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(cmd)
                proc.stdin.flush()
                reply = proc.stdout.readline().strip()
            except Exception as exc:
                self.close()
                raise RuntimeError(f"Windows TTS worker failed: {exc}") from exc
            if reply != "OK" or not out_path.is_file():
                raise RuntimeError(f"Windows TTS synthesis failed: {reply or 'no reply'}")

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                if self._proc.stdin is not None:
                    self._proc.stdin.write("__EXIT__\n")
                    self._proc.stdin.flush()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None


_WORKER = _WarmTTSWorker()


@TTSRegistry.register("windows_tts")
class WindowsTTSBackend(TTSBackend):
    """Offline Windows System.Speech TTS fallback backend (warm worker)."""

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

            _WORKER.synthesize(
                ps, in_path, out_path, voice_id, _speed_to_sapi_rate(speed)
            )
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
            voice_id=voice_id or "Microsoft Zira Desktop",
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
