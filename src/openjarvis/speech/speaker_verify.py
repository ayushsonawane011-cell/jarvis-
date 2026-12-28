"""Local offline neural speaker verification (WeSpeaker ECAPA-TDNN512 ONNX).

Uses ``onnxruntime`` (CPU) with the pretrained ``voxceleb_ECAPA512_LM.onnx``
model stored at ``~/.openjarvis/models/voxceleb_ECAPA512_LM.onnx`` to extract
192-dimensional speaker embeddings. Everything runs 100% locally — your voice
and voiceprint (``~/.openjarvis/voiceprint.npz``) never leave your PC.
"""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
import soundfile as sf

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_DEFAULT_NEURAL_THRESHOLD = 0.48
_SAMPLE_RATE = 16000
_N_FFT = 512
_HOP = 160  # 10 ms
_WIN = 400  # 25 ms
_N_MELS = 80
_MODEL_FILENAME = "voxceleb_ECAPA512_LM.onnx"


def get_voiceprint_path() -> Path:
    """Return path to the owner's locally stored voiceprint file."""
    override = os.environ.get("OPENJARVIS_VOICEPRINT_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return get_config_dir() / "voiceprint.npz"


def get_speaker_model_path() -> Path:
    """Return path to the local WeSpeaker ECAPA-TDNN512 ONNX model."""
    override = os.environ.get("OPENJARVIS_SPEAKER_MODEL", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return get_config_dir() / "models" / _MODEL_FILENAME


def _hz_to_mel_kaldi(hz: np.ndarray | float) -> np.ndarray | float:
    return 1127.0 * np.log1p(np.asarray(hz) / 700.0)


def _mel_to_hz_kaldi(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (np.exp(mel / 1127.0) - 1.0)


def _kaldi_fbank_matrix(sr: int, n_fft: int, n_mels: int) -> np.ndarray:
    """Kaldi-compatible triangular Mel filterbank (20 Hz – Nyquist)."""
    low_mel = float(_hz_to_mel_kaldi(20.0))
    high_mel = float(_hz_to_mel_kaldi(sr / 2.0))
    mel_pts = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_pts = _mel_to_hz_kaldi(mel_pts)
    fft_freqs = np.linspace(0.0, sr / 2.0, n_fft // 2 + 1, dtype=np.float32)

    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for m in range(n_mels):
        left, center, right = hz_pts[m], hz_pts[m + 1], hz_pts[m + 2]
        up = (fft_freqs - left) / max(center - left, 1e-6)
        down = (right - fft_freqs) / max(right - center, 1e-6)
        fb[m] = np.maximum(0.0, np.minimum(up, down))
    return fb


_POVEY_WIN = np.power(
    0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(_WIN) / (_WIN - 1)), 0.85
).astype(np.float32)
_KALDI_FB = _kaldi_fbank_matrix(_SAMPLE_RATE, _N_FFT, _N_MELS)

_ORT_SESSION = None
_ORT_INPUT_NAME = "feats"


def _get_ort_session():
    """Lazy-load the ONNXRuntime session once per process."""
    global _ORT_SESSION, _ORT_INPUT_NAME
    if _ORT_SESSION is not None:
        return _ORT_SESSION
    model_path = get_speaker_model_path()
    if not model_path.is_file():
        return None
    import onnxruntime as ort

    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    _ORT_INPUT_NAME = sess.get_inputs()[0].name
    _ORT_SESSION = sess
    logger.info("Loaded neural speaker model from %s", model_path)
    return _ORT_SESSION


def _decode_wav_mono(audio_bytes: bytes) -> Tuple[np.ndarray, int]:
    """Decode WAV bytes to mono float32 waveform resampled to 16 kHz."""
    data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != _SAMPLE_RATE and len(data) > 0:
        target_len = max(1, int(round(len(data) * _SAMPLE_RATE / sr)))
        x_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
        x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)
        sr = _SAMPLE_RATE
    return data, sr


def _compute_kaldi_fbank(wav_16k: np.ndarray) -> np.ndarray:
    """Compute CMN-normalized 80-dim Kaldi-style log-Mel filterbank features."""
    # Scale float [-1, 1] to Kaldi int16-equivalent range (helps numerical parity).
    sig = wav_16k * 32768.0
    num_frames = 1 + (len(sig) - _WIN) // _HOP
    idx = np.arange(_WIN)[None, :] + np.arange(num_frames)[:, None] * _HOP
    frames = sig[idx].astype(np.float32)
    # Remove DC offset per frame, then apply pre-emphasis and Povey window.
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames[:, 1:] = frames[:, 1:] - 0.97 * frames[:, :-1]
    frames *= _POVEY_WIN[None, :]
    power = np.abs(np.fft.rfft(frames, n=_N_FFT)) ** 2
    mel = np.maximum(power @ _KALDI_FB.T, 1e-6)
    feats = np.log(mel).astype(np.float32)
    # Cepstral Mean Normalization (CMN) across the utterance.
    feats -= feats.mean(axis=0, keepdims=True)
    return feats


def is_human_voice(audio_bytes: bytes) -> Tuple[bool, float]:
    """Return ``(is_human, median_pitch_hz)`` filtering out non-speech noise.

    Requires sustained voiced harmonic energy strictly in the typical human
    speech range (80–300 Hz), silently ignoring fans, clicks, taps, hums,
    and high-frequency beeps.
    """
    if not audio_bytes or len(audio_bytes) <= 44:
        return False, 0.0
    try:
        wav, sr = _decode_wav_mono(audio_bytes)
    except Exception:
        return False, 0.0
    if len(wav) < int(sr * 0.28):
        return False, 0.0
    peak = float(np.max(np.abs(wav)))
    if peak < 0.008:
        return False, 0.0

    norm_wav = wav / peak
    num_frames = 1 + (len(norm_wav) - _WIN) // _HOP
    if num_frames < 12:
        return False, 0.0
    idx = np.arange(_WIN)[None, :] + np.arange(num_frames)[:, None] * _HOP
    frames = norm_wav[idx]
    energies = np.mean(frames * frames, axis=1)
    thresh = max(float(np.percentile(energies, 35)) * 1.4, float(np.max(energies)) * 0.04)
    active = frames[energies >= thresh]
    if len(active) < 10:
        return False, 0.0

    min_lag = int(sr / 300.0)
    max_lag = int(sr / 80.0)
    voiced_pitches: List[float] = []
    for frame in active[::2]:
        f = frame - float(frame.mean())
        if float(np.dot(f, f)) < 1e-4:
            continue
        corr = np.correlate(f, f, mode="full")[len(f) - 1 :]
        if max_lag >= len(corr) or corr[0] <= 0:
            continue
        search = corr[min_lag:max_lag]
        if search.size == 0:
            continue
        pidx = int(np.argmax(search))
        strength = float(search[pidx] / corr[0])
        if strength >= 0.40:
            voiced_pitches.append(sr / float(min_lag + pidx))

    min_voiced = max(4, int(len(active[::2]) * 0.16))
    if len(voiced_pitches) < min_voiced:
        return False, 0.0
    median_f0 = float(np.median(np.asarray(voiced_pitches, dtype=np.float32)))
    return 80.0 <= median_f0 <= 300.0, median_f0


def extract_voice_embedding(audio_bytes: bytes) -> Optional[Tuple[np.ndarray, float]]:
    """Extract a 192-dim L2-normalized neural speaker embedding + pitch (Hz)."""
    if not audio_bytes or len(audio_bytes) <= 44:
        return None
    sess = _get_ort_session()
    if sess is None:
        raise RuntimeError(
            f"Speaker verification model missing at {get_speaker_model_path()}"
        )
    wav, sr = _decode_wav_mono(audio_bytes)
    if len(wav) < _WIN * 6:
        return None
    peak = float(np.max(np.abs(wav)))
    if peak < 1e-4:
        return None
    wav = wav / peak

    # Trim dead silence before embedding so background air doesn't dilute identity.
    num_frames = 1 + (len(wav) - _WIN) // _HOP
    idx = np.arange(_WIN)[None, :] + np.arange(num_frames)[:, None] * _HOP
    energies = np.mean(wav[idx] ** 2, axis=1)
    active = energies >= max(float(np.percentile(energies, 30)) * 1.2, float(energies.max()) * 0.02)
    sample_mask = np.zeros(len(wav), dtype=bool)
    for fi in np.flatnonzero(active):
        s = fi * _HOP
        sample_mask[s : s + _WIN] = True
    voiced = wav[sample_mask]
    if len(voiced) < _WIN * 6:
        voiced = wav

    feats = _compute_kaldi_fbank(voiced)
    emb = sess.run(None, {_ORT_INPUT_NAME: feats[None, :, :]})[0][0].astype(np.float32)
    norm = float(np.linalg.norm(emb))
    if norm < 1e-8:
        return None
    _, f0 = is_human_voice(audio_bytes)
    return emb / norm, f0


def _split_wav_segments(audio_bytes: bytes, parts: int = 3) -> List[bytes]:
    """Split a single WAV clip into overlapping chunks for 1-sample enrollment."""
    try:
        wav, sr = _decode_wav_mono(audio_bytes)
    except Exception:
        return [audio_bytes]
    if len(wav) < int(sr * 1.2):
        return [audio_bytes]
    seg_len = max(int(sr * 0.8), int(len(wav) * 0.6))
    max_start = len(wav) - seg_len
    if max_start <= 0:
        return [audio_bytes]
    chunks: List[bytes] = []
    for i in range(parts):
        start = int(round(max_start * i / max(1, parts - 1)))
        buf = io.BytesIO()
        sf.write(buf, wav[start : start + seg_len], sr, format="WAV", subtype="PCM_16")
        chunks.append(buf.getvalue())
    return chunks


def enroll_voiceprint(
    samples_wav: List[bytes],
    path: Optional[Path] = None,
    threshold: float = _DEFAULT_NEURAL_THRESHOLD,
) -> Path:
    """Create and save the owner's neural voiceprint from 1+ WAV recordings."""
    expanded = list(samples_wav)
    if len(expanded) == 1:
        expanded = [expanded[0], *_split_wav_segments(expanded[0], parts=2)]

    vecs: List[np.ndarray] = []
    pitches: List[float] = []
    for wav_bytes in expanded:
        extracted = extract_voice_embedding(wav_bytes)
        if extracted is not None:
            vec, pitch = extracted
            vecs.append(vec)
            if pitch > 0:
                pitches.append(pitch)

    if not vecs:
        raise ValueError(
            "Could not extract clear speech — please speak a bit louder or longer."
        )

    mat = np.stack(vecs, axis=0)
    centroid = mat.mean(axis=0)
    centroid = centroid / max(float(np.linalg.norm(centroid)), 1e-8)
    pitch_med = float(np.median(pitches)) if pitches else 0.0

    target = path or get_voiceprint_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    np.savez(
        str(target),
        backend=np.array(["wespeaker_ecapa512"]),
        centroid=centroid.astype(np.float32),
        samples=mat.astype(np.float32),
        pitch_hz=np.array([pitch_med], dtype=np.float32),
        threshold=np.array([threshold], dtype=np.float32),
    )
    logger.info(
        "Enrolled neural voiceprint (%d samples, dim=%d, median_f0=%.1f Hz) -> %s",
        len(vecs),
        centroid.shape[0],
        pitch_med,
        target,
    )
    return target


class SpeakerVerifier:
    """Loads the owner's neural voiceprint and verifies incoming voice clips."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path or get_voiceprint_path()
        self._centroid: Optional[np.ndarray] = None
        self._samples: Optional[np.ndarray] = None
        self._pitch_hz: float = 0.0
        self._threshold: float = _DEFAULT_NEURAL_THRESHOLD
        self.reload()

    @property
    def enrolled(self) -> bool:
        return self._centroid is not None

    @property
    def path(self) -> Path:
        return self._path

    def reload(self) -> bool:
        if not self._path.is_file():
            self._centroid = None
            self._samples = None
            return False
        try:
            data = np.load(str(self._path))
            # Only load neural 192-dim voiceprints (legacy MFCC prints need re-enroll).
            backend = str(data["backend"][0]) if "backend" in data else "legacy"
            centroid = data["centroid"].astype(np.float32)
            if backend != "wespeaker_ecapa512" or centroid.shape[0] != 192:
                logger.warning(
                    "Voiceprint %s uses legacy format (%s, dim=%d); please re-enroll.",
                    self._path,
                    backend,
                    centroid.shape[0],
                )
                self._centroid = None
                self._samples = None
                return False
            self._centroid = centroid
            self._samples = data["samples"].astype(np.float32)
            self._pitch_hz = float(data["pitch_hz"][0]) if "pitch_hz" in data else 0.0
            env_thresh = os.environ.get("OPENJARVIS_VOICE_THRESHOLD", "").strip()
            if env_thresh:
                self._threshold = float(env_thresh)
            elif "threshold" in data:
                self._threshold = float(data["threshold"][0])
            else:
                self._threshold = _DEFAULT_NEURAL_THRESHOLD
            return True
        except Exception as exc:
            logger.warning("Failed to load voiceprint %s: %s", self._path, exc)
            self._centroid = None
            self._samples = None
            return False

    def verify(self, audio_bytes: bytes) -> Tuple[bool, float]:
        """Return ``(matched, cosine_similarity)`` for an incoming utterance."""
        if not self.enrolled or self._centroid is None:
            return True, 1.0

        extracted = extract_voice_embedding(audio_bytes)
        if extracted is None:
            return False, 0.0

        vec, pitch_hz = extracted
        sim_centroid = float(np.dot(vec, self._centroid))
        sim_best = (
            float(np.max(self._samples @ vec))
            if self._samples is not None and len(self._samples) > 0
            else sim_centroid
        )
        score = max(sim_centroid, 0.7 * sim_centroid + 0.3 * sim_best)
        matched = score >= self._threshold
        logger.info(
            "Neural voice check: matched=%s score=%.3f (threshold=%.2f, f0=%.1f vs ref %.1f Hz)",
            matched,
            score,
            self._threshold,
            pitch_hz,
            self._pitch_hz,
        )
        return matched, score


def run_enrollment_cli() -> None:
    """Interactive terminal helper to enroll the owner's neural voiceprint."""
    from openjarvis.speech.voice_io import record_until_silence

    phrases = [
        "Hey Jarvis, unlock my personal assistant.",
        "Jarvis, open Chrome and check my screen brightness.",
        "Jarvis, this is my voice. Only listen to me.",
    ]
    print("\n=== OpenJarvis Neural Voice Lock Enrollment ===")
    print("Record 3 short samples of YOUR voice in a normal tone.\n")

    samples: List[bytes] = []
    for idx, phrase in enumerate(phrases, start=1):
        input(f"[{idx}/3] Press Enter, then say: \"{phrase}\" ")
        print("  Listening... (stops automatically after you finish)")
        wav = record_until_silence(startup_silence_seconds=8.0, silence_seconds=1.1)
        is_human, f0 = is_human_voice(wav)
        extracted = extract_voice_embedding(wav) if is_human else None
        if extracted is None:
            print("  Could not hear clear human speech — please try again.")
            input(f"  [{idx}/3] Press Enter to retry: \"{phrase}\" ")
            wav = record_until_silence(startup_silence_seconds=8.0, silence_seconds=1.1)
            is_human, f0 = is_human_voice(wav)
            extracted = extract_voice_embedding(wav) if is_human else None
        if extracted is None:
            raise SystemExit("Enrollment failed: not enough clear human speech.")
        print(f"  Captured sample {idx}/3 (pitch ~{f0:.0f} Hz).")
        samples.append(wav)

    saved = enroll_voiceprint(samples)
    verifier = SpeakerVerifier(saved)
    scores = [round(verifier.verify(s)[1], 2) for s in samples]
    print(f"\nNeural voiceprint saved locally to: {saved}")
    print(f"Self-match scores: {scores} (threshold: {verifier._threshold:.2f})")
    print("Neural Voice Lock is now ACTIVE! Press Alt+J to launch Jarvis.\n")


__all__ = [
    "SpeakerVerifier",
    "enroll_voiceprint",
    "extract_voice_embedding",
    "get_speaker_model_path",
    "get_voiceprint_path",
    "is_human_voice",
    "run_enrollment_cli",
]
