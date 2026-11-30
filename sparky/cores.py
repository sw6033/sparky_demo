"""Dual-Core Pedagogical Engine: switchable BilingualBridgeCore (5-8y) & AudioImmersionCore (2-4y screenless)."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re

from . import mastery, sfx
from .curriculum import Curriculum, ROOT


CORE_BRIDGE = "bilingual_bridge"
CORE_IMMERSION = "audio_immersion"
VALID_CORES = (CORE_BRIDGE, CORE_IMMERSION)

DISTRESS_RE = re.compile(
    r"(?:\b(?:hurt|scared|afraid|crying|mommy|mama|daddy|papa|help\s+me|ouch)\b|好痛|好疼|害怕|哭|找妈妈|找爸爸|救命)",
    re.IGNORECASE,
)


class CurriculumBundle:
    """Holds both validated core curricula so any profile can switch cores at zero reload cost."""

    def __init__(self, directory: Path | str = ROOT / "curriculum"):
        self.directory = Path(directory)
        self.bridge = Curriculum(self.directory)
        imm_ped = self.directory / "immersion_pedagogy.json"
        imm_syl = self.directory / "immersion_syllabus.json"
        if imm_ped.is_file() and imm_syl.is_file():
            self.immersion = Curriculum.from_files(imm_ped, imm_syl)
        else:
            self.immersion = self.bridge

    def for_core(self, core_mode: str | None) -> Curriculum:
        if core_mode == CORE_IMMERSION:
            return self.immersion
        return self.bridge

    def reload(self) -> dict:
        self.bridge.reload()
        imm_ped = self.directory / "immersion_pedagogy.json"
        imm_syl = self.directory / "immersion_syllabus.json"
        if imm_ped.is_file() and imm_syl.is_file():
            self.immersion = Curriculum.from_files(imm_ped, imm_syl)
        return self.bridge.summary()


def normalize_core_mode(mode: str | None) -> str:
    return CORE_IMMERSION if mode == CORE_IMMERSION else CORE_BRIDGE


def is_distress_utterance(text: str) -> bool:
    return bool(text and DISTRESS_RE.search(text))


def match_immersion_target(curriculum: Curriculum, text: str) -> list[tuple[dict, str]]:
    """Match toddler speech against Mandarin targets AND baby-talk/onomatopoeic aliases."""
    if not text or not text.strip():
        return []
    clean = text.strip().lower()
    hits: list[tuple[dict, str]] = []
    for tid, spec in curriculum.targets.items():
        if mastery.target_appears_in_text(spec, text):
            hits.append((spec, "word"))
            continue
        for alias in spec.get("aliases") or []:
            al = str(alias).strip().lower()
            if al and al in clean:
                # Onomatopoeia like '汪汪'/'喵喵' counts as scaffolded sound imitation; reduplicated noun like '狗狗' counts as word
                kind = "onomatopoeia" if al in {"汪汪", "喵", "喵喵", "啊呜", "咕噜", "咕噜咕噜", "啪啪", "啪啪啪", "吼", "呼噜"} else "word"
                hits.append((spec, kind))
                break
    return hits


def compute_immersion_focus(
    curriculum: Curriculum,
    profile_state: dict,
    user_text: str = "",
    signal: str = "speech",
) -> dict:
    """Compute per-turn focus for Core B (2-4y screenless pure-audio sensory immersion)."""
    rhythm = curriculum.pedagogy["session_rhythm"]
    ladder = curriculum.pedagogy["mastery_ladder"]
    ledger: dict = profile_state.setdefault("mastery_ledger", {})
    session: dict = profile_state["active_session"]
    turn_idx = session.get("turn_count", 0)
    session_num = session.get("session_num", 1)
    cooldown_until = session.get("cooldown_until_turn", 0)
    new_introduced: list[str] = session.get("new_targets_introduced", [])

    decline = bool(any(k in user_text for k in ("不要", "不玩", "累了", "困了")))
    distress = is_distress_utterance(user_text)

    if distress:
        rhythm_mode = "distress_comfort"
    elif decline or turn_idx < cooldown_until:
        rhythm_mode = "cooldown_companionship"
    else:
        rhythm_mode = "immersion_carousel"

    active_unit = mastery.select_active_unit(curriculum, ledger)
    budget_left = max(0, rhythm["max_new_targets_per_session"] - len(new_introduced))

    def _fmt(spec: dict) -> dict:
        st = ledger.get(spec["id"], {}).get("stage", "unseen")
        stage_cfg = ladder[st]
        return {
            "id": spec["id"],
            "kind": spec["kind"],
            "zh": spec["zh"],
            "pinyin": spec["pinyin"],
            "en": spec["en"],
            "emoji": spec["emoji"],
            "sfx": spec.get("sfx") or "chime_hello",
            "aliases": spec.get("aliases", []),
            "hook": spec.get("hook"),
            "examples": spec.get("examples", [])[:2],
            "current_stage": st,
            "allowed_moves": stage_cfg["allowed_moves"],
            "stage_goal": stage_cfg["goal"],
        }

    primary_targets: list[dict] = []
    if rhythm_mode == "immersion_carousel":
        # Check if toddler just uttered a word/alias from any immersion unit
        spoken_hits = match_immersion_target(curriculum, user_text) if signal == "speech" else []
        if spoken_hits:
            for spec, _ in spoken_hits[:2]:
                primary_targets.append(_fmt(spec))
        else:
            # Pick 1 active/in-progress target first (exposed/scaffolded), else 1 unseen vocab
            candidates = [*active_unit["vocabulary"], *active_unit["patterns"]]
            order_map = {"exposed": 0, "scaffolded": 1, "unseen": 2, "practiced": 3, "mastered": 4}
            for item in sorted(candidates, key=lambda it: order_map.get(ledger.get(it["id"], {}).get("stage", "unseen"), 5)):
                st = ledger.get(item["id"], {}).get("stage", "unseen")
                if st == "mastered":
                    continue
                if st == "unseen" and budget_left <= 0 and item["id"] not in new_introduced:
                    continue
                primary_targets.append(_fmt(curriculum.target(item["id"])))
                if len(primary_targets) >= 2:
                    break

    practiced_idx = curriculum.stage_index("practiced")
    snowball = []
    for tid, entry in ledger.items():
        spec = curriculum.target(tid)
        if not spec:
            continue
        st_idx = curriculum.stage_index(entry.get("stage", "unseen"))
        if st_idx >= practiced_idx or (st_idx >= 1 and entry.get("last_session", 0) < session_num):
            snowball.append({
                "id": tid,
                "zh": spec["zh"],
                "sfx": spec.get("sfx"),
                "stage": entry["stage"],
            })
    snowball = snowball[: rhythm["max_snowball_items_in_context"]]

    return {
        "core_mode": CORE_IMMERSION,
        "screenless": True,
        "input_signal": signal,
        "session_num": session_num,
        "turn_index": turn_idx + 1,
        "language_mode": "chinese",
        "rhythm_mode": rhythm_mode,
        "silence_wait_ms": rhythm.get("silence_wait_ms", 2800),
        "vad_endpoint_ms": rhythm.get("vad_endpoint_ms", 1350),
        "available_sfx": list(sfx.KNOWN_SFX),
        "active_unit": {
            "id": active_unit["id"],
            "title": active_unit["title"],
            "title_zh": active_unit.get("title_zh", active_unit["title"]),
            "goal": active_unit["communicative_goal"],
        },
        "primary_targets": primary_targets,
        "snowball_familiar_bank": snowball,
        "playlet": active_unit["playlets"][0] if active_unit.get("playlets") else None,
        "allow_dynamic_interest_vocab": False,
        "coach_playbook": list((profile_state.get("memory") or {}).get("coach_playbook") or [])[:3],
        "scaffolding_principles": curriculum.pedagogy["scaffolding_principles"],
    }


def enrich_immersion_meta(curriculum: Curriculum, user_text: str, focus: dict, meta: dict) -> dict:
    """Deterministically ensure toddler speech/alias/babble hits are recorded in `meta['observations']`."""
    out = dict(meta)
    obs = list(out.get("observations") if isinstance(out.get("observations"), list) else [])
    active_outcomes = {"comprehended", "imitated", "scaffolded_use", "spontaneous_use"}
    recorded_active = {
        str(o.get("target_id"))
        for o in obs
        if isinstance(o, dict) and o.get("outcome") in active_outcomes
    }
    signal = focus.get("input_signal", "speech")
    targets = focus.get("primary_targets") or []

    if signal == "speech" and user_text.strip() and not is_distress_utterance(user_text):
        for spec, hit_kind in match_immersion_target(curriculum, user_text)[:2]:
            if spec["id"] in recorded_active:
                continue
            st = next((t["current_stage"] for t in targets if t["id"] == spec["id"]), "exposed")
            if hit_kind == "onomatopoeia":
                outcome = "imitated"
            elif st in {"scaffolded", "practiced", "mastered"}:
                outcome = "spontaneous_use"
            else:
                outcome = "scaffolded_use"
            obs.append({"target_id": spec["id"], "outcome": outcome})
            recorded_active.add(spec["id"])
    elif signal == "babble" and targets:
        top = targets[0]
        if top["current_stage"] in {"exposed", "scaffolded"} and top["id"] not in recorded_active:
            obs.append({"target_id": top["id"], "outcome": "comprehended"})

    out["observations"] = obs
    out["cards"] = []
    return out


def offline_immersion_turn(curriculum: Curriculum, user_text: str, turn_ctx: dict) -> tuple[str, dict]:
    """Deterministic Dora-style 3-way fail-forward engine for Core B (speech / babble / silence_timeout)."""
    focus = turn_ctx["focus"]
    signal = focus.get("input_signal", "speech")
    targets = focus.get("primary_targets") or []
    top = targets[0] if targets else None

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

    # 1. Distress / crying override -> gentle comfort + call Mama/Papa
    if focus["rhythm_mode"] == "distress_comfort":
        return "[SFX:chime_bye] 抱抱宝宝，不怕不怕，我们找妈妈抱抱好不好？", meta

    # 2. Decline / tired -> soothing lullaby pause
    if focus["rhythm_mode"] == "cooldown_companionship":
        meta["move"] = "cooldown"
        meta["observations"].append({"target_id": "general", "outcome": "declined"})
        return "[SFX:gentle_snore] 好哒，宝宝歇一歇，嘘，抱抱小狐狸。", meta

    # 3. Branch A: Speech hit (toddler said target word or onomatopoeic alias!)
    if signal == "speech" and user_text.strip():
        hits = match_immersion_target(curriculum, user_text)
        if hits:
            spec, hit_kind = hits[0]
            st = next((t["current_stage"] for t in targets if t["id"] == spec["id"]), "exposed")
            if hit_kind == "onomatopoeia":
                outcome = "imitated"
            elif st in {"scaffolded", "practiced", "mastered"}:
                outcome = "spontaneous_use"
            else:
                outcome = "scaffolded_use"
            meta["move"] = "echo_rhythm_invite"
            meta["observations"].append({"target_id": spec["id"], "outcome": outcome})
            sfx_id = spec.get("sfx") or "happy_cheer"
            # Optionally model the simple pattern or next joyful chant without overwhelming!
            return f"[SFX:happy_cheer] 哇，真棒！ [SFX:{sfx_id}] {spec['zh']}！你好，{spec['zh']}！", meta

    # 4. Branch B: Babble / giggle / clap vocal energy without recognized words -> NEVER say "没听清"!
    if signal == "babble":
        if top:
            sfx_id = top.get("sfx") or "happy_cheer"
            if top["current_stage"] in {"exposed", "scaffolded"}:
                meta["observations"].append({"target_id": top["id"], "outcome": "comprehended"})
            meta["move"] = "echo_rhythm_invite"
            return f"[SFX:happy_cheer] 哈哈听到宝宝啦！ [SFX:{sfx_id}] 是{top['zh']}呀！跟小狐狸说：{top['zh']}！", meta
        return "[SFX:happy_cheer] 哈哈好开心呀！来，拍拍手！", meta

    # 5. Branch C: Silence timeout (3s quiet listening) -> cheerful Dora self-reveal & move forward!
    if signal == "silence_timeout":
        if top:
            sfx_id = top.get("sfx") or "door_knock"
            meta["move"] = "sound_ostension" if top["current_stage"] == "unseen" else "dora_call_pause"
            return f"[SFX:door_knock] 噔噔！开门喽！ [SFX:{sfx_id}] 原来是{top['zh']}呀！你好，{top['zh']}！", meta
        return "[SFX:clap_beat] 啪啪啪！和Sparky一起拍拍手吧！", meta

    # 6. Normal turn progression on top audible target
    if top:
        sfx_id = top.get("sfx") or "chime_hello"
        st = top["current_stage"]
        if st == "unseen":
            meta["move"] = "sound_ostension"
            hook = top.get("hook") or f"[SFX:{sfx_id}] {top['zh']}！"
            return f"{hook} 听，{top['zh']}来啦！", meta
        if st == "exposed":
            meta["move"] = "dora_call_pause"
            return f"[SFX:door_knock] 笃笃笃！ [SFX:{sfx_id}] 咦？是谁呀？", meta
        meta["move"] = "peekaboo_sound_guess"
        return f"[SFX:{sfx_id}] 竖起小耳朵！这是谁的声音呀？", meta

    return "[SFX:clap_beat] 哇，真好玩！拍拍小手！", meta
