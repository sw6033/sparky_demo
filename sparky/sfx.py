"""24kHz 16-bit PCM acoustic icon engine: external WAV sample pack loader + organic synthesizer + [SFX:...] parser."""
from __future__ import annotations

import math
from pathlib import Path
import random
import re
import struct
import wave


PCM_RATE = 24000
POST_SFX_BREATH_MS = 220
SFX_TAG_RE = re.compile(r"\[SFX:([a-zA-Z0-9_-]+)\]")
ASSET_DIRS = (
    Path(__file__).resolve().parent.parent / "curriculum" / "sfx",
    Path(__file__).resolve().parent / "assets" / "sfx",
)

KNOWN_SFX = (
    "chime_hello",
    "chime_bye",
    "happy_cheer",
    "door_knock",
    "dog_bark",
    "cat_meow",
    "apple_crunch",
    "water_gulp",
    "clap_beat",
    "boing_jump",
    "dino_roar",
    "gentle_snore",
)

_CACHE: dict[str, bytes] = {}


def clear_sfx_cache() -> None:
    _CACHE.clear()


def _pack_samples(samples: list[float]) -> bytes:
    buf = bytearray(len(samples) * 2)
    for i, s in enumerate(samples):
        clamped = max(-0.92, min(0.92, s))
        struct.pack_into("<h", buf, i * 2, int(clamped * 32767.0))
    return bytes(buf)


def _silence(ms: float) -> list[float]:
    return [0.0] * int(PCM_RATE * ms / 1000.0)


def _load_wav_override(sfx_id: str, extra_dir: Path | None = None) -> bytes | None:
    """Load real recorded `.wav` sample if present (auto-converting mono/stereo & resampling to 24kHz 16-bit PCM)."""
    dirs = ([extra_dir] if extra_dir else []) + list(ASSET_DIRS)
    for d in dirs:
        wav_path = d / f"{sfx_id}.wav"
        if not wav_path.is_file():
            continue
        try:
            with wave.open(str(wav_path), "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                src_rate = wf.getframerate()
                nframes = min(wf.getnframes(), src_rate * 4)  # Cap at 4s safety ceiling
                raw = wf.readframes(nframes)
            if sampwidth != 2 or channels < 1 or nframes <= 0:
                continue
            total_shorts = len(raw) // 2
            shorts = struct.unpack(f"<{total_shorts}h", raw[: total_shorts * 2])
            mono = [shorts[i] / 32768.0 for i in range(0, len(shorts), channels)]
            if src_rate != PCM_RATE and src_rate > 0:
                out_len = max(1, int(len(mono) * PCM_RATE / src_rate))
                resampled = []
                for idx in range(out_len):
                    pos = idx * (len(mono) - 1) / max(1, out_len - 1)
                    lo = int(pos)
                    hi = min(len(mono) - 1, lo + 1)
                    frac = pos - lo
                    resampled.append(mono[lo] * (1.0 - frac) + mono[hi] * frac)
                mono = resampled
            return _pack_samples(mono + _silence(POST_SFX_BREATH_MS))
        except Exception:
            continue
    return None


def _tone(
    freq_start: float,
    freq_end: float,
    ms: float,
    amp: float = 0.35,
    harmonics: tuple[float, ...] = (1.0, 0.25),
    vibrato_hz: float = 0.0,
    vibrato_depth: float = 0.0,
) -> list[float]:
    n = max(1, int(PCM_RATE * ms / 1000.0))
    out = [0.0] * n
    phase = 0.0
    attack = max(1, int(0.08 * n))
    release = max(1, int(0.28 * n))
    for i in range(n):
        t = i / n
        sec = i / PCM_RATE
        base_freq = freq_start + (freq_end - freq_start) * t
        if vibrato_hz > 0.0 and vibrato_depth > 0.0:
            base_freq *= 1.0 + vibrato_depth * math.sin(2.0 * math.pi * vibrato_hz * sec)
        phase += 2.0 * math.pi * base_freq / PCM_RATE
        env = 1.0
        if i < attack:
            env = i / attack
        elif i > n - release:
            env = max(0.0, (n - i) / release)
        val = sum(weight * math.sin(phase * (idx + 1)) for idx, weight in enumerate(harmonics))
        out[i] = amp * env * val
    return out


def _noise_burst(ms: float, amp: float = 0.32, seed: int = 42, decay_power: float = 2.2, smooth: float = 0.55) -> list[float]:
    rng = random.Random(seed)
    n = max(1, int(PCM_RATE * ms / 1000.0))
    out = [0.0] * n
    prev = 0.0
    for i in range(n):
        env = ((1.0 - i / n) ** decay_power) * min(1.0, i / max(1, int(0.04 * n)))
        raw = rng.uniform(-1.0, 1.0)
        prev = smooth * prev + (1.0 - smooth) * raw
        out[i] = amp * env * prev
    return out


def _mix(a: list[float], b: list[float]) -> list[float]:
    length = max(len(a), len(b))
    out = [0.0] * length
    for i in range(length):
        va = a[i] if i < len(a) else 0.0
        vb = b[i] if i < len(b) else 0.0
        out[i] = va + vb
    return out


def _build_sfx(sfx_id: str) -> bytes:
    if sfx_id == "chime_hello":
        samples = (
            _tone(523.25, 523.25, 95, 0.30, (1.0, 0.3, 0.08))
            + _tone(659.25, 659.25, 95, 0.32, (1.0, 0.3, 0.08))
            + _tone(783.99, 783.99, 155, 0.34, (1.0, 0.25, 0.06))
        )
    elif sfx_id == "chime_bye":
        samples = (
            _tone(783.99, 783.99, 105, 0.30, (1.0, 0.25))
            + _tone(659.25, 659.25, 105, 0.28, (1.0, 0.25))
            + _tone(523.25, 523.25, 185, 0.26, (1.0, 0.2))
        )
    elif sfx_id == "happy_cheer":
        samples = (
            _tone(523.25, 523.25, 75, 0.32)
            + _tone(659.25, 659.25, 75, 0.33)
            + _tone(783.99, 783.99, 75, 0.35)
            + _tone(1046.5, 1046.5, 175, 0.36, (1.0, 0.3), vibrato_hz=7.0, vibrato_depth=0.015)
        )
    elif sfx_id == "door_knock":
        wood_body = _mix(_tone(195, 118, 72, 0.46, (1.0, 0.55, 0.18)), _noise_burst(58, 0.22, 7, 3.8, 0.42))
        samples = wood_body + _silence(95) + wood_body + _silence(95) + wood_body
    elif sfx_id == "dog_bark":
        # Two-formant playful puppy bark ("woof-woof!")
        woof1 = _mix(
            _tone(310, 610, 78, 0.38, (1.0, 0.62, 0.32)) + _tone(610, 265, 72, 0.34, (1.0, 0.48, 0.2)),
            _noise_burst(110, 0.12, 17, 2.8, 0.48),
        )
        woof2 = _mix(
            _tone(330, 645, 82, 0.40, (1.0, 0.60, 0.30)) + _tone(645, 275, 78, 0.35, (1.0, 0.45, 0.2)),
            _noise_burst(115, 0.12, 19, 2.8, 0.48),
        )
        samples = woof1 + _silence(105) + woof2
    elif sfx_id == "cat_meow":
        samples = (
            _tone(520, 880, 175, 0.33, (1.0, 0.42, 0.18), vibrato_hz=6.0, vibrato_depth=0.018)
            + _tone(880, 470, 255, 0.31, (1.0, 0.38, 0.14), vibrato_hz=5.5, vibrato_depth=0.015)
        )
    elif sfx_id == "apple_crunch":
        # Crisp multi-grain apple bite
        bite1 = _mix(_noise_burst(55, 0.42, 11, 2.0, 0.25), _noise_burst(95, 0.28, 13, 1.6, 0.45))
        bite2 = _mix(_noise_burst(60, 0.38, 23, 2.1, 0.25), _noise_burst(100, 0.25, 29, 1.7, 0.45))
        samples = bite1 + _silence(75) + bite2
    elif sfx_id == "water_gulp":
        gulp1 = _tone(295, 690, 95, 0.34, (1.0, 0.18))
        gulp2 = _tone(320, 730, 95, 0.35, (1.0, 0.18))
        samples = gulp1 + _silence(75) + gulp2 + _silence(75) + gulp1
    elif sfx_id == "clap_beat":
        clap = _mix(_noise_burst(62, 0.42, 31, 2.7, 0.32), _tone(920, 440, 35, 0.14, (1.0,)))
        samples = clap + _silence(125) + clap + _silence(125) + clap
    elif sfx_id == "boing_jump":
        samples = _tone(180, 810, 250, 0.38, (1.0, 0.35), vibrato_hz=12.0, vibrato_depth=0.03)
    elif sfx_id == "dino_roar":
        growl = _tone(142, 88, 390, 0.38, (1.0, 0.72, 0.48, 0.28), vibrato_hz=16.0, vibrato_depth=0.04)
        rumble = _noise_burst(390, 0.24, 55, 1.25, 0.65)
        samples = _mix(growl, rumble)
    elif sfx_id == "gentle_snore":
        samples = _tone(392.0, 329.6, 230, 0.20, (1.0,)) + _silence(70) + _noise_burst(250, 0.12, 99, 1.4, 0.72)
    else:
        samples = _tone(587.3, 880.0, 120, 0.28)
    # Append 220ms cognitive breathing cushion so spoken Motherese never collides abruptly with the sound effect!
    return _pack_samples(samples + _silence(POST_SFX_BREATH_MS))


def pcm_for_sfx(sfx_id: str, asset_dir: Path | None = None) -> bytes | None:
    clean = (sfx_id or "").strip().lower()
    if clean not in KNOWN_SFX:
        return None
    if asset_dir is not None:
        return _load_wav_override(clean, extra_dir=asset_dir) or _build_sfx(clean)
    if clean not in _CACHE:
        _CACHE[clean] = _load_wav_override(clean) or _build_sfx(clean)
    return _CACHE[clean]


def extract_sfx_tags(text: str) -> tuple[str, list[str]]:
    """Strip `[SFX:...]` tags from spoken text and return `(clean_spoken_text, valid_sfx_ids)`."""
    if not text:
        return "", []
    found = [m.group(1).strip().lower() for m in SFX_TAG_RE.finditer(text)]
    valid = [s for s in found if s in KNOWN_SFX]
    stripped = SFX_TAG_RE.sub(" ", text)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    return stripped, valid


def split_audio_atoms(segment_text: str) -> list[tuple[str, str]]:
    """Split a sentence containing `[SFX:id]` into ordered `('sfx', id)` and `('speech', clean_text)` atoms."""
    if not segment_text:
        return []
    atoms: list[tuple[str, str]] = []
    pos = 0
    for m in SFX_TAG_RE.finditer(segment_text):
        before = segment_text[pos:m.start()].strip()
        if before:
            atoms.append(("speech", before))
        sfx_id = m.group(1).strip().lower()
        if sfx_id in KNOWN_SFX:
            atoms.append(("sfx", sfx_id))
        pos = m.end()
    tail = segment_text[pos:].strip()
    if tail:
        atoms.append(("speech", tail))
    return atoms
