"""Streaming companion brain (OpenAI gpt-4.1 SSE + deterministic offline fallback)."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Iterator
from urllib.error import HTTPError

from . import connections, cores, diagnostics, segments, sfx

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
SYSTEM_PROMPT = (PROMPT_DIR / "companion_system.md").read_text(encoding="utf-8").strip()
IMMERSION_PROMPT = (PROMPT_DIR / "immersion_system.md").read_text(encoding="utf-8").strip()
OPENING_PROMPT = (PROMPT_DIR / "session_opening.md").read_text(encoding="utf-8").strip()
IMMERSION_OPENING_PROMPT = (PROMPT_DIR / "immersion_opening.md").read_text(encoding="utf-8").strip()
SUMMARY_PROMPT = (PROMPT_DIR / "session_summary.md").read_text(encoding="utf-8").strip()
DREAM_PROMPT = (PROMPT_DIR / "dream_consolidate.md").read_text(encoding="utf-8").strip()

META_DELIMITER = "---META---"
LEADING_SFX_RE = re.compile(r"^\s*((?:\[SFX:[a-zA-Z0-9_-]+\]\s*)+)")


def _strip_streaming_tail_hazard(raw_text: str) -> str:
    """Trim only an incomplete trailing ---META--- prefix or unclosed [SFX:... tag."""
    text = raw_text
    # Trim any partial prefix of ---META--- (or \n---META---) at the very end of the stream
    for candidate in ("\n" + META_DELIMITER, META_DELIMITER):
        for k in range(len(candidate) - 1, 0, -1):
            if text.endswith(candidate[:k]):
                text = text[:-k]
                break
    open_sfx = text.rfind("[SFX:")
    if open_sfx != -1 and text.rfind("]") < open_sfx:
        text = text[:open_sfx]
    return text


def _confirmed_sentence_prefix(text: str) -> str:
    """Return prefix ending at the last confirmed sentence boundary outside quotes."""
    in_quote = False
    last_end = 0
    for idx, ch in enumerate(text):
        if ch in '"“”「」『』':
            in_quote = not in_quote
        if in_quote:
            continue
        if ch in "。！？":
            last_end = idx + 1
        elif ch in ".!?":
            if ch == "." and idx > 0 and idx + 1 < len(text) and text[idx - 1].isdigit() and text[idx + 1].isdigit():
                continue
            # Require at least one trailing whitespace/newline so '3.' before '14' never splits prematurely
            if idx + 1 < len(text) and text[idx + 1].isspace():
                last_end = idx + 1
    return text[:last_end]
DEFAULT_MODEL = "gpt-4.1"
DEFAULT_URL = "https://api.openai.com/v1/chat/completions"


def model_config() -> tuple[str, str, str]:
    key = os.getenv("SPARKY_MODEL_KEY") or os.getenv("OPENAI_API_KEY") or ""
    url = os.getenv("SPARKY_MODEL_URL") or (DEFAULT_URL if key else "")
    model = os.getenv("SPARKY_MODEL") or DEFAULT_MODEL
    return url, model, key


def configured() -> bool:
    url, model, _ = model_config()
    return bool(url and model)


def _clean_spoken(text: str, keep_sfx: bool = False) -> str:
    """Strip accidental markdown or parenthetical pinyin so TTS speaks naturally."""
    cleaned = text.replace("**", "").replace("*", "")
    # Remove parenthetical Latin pinyin annotations if model slipped any in
    cleaned = re.sub(r"\s*\([a-zA-Zāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ\s,'-]{2,35}\)", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not keep_sfx:
        cleaned, _ = sfx.extract_sfx_tags(cleaned)
    return cleaned


def _parse_meta_block(raw_meta: str) -> dict:
    raw = raw_meta.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        match = re.search(r"\{.*\}", raw, flags=re.S)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else {}
            except ValueError:
                pass
    return {}


def parse_two_part_output(full_text: str) -> tuple[str, dict]:
    if META_DELIMITER in full_text:
        spoken_part, meta_part = full_text.split(META_DELIMITER, 1)
        meta = _parse_meta_block(meta_part)
        audio_script = _clean_spoken(spoken_part, keep_sfx=True)
        clean_text, sfx_ids = sfx.extract_sfx_tags(audio_script)
        if sfx_ids:
            meta["sfx_played"] = sfx_ids
            meta["audio_script"] = audio_script
        return clean_text, meta
    # Graceful fallback if model emitted pure JSON or plain text
    stripped = full_text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        obj = _parse_meta_block(stripped)
        if isinstance(obj.get("reply"), str):
            audio_script = _clean_spoken(obj["reply"], keep_sfx=True)
            clean_text, sfx_ids = sfx.extract_sfx_tags(audio_script)
            if sfx_ids:
                obj["sfx_played"] = sfx_ids
                obj["audio_script"] = audio_script
            return clean_text, obj
    audio_script = _clean_spoken(full_text, keep_sfx=True)
    clean_text, sfx_ids = sfx.extract_sfx_tags(audio_script)
    meta_out = {"sfx_played": sfx_ids, "audio_script": audio_script} if sfx_ids else {}
    return clean_text, meta_out


def stream_turn(user_text: str, turn_ctx: dict) -> Iterator[tuple]:
    """Yield ('sentence', text) as soon as each spoken sentence finishes, then ('done', full_reply, meta, stats)."""
    started = time.monotonic()
    url, model, key = model_config()
    if not url:
        reply, meta = offline_turn(user_text, turn_ctx)
        for s in segments.split_sentences(meta.get("audio_script") or reply):
            yield ("sentence", s)
        yield ("done", reply, meta, {"source": "offline_fallback", "ttft_ms": 0.0, "brain_ms": diagnostics.elapsed(started)})
        return

    mem_ctx = turn_ctx["memory"]
    compact_memory = (
        {
            "child_name": mem_ctx.get("child_name"),
            "core_profile": mem_ctx.get("core_profile", []),
            "active_threads": mem_ctx.get("active_threads", []),
            "recent_episodes": mem_ctx.get("recent_episodes", []),
        }
        if isinstance(mem_ctx, dict) and "core_profile" in mem_ctx
        else mem_ctx
    )
    # Strip canned `scaffolds` strings from live LLM prompt so the model speaks naturally in context
    # instead of parroting rigid textbook example sentences!
    focus_for_llm = {
        **turn_ctx["focus"],
        "primary_targets": [
            {k: v for k, v in t.items() if k != "scaffolds"}
            for t in (turn_ctx["focus"].get("primary_targets") or [])
        ],
    }
    is_immersion = focus_for_llm.get("core_mode") == cores.CORE_IMMERSION
    is_story_mode = focus_for_llm.get("rhythm_mode") == "story_fulfillment"
    sys_prompt = IMMERSION_PROMPT if is_immersion else SYSTEM_PROMPT
    user_payload = {
        "child_utterance": user_text,
        "memory": compact_memory,
        "recent_turns": turn_ctx["recent_turns"],
        "previous_reply_delivery": turn_ctx["last_reply_delivery"].get("delivery", "complete"),
        "session_focus": focus_for_llm,
    }
    body = {
        "model": model,
        "stream": True,
        "temperature": 0.45,
        "max_tokens": 700 if is_story_mode else 550,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    raw_accum = ""
    emitted_count = 0
    emitted_early_sfx = 0
    ttft_ms: float | None = None
    first_sentence_ms: float | None = None

    try:
        with connections.open_response(req, timeout=25.0) as resp:
            while True:
                raw_line = resp.readline()
                if not raw_line:
                    resp.close()
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                payload_str = line[5:].strip()
                if payload_str == "[DONE]":
                    resp.read()
                    resp.close()
                    break
                chunk = json.loads(payload_str)
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {}).get("content")
                if not delta:
                    continue
                if ttft_ms is None:
                    ttft_ms = diagnostics.elapsed(started)
                raw_accum += delta

                # 1. Flush leading [SFX:...] tags at the start of the reply immediately at TTFT (0ms sentence wait!)
                if emitted_count == 0:
                    pre_meta = raw_accum.split(META_DELIMITER, 1)[0]
                    m_lead = LEADING_SFX_RE.match(pre_meta)
                    if m_lead:
                        _, lead_tags = sfx.extract_sfx_tags(m_lead.group(1))
                        while emitted_early_sfx < len(lead_tags):
                            yield ("early_sfx", lead_tags[emitted_early_sfx])
                            emitted_early_sfx += 1

                # 2. Stream out complete sentences immediately once terminal punctuation arrives
                if META_DELIMITER in raw_accum:
                    spoken_so_far = raw_accum.split(META_DELIMITER, 1)[0]
                    sents = segments.split_sentences(_clean_spoken(spoken_so_far, keep_sfx=True))
                    while emitted_count < len(sents):
                        if first_sentence_ms is None:
                            first_sentence_ms = diagnostics.elapsed(started)
                        yield ("sentence", sents[emitted_count])
                        emitted_count += 1
                else:
                    safe_spoken = _strip_streaming_tail_hazard(raw_accum)
                    confirmed = _confirmed_sentence_prefix(safe_spoken)
                    if confirmed:
                        sents = segments.split_sentences(_clean_spoken(confirmed, keep_sfx=True))
                        for idx in range(emitted_count, len(sents)):
                            cand = sents[idx]
                            cand_clean, _ = sfx.extract_sfx_tags(cand)
                            # If this is segment 0 and still <= 6 weight, wait to merge with next clause; otherwise flush now!
                            if idx == 0 and (not cand_clean or segments.weighted_len(cand_clean) <= 6) and idx == len(sents) - 1:
                                break
                            if first_sentence_ms is None:
                                first_sentence_ms = diagnostics.elapsed(started)
                            yield ("sentence", cand)
                            emitted_count += 1

        spoken_reply, meta = parse_two_part_output(raw_accum)
        if not spoken_reply and not meta.get("sfx_played"):
            raise ValueError("Empty spoken reply from model")
        final_sents = segments.split_sentences(meta.get("audio_script") or spoken_reply)
        while emitted_count < len(final_sents):
            if first_sentence_ms is None:
                first_sentence_ms = diagnostics.elapsed(started)
            yield ("sentence", final_sents[emitted_count])
            emitted_count += 1

        yield (
            "done",
            spoken_reply,
            meta,
            {
                "source": "openai_stream",
                "model": model,
                "ttft_ms": ttft_ms or 0.0,
                "first_sentence_ms": first_sentence_ms or diagnostics.elapsed(started),
                "brain_ms": diagnostics.elapsed(started),
            },
        )
    except (HTTPError, OSError, TimeoutError, ValueError, KeyError) as exc:
        diagnostics.note("brain_error", error=type(exc).__name__)
        if emitted_count == 0:
            reply, meta = offline_turn(user_text, turn_ctx)
            for s in segments.split_sentences(meta.get("audio_script") or reply):
                yield ("sentence", s)
            yield (
                "done",
                reply,
                meta,
                {"source": "offline_fallback_after_error", "error": type(exc).__name__, "brain_ms": diagnostics.elapsed(started)},
            )
        else:
            spoken_reply, meta = parse_two_part_output(raw_accum)
            yield (
                "done",
                spoken_reply or "Let's keep chatting!",
                meta,
                {"source": "partial_stream", "error": type(exc).__name__, "brain_ms": diagnostics.elapsed(started)},
            )


def request_json_sync(system_prompt: str, user_obj: dict, max_tokens: int = 350, json_mode: bool = False) -> dict | None:
    url, model, key = model_config()
    if not url:
        return None
    body: dict = {
        "model": model,
        "temperature": 0.35,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_obj, ensure_ascii=False)},
        ],
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with connections.urlopen(req, timeout=18.0) as resp:
            data = json.loads(resp.read())
        content = data["choices"][0]["message"]["content"]
        return _parse_meta_block(content)
    except Exception:
        return None


def generate_session_opening(mem_snapshot: dict, next_focus: dict) -> tuple[str, list[str]]:
    is_immersion = next_focus.get("core_mode") == cores.CORE_IMMERSION
    prompt = IMMERSION_OPENING_PROMPT if is_immersion else OPENING_PROMPT
    res = request_json_sync(prompt, {"memory": mem_snapshot, "next_focus": next_focus}, max_tokens=220)
    if res and isinstance(res.get("opening"), str) and res["opening"].strip():
        cards = [] if is_immersion else [str(c) for c in res.get("cards", []) if isinstance(c, str)][:2]
        return _clean_spoken(res["opening"], keep_sfx=is_immersion), cards
    return "", []


def summarize_session(session_num: int, turns: list[dict], mem: dict) -> dict | None:
    compact_turns = [{"child": t["user_text"], "sparky": t["reply_text"]} for t in turns[-20:]]
    res = request_json_sync(
        SUMMARY_PROMPT,
        {"session_num": session_num, "turns": compact_turns, "existing_facts": [f["text"] for f in mem.get("facts", [])]},
        max_tokens=300,
    )
    if not res or not isinstance(res.get("summary"), str):
        return None
    return {
        "session_num": session_num,
        "turn_count": len(turns),
        "summary": res["summary"].strip()[:220],
        "highlights": [str(x)[:100] for x in res.get("highlights", []) if isinstance(x, str)][:3],
        "open_threads": [str(x)[:120] for x in res.get("open_threads", []) if isinstance(x, str)][:2],
        "practiced_zh": [str(x)[:24] for x in res.get("practiced_zh", []) if isinstance(x, str)][:8],
    }


def dream_consolidate(
    session_num: int,
    current_memory: dict,
    session_turns: list[dict],
    learner_stats: dict,
    next_focus: dict,
) -> dict | None:
    """Offline sleep-time consolidation: verify facts, resolve threads, update coach_playbook & pre-bake opening."""
    compact_turns = [
        {
            "id": t["id"],
            "move": t.get("move"),
            "in_playlet": bool(t.get("move") == "playlet_turn" or (t.get("focus") or {}).get("rhythm_mode") == "playlet_active"),
            "child": t["user_text"],
            "sparky": t["reply_text"],
        }
        for t in session_turns[-25:]
    ]
    payload = {
        "session_num": session_num,
        "current_memory": {
            "child_name": current_memory.get("child_name") or None,
            "core_profile": [
                {"id": x["id"], "text": x["text"]}
                for x in current_memory.get("core_profile", [])
                if x.get("status", "active") == "active"
            ],
            "candidate_notes": [
                {"text": c["text"], "turn_id": c.get("turn_id"), "in_playlet": bool(c.get("in_playlet"))}
                for c in current_memory.get("candidate_notes", [])
                if c.get("status", "pending") == "pending"
            ],
            "active_threads": [
                {"id": th["id"], "text": th["text"], "created_session": th.get("created_session")}
                for th in current_memory.get("active_threads", [])
            ],
            "coach_playbook": current_memory.get("coach_playbook", []),
        },
        "retractions": [r.get("text") for r in current_memory.get("retractions", [])],
        "session_turns": compact_turns,
        "learner_stats": learner_stats,
        "next_focus": next_focus,
    }
    res = request_json_sync(DREAM_PROMPT, payload, max_tokens=1100, json_mode=True)
    if not res or not isinstance(res, dict):
        return None
    if isinstance(res.get("next_opening"), dict) and isinstance(res["next_opening"].get("opening"), str):
        keep_sfx = next_focus.get("core_mode") == cores.CORE_IMMERSION
        res["next_opening"]["opening"] = _clean_spoken(res["next_opening"]["opening"], keep_sfx=keep_sfx)
        if keep_sfx:
            res["next_opening"]["cards"] = []
    return res


def offline_turn(user_text: str, turn_ctx: dict) -> tuple[str, dict]:
    """Curriculum-aware deterministic fallback so local demos & tests run cleanly without API keys."""
    if turn_ctx.get("focus", {}).get("core_mode") == cores.CORE_IMMERSION:
        curr = turn_ctx.get("curriculum") or cores.CurriculumBundle().immersion
        raw_reply, meta = cores.offline_immersion_turn(curr, user_text, turn_ctx)
        clean_reply, sfx_ids = sfx.extract_sfx_tags(raw_reply)
        if sfx_ids:
            meta["sfx_played"] = sfx_ids
            meta["audio_script"] = raw_reply
        return clean_reply, meta

    text = user_text.strip()
    lower = text.casefold()
    focus = turn_ctx["focus"]
    targets = focus.get("primary_targets", [])
    snowball = focus.get("snowball_familiar_bank", [])

    meta: dict = {
        "move": "companionship_only",
        "cards": [],
        "observations": [],
        "child_name": None,
        "memory_notes": [],
        "new_personal_vocab": None,
        "playlet_state": None,
        "language_mode": None,
    }

    # 1. Explicit language switch
    if re.search(r"\b(speak|use|only)\s+english\b", lower) or "说英语" in text or "说英文" in text:
        meta["language_mode"] = "english"
        return "Got it! Let's stick to English whenever you want.", meta
    if re.search(r"\b(both languages|bilingual)\b", lower) or "双语" in text:
        meta["language_mode"] = "bilingual"
        return "Awesome! We'll chat in English and mix in fun Chinese together.", meta

    # 2. Extract child name or simple personal interest notes
    name_match = re.search(r"(?:my name is|i am|i'm|call me)\s+([A-Z][a-z]{1,15})\b", text) or re.search(r"我是([A-Za-z\u4e00-\u9fff]{1,8})", text)
    if name_match:
        cand = name_match.group(1)
        if cand.lower() not in {"good", "great", "happy", "sad", "hungry", "ready", "back", "here"}:
            meta["child_name"] = cand

    like_match = re.search(r"\bi (?:really )?(?:love|like|built|have|saw)\s+([^.!?]{2,45})", lower)
    if like_match:
        meta["memory_notes"].append(f"Shared: {text[:75]}")

    # 3. Decline detection
    if any(p in lower for p in ("no chinese", "don't want to practice", "stop the game", "no more game")) or any(
        p in text for p in ("不想学", "不想练", "不玩了")
    ):
        meta["move"] = "cooldown"
        meta["observations"].append({"target_id": "general", "outcome": "declined"})
        return "Totally fine! Let's just hang out and chat. What would you like to talk about?", meta

    # 4. Detect if child used any Chinese from primary_targets or snowball_bank!
    all_known = [*targets, *snowball]
    matched_zh = None
    for t in all_known:
        zh_core = re.sub(r"\{[a-zA-Z0-9_]+\}", "", t["zh"]).replace("？", "").replace("，", "").strip()
        if zh_core and zh_core in text:
            matched_zh = t
            st = t.get("current_stage") or t.get("stage", "exposed")
            outcome = "spontaneous_use" if st in {"scaffolded", "practiced", "mastered"} else "scaffolded_use"
            meta["observations"].append({"target_id": t["id"], "outcome": outcome})
            meta["cards"].append(t["id"])

    if focus["rhythm_mode"] == "story_fulfillment":
        return (
            "Once upon a time, a tiny cloud dragon named Ember lived atop a glittering mountain. "
            "Every morning, Ember blew warm rainbow sparks that turned raindrops into glowing lanterns. "
            "One windy afternoon, a mysterious golden map fluttered right onto Ember's nose! "
            "The map pointed to two secret paths: a crystal cave and a floating sky island. "
            "Which path should Ember fly to next?",
            meta,
        )

    if focus["rhythm_mode"] in {"warmup_companionship", "cooldown_companionship", "english_only_requested"} and not matched_zh:
        greet = "你好! " if snowball and any(s["zh"] == "你好" for s in snowball) and focus["turn_index"] == 1 else ""
        if meta["child_name"]:
            return f"{greet}Awesome to meet you, {meta['child_name']}! What cool stuff did you do today?", meta
        return f"{greet}That sounds super fun! Tell me more about it!", meta

    if matched_zh:
        # Advance to next target or celebrate
        next_t = next((t for t in targets if t["id"] != matched_zh["id"]), None)
        if next_t:
            meta["move"] = "recast_expand"
            meta["cards"] = list(dict.fromkeys([matched_zh["id"], next_t["id"]]))[:3]
            if next_t["current_stage"] == "unseen":
                hook = next_t.get("hook") or next_t.get("en", "")
                return f"Nice one using {matched_zh['zh']}! Here's another fun one: {next_t['zh']} means {next_t['en']} — {hook}", meta
            return f"You nailed {matched_zh['zh']}! Want to try combining it with {next_t['zh']}?", meta
        meta["move"] = "recast_expand"
        return f"Woohoo, you used {matched_zh['zh']} like a natural! What else is on your mind?", meta

    # 5. Pedagogical move on top priority target
    if targets:
        top = targets[0]
        vocabs = [t for t in targets if t["kind"] == "vocab"]
        st = top["current_stage"]
        if st == "unseen":
            target_to_expose = vocabs[0] if vocabs and vocabs[0]["current_stage"] == "unseen" else top
            meta["move"] = "expose_in_context"
            meta["cards"] = [target_to_expose["id"]]
            if target_to_expose["kind"] == "vocab":
                return (
                    f"Speaking of fun stuff — in Chinese, {target_to_expose['en']} is {target_to_expose['zh']}! "
                    f"{target_to_expose.get('hook', '')}"
                ).strip(), meta
            expose_line = target_to_expose.get("scaffolds", {}).get("expose") or f"In Chinese we can say {target_to_expose['zh']}!"
            return expose_line, meta
        if st == "exposed":
            if len(vocabs) >= 2:
                meta["move"] = "either_or_choice"
                meta["cards"] = [vocabs[0]["id"], vocabs[1]["id"]]
                return f"Quick buddy pick in Chinese — {vocabs[0]['zh']} 还是 {vocabs[1]['zh']}?", meta
            meta["move"] = "cloze_starter"
            meta["cards"] = [top["id"]]
            cloze = (top.get("scaffolds") or {}).get("cloze") or f"Want to try saying {top['zh']}?"
            return cloze, meta
        meta["move"] = "situational_invite"
        meta["cards"] = [top["id"]]
        invite = (top.get("scaffolds") or {}).get("invite") or f"How would you use {top['en']} in Chinese right now?"
        return invite, meta

    return "That is super cool! What should we chat about or play next?", meta
