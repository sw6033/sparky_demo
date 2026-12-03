"""Split spoken reply into natural TTS sentence chunks while preserving [SFX:...] audio cues."""
from __future__ import annotations

from . import sfx


def weighted_len(text: str) -> int:
    return sum(3 if "\u3400" <= ch <= "\u9fff" else 1 for ch in text)


def split_sentences(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    parts: list[str] = []
    start = 0
    in_quote = False
    for idx, ch in enumerate(text):
        if ch in '"“”「」『』':
            in_quote = not in_quote
        if in_quote or ch not in ".!?。！？":
            continue
        if ch == "." and idx > 0 and idx + 1 < len(text) and text[idx - 1].isdigit() and text[idx + 1].isdigit():
            continue
        if ch in ".!?" and idx + 1 < len(text) and not text[idx + 1].isspace():
            continue
        chunk = text[start : idx + 1].strip()
        if chunk:
            parts.append(chunk)
        start = idx + 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)

    # Merge standalone [SFX:...] prefix or 1-syllable interjection ("哇！", "Hi!") with the next clause,
    # without delaying longer short sentences ("哇，小狗！", "Whoa, Leo!") from starting TTS immediately.
    while len(parts) > 1:
        first_clean, _ = sfx.extract_sfx_tags(parts[0])
        if not first_clean or weighted_len(first_clean) <= 6:
            parts[:2] = [f"{parts[0]} {parts[1]}".strip()]
        else:
            break
    return parts


def make_segments(text: str) -> list[dict]:
    out: list[dict] = []
    for raw_part in split_sentences(text):
        clean_part, sfx_ids = sfx.extract_sfx_tags(raw_part)
        if not clean_part and not sfx_ids:
            continue
        out.append({
            "index": len(out),
            "text": clean_part,
            "audio_script": raw_part,
            "sfx": sfx_ids,
            "delivery": "pending",
        })
    return out
