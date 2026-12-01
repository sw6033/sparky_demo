"""Dual-Core Pedagogical Engine: BilingualBridgeCore (5-8y) & AudioImmersionCore (2-5y dual-tier screenless)."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from . import mastery, sfx
from .curriculum import Curriculum, ROOT


CORE_BRIDGE = "bilingual_bridge"
CORE_IMMERSION = "audio_immersion"
VALID_CORES = (CORE_BRIDGE, CORE_IMMERSION)

TIER_AUTO = "auto"
TIER_SPROUT = "sprout"      # 2 - 3.5yo: Motherese reduplication + peekaboo sound play
TIER_EXPLORER = "explorer"  # 3.5 - 5yo: Pure-Mandarin mini-story quests + TPR body games
VALID_IMMERSION_TIERS = (TIER_AUTO, TIER_SPROUT, TIER_EXPLORER)

DISTRESS_RE = re.compile(
    r"(?:\b(?:hurt|scared|afraid|crying|mommy|mama|daddy|papa|help\s+me|ouch)\b|好痛|好疼|害怕|哭|找妈妈|找爸爸|救命)",
    re.IGNORECASE,
)
CJK_EXTRACT_RE = re.compile(r"[\u3400-\u9fff]+")

ONOMATOPOEIA_ALIASES = frozenset({
    "汪汪", "喵", "喵喵", "啊呜", "咕噜", "咕噜咕噜", "啪啪", "啪啪啪", "吼", "呼噜",
})

# High-frequency Mandarin characters emitted by ASR when 2-5yo toddlers mispronounce syllabus words
# (covering retroflex fronting zh/ch/sh->z/c/s, velar fronting g/k->d/t, nasal merging ing/in & ong/on, and homophones)
CHAR_PINYIN_MAP: dict[str, str] = {
    # Greetings & social rituals
    "你": "ni", "泥": "ni", "尼": "ni", "拟": "ni", "里": "li", "礼": "li",
    "好": "hao", "号": "hao", "浩": "hao", "豪": "hao",
    "再": "zai", "在": "zai", "载": "zai", "崽": "zai",
    "见": "jian", "件": "jian", "间": "jian", "尖": "jian", "健": "jian",
    "拜": "bai", "白": "bai", "百": "bai", "摆": "bai",
    "谢": "xie", "写": "xie", "鞋": "xie", "些": "xie", "蟹": "xie", "姐": "jie",
    "我": "wo", "窝": "wo", "握": "wo", "是": "shi", "四": "si", "十": "shi",
    # Animals
    "小": "xiao", "晓": "xiao", "笑": "xiao", "少": "shao", "校": "xiao",
    "大": "da", "打": "da", "答": "da",
    "狗": "gou", "够": "gou", "勾": "gou", "沟": "gou", "斗": "dou", "豆": "dou", "兜": "dou", "头": "tou",
    "猫": "mao", "毛": "mao", "帽": "mao", "苗": "miao", "妙": "miao", "咪": "mi", "米": "mi",
    "恐": "kong", "孔": "kong", "空": "kong", "控": "kong", "桶": "tong", "统": "tong", "痛": "tong", "童": "tong",
    "龙": "long", "笼": "long", "隆": "long", "聋": "long", "弄": "nong", "浓": "nong",
    # Food & drink
    "苹": "ping", "平": "ping", "品": "pin", "瓶": "ping", "拼": "pin", "频": "pin",
    "果": "guo", "国": "guo", "锅": "guo", "过": "guo", "朵": "duo", "多": "duo", "躲": "duo",
    "喝": "he", "禾": "he", "河": "he", "合": "he", "盒": "he", "科": "ke",
    "水": "shui", "岁": "sui", "碎": "sui", "睡": "shui", "谁": "shui", "随": "sui",
    "还": "hai", "海": "hai", "孩": "hai", "害": "hai",
    "要": "yao", "药": "yao", "咬": "yao", "摇": "yao",
    "吃": "chi", "次": "ci", "词": "ci", "池": "chi", "齿": "chi",
    # Body rhythm & bedtime
    "拍": "pai", "排": "pai", "牌": "pai", "派": "pai", "啪": "pa",
    "手": "shou", "守": "shou", "首": "shou", "受": "shou", "搜": "sou", "走": "zou",
    "跳": "tiao", "掉": "diao", "挑": "tiao", "条": "tiao", "调": "tiao", "鸟": "niao",
    "一": "yi", "以": "yi", "衣": "yi", "姨": "yi",
    "觉": "jiao", "叫": "jiao", "脚": "jiao", "教": "jiao", "交": "jiao",
    "晚": "wan", "碗": "wan", "玩": "wan", "安": "an", "按": "an",
    "喜": "xi", "洗": "xi", "欢": "huan", "换": "huan",
}


def _strip_tones(pinyin_text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFD", pinyin_text.lower())
    ascii_only = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return [tok for tok in re.findall(r"[a-z]+", ascii_only) if tok]


def _toddler_phonetic_key(syllable: str, allow_velar_fronting: bool = True) -> str:
    """Normalize common 2-5y Mandarin developmental substitutions into a shared phonetic skeleton."""
    s = syllable.lower().strip()
    # 1. Retroflex -> alveolar fronting (zh/ch/sh -> z/c/s)
    if s.startswith(("zh", "ch", "sh")):
        s = s[0] + s[2:]
    # 2. Lateral/nasal initial merge (n <-> l)
    if s.startswith("l"):
        s = "n" + s[1:]
    # 3. Velar fronting (g -> d, k -> t): classic toddler '小狗 -> 小豆', '恐龙 -> 桶龙', '果果 -> 朵朵'
    if allow_velar_fronting:
        if s.startswith("g"):
            s = "d" + s[1:]
        elif s.startswith("k"):
            s = "t" + s[1:]
    # 4. Posterior/anterior nasal rhyme merging (ing->in, eng->en, ong->on, ang->an)
    for src, dst in (("ing", "in"), ("eng", "en"), ("ong", "on"), ("ang", "an")):
        if s.endswith(src):
            s = s[: -len(src)] + dst
            break
    # 5. Labial rounding simplification (uo -> o when preceded by d/t/g/k: guo/duo -> do)
    if s in {"duo", "guo"}:
        s = "do"
    return s


def _text_to_toddler_keys(text: str) -> list[str] | None:
    cjk = "".join(CJK_EXTRACT_RE.findall(text))
    if not cjk or len(cjk) > 8:
        return None
    syllables: list[str] = []
    for ch in cjk:
        py = CHAR_PINYIN_MAP.get(ch)
        if not py:
            return None
        syllables.append(_toddler_phonetic_key(py))
    return syllables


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


def normalize_immersion_tier(tier: str | None) -> str:
    return tier if tier in VALID_IMMERSION_TIERS else TIER_AUTO


def is_distress_utterance(text: str) -> bool:
    return bool(text and DISTRESS_RE.search(text))


def should_promote_asr_to_babble(text: str) -> bool:
    """Rescue empty or non-Chinese ASR hallucinations on toddler vocalizations into joyful babble."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    if is_distress_utterance(stripped):
        return False
    # If zero Chinese characters were recognized in a pure-Mandarin toddler turn (e.g. ASR hallucinated 'oh', 'go', 'you', '...')
    if not CJK_EXTRACT_RE.search(stripped):
        return True
    return False


def resolve_immersion_tier(curriculum: Curriculum, profile_state: dict, user_text: str = "", signal: str = "speech") -> str:
    """Resolve effective Core B sub-tier: `sprout` (2-3.5y Motherese) vs `explorer` (3.5-5y Story/TPR)."""
    configured = normalize_immersion_tier(profile_state.get("immersion_tier"))
    if configured in {TIER_SPROUT, TIER_EXPLORER}:
        return configured

    session = profile_state.get("active_session") or {}
    if session.get("auto_explorer_unlocked"):
        return TIER_EXPLORER

    # Auto-promote to Explorer if Unit 1 is completed OR child speaks full 6+ char Mandarin sentences
    ledger = profile_state.get("mastery_ledger") or {}
    u1 = curriculum.unit("im1_knock_animals")
    if u1 and mastery.unit_completed(curriculum, u1, ledger):
        return TIER_EXPLORER

    if signal == "speech" and user_text and not user_text.strip().startswith("["):
        cjk_len = sum(len(chunk) for chunk in CJK_EXTRACT_RE.findall(user_text))
        if cjk_len >= 6:
            return TIER_EXPLORER
    return TIER_SPROUT


def match_immersion_target(
    curriculum: Curriculum,
    text: str,
    context_target_ids: list[str] | None = None,
) -> list[tuple[dict, str]]:
    """Match toddler speech against Mandarin targets, baby-talk aliases, AND fuzzy toddler phonetics."""
    if not text or not text.strip() or text.strip().startswith("["):
        return []
    clean = text.strip().lower()
    hits: list[tuple[dict, str]] = []
    seen_ids: set[str] = set()

    # Pass 1: Exact canonical Mandarin target or registered baby-talk/onomatopoeia alias
    stripped_single = re.sub(r"[，。！？、,.!?;:：；~～\s]+", "", clean)
    for tid, spec in curriculum.targets.items():
        if mastery.target_appears_in_text(spec, text):
            hits.append((spec, "word"))
            seen_ids.add(tid)
            continue
        for alias in spec.get("aliases") or []:
            al = str(alias).strip().lower()
            if not al:
                continue
            # Single-character aliases (e.g. '狗', '龙', '水', '要', '吼') only match standalone 1-char holophrases,
            # preventing false substring hits inside '不要' or mispronounced compounds like '桶龙'!
            matched = (stripped_single == al) if len(al) == 1 else (al in clean)
            if matched:
                kind = "onomatopoeia" if al in ONOMATOPOEIA_ALIASES else "word"
                hits.append((spec, kind))
                seen_ids.add(tid)
                break

    if hits:
        return hits

    # Pass 2: Toddler Fuzzy Phonetic Skeleton Match (e.g. '小斗'->'小狗', '平果'/'品朵'->'苹果', '桶龙'->'恐龙', '喝岁'->'喝水')
    spoken_keys = _text_to_toddler_keys(text)
    if not spoken_keys or len(spoken_keys) < 2:
        return []

    spoken_str = " ".join(spoken_keys)
    prioritized_specs = sorted(
        curriculum.targets.values(),
        key=lambda sp: (0 if context_target_ids and sp["id"] in context_target_ids else 1),
    )
    for spec in prioritized_specs:
        if spec["id"] in seen_ids or spec["kind"] != "vocab":
            continue
        target_py_tokens = [_toddler_phonetic_key(tok) for tok in _strip_tones(spec["pinyin"])]
        candidate_key_seqs = [target_py_tokens]
        # Also include 2+ char aliases (e.g. '狗狗' -> 'dou dou', '果果' -> 'do do')
        for alias in spec.get("aliases") or []:
            if alias not in ONOMATOPOEIA_ALIASES:
                alias_keys = _text_to_toddler_keys(alias)
                if alias_keys and len(alias_keys) >= 2:
                    candidate_key_seqs.append(alias_keys)

        for seq in candidate_key_seqs:
            if len(seq) < 2:
                continue
            seq_str = " ".join(seq)
            if seq_str in spoken_str:
                hits.append((spec, "fuzzy"))
                seen_ids.add(spec["id"])
                break

    return hits


def compute_immersion_focus(
    curriculum: Curriculum,
    profile_state: dict,
    user_text: str = "",
    signal: str = "speech",
) -> dict:
    """Compute per-turn focus for Core B (2-5y dual-tier screenless immersion + 2-turn carousel)."""
    rhythm = curriculum.pedagogy["session_rhythm"]
    ladder = curriculum.pedagogy["mastery_ladder"]
    ledger: dict = profile_state.setdefault("mastery_ledger", {})
    session: dict = profile_state["active_session"]
    turn_idx = session.get("turn_count", 0)
    session_num = session.get("session_num", 1)
    cooldown_until = session.get("cooldown_until_turn", 0)
    new_introduced: list[str] = session.get("new_targets_introduced", [])

    tier = resolve_immersion_tier(curriculum, profile_state, user_text, signal=signal)
    tier_cfg = (rhythm.get("tiers") or {}).get(tier) or {}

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
    max_dwell = rhythm.get("max_dwell_turns_per_target", 2)

    dwell_state = session.get("immersion_dwell") or {}
    dwell_tid = dwell_state.get("target_id")
    dwell_turns = int(dwell_state.get("turns", 0)) if dwell_tid else 0

    def _fmt(spec: dict) -> dict:
        st = ledger.get(spec["id"], {}).get("stage", "unseen")
        stage_cfg = ladder[st]
        hook = (spec.get("explorer_hook") or spec.get("hook")) if tier == TIER_EXPLORER else spec.get("hook")
        return {
            "id": spec["id"],
            "kind": spec["kind"],
            "zh": spec["zh"],
            "pinyin": spec["pinyin"],
            "en": spec["en"],
            "emoji": spec["emoji"],
            "sfx": spec.get("sfx") or "chime_hello",
            "aliases": spec.get("aliases", []),
            "hook": hook,
            "examples": spec.get("examples", [])[:2],
            "current_stage": st,
            "allowed_moves": stage_cfg["allowed_moves"],
            "stage_goal": stage_cfg["goal"],
        }

    primary_targets: list[dict] = []
    recast_hint: dict | None = None
    carousel_beat = "scene_setup"
    transition_from: str | None = None

    unit_target_ids = [v["id"] for v in active_unit["vocabulary"]] + [p["id"] for p in active_unit["patterns"]]
    context_ids = ([dwell_tid] if dwell_tid else []) + unit_target_ids

    if rhythm_mode == "immersion_carousel":
        spoken_hits = match_immersion_target(curriculum, user_text, context_target_ids=context_ids) if signal == "speech" else []
        if spoken_hits:
            for spec, hit_kind in spoken_hits[:2]:
                primary_targets.append(_fmt(spec))
                if hit_kind == "fuzzy" and recast_hint is None:
                    recast_hint = {
                        "target_id": spec["id"],
                        "heard_asr": user_text.strip(),
                        "standard_zh": spec["zh"],
                        "pinyin": spec["pinyin"],
                    }
            carousel_beat = "celebrate_and_expand"
        else:
            rotate_away_id = dwell_tid if (dwell_tid and dwell_turns >= max_dwell) else None
            visited_ids: set[str] = set(session.get("immersion_visited") or [])
            candidates = [*active_unit["vocabulary"], *active_unit["patterns"]]
            if rotate_away_id:
                # When rotating scenes after 2 turns, prefer concrete unit targets not yet featured as lead scene!
                order_map = {"unseen": 0, "exposed": 1, "scaffolded": 2, "practiced": 3, "mastered": 4}
                sorted_cands = sorted(
                    candidates,
                    key=lambda it: (
                        1 if it["id"] == rotate_away_id else 0,
                        1 if it["id"] in visited_ids else 0,
                        order_map.get(ledger.get(it["id"], {}).get("stage", "unseen"), 5),
                    ),
                )
            else:
                # Keep dwelling on current lead target if in-progress, else pick next unmastered target
                order_map = {"exposed": 0, "scaffolded": 1, "unseen": 2, "practiced": 3, "mastered": 4}
                sorted_cands = sorted(
                    candidates,
                    key=lambda it: (
                        0 if (dwell_tid and it["id"] == dwell_tid) else 1,
                        order_map.get(ledger.get(it["id"], {}).get("stage", "unseen"), 5),
                    ),
                )
            for item in sorted_cands:
                st = ledger.get(item["id"], {}).get("stage", "unseen")
                if st == "mastered":
                    continue
                if st == "unseen" and budget_left <= 0 and item["id"] not in new_introduced:
                    # Exception: allow rotating to 1 fresh item if rotating away from a dwelled target so carousel never stalls!
                    if not rotate_away_id or primary_targets:
                        continue
                primary_targets.append(_fmt(curriculum.target(item["id"])))
                if len(primary_targets) >= 2:
                    break

            top_id = primary_targets[0]["id"] if primary_targets else None
            if rotate_away_id and top_id and top_id != rotate_away_id:
                carousel_beat = "scene_transition"
                prev_spec = curriculum.target(rotate_away_id)
                transition_from = prev_spec["zh"] if prev_spec else None
            elif top_id and top_id == dwell_tid and dwell_turns >= 1:
                carousel_beat = "interactive_invite"
            else:
                carousel_beat = "scene_setup"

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
        "immersion_tier": tier,
        "immersion_tier_label": tier_cfg.get("label", tier),
        "max_clause_chars": tier_cfg.get("max_clause_chars", rhythm.get("max_clause_chars", 10)),
        "screenless": True,
        "input_signal": signal,
        "carousel_beat": carousel_beat,
        "transition_from": transition_from,
        "recast_hint": recast_hint,
        "session_num": session_num,
        "turn_index": turn_idx + 1,
        "language_mode": "chinese",
        "rhythm_mode": rhythm_mode,
        "silence_wait_ms": tier_cfg.get("silence_wait_ms", rhythm.get("silence_wait_ms", 2800)),
        "vad_endpoint_ms": tier_cfg.get("vad_endpoint_ms", rhythm.get("vad_endpoint_ms", 1350)),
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
    """Deterministically ensure toddler speech, fuzzy pinyin, alias, or babble hits update `meta['observations']`."""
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
    context_ids = [t["id"] for t in targets]

    if signal == "speech" and user_text.strip() and not is_distress_utterance(user_text):
        for spec, hit_kind in match_immersion_target(curriculum, user_text, context_target_ids=context_ids)[:2]:
            if spec["id"] in recorded_active:
                continue
            st = next((t["current_stage"] for t in targets if t["id"] == spec["id"]), "exposed")
            if hit_kind == "onomatopoeia":
                outcome = "imitated"
            elif hit_kind == "fuzzy":
                outcome = "imitated" if st in {"unseen", "exposed"} else "scaffolded_use"
                out["fuzzy_recast"] = {"heard": user_text.strip(), "target_id": spec["id"], "zh": spec["zh"]}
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
    """Deterministic Dora-style 3-way & 2-tier engine for Core B (sprout 2-3.5y & explorer 3.5-5y)."""
    focus = turn_ctx["focus"]
    tier = focus.get("immersion_tier", TIER_SPROUT)
    signal = focus.get("input_signal", "speech")
    beat = focus.get("carousel_beat", "scene_setup")
    transition_from = focus.get("transition_from")
    targets = focus.get("primary_targets") or []
    top = targets[0] if targets else None
    context_ids = [t["id"] for t in targets]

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
        return "[SFX:chime_bye] 抱抱宝宝，不怕不怕，我们快找妈妈抱抱好不好？", meta

    # 2. Decline / tired -> soothing lullaby pause
    if focus["rhythm_mode"] == "cooldown_companionship":
        meta["move"] = "cooldown"
        meta["observations"].append({"target_id": "general", "outcome": "declined"})
        if tier == TIER_EXPLORER:
            return "[SFX:gentle_snore] 好呀，探险小队长累啦，靠着小狐狸休息一会儿吧。", meta
        return "[SFX:gentle_snore] 好哒，宝宝歇一歇，嘘，抱抱小狐狸。", meta

    # 3. Branch A: Speech hit (exact word, baby-talk alias, or fuzzy toddler pronunciation!)
    if signal == "speech" and user_text.strip():
        hits = match_immersion_target(curriculum, user_text, context_target_ids=context_ids)
        if hits:
            spec, hit_kind = hits[0]
            st = next((t["current_stage"] for t in targets if t["id"] == spec["id"]), "exposed")
            if hit_kind == "onomatopoeia":
                outcome = "imitated"
            elif hit_kind == "fuzzy":
                outcome = "imitated" if st in {"unseen", "exposed"} else "scaffolded_use"
            elif st in {"scaffolded", "practiced", "mastered"}:
                outcome = "spontaneous_use"
            else:
                outcome = "scaffolded_use"

            meta["observations"].append({"target_id": spec["id"], "outcome": outcome})
            sfx_id = spec.get("sfx") or "happy_cheer"
            if hit_kind == "fuzzy":
                meta["move"] = "echo_rhythm_invite"
                if tier == TIER_EXPLORER:
                    return f"[SFX:happy_cheer] 哇，答对啦！ [SFX:{sfx_id}] 就是{spec['zh']}！来，我们跟{spec['zh']}一起出发吧！", meta
                return f"[SFX:happy_cheer] 哇，说对啦！ [SFX:{sfx_id}] 是{spec['zh']}！真棒，{spec['zh']}！", meta

            if tier == TIER_EXPLORER:
                meta["move"] = "story_choice_mission"
                return f"[SFX:happy_cheer] 太厉害啦！ [SFX:{sfx_id}] {spec['zh']}开心得转圈圈啦！接下来你想跟{spec['zh']}拍拍手，还是去寻宝呀？", meta
            meta["move"] = "echo_rhythm_invite"
            return f"[SFX:happy_cheer] 哇，真棒！ [SFX:{sfx_id}] {spec['zh']}！你好，{spec['zh']}！", meta

    # 4. Carousel Beat 3: Scene Transition after 2 consecutive turns on previous target!
    if beat == "scene_transition" and top and transition_from:
        sfx_id = top.get("sfx") or "door_knock"
        hook = top.get("hook") or f"[SFX:{sfx_id}] {top['zh']}！"
        if tier == TIER_EXPLORER:
            meta["move"] = "story_choice_mission"
            return f"[SFX:happy_cheer] {transition_from}挥挥手去花园玩啦！ {hook}", meta
        meta["move"] = "sound_ostension"
        if top["id"] in {"voc_nihao", "voc_zaijian", "voc_thanks", "voc_more"}:
            return f"[SFX:happy_cheer] {transition_from}去玩喽！ {hook}", meta
        return f"[SFX:happy_cheer] {transition_from}去玩喽！ [SFX:door_knock] 笃笃！ [SFX:{sfx_id}] 哇，换{top['zh']}来啦！", meta

    # 5. Branch B: Babble / giggle / clap vocal energy -> NEVER say "没听清"!
    if signal == "babble":
        if top:
            sfx_id = top.get("sfx") or "happy_cheer"
            if top["current_stage"] in {"exposed", "scaffolded"}:
                meta["observations"].append({"target_id": top["id"], "outcome": "comprehended"})
            if tier == TIER_EXPLORER:
                meta["move"] = "story_choice_mission"
                return f"[SFX:happy_cheer] 哈哈听到你的笑声暗号啦！ [SFX:{sfx_id}] {top['zh']}收到信号喽，快大声喊出{top['zh']}吧！", meta
            meta["move"] = "echo_rhythm_invite"
            return f"[SFX:happy_cheer] 哈哈听到宝宝啦！ [SFX:{sfx_id}] 是{top['zh']}呀！跟小狐狸说：{top['zh']}！", meta
        return "[SFX:happy_cheer] 哈哈好开心呀！来，拍拍手！", meta

    # 6. Branch C: Silence timeout (3s quiet listening) -> cheerful Dora self-reveal!
    if signal == "silence_timeout":
        if top:
            sfx_id = top.get("sfx") or "door_knock"
            if tier == TIER_EXPLORER:
                meta["move"] = "story_choice_mission"
                return f"[SFX:door_knock] 噔噔，揭晓谜底喽！ [SFX:{sfx_id}] 躲在门后的就是{top['zh']}！我们一起对它说你好，{top['zh']}！", meta
            meta["move"] = "sound_ostension" if top["current_stage"] == "unseen" else "dora_call_pause"
            return f"[SFX:door_knock] 噔噔！开门喽！ [SFX:{sfx_id}] 原来是{top['zh']}呀！你好，{top['zh']}！", meta
        return "[SFX:clap_beat] 啪啪啪！和Sparky一起拍拍手吧！", meta

    # 7. Normal turn progression on top audible target
    if top:
        sfx_id = top.get("sfx") or "chime_hello"
        st = top["current_stage"]
        if tier == TIER_EXPLORER:
            if st == "unseen":
                meta["move"] = "story_choice_mission"
                return top.get("hook") or f"[SFX:{sfx_id}] 听，{top['zh']}闪亮登场啦！", meta
            meta["move"] = "tpr_action_quest"
            return f"[SFX:{sfx_id}] 小探险家竖起耳朵听！刚才是{top['zh']}发出的声音对不对？快拍两下手回答我吧！", meta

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
