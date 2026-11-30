"""Four-layer companion memory, sleep-time Dreaming consolidation, coach playbook & tombstones."""
from __future__ import annotations

from copy import deepcopy
import re
import uuid


MAX_CORE_PROFILE = 6
MAX_ACTIVE_THREADS = 2
MAX_RECENT_EPISODES = 2
MAX_ARCHIVED_EPISODES = 6
MAX_COACH_PLAYBOOK = 3
MAX_ASR_BOOST_WORDS = 4
MAX_CANDIDATE_NOTES = 24
MAX_RETRACTIONS = 64
THREAD_STALE_SESSIONS = 3
SNAPSHOT_CHAR_BUDGET = 950  # ~240-270 tokens ceiling for Layer-4 always-loaded context

TEACHING_MOVES = (
    "either_or_choice",
    "cloze_starter",
    "situational_invite",
    "playlet_turn",
    "recast_expand",
    "expose_in_context",
)
POSITIVE_OUTCOMES = {"comprehended", "imitated", "scaffolded_use", "spontaneous_use"}

# Module 4: Deterministic child-privacy PII filters (phone, email, street address, full school name)
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[-\s.]?)?(?:\b1[3-9]\d{9}\b|\b\d{3}[-\s.]\d{3,4}[-\s.]\d{4}\b)")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
EN_ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+[A-Za-z0-9.\s]{2,30}\b(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct)\b",
    re.IGNORECASE,
)
ZH_ADDRESS_RE = re.compile(r"[\u4e00-\u9fff]{2,10}(?:省|市|区|县)[\u4e00-\u9fff0-9]{2,20}(?:路|街|巷|弄|号|小区|单元|室)")
SCHOOL_RE = re.compile(
    r"(?:\b[A-Z][A-Za-z]+\s+(?:Elementary|Primary)\s+School\b|[\u4e00-\u9fff]{2,12}(?:小学|幼儿园|实验学校|国际学校|附属学校))"
)

ROLEPLAY_UTTERANCE_RE = re.compile(
    r"\b(?:let'?s\s+pretend|pretend\s+i(?:'m|\s+am)|i\s+am\s+captain\b|i(?:'m|\s+am)\s+a\s+(?:space\s+pirate|dragon\s+king|robot\s+alien))",
    re.IGNORECASE,
)
CORRECTION_NOT_RE = re.compile(
    r"(?:meant\s+(?:that\s+)?(.+?),\s*not\s+([A-Za-z0-9\u4e00-\u9fff'_-]{2,30})|is\s+(?:named\s+)?([A-Za-z0-9\u4e00-\u9fff'_-]{2,24}),\s*not\s+([A-Za-z0-9\u4e00-\u9fff'_-]{2,24}))",
    re.IGNORECASE,
)
NAMED_SLOT_RE = re.compile(r"(.{2,40}?\bis\s+named)\s+([A-Za-z0-9\u4e00-\u9fff'_-]{2,24})\b", re.IGNORECASE)
DURABLE_TRAIT_RE = re.compile(
    r"\b(?:named|pet|dog|puppy|cat|kitty|fox|plush|toy|love|loves|favorite|favourite|obsessed|always|brother|sister)\b",
    re.IGNORECASE,
)
TRANSIENT_TRIVIA_RE = re.compile(
    r"\b(?:for\s+(?:lunch|breakfast|dinner)|ate\s+|drank\s+|saw\s+a\s+cloud|weather\s+is|wore\s+my|went\s+to\s+bed)\b",
    re.IGNORECASE,
)
CJK_WORD_RE = re.compile(r"[\u3400-\u9fff]{1,8}")

STOPWORDS = {
    "the", "and", "for", "that", "with", "this", "from", "have", "has", "had", "was", "were",
    "are", "you", "your", "his", "her", "their", "our", "about", "ask", "whether", "next",
    "time", "today", "last", "went", "any", "new", "shared", "likes", "loves", "built", "made",
    "into", "what", "how", "when", "where", "who", "did", "does", "still", "very", "really",
}


def _short_id(prefix: str = "m") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def initial_memory(child_name: str = "") -> dict:
    return {
        "schema_version": 2,
        "snapshot_version": 0,
        "child_name": child_name.strip(),
        "core_profile": [],        # Layer 3/4 durable identity, pets/toys, core interests (max 6)
        "superseded_facts": [],    # Historical audit of replaced/corrected facts
        "candidate_notes": [],     # Layer 2 in-session scratch notes awaiting Dreaming review
        "active_threads": [],      # Layer 3/4 unresolved follow-up threads (max 2)
        "resolved_threads": [],    # Closed or stale threads so Sparky doesn't repeat them
        "episodic_summaries": [],  # Layer 3 session archive (last 6 kept; last 2 injected)
        "coach_playbook": [],      # Module 3 child-specific scaffolding & topic-bridge hints (max 3)
        "asr_boost_words": [],     # Module 3 child-specific Mandarin hotwords (max 4)
        "learner_stats": {},       # Module 3 aggregated per-move response rates
        "retractions": [],         # Module 4 deletion tombstones preventing Dreaming resurrection
        "prebaked_next_opening": None,  # Module 2 pre-generated opening for 0ms next-session start
        "facts": [],               # Synchronized public projection for Inspector UI compatibility
    }


def ensure_memory_schema(memory: dict | None) -> dict:
    """Transparently upgrade legacy POC v2 memory dicts to the 4-layer schema."""
    base = initial_memory((memory or {}).get("child_name", "") if isinstance(memory, dict) else "")
    if not isinstance(memory, dict):
        return base

    had_v2 = memory.get("schema_version") == 2
    for key in base:
        if key in memory and memory[key] is not None:
            base[key] = memory[key]

    # Migrate legacy `facts` into `core_profile` if upgrading from schema v1
    if not had_v2 and memory.get("facts") and not base["core_profile"]:
        for item in memory.get("facts", []):
            if not isinstance(item, dict) or not str(item.get("text", "")).strip():
                continue
            text = str(item["text"]).strip()
            if contains_sensitive_pii(text) or is_retracted(text, base["retractions"]):
                continue
            base["core_profile"].append({
                "id": str(item.get("id") or _short_id("core")),
                "text": text[:120],
                "session": int(item.get("session", 1)),
                "origin": item.get("origin", "seed"),
                "source_turn_ids": list(item.get("source_turn_ids") or ["seed"]),
                "status": "active",
            })
        base["core_profile"] = base["core_profile"][-MAX_CORE_PROFILE:]

    # Migrate legacy open_threads from the latest episodic summary if upgrading from schema v1
    if not had_v2 and not base["active_threads"] and base["episodic_summaries"]:
        last_ep = base["episodic_summaries"][-1]
        ep_session = int(last_ep.get("session_num", 1))
        for th in (last_ep.get("open_threads") or [])[:MAX_ACTIVE_THREADS]:
            th_text = str(th).strip()
            if th_text and not is_retracted(th_text, base["retractions"]):
                base["active_threads"].append({
                    "id": _short_id("thr"),
                    "text": th_text[:120],
                    "created_session": ep_session,
                    "source_turn_ids": ["seed"],
                    "status": "open",
                })

    base["schema_version"] = 2
    sync_public_facts_projection(base)
    return base


def contains_sensitive_pii(text: str) -> bool:
    """Return True if text contains home address, phone number, email, or full school name."""
    if not text:
        return False
    return bool(
        PHONE_RE.search(text)
        or EMAIL_RE.search(text)
        or EN_ADDRESS_RE.search(text)
        or ZH_ADDRESS_RE.search(text)
        or SCHOOL_RE.search(text)
    )


def _extract_keywords(text: str) -> list[str]:
    en_tokens = [
        tok for tok in re.findall(r"[a-zA-Z]{3,}", text.casefold())
        if tok not in STOPWORDS
    ]
    zh_tokens = CJK_WORD_RE.findall(text)
    seen: list[str] = []
    for tok in [*en_tokens, *zh_tokens]:
        if tok not in seen:
            seen.append(tok)
    return seen[:8]


def is_retracted(text: str, retractions: list[dict]) -> bool:
    """Check whether candidate text hits any deletion tombstone in `retractions`."""
    clean = (text or "").strip().casefold()
    if not clean or not retractions:
        return False
    cand_tokens = set(_extract_keywords(text))
    for tomb in retractions:
        tomb_text = str(tomb.get("text", "")).strip().casefold()
        if not tomb_text:
            continue
        if tomb_text in clean or clean in tomb_text:
            return True
        tomb_kw = [k.casefold() for k in (tomb.get("keywords") or []) if len(k) >= 4 or CJK_WORD_RE.fullmatch(k)]
        if tomb_kw:
            # Require high specificity match so deleting "treehouse in Maple Park" blocks "treehouse" / "Maple Park"
            # without blocking generic single words.
            if len(tomb_kw) == 1 and tomb_kw[0] in cand_tokens:
                return True
            if len(tomb_kw) >= 2 and sum(1 for k in tomb_kw if k in clean or k in cand_tokens) >= min(2, len(tomb_kw)):
                return True
    return False


def sync_public_facts_projection(memory: dict) -> list[dict]:
    """Synchronize `memory['facts']` for Inspector UI (active core_profile + pending candidate_notes)."""
    projected: list[dict] = []
    seen_norm: set[str] = set()
    for item in memory.get("core_profile", []):
        if item.get("status", "active") != "active":
            continue
        norm = item["text"].strip().casefold()
        if norm in seen_norm or is_retracted(item["text"], memory.get("retractions", [])):
            continue
        seen_norm.add(norm)
        projected.append({
            "id": item["id"],
            "text": item["text"],
            "session": item.get("session", 1),
            "layer": "core_profile",
        })
    for cand in memory.get("candidate_notes", []):
        if cand.get("status", "pending") != "pending":
            continue
        norm = cand["text"].strip().casefold()
        if norm in seen_norm or is_retracted(cand["text"], memory.get("retractions", [])):
            continue
        seen_norm.add(norm)
        projected.append({
            "id": cand["id"],
            "text": cand["text"],
            "session": cand.get("session", 1),
            "layer": "candidate_note",
        })
    memory["facts"] = projected[-16:]
    return memory["facts"]


def apply_memory_notes(
    memory: dict,
    meta: dict,
    session_num: int,
    turn_id: str | None = None,
    user_text: str = "",
    in_playlet: bool = False,
) -> list[dict]:
    """Layer 2 intake: stage live META notes into `candidate_notes` without polluting Layer 4."""
    ensure_memory_schema(memory)
    added: list[dict] = []

    discovered_name = meta.get("child_name")
    if isinstance(discovered_name, str) and 1 <= len(discovered_name.strip()) <= 24:
        clean_name = discovered_name.strip()
        if clean_name.lower() not in {"sparky", "unknown", "child", "kid"} and not contains_sensitive_pii(clean_name):
            memory["child_name"] = clean_name

    notes = meta.get("memory_notes")
    if not isinstance(notes, list):
        return added

    existing_norm = {
        x["text"].strip().casefold()
        for x in [*memory.get("core_profile", []), *memory.get("candidate_notes", [])]
        if x.get("status", "active") in {"active", "pending"}
    }
    roleplay_flag = bool(in_playlet or meta.get("move") == "playlet_turn" or ROLEPLAY_UTTERANCE_RE.search(user_text or ""))

    for note in notes[:3]:
        text = (
            str(note).strip()
            if isinstance(note, (str, int))
            else str(note.get("text", "")).strip()
            if isinstance(note, dict)
            else ""
        )
        if not text or len(text) > 120:
            continue
        if text.casefold() in existing_norm:
            continue
        if contains_sensitive_pii(text) or is_retracted(text, memory.get("retractions", [])):
            continue
        existing_norm.add(text.casefold())
        item = {
            "id": _short_id("cand"),
            "text": text,
            "session": session_num,
            "turn_id": turn_id,
            "in_playlet": roleplay_flag,
            "status": "pending",
        }
        memory["candidate_notes"].append(item)
        added.append(item)

    memory["candidate_notes"] = memory["candidate_notes"][-MAX_CANDIDATE_NOTES:]
    if added:
        # New live interaction invalidates any stale pre-baked opening until next Dream pass
        memory["prebaked_next_opening"] = None
    sync_public_facts_projection(memory)
    return added


def add_manual_fact(memory: dict, text: str, session_num: int) -> dict | None:
    """Directly add a parent/tester-entered fact to `core_profile` (with dedup & PII check)."""
    ensure_memory_schema(memory)
    clean = (text or "").strip()[:120]
    if not clean or contains_sensitive_pii(clean):
        return None

    # If the user explicitly re-adds an exact fact they previously deleted, lift that exact retraction
    memory["retractions"] = [
        r for r in memory.get("retractions", []) if str(r.get("text", "")).strip().casefold() != clean.casefold()
    ]

    existing_norm = {
        x["text"].strip().casefold()
        for x in [*memory.get("core_profile", []), *memory.get("candidate_notes", [])]
        if x.get("status", "active") in {"active", "pending"}
    }
    if clean.casefold() in existing_norm:
        sync_public_facts_projection(memory)
        return None

    item = {
        "id": _short_id("core"),
        "text": clean,
        "session": session_num,
        "origin": "manual",
        "source_turn_ids": ["manual"],
        "status": "active",
    }
    memory["core_profile"].append(item)
    memory["core_profile"] = _trim_core_profile(memory["core_profile"], MAX_CORE_PROFILE)
    memory["prebaked_next_opening"] = None
    sync_public_facts_projection(memory)
    return item


def retract_fact(memory: dict, identifier: str, session_num: int) -> dict | None:
    """Module 4: Remove fact from active memory AND write a deletion tombstone into `retractions`."""
    ensure_memory_schema(memory)
    target_text = None
    target_id = identifier.strip()
    if not target_id:
        return None

    kept_core = []
    for item in memory.get("core_profile", []):
        if item["id"] == target_id or item["text"].strip().casefold() == target_id.casefold():
            target_text = item["text"]
        else:
            kept_core.append(item)
    memory["core_profile"] = kept_core

    kept_cands = []
    for cand in memory.get("candidate_notes", []):
        if cand["id"] == target_id or cand["text"].strip().casefold() == target_id.casefold():
            target_text = target_text or cand["text"]
        else:
            kept_cands.append(cand)
    memory["candidate_notes"] = kept_cands

    if not target_text:
        sync_public_facts_projection(memory)
        return None

    tomb = {
        "id": target_id,
        "text": target_text,
        "keywords": _extract_keywords(target_text),
        "retracted_session": session_num,
    }
    memory["retractions"].append(tomb)
    memory["retractions"] = memory["retractions"][-MAX_RETRACTIONS:]

    # Scrub any matching active threads or pre-baked opening immediately
    still_open = []
    for th in memory.get("active_threads", []):
        if is_retracted(th["text"], [tomb]):
            resolved = {**th, "status": "retracted", "resolved_session": session_num}
            memory.setdefault("resolved_threads", []).append(resolved)
        else:
            still_open.append(th)
    memory["active_threads"] = still_open

    memory["prebaked_next_opening"] = None
    sync_public_facts_projection(memory)
    return tomb


def _core_item_priority(item: dict) -> int:
    """Return retention priority so durable identity/pets/manual facts are never evicted by transient notes."""
    if item.get("origin") in {"preset", "manual"}:
        return 2
    if DURABLE_TRAIT_RE.search(item.get("text", "")):
        return 2
    return 1


def _trim_core_profile(items: list[dict], limit: int = MAX_CORE_PROFILE) -> list[dict]:
    if len(items) <= limit:
        return items
    # Drop oldest low-priority items first; only drop oldest high-priority items if all exceed limit
    working = list(items)
    while len(working) > limit:
        low_idx = next((i for i, x in enumerate(working) if _core_item_priority(x) == 1), None)
        if low_idx is not None:
            working.pop(low_idx)
        else:
            working.pop(0)
    return working


def compute_learner_stats(all_turns: list[dict]) -> dict:
    """Module 3 (Python half): Deterministically aggregate per-move child uptake & decline rates."""
    ordered = sorted(all_turns, key=lambda t: (t.get("session_num", 0), t.get("turn_index", 0)))
    move_counts: dict[str, dict[str, float | int]] = {
        mv: {"prompts": 0, "uptakes": 0, "declines": 0, "uptake_rate": 0.0}
        for mv in TEACHING_MOVES
    }

    for idx, turn in enumerate(ordered):
        mv = str(turn.get("move") or "")
        if mv not in move_counts:
            continue
        # Evaluate how the child responded on the NEXT turn in the same session
        nxt = ordered[idx + 1] if idx + 1 < len(ordered) and ordered[idx + 1].get("session_num") == turn.get("session_num") else None
        if nxt is None:
            continue
        move_counts[mv]["prompts"] += 1
        nxt_meta = nxt.get("meta") or {}
        obs_list = nxt_meta.get("applied_observations") or nxt_meta.get("observations") or []
        outcomes = {str(o.get("effective_outcome") or o.get("outcome") or "") for o in obs_list if isinstance(o, dict)}
        if "declined" in outcomes or nxt.get("move") == "cooldown":
            move_counts[mv]["declines"] += 1
        elif outcomes & POSITIVE_OUTCOMES:
            move_counts[mv]["uptakes"] += 1

    active_stats = {}
    for mv, st in move_counts.items():
        if st["prompts"] > 0:
            st["uptake_rate"] = round(int(st["uptakes"]) / int(st["prompts"]), 2)
            active_stats[mv] = st
    return {"total_turns": len(ordered), "by_move": active_stats}


def derive_coach_playbook(
    learner_stats: dict,
    all_turns: list[dict],
    dream_hints: list[str] | None = None,
    retractions: list[dict] | None = None,
) -> list[str]:
    """Combine objective Python move stats with Dreamer hints into <= 3 concise coach playbook items."""
    retractions = retractions or []
    hints: list[str] = []
    by_move = (learner_stats or {}).get("by_move") or {}

    # 1. Data-driven scaffolding preference hint
    strong_moves = [
        mv for mv, s in sorted(by_move.items(), key=lambda kv: (-kv[1]["uptake_rate"], -kv[1]["uptakes"]))
        if s["prompts"] >= 1 and s["uptake_rate"] >= 0.6 and mv in {"either_or_choice", "cloze_starter", "playlet_turn", "situational_invite"}
    ]
    weak_moves = [
        mv for mv, s in by_move.items()
        if s["prompts"] >= 1 and (s["declines"] >= 1 or s["uptake_rate"] == 0.0) and mv in {"situational_invite", "playlet_turn", "either_or_choice", "cloze_starter"}
    ]
    if strong_moves and weak_moves and strong_moves[0] != weak_moves[0]:
        hints.append(
            f"Scaffold affinity: responds well to {strong_moves[0]}; go easy on {weak_moves[0]} unless warmed up."
        )
    elif strong_moves and by_move[strong_moves[0]]["prompts"] >= 2:
        hints.append(f"Scaffold affinity: {strong_moves[0]} reliably sparks Mandarin uptake ({int(by_move[strong_moves[0]]['uptake_rate'] * 100)}%).")

    # 2. Merge validated Dreamer hints (topic bridges / engagement observations)
    for raw in dream_hints or []:
        if not isinstance(raw, str):
            continue
        clean = raw.strip()[:110]
        if not clean or contains_sensitive_pii(clean) or is_retracted(clean, retractions):
            continue
        if clean.casefold() not in {h.casefold() for h in hints}:
            hints.append(clean)
        if len(hints) >= MAX_COACH_PLAYBOOK:
            break

    # 3. Offline fallback engagement bridge from excited child utterances if room remains
    if len(hints) < MAX_COACH_PLAYBOOK and len(all_turns) >= 3:
        excited = [
            t["user_text"].strip()
            for t in reversed(all_turns)
            if len((t.get("user_text") or "").split()) >= 6
            and t.get("move") != "cooldown"
            and not ROLEPLAY_UTTERANCE_RE.search(t.get("user_text") or "")
            and not contains_sensitive_pii(t.get("user_text") or "")
            and not is_retracted(t.get("user_text") or "", retractions)
        ]
        if excited:
            snippet = excited[0][:65]
            bridge_hint = f"High-interest chat anchor: {snippet}"
            if bridge_hint.casefold() not in {h.casefold() for h in hints}:
                hints.append(bridge_hint)

    return hints[:MAX_COACH_PLAYBOOK]


def _detect_offline_contradictions(
    core_profile: list[dict],
    session_turns: list[dict],
    pending_candidates: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Offline heuristic detector for explicit corrections like 'Scout, not Blue' or 'X is named Y'."""
    supersedes: list[dict] = []
    superseded_old_ids: set[str] = set()
    consumed_turn_ids: set[str] = set()

    # Check explicit "... not OLD" corrections in raw session turns
    for turn in session_turns:
        utext = turn.get("user_text") or ""
        m = CORRECTION_NOT_RE.search(utext)
        if not m:
            continue
        old_token = (m.group(2) or m.group(4) or "").strip(" .,!?\"'")
        if not old_token or len(old_token) < 2:
            continue
        # Find candidate note from this turn if available
        turn_cand = next((c for c in pending_candidates if c.get("turn_id") == turn["id"]), None)
        new_fact_text = turn_cand["text"] if turn_cand else (m.group(1) or f"Updated to {m.group(3)}").strip()

        # Match against existing core_profile OR earlier candidate note in the same session!
        matched_old = next(
            (item for item in core_profile if re.search(rf"\b{re.escape(old_token)}\b", item["text"], re.IGNORECASE)),
            None,
        )
        if matched_old and matched_old["id"] not in superseded_old_ids:
            superseded_old_ids.add(matched_old["id"])
            consumed_turn_ids.add(turn["id"])
            supersedes.append({
                "old_id": matched_old["id"],
                "new_text": new_fact_text[:120],
                "source_turn_ids": [turn["id"]],
            })

    # Also deduplicate/supersede same-session candidate pairs (e.g. Turn 1: "fox is named Blue", Turn 2: "fox is named Scout")
    filtered_candidates: list[dict] = []
    slot_map: dict[str, int] = {}
    for cand in pending_candidates:
        if cand.get("turn_id") in consumed_turn_ids:
            continue
        # Check if a later turn in this session explicitly negated a word in this candidate
        negated_later = False
        for turn in session_turns:
            m = CORRECTION_NOT_RE.search(turn.get("user_text") or "")
            if m:
                old_tok = (m.group(2) or m.group(4) or "").strip(" .,!?\"'")
                if old_tok and re.search(rf"\b{re.escape(old_tok)}\b", cand["text"], re.IGNORECASE) and cand.get("turn_id") != turn["id"]:
                    negated_later = True
                    break
        if negated_later:
            continue

        m_slot = NAMED_SLOT_RE.search(cand["text"])
        if m_slot:
            slot_key = m_slot.group(1).strip().casefold()
            # Check if this named slot supersedes an existing core_profile item
            old_core = next(
                (
                    item for item in core_profile
                    if item["id"] not in superseded_old_ids
                    and (ms := NAMED_SLOT_RE.search(item["text"]))
                    and ms.group(1).strip().casefold() == slot_key
                    and ms.group(2).casefold() != m_slot.group(2).casefold()
                ),
                None,
            )
            if old_core:
                superseded_old_ids.add(old_core["id"])
                supersedes.append({
                    "old_id": old_core["id"],
                    "new_text": cand["text"][:120],
                    "source_turn_ids": [cand["turn_id"]] if cand.get("turn_id") else [],
                })
                continue
            if slot_key in slot_map:
                filtered_candidates[slot_map[slot_key]] = cand
                continue
            slot_map[slot_key] = len(filtered_candidates)

        filtered_candidates.append(cand)

    return supersedes, filtered_candidates


def _thread_discussed_in_turns(thread_text: str, session_turns: list[dict]) -> bool:
    keywords = [k for k in _extract_keywords(thread_text) if len(k) >= 4 or CJK_WORD_RE.fullmatch(k)]
    if not keywords or not session_turns:
        return False
    combined = " ".join(f"{t.get('user_text', '')} {t.get('reply_text', '')}" for t in session_turns).casefold()
    matched = sum(1 for k in keywords if k.casefold() in combined)
    return matched >= min(2, len(keywords))


def fallback_consolidate_session(
    session_num: int,
    turns: list[dict],
    ledger: dict,
    personal_lexicon: list[dict],
) -> dict:
    """Deterministic session episode summary when offline or if model summary is skipped."""
    user_lines = [
        t["user_text"].strip()
        for t in turns
        if t.get("user_text", "").strip() and not ROLEPLAY_UTTERANCE_RE.search(t.get("user_text", ""))
    ] or [t["user_text"].strip() for t in turns if t.get("user_text", "").strip()]

    practiced_zh = []
    for t in turns:
        meta = t.get("meta") or {}
        for obs in meta.get("applied_observations", []):
            zh = obs.get("zh")
            if zh and zh not in practiced_zh:
                practiced_zh.append(zh)
    for dyn in personal_lexicon:
        if dyn.get("session_added") == session_num and dyn["zh"] not in practiced_zh:
            practiced_zh.append(dyn["zh"])

    if user_lines:
        highlights = user_lines[:2]
        summary_text = f"Chatted for {len(turns)} turn(s). Shared: {' / '.join(h[:60] for h in highlights)}."
    else:
        highlights = []
        summary_text = "Opened a quick visit with Sparky."

    return {
        "session_num": session_num,
        "turn_count": len(turns),
        "summary": summary_text[:200],
        "highlights": [h[:100] for h in highlights],
        "open_threads": [],
        "practiced_zh": practiced_zh[:8],
    }


def offline_dream_consolidate(
    session_num: int,
    current_memory: dict,
    session_turns: list[dict],
    all_turns: list[dict],
    ledger: dict,
    personal_lexicon: list[dict],
) -> dict:
    """Deterministic offline Dreamer implementing Modules 1-4 without network calls."""
    mem = ensure_memory_schema(deepcopy(current_memory))
    retractions = mem.get("retractions", [])
    pending = [
        c for c in mem.get("candidate_notes", [])
        if c.get("status", "pending") == "pending"
        and not c.get("in_playlet")
        and not contains_sensitive_pii(c.get("text", ""))
        and not is_retracted(c.get("text", ""), retractions)
    ]

    supersedes, remaining_cands = _detect_offline_contradictions(mem.get("core_profile", []), session_turns, pending)
    promote_core = [
        {"text": c["text"], "source_turn_ids": [c["turn_id"]]}
        for c in remaining_cands
        if c.get("turn_id") and not TRANSIENT_TRIVIA_RE.search(c["text"])
    ]

    resolved_ids = [
        th["id"]
        for th in mem.get("active_threads", [])
        if _thread_discussed_in_turns(th["text"], session_turns)
    ]

    # Propose a follow-up thread if child mentioned a future plan ("next", "tomorrow", "going to", "painting ... next")
    new_threads = []
    for t in reversed(session_turns):
        utext = (t.get("user_text") or "").strip()
        if (
            re.search(r"\b(?:next|tomorrow|soon|going to|gonna|plan to)\b", utext, re.IGNORECASE)
            and not ROLEPLAY_UTTERANCE_RE.search(utext)
            and not contains_sensitive_pii(utext)
            and not is_retracted(utext, retractions)
        ):
            new_threads.append({"text": f"Follow up on: {utext[:95]}", "source_turn_ids": [t["id"]]})
            break

    episode = fallback_consolidate_session(session_num, session_turns, ledger, personal_lexicon)
    clean_fact_highlights = [
        re.sub(r"^Shared:\s*", "", text, flags=re.IGNORECASE).strip()
        for text in (
            *(s["new_text"] for s in supersedes if s.get("new_text")),
            *(p["text"] for p in promote_core if p.get("text")),
        )
    ]
    if clean_fact_highlights:
        episode["highlights"] = [h[:100] for h in clean_fact_highlights[:2]]
        episode["summary"] = f"Chatted for {len(session_turns)} turn(s). Shared: {' / '.join(h[:60] for h in episode['highlights'])}."[:200]
    stats = compute_learner_stats(all_turns)
    playbook = derive_coach_playbook(stats, all_turns, retractions=retractions)

    return {
        "child_name": mem.get("child_name") or None,
        "promote_core": promote_core,
        "supersede_core": supersedes,
        "resolved_thread_ids": resolved_ids,
        "new_threads": new_threads[:MAX_ACTIVE_THREADS],
        "episode": episode,
        "coach_playbook": playbook,
        "asr_boost_words": mem.get("asr_boost_words", [])[:MAX_ASR_BOOST_WORDS],
    }


def validate_and_build_snapshot(
    current_memory: dict,
    dream_payload: dict,
    session_num: int,
    valid_turn_ids: set[str],
    all_turns: list[dict],
    override_episode: dict | None = None,
) -> tuple[dict, dict]:
    """Module 2.4 Python Deterministic Guard + Copy-on-Write snapshot builder.

    Verifies `source_turn_ids` against real profile `turns`, enforces `retractions` tombstones
    and PII filters, expires stale threads, and returns `(new_memory_state, diff_summary)`.
    """
    if not isinstance(dream_payload, dict):
        raise ValueError("Dream payload must be a JSON object")

    nxt = ensure_memory_schema(deepcopy(current_memory))
    retractions = nxt.get("retractions", [])
    diff = {
        "promoted": [],
        "superseded": [],
        "resolved_threads": [],
        "expired_threads": [],
        "new_threads": [],
        "blocked_ungrounded": [],
        "blocked_retracted_or_pii": [],
    }

    def _valid_sources(raw_ids: object) -> list[str]:
        if not isinstance(raw_ids, list):
            return []
        return [str(tid) for tid in raw_ids if isinstance(tid, str) and tid in valid_turn_ids]

    # 1. Child name update if valid
    cand_name = dream_payload.get("child_name")
    if isinstance(cand_name, str) and 1 <= len(cand_name.strip()) <= 24:
        clean_name = cand_name.strip()
        if clean_name.lower() not in {"sparky", "unknown", "child", "kid"} and not contains_sensitive_pii(clean_name):
            nxt["child_name"] = clean_name

    # 2. Apply validated `supersede_core` operations first
    core_by_id = {item["id"]: item for item in nxt["core_profile"]}
    for sup in (dream_payload.get("supersede_core") or [])[:6]:
        if not isinstance(sup, dict):
            continue
        old_id = str(sup.get("old_id", "")).strip()
        new_text = str(sup.get("new_text", "")).strip()[:120]
        sources = _valid_sources(sup.get("source_turn_ids"))
        if not old_id or old_id not in core_by_id or not new_text:
            continue
        if not sources:
            diff["blocked_ungrounded"].append(new_text)
            continue
        if contains_sensitive_pii(new_text) or is_retracted(new_text, retractions):
            diff["blocked_retracted_or_pii"].append(new_text)
            continue

        old_item = core_by_id.pop(old_id)
        new_id = _short_id("core")
        nxt["superseded_facts"].append({
            **old_item,
            "status": "superseded",
            "superseded_by": new_id,
            "superseded_session": session_num,
        })
        nxt["superseded_facts"] = nxt["superseded_facts"][-24:]
        replacement = {
            "id": new_id,
            "text": new_text,
            "session": session_num,
            "origin": "dream",
            "source_turn_ids": sources,
            "status": "active",
        }
        core_by_id[new_id] = replacement
        diff["superseded"].append({"old": old_item["text"], "new": new_text, "source_turn_ids": sources})

    nxt["core_profile"] = list(core_by_id.values())

    # 3. Promote grounded new durable facts into `core_profile` (capped at MAX_CORE_PROFILE)
    existing_norm = {item["text"].strip().casefold() for item in nxt["core_profile"]}
    for item in (dream_payload.get("promote_core") or [])[:6]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()[:120]
        if not text or text.casefold() in existing_norm:
            continue
        sources = _valid_sources(item.get("source_turn_ids"))
        if not sources:
            diff["blocked_ungrounded"].append(text)
            continue
        if contains_sensitive_pii(text) or is_retracted(text, retractions):
            diff["blocked_retracted_or_pii"].append(text)
            continue
        existing_norm.add(text.casefold())
        new_entry = {
            "id": _short_id("core"),
            "text": text,
            "session": session_num,
            "origin": "dream",
            "source_turn_ids": sources,
            "status": "active",
        }
        nxt["core_profile"].append(new_entry)
        diff["promoted"].append({"text": text, "source_turn_ids": sources})

    nxt["core_profile"] = _trim_core_profile(nxt["core_profile"], MAX_CORE_PROFILE)

    # 4. Resolve discussed threads & expire 3-session stale threads
    resolved_set = {
        str(tid) for tid in (dream_payload.get("resolved_thread_ids") or []) if isinstance(tid, str)
    }
    session_turns = [t for t in all_turns if t.get("session_num") == session_num]
    kept_threads: list[dict] = []
    for th in nxt.get("active_threads", []):
        if is_retracted(th["text"], retractions):
            continue
        if th["id"] in resolved_set or _thread_discussed_in_turns(th["text"], session_turns):
            nxt["resolved_threads"].append({**th, "status": "resolved", "resolved_session": session_num})
            diff["resolved_threads"].append(th["text"])
        elif session_num - int(th.get("created_session", session_num)) >= THREAD_STALE_SESSIONS:
            nxt["resolved_threads"].append({**th, "status": "stale", "resolved_session": session_num})
            diff["expired_threads"].append(th["text"])
        else:
            kept_threads.append(th)

    existing_thread_norm = {th["text"].strip().casefold() for th in kept_threads}
    for th in (dream_payload.get("new_threads") or [])[:MAX_ACTIVE_THREADS]:
        if isinstance(th, str):
            continue
        if not isinstance(th, dict):
            continue
        th_text = str(th.get("text", "")).strip()[:120]
        if not th_text or th_text.casefold() in existing_thread_norm:
            continue
        sources = _valid_sources(th.get("source_turn_ids"))
        if not sources:
            diff["blocked_ungrounded"].append(th_text)
            continue
        if contains_sensitive_pii(th_text) or is_retracted(th_text, retractions):
            diff["blocked_retracted_or_pii"].append(th_text)
            continue
        existing_thread_norm.add(th_text.casefold())
        kept_threads.append({
            "id": _short_id("thr"),
            "text": th_text,
            "created_session": session_num,
            "source_turn_ids": sources,
            "status": "open",
        })
        diff["new_threads"].append(th_text)

    nxt["active_threads"] = kept_threads[-MAX_ACTIVE_THREADS:]
    nxt["resolved_threads"] = nxt["resolved_threads"][-24:]

    # 5. Record episodic summary (preserving exact override_episode when provided by caller/tests)
    if override_episode is not None:
        record_session_summary(nxt, override_episode)
        # Also seed active_threads from override_episode.open_threads if session turns exist
        latest_turn_id = session_turns[-1]["id"] if session_turns else None
        for raw_th in (override_episode.get("open_threads") or [])[:MAX_ACTIVE_THREADS]:
            th_text = str(raw_th).strip()[:120]
            if (
                th_text
                and latest_turn_id
                and not contains_sensitive_pii(th_text)
                and not is_retracted(th_text, retractions)
                and th_text.casefold() not in {x["text"].casefold() for x in nxt["active_threads"]}
            ):
                nxt["active_threads"].append({
                    "id": _short_id("thr"),
                    "text": th_text,
                    "created_session": session_num,
                    "source_turn_ids": [latest_turn_id],
                    "status": "open",
                })
        nxt["active_threads"] = nxt["active_threads"][-MAX_ACTIVE_THREADS:]
    elif isinstance(dream_payload.get("episode"), dict) and session_turns:
        ep_raw = dream_payload["episode"]
        clean_highlights = [
            str(h).strip()[:100]
            for h in (ep_raw.get("highlights") or [])
            if isinstance(h, str) and not contains_sensitive_pii(h) and not is_retracted(h, retractions)
        ][:3]
        episode_obj = {
            "session_num": session_num,
            "turn_count": len(session_turns),
            "summary": str(ep_raw.get("summary", "")).strip()[:220] or f"Chatted in Session {session_num}.",
            "highlights": clean_highlights,
            "open_threads": [t["text"] for t in nxt["active_threads"]],
            "practiced_zh": [str(z).strip()[:24] for z in (ep_raw.get("practiced_zh") or []) if isinstance(z, str)][:8],
        }
        if not is_retracted(episode_obj["summary"], retractions) and not contains_sensitive_pii(episode_obj["summary"]):
            record_session_summary(nxt, episode_obj)

    # 6. Module 3: Update learner stats, `coach_playbook`, and `asr_boost_words`
    stats = compute_learner_stats(all_turns)
    nxt["learner_stats"] = stats
    nxt["coach_playbook"] = derive_coach_playbook(
        stats,
        all_turns,
        dream_hints=dream_payload.get("coach_playbook") if isinstance(dream_payload.get("coach_playbook"), list) else None,
        retractions=retractions,
    )

    boost_words: list[str] = []
    for w in (dream_payload.get("asr_boost_words") or []):
        if isinstance(w, str):
            cw = w.strip()[:12]
            if cw and CJK_WORD_RE.fullmatch(cw) and cw not in boost_words:
                boost_words.append(cw)
    if boost_words:
        nxt["asr_boost_words"] = boost_words[:MAX_ASR_BOOST_WORDS]

    # 7. Clear consolidated candidate notes for sessions <= session_num
    nxt["candidate_notes"] = [
        c for c in nxt.get("candidate_notes", [])
        if int(c.get("session", 0)) > session_num
    ]

    nxt["snapshot_version"] = int(nxt.get("snapshot_version", 0)) + 1
    sync_public_facts_projection(nxt)
    return nxt, diff


def record_session_summary(memory: dict, episode: dict) -> None:
    ensure_memory_schema(memory)
    episodes = memory.setdefault("episodic_summaries", [])
    episodes = [e for e in episodes if e.get("session_num") != episode.get("session_num")]
    episodes.append(deepcopy(episode))
    memory["episodic_summaries"] = episodes[-MAX_ARCHIVED_EPISODES:]


def context_snapshot(memory: dict) -> dict:
    """Layer 4 Always-Loaded Context: 4 structured high-signal slots strictly under <280 tokens."""
    mem = ensure_memory_schema(deepcopy(memory))
    retractions = mem.get("retractions", [])

    core_texts = [
        item["text"]
        for item in mem.get("core_profile", [])
        if item.get("status", "active") == "active" and not is_retracted(item["text"], retractions)
    ][-MAX_CORE_PROFILE:]

    active_thread_texts = [
        th["text"]
        for th in mem.get("active_threads", [])
        if th.get("status", "open") == "open" and not is_retracted(th["text"], retractions)
    ][-MAX_ACTIVE_THREADS:]

    # Keep last 2 episodic summaries; scrub retracted content and resolved open_threads
    raw_recent = []
    resolved_texts = {
        str(r.get("text", "")).strip().casefold() for r in mem.get("resolved_threads", [])
    }
    for ep in deepcopy(mem.get("episodic_summaries", [])[-MAX_RECENT_EPISODES:]):
        if is_retracted(str(ep.get("summary", "")), retractions):
            continue
        if isinstance(ep.get("highlights"), list):
            ep["highlights"] = [h for h in ep["highlights"] if not is_retracted(str(h), retractions)]
        if isinstance(ep.get("open_threads"), list):
            ep["open_threads"] = [
                t for t in ep["open_threads"]
                if str(t).strip().casefold() not in resolved_texts and not is_retracted(str(t), retractions)
            ]
        raw_recent.append(ep)

    playbook = [
        h for h in mem.get("coach_playbook", [])
        if not is_retracted(h, retractions)
    ][:MAX_COACH_PLAYBOOK]

    # Enforce strict <280-token (~SNAPSHOT_CHAR_BUDGET chars) ceiling on the 4-slot Layer 4 payload
    while len(core_texts) > 2 and _four_slot_char_len(core_texts, active_thread_texts, raw_recent, playbook) > SNAPSHOT_CHAR_BUDGET:
        if len(playbook) > 1:
            playbook = playbook[:-1]
        elif len(raw_recent) > 1:
            raw_recent = raw_recent[-1:]
        else:
            core_texts = core_texts[1:]

    return {
        "child_name": mem.get("child_name") or None,
        "core_profile": core_texts,
        "active_threads": active_thread_texts,
        "recent_episodes": [
            {"session_num": ep.get("session_num"), "summary": ep.get("summary", "")[:160]}
            for ep in raw_recent
        ],
        "coach_playbook": playbook,
        # Backward-compatible aliases consumed by existing prompts & tests
        "confirmed_facts": core_texts,
        "past_sessions": raw_recent,
    }


def _four_slot_char_len(core: list[str], threads: list[str], episodes: list[dict], playbook: list[str]) -> int:
    return (
        sum(len(x) for x in core)
        + sum(len(x) for x in threads)
        + sum(len(str(ep.get("summary", ""))) for ep in episodes)
        + sum(len(x) for x in playbook)
    )
