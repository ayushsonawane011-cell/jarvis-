"""Microphone recording with silence detection and audio playback helpers."""

from __future__ import annotations

import io
import wave
from pathlib import Path

_SAMPLE_RATE = 16000
_CHANNELS = 1
_CHUNK = 1024
_SILENCE_THRESHOLD = 140  # Baseline floor (calibrated up if room is noisy)
_SILENCE_SECONDS = 0.75  # crisp end-of-speech pause (saves ~0.85s every turn)
_STARTUP_SILENCE_SECONDS = 4.5  # retry listening sooner if nothing heard
_MAX_RECORD_SECONDS = 25  # safety ceiling
_PRE_ROLL_CHUNKS = 6  # keep ~0.38s before speech starts so first syllable isn't clipped
_CALIBRATION_CHUNKS = 4  # ~0.25s ambient room-noise sampling


def _rms(data: bytes) -> float:
    """Compute RMS amplitude of 16-bit PCM bytes."""
    import struct

    n = len(data) // 2
    if n == 0:
        return 0.0
    shorts = struct.unpack(f"{n}h", data[: n * 2])
    return (sum(s * s for s in shorts) / n) ** 0.5


def record_until_silence(
    *,
    sample_rate: int = _SAMPLE_RATE,
    silence_threshold: int = _SILENCE_THRESHOLD,
    silence_seconds: float = _SILENCE_SECONDS,
    startup_silence_seconds: float = _STARTUP_SILENCE_SECONDS,
    max_seconds: float = _MAX_RECORD_SECONDS,
) -> bytes:
    """Record from the default microphone until silence is detected.

    Returns raw WAV bytes (16-bit mono).
    Raises RuntimeError if sounddevice is not installed.
    """
    try:
        import sounddevice as sd
    except ImportError:
        raise RuntimeError(
            "sounddevice is required for voice input. "
            "Install with: pip install sounddevice"
        )

    chunks_per_second = sample_rate / _CHUNK
    silence_chunks = int(silence_seconds * chunks_per_second)
    startup_silence_chunks = max(1, int(startup_silence_seconds * chunks_per_second))
    max_chunks = int(max_seconds * chunks_per_second)

    pre_roll: list[bytes] = []
    calibration_rms: list[float] = []
    frames: list[bytes] = []
    silence_count = 0
    has_speech = False
    active_threshold = float(silence_threshold)

    with sd.RawInputStream(
        samplerate=sample_rate,
        channels=_CHANNELS,
        dtype="int16",
        blocksize=_CHUNK,
    ) as stream:
        for idx in range(max_chunks):
            raw, _ = stream.read(_CHUNK)
            data = bytes(raw)
            amplitude = _rms(data)

            if not has_speech:
                pre_roll.append(data)
                if len(pre_roll) > _PRE_ROLL_CHUNKS:
                    pre_roll.pop(0)
                if idx < _CALIBRATION_CHUNKS:
                    calibration_rms.append(amplitude)
                    if idx == _CALIBRATION_CHUNKS - 1:
                        noise_floor = sorted(calibration_rms)[len(calibration_rms) // 2]
                        # Adapt to noisy rooms while keeping quiet mics sensitive.
                        active_threshold = max(
                            float(silence_threshold),
                            min(650.0, noise_floor * 3.5),
                        )
                    continue

            if amplitude > active_threshold:
                if not has_speech:
                    frames.extend(pre_roll)
                    pre_roll.clear()
                else:
                    frames.append(data)
                has_speech = True
                silence_count = 0
            elif not has_speech and idx >= startup_silence_chunks:
                break
            elif has_speech:
                frames.append(data)
                silence_count += 1
                if silence_count >= silence_chunks:
                    break

    if not has_speech or not frames:
        return _frames_to_wav([], sample_rate)

    return _frames_to_wav(_normalize_gain(frames), sample_rate)


def _normalize_gain(frames: list[bytes], target_peak: int = 24000) -> list[bytes]:
    """Gently boost quiet microphone captures so Whisper transcribes accurately."""
    import struct

    pcm = b"".join(frames)
    n = len(pcm) // 2
    if n == 0:
        return frames
    samples = struct.unpack(f"{n}h", pcm[: n * 2])
    peak = max((abs(s) for s in samples), default=0)
    if peak < 100 or peak >= target_peak:
        return frames
    gain = min(8.0, target_peak / peak)
    boosted = [max(-32768, min(32767, int(s * gain))) for s in samples]
    return [struct.pack(f"{n}h", *boosted)]


def _frames_to_wav(frames: list[bytes], sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(_CHANNELS)
        wf.setsampwidth(2)  # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(b"".join(frames))
    return buf.getvalue()


def play_audio_file(path: str | Path) -> None:
    """Decode and play an audio file using its own sample rate.

    Decode errors propagate. Encoded or corrupt file bytes must never be
    interpreted as raw PCM, unlike the raw-audio fallback in ``play_wav``.
    """
    try:
        import sounddevice as sd
        import soundfile as sf
    except ImportError:
        raise RuntimeError(
            "sounddevice and soundfile are required for audio playback. "
            "Install with: pip install 'openjarvis[speech]'"
        ) from None

    data, sample_rate = sf.read(str(path), dtype="float32")
    try:
        sd.play(data, sample_rate)
        sd.wait()
    finally:
        sd.stop()


def play_wav(audio: bytes, sample_rate: int = 24000) -> None:
    """Play raw WAV bytes through the default output device.

    If the bytes are a valid WAV file, sample rate is read from the header;
    otherwise ``sample_rate`` is used as a fallback.
    """
    try:
        import numpy as np
        import sounddevice as sd
        import soundfile as sf
    except ImportError:
        raise RuntimeError(
            "sounddevice, numpy, and soundfile are required for voice output. "
            "Install with: pip install sounddevice numpy soundfile"
        )

    buf = io.BytesIO(audio)
    try:
        data, sr = sf.read(buf, dtype="float32")
    except Exception:
        # Fall back: treat as raw PCM
        import struct

        n = len(audio) // 2
        data = (
            np.array(struct.unpack(f"{n}h", audio[: n * 2]), dtype="float32") / 32768.0
        )
        sr = sample_rate

    sd.play(data, sr)
    sd.wait()


__all__ = ["play_audio_file", "play_wav", "record_until_silence"]
