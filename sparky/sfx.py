"""Zero-dependency 24kHz 16-bit PCM acoustic icon synthesizer & [SFX:...] tag parser for screenless immersion."""
from __future__ import annotations

import math
import random
import re
import struct


PCM_RATE = 24000
SFX_TAG_RE = re.compile(r"\[SFX:([a-zA-Z0-9_-]+)\]")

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


def _pack_samples(samples: list[float]) -> bytes:
    buf = bytearray(len(samples) * 2)
    for i, s in enumerate(samples):
        clamped = max(-0.92, min(0.92, s))
        struct.pack_into("<h", buf, i * 2, int(clamped * 32767.0))
    return bytes(buf)


def _silence(ms: float) -> list[float]:
    return [0.0] * int(PCM_RATE * ms / 1000.0)


def _tone(freq_start: float, freq_end: float, ms: float, amp: float = 0.35, harmonics: tuple[float, ...] = (1.0, 0.25)) -> list[float]:
    n = max(1, int(PCM_RATE * ms / 1000.0))
    out = [0.0] * n
    phase = 0.0
    attack = max(1, int(0.08 * n))
    release = max(1, int(0.28 * n))
    for i in range(n):
        t = i / n
        freq = freq_start + (freq_end - freq_start) * t
        phase += 2.0 * math.pi * freq / PCM_RATE
        env = 1.0
        if i < attack:
            env = i / attack
        elif i > n - release:
            env = max(0.0, (n - i) / release)
        val = sum(weight * math.sin(phase * (idx + 1)) for idx, weight in enumerate(harmonics))
        out[i] = amp * env * val
    return out


def _noise_burst(ms: float, amp: float = 0.32, seed: int = 42, decay_power: float = 2.2) -> list[float]:
    rng = random.Random(seed)
    n = max(1, int(PCM_RATE * ms / 1000.0))
    out = [0.0] * n
    prev = 0.0
    for i in range(n):
        env = ((1.0 - i / n) ** decay_power) * min(1.0, i / max(1, int(0.04 * n)))
        raw = rng.uniform(-1.0, 1.0)
        # Simple 1-pole band shaping so bursts sound crisp and warm, never harsh
        prev = 0.55 * prev + 0.45 * raw
        out[i] = amp * env * prev
    return out


def _build_sfx(sfx_id: str) -> bytes:
    if sfx_id == "chime_hello":
        samples = (
            _tone(523.25, 523.25, 95, 0.30)
            + _tone(659.25, 659.25, 95, 0.32)
            + _tone(783.99, 783.99, 140, 0.34)
        )
    elif sfx_id == "chime_bye":
        samples = (
            _tone(783.99, 783.99, 100, 0.30)
            + _tone(659.25, 659.25, 100, 0.28)
            + _tone(523.25, 523.25, 170, 0.26)
        )
    elif sfx_id == "happy_cheer":
        samples = (
            _tone(523.25, 523.25, 75, 0.32)
            + _tone(659.25, 659.25, 75, 0.33)
            + _tone(783.99, 783.99, 75, 0.35)
            + _tone(1046.5, 1046.5, 160, 0.36)
        )
    elif sfx_id == "door_knock":
        knock = [a + b for a, b in zip(_tone(210, 135, 65, 0.45, (1.0, 0.5)), _noise_burst(65, 0.18, 7, 3.5))]
        samples = knock + _silence(95) + knock + _silence(95) + knock
    elif sfx_id == "dog_bark":
        arf1 = _tone(290, 560, 75, 0.40, (1.0, 0.55, 0.30)) + _tone(560, 250, 65, 0.36, (1.0, 0.45, 0.2))
        samples = arf1 + _silence(110) + arf1
    elif sfx_id == "cat_meow":
        samples = (
            _tone(540, 860, 170, 0.33, (1.0, 0.35, 0.15))
            + _tone(860, 490, 240, 0.31, (1.0, 0.35, 0.12))
        )
    elif sfx_id == "apple_crunch":
        bite1 = _noise_burst(85, 0.40, 11, 1.8)
        bite2 = _noise_burst(95, 0.36, 23, 2.0)
        samples = bite1 + _silence(80) + bite2
    elif sfx_id == "water_gulp":
        gulp = _tone(310, 680, 95, 0.34, (1.0, 0.15))
        samples = gulp + _silence(75) + gulp + _silence(75) + gulp
    elif sfx_id == "clap_beat":
        clap = _noise_burst(60, 0.42, 31, 2.6)
        samples = clap + _silence(125) + clap + _silence(125) + clap
    elif sfx_id == "boing_jump":
        samples = _tone(175, 790, 240, 0.38, (1.0, 0.35))
    elif sfx_id == "dino_roar":
        growl = _tone(135, 92, 380, 0.38, (1.0, 0.7, 0.45, 0.25))
        rumble = _noise_burst(380, 0.22, 55, 1.2)
        samples = [a + b for a, b in zip(growl, rumble)]
    elif sfx_id == "gentle_snore":
        samples = _tone(392.0, 329.6, 220, 0.20, (1.0,)) + _silence(60) + _noise_burst(240, 0.12, 99, 1.4)
    else:
        samples = _tone(587.3, 880.0, 120, 0.28)
    return _pack_samples(samples + _silence(45))


def pcm_for_sfx(sfx_id: str) -> bytes | None:
    clean = (sfx_id or "").strip().lower()
    if clean not in KNOWN_SFX:
        return None
    if clean not in _CACHE:
        _CACHE[clean] = _build_sfx(clean)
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
