"""SQLite persistence for learner profiles, multi-session turns, mastery, memory & Dreaming snapshots."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Callable

from . import cores, diagnostics, mastery, memory, segments, sfx
from .curriculum import Curriculum


class Missing(Exception):
    pass


class Conflict(Exception):
    pass


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _uid() -> str:
    return uuid.uuid4().hex


def _new_session_state(session_num: int, opening_text: str, opening_cards: list[dict] | None = None) -> dict:
    reply_id = _uid()
    clean_opening, sfx_ids = sfx.extract_sfx_tags(opening_text)
    segs = segments.make_segments(opening_text)
    return {
        "id": _uid(),
        "session_num": session_num,
        "turn_count": 0,
        "cooldown_until_turn": 0,
        "new_targets_introduced": [],
        "dynamic_words_created": 0,
        "immersion_dwell": {"target_id": None, "turns": 0},
        "immersion_visited": [],
        "auto_explorer_unlocked": False,
        "active_playlet": None,
        "ui_cards": opening_cards or [],
        "latest_reply": {
            "id": reply_id,
            "text": clean_opening,
            "sfx": sfx_ids,
            "delivery": "pending",
            "segments": segs,
        },
    }


class Store:
    def __init__(
        self,
        db_path: Path | str,
        curriculum: Curriculum,
        idle_dream_seconds: float | None = None,
        default_dreamer: Callable | None = None,
    ):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.curricula = cores.CurriculumBundle(curriculum.directory)
        self.curriculum = curriculum
        self.curricula.bridge = curriculum
        self.idle_dream_seconds = idle_dream_seconds
        self.default_dreamer = default_dreamer
        self._dream_lock = threading.RLock()
        self._dream_timers: dict[str, threading.Timer] = {}
        self._metrics_lock = threading.Lock()
        self._pending_metrics: dict[tuple[str, str], dict] = {}
        self._closed = False

        with self._conn() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS profiles(
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    preset TEXT NOT NULL DEFAULT 'fresh',
                    created_at REAL NOT NULL,
                    state_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turns(
                    id TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                    session_num INTEGER NOT NULL,
                    turn_index INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    user_text TEXT NOT NULL,
                    source TEXT NOT NULL,
                    reply_id TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    move TEXT NOT NULL,
                    ui_cards_json TEXT NOT NULL,
                    meta_json TEXT NOT NULL,
                    focus_json TEXT NOT NULL,
                    delivery_json TEXT NOT NULL,
                    timing_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS turns_profile_session ON turns(profile_id, session_num, turn_index);
                CREATE TABLE IF NOT EXISTS cancellations(
                    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                    turn_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(profile_id, turn_id)
                );
                CREATE TABLE IF NOT EXISTS memory_snapshots(
                    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    session_num INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    source TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    diff_json TEXT NOT NULL,
                    prebaked_opening_json TEXT NOT NULL,
                    PRIMARY KEY(profile_id, version)
                );
                """
            )

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def close(self) -> None:
        with self._dream_lock:
            self._closed = True
            for timer in self._dream_timers.values():
                timer.cancel()
            self._dream_timers.clear()

    def _cancel_idle_dream_timer(self, pid: str) -> None:
        with self._dream_lock:
            timer = self._dream_timers.pop(pid, None)
            if timer:
                timer.cancel()

    def _arm_idle_dream_timer(self, pid: str) -> None:
        if self.idle_dream_seconds is None or self.idle_dream_seconds <= 0:
            return
        with self._dream_lock:
            if self._closed:
                return
            prev = self._dream_timers.pop(pid, None)
            if prev:
                prev.cancel()
            timer = threading.Timer(self.idle_dream_seconds, self._run_scheduled_dream, args=(pid,))
            timer.daemon = True
            self._dream_timers[pid] = timer
            timer.start()

    def _run_scheduled_dream(self, pid: str) -> None:
        with self._dream_lock:
            self._dream_timers.pop(pid, None)
            if self._closed:
                return
        try:
            self.run_dream(pid, dreamer=self.default_dreamer)
        except Exception:
            pass

    def run_dream_async(self, pid: str, dreamer: Callable | None = None) -> threading.Thread:
        """Spawn an out-of-band background Dreaming pass immediately (zero live turn latency)."""
        self._cancel_idle_dream_timer(pid)
        use_dreamer = dreamer if dreamer is not None else self.default_dreamer
        worker = threading.Thread(target=self.run_dream, kwargs={"pid": pid, "dreamer": use_dreamer}, daemon=True)
        worker.start()
        return worker

    def _curr_for(self, state: dict) -> Curriculum:
        return self.curricula.for_core(state.get("core_mode"))

    def _compute_focus_for(self, state: dict, user_text: str = "", signal: str = "speech") -> dict:
        curr = self._curr_for(state)
        if cores.normalize_core_mode(state.get("core_mode")) == cores.CORE_IMMERSION:
            return cores.compute_immersion_focus(curr, state, user_text, signal=signal)
        focus = mastery.compute_session_focus(curr, state, user_text)
        focus["core_mode"] = cores.CORE_BRIDGE
        focus["screenless"] = False
        focus["input_signal"] = signal
        return focus

    def profile_core_mode(self, pid: str) -> str:
        with self._conn() as db:
            _, state = self._load(db, pid)
        return cores.normalize_core_mode(state.get("core_mode"))

    def list_profiles(self) -> list[dict]:
        with self._conn() as db:
            rows = db.execute("SELECT id, name, preset, created_at, state_json FROM profiles ORDER BY created_at ASC").fetchall()
        out = []
        for r in rows:
            st = json.loads(r["state_json"])
            out.append({
                "id": r["id"],
                "name": r["name"],
                "preset": r["preset"],
                "core_mode": cores.normalize_core_mode(st.get("core_mode")),
                "immersion_tier": cores.normalize_immersion_tier(st.get("immersion_tier")),
                "session_num": st["active_session"]["session_num"],
            })
        return out

    def create_profile(
        self,
        name: str,
        preset: str = "fresh",
        core_mode: str | None = None,
        immersion_tier: str | None = None,
    ) -> dict:
        pid = _uid()
        resolved_core = cores.normalize_core_mode(
            core_mode
            or (cores.CORE_IMMERSION if preset in {"immersion_toddler", "immersion_explorer"} else cores.CORE_BRIDGE)
        )
        resolved_tier = cores.normalize_immersion_tier(
            immersion_tier or (cores.TIER_EXPLORER if preset == "immersion_explorer" else cores.TIER_AUTO)
        )
        if preset in {"immersion_toddler", "immersion_explorer"} or (preset == "fresh" and resolved_core == cores.CORE_IMMERSION):
            is_exp = resolved_tier == cores.TIER_EXPLORER
            clean_name = (name or "").strip()[:32] or ("果果" if is_exp else "团团")
            preset = preset if preset in {"immersion_toddler", "immersion_explorer"} else "fresh"
            if is_exp:
                opening = (
                    f"[SFX:chime_hello] 叮咚！欢迎来到小狐狸的森林树屋，{clean_name}！ "
                    f"[SFX:door_knock] 笃笃笃，门外有位神秘动物邮差送信来啦！ [SFX:dog_bark] 你听出是谁在汪汪叫了吗？"
                )
            else:
                opening = f"[SFX:chime_hello] 你好呀{clean_name}！我是小狐狸！ [SFX:dog_bark] 听，汪汪！是谁来啦？"
            state = {
                "revision": 0,
                "core_mode": cores.CORE_IMMERSION,
                "immersion_tier": resolved_tier,
                "language_mode": "chinese",
                "mastery_ledger": {},
                "personal_lexicon": [],
                "memory": memory.initial_memory(clean_name if clean_name not in {"小朋友", "New Kid"} else ""),
                "active_session": _new_session_state(1, opening, []),
            }
        elif preset == "returning_dino":
            clean_name = (name or "").strip()[:32] or "Maya"
            state = self._seed_returning_dino(clean_name)
            state["core_mode"] = resolved_core
            state["immersion_tier"] = resolved_tier
        else:
            clean_name = (name or "").strip()[:32] or "Leo"
            preset = "fresh"
            opening = (
                f"Hey there! I'm Sparky, your bilingual fox buddy! "
                f"What's your name, or what fun thing were you up to today?"
            )
            state = {
                "revision": 0,
                "core_mode": cores.CORE_BRIDGE,
                "immersion_tier": resolved_tier,
                "language_mode": "bilingual",
                "mastery_ledger": {},
                "personal_lexicon": [],
                "memory": memory.initial_memory(clean_name if clean_name not in {"小朋友", "New Kid"} else ""),
                "active_session": _new_session_state(1, opening),
            }
        with self._conn() as db:
            db.execute(
                "INSERT INTO profiles(id, name, preset, created_at, state_json) VALUES(?, ?, ?, ?, ?)",
                (pid, clean_name, preset, time.time(), _dump(state)),
            )
        return self.public_state(pid)

    def _seed_returning_dino(self, name: str) -> dict:
        """Pre-seed a child entering Session 2 after completing Unit 1 & sharing dinosaur interest."""
        ledger = {
            "voc_nihao": {**mastery.default_entry(), "stage": "mastered", "exposures": 3, "uses": 3, "spontaneous_uses": 2, "last_session": 1, "last_turn": 4, "last_outcome": "spontaneous_use"},
            "voc_henhao": {**mastery.default_entry(), "stage": "practiced", "exposures": 2, "uses": 2, "spontaneous_uses": 1, "last_session": 1, "last_turn": 3, "last_outcome": "scaffolded_use"},
            "voc_pengyou": {**mastery.default_entry(), "stage": "practiced", "exposures": 2, "uses": 1, "spontaneous_uses": 0, "last_session": 1, "last_turn": 5, "last_outcome": "scaffolded_use"},
            "pat_hello_name": {**mastery.default_entry(), "stage": "practiced", "exposures": 2, "uses": 2, "spontaneous_uses": 1, "last_session": 1, "last_turn": 4, "last_outcome": "scaffolded_use"},
        }
        mem = memory.initial_memory(name)
        mem["core_profile"] = [
            {"id": "seed1", "text": f"{name} built a giant Lego T-Rex named Chomper", "session": 1, "origin": "preset", "source_turn_ids": ["seed"], "status": "active"},
            {"id": "seed2", "text": "Loves dinosaurs and space rockets", "session": 1, "origin": "preset", "source_turn_ids": ["seed"], "status": "active"},
        ]
        mem["active_threads"] = [
            {"id": "seed_thr1", "text": "Ask if Chomper the Lego T-Rex went on any new adventures today", "created_session": 1, "source_turn_ids": ["seed"], "status": "open"},
        ]
        mem["episodic_summaries"] = [
            {
                "session_num": 1,
                "turn_count": 5,
                "summary": f"Met {name}, talked about building a Lego T-Rex named Chomper, and practiced our secret friend greeting in Chinese.",
                "highlights": ["Built a Lego T-Rex named Chomper", "Became 好朋友 (good friends) with Sparky"],
                "open_threads": ["Ask if Chomper the Lego T-Rex went on any new adventures today"],
                "practiced_zh": ["你好", f"你好，我是{name}", "很好", "好朋友"],
            }
        ]
        memory.sync_public_facts_projection(mem)
        opening = (
            f"你好, {name}! Welcome back, my 好朋友! "
            f"Did Chomper your Lego T-Rex go on any wild adventures since last time?"
        )
        cards = [c for c in (self.curriculum.card_for("voc_nihao"), self.curriculum.card_for("voc_pengyou")) if c]
        return {
            "revision": 0,
            "language_mode": "bilingual",
            "mastery_ledger": ledger,
            "personal_lexicon": [],
            "memory": mem,
            "active_session": _new_session_state(2, opening, cards),
        }

    def delete_profile(self, pid: str) -> None:
        self._cancel_idle_dream_timer(pid)
        with self._conn() as db:
            cur = db.execute("DELETE FROM profiles WHERE id = ?", (pid,))
            if cur.rowcount == 0:
                raise Missing("档案不存在。")

    def _load(self, db: sqlite3.Connection, pid: str) -> tuple[sqlite3.Row, dict]:
        row = db.execute("SELECT id, name, preset, created_at, state_json FROM profiles WHERE id = ?", (pid,)).fetchone()
        if not row:
            raise Missing("档案不存在。")
        state = json.loads(row["state_json"])
        state["memory"] = memory.ensure_memory_schema(state.get("memory"))
        return row, state

    def _save(self, db: sqlite3.Connection, pid: str, state: dict) -> None:
        db.execute("UPDATE profiles SET state_json = ? WHERE id = ?", (_dump(state), pid))

    def _all_profile_turns(self, pid: str, limit: int = 120) -> list[dict]:
        with self._conn() as db:
            self._load(db, pid)
            rows = db.execute(
                """
                SELECT id, session_num, turn_index, created_at, user_text, source,
                       reply_id, reply_text, move, ui_cards_json, meta_json, focus_json,
                       delivery_json, timing_json
                FROM turns
                WHERE profile_id = ?
                ORDER BY session_num ASC, turn_index ASC
                """,
                (pid,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "session_num": r["session_num"],
                "turn_index": r["turn_index"],
                "created_at": r["created_at"],
                "user_text": r["user_text"],
                "source": r["source"],
                "reply_id": r["reply_id"],
                "reply_text": r["reply_text"],
                "move": r["move"],
                "ui_cards": json.loads(r["ui_cards_json"]),
                "meta": json.loads(r["meta_json"]),
                "focus": json.loads(r["focus_json"]),
                "delivery": json.loads(r["delivery_json"]),
                "timing": json.loads(r["timing_json"]),
            }
            for r in rows[-limit:]
        ]

    def _valid_turn_ids(self, db: sqlite3.Connection, pid: str) -> set[str]:
        rows = db.execute("SELECT id FROM turns WHERE profile_id = ?", (pid,)).fetchall()
        return {r["id"] for r in rows}

    def session_turns(self, pid: str, session_num: int | None = None, limit: int = 20) -> list[dict]:
        with self._conn() as db:
            row, state = self._load(db, pid)
            s_num = session_num if session_num is not None else state["active_session"]["session_num"]
            rows = db.execute(
                """
                SELECT id, session_num, turn_index, created_at, user_text, source,
                       reply_id, reply_text, move, ui_cards_json, meta_json, focus_json,
                       delivery_json, timing_json
                FROM turns
                WHERE profile_id = ? AND session_num = ?
                ORDER BY turn_index ASC
                """,
                (pid, s_num),
            ).fetchall()
        out = []
        for r in rows[-limit:]:
            out.append({
                "id": r["id"],
                "session_num": r["session_num"],
                "turn_index": r["turn_index"],
                "created_at": r["created_at"],
                "user_text": r["user_text"],
                "source": r["source"],
                "reply_id": r["reply_id"],
                "reply_text": r["reply_text"],
                "move": r["move"],
                "ui_cards": json.loads(r["ui_cards_json"]),
                "meta": json.loads(r["meta_json"]),
                "focus": json.loads(r["focus_json"]),
                "delivery": json.loads(r["delivery_json"]),
                "timing": json.loads(r["timing_json"]),
            })
        return out

    def recent_traces(self, pid: str, limit: int = 30) -> list[dict]:
        with self._conn() as db:
            self._load(db, pid)
            rows = db.execute(
                """
                SELECT id, session_num, turn_index, created_at, user_text, source,
                       reply_id, reply_text, move, ui_cards_json, meta_json, focus_json,
                       delivery_json, timing_json
                FROM turns
                WHERE profile_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (pid, limit),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "session_num": r["session_num"],
                "turn_index": r["turn_index"],
                "created_at": r["created_at"],
                "user_text": r["user_text"],
                "source": r["source"],
                "reply_id": r["reply_id"],
                "reply_text": r["reply_text"],
                "move": r["move"],
                "ui_cards": json.loads(r["ui_cards_json"]),
                "meta": json.loads(r["meta_json"]),
                "focus": json.loads(r["focus_json"]),
                "delivery": json.loads(r["delivery_json"]),
                "timing": json.loads(r["timing_json"]),
            }
            for r in rows
        ]

    def memory_snapshots(self, pid: str) -> list[dict]:
        """List Copy-on-Write consolidated L3 snapshots for inspection or rollback."""
        with self._conn() as db:
            self._load(db, pid)
            rows = db.execute(
                """
                SELECT version, session_num, created_at, source, snapshot_json, diff_json, prebaked_opening_json
                FROM memory_snapshots
                WHERE profile_id = ?
                ORDER BY version ASC
                """,
                (pid,),
            ).fetchall()
        return [
            {
                "version": r["version"],
                "session_num": r["session_num"],
                "created_at": r["created_at"],
                "source": r["source"],
                "snapshot": json.loads(r["snapshot_json"]),
                "diff": json.loads(r["diff_json"]),
                "prebaked_opening": json.loads(r["prebaked_opening_json"]),
            }
            for r in rows
        ]

    def rollback_memory_snapshot(self, pid: str, version: int) -> dict:
        """Atomically restore a profile's memory state to an earlier verified snapshot version."""
        self._cancel_idle_dream_timer(pid)
        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            _, state = self._load(db, pid)
            snap_row = db.execute(
                "SELECT snapshot_json FROM memory_snapshots WHERE profile_id = ? AND version = ?",
                (pid, version),
            ).fetchone()
            if not snap_row:
                raise Missing(f"未找到记忆快照版本 v{version}。")
            restored = memory.ensure_memory_schema(json.loads(snap_row["snapshot_json"]))
            memory.sync_public_facts_projection(restored)
            state["memory"] = restored
            state["revision"] += 1
            self._save(db, pid, state)
        return self.public_state(pid)

    def public_state(self, pid: str) -> dict:
        with self._conn() as db:
            row, state = self._load(db, pid)
        session = state["active_session"]
        core_mode = cores.normalize_core_mode(state.get("core_mode"))
        curr = self._curr_for(state)
        progress = mastery.syllabus_progress(
            curr,
            state.get("mastery_ledger", {}),
            state.get("personal_lexicon", []),
        )
        focus_preview = self._compute_focus_for(deepcopy(state), "")
        turns = self.session_turns(pid, session["session_num"], limit=30)

        stars = []
        for u in progress["units"]:
            for t in u["targets"]:
                if t["stage"] != "unseen":
                    stars.append({
                        "id": t["id"],
                        "zh": t["zh"].split("{")[0] + ("…" if "{" in t["zh"] else ""),
                        "en": t["en"],
                        "emoji": t["emoji"],
                        "stage": t["stage"],
                    })
        for d in state.get("personal_lexicon", []):
            stars.append({
                "id": d["id"],
                "zh": d["zh"],
                "en": d["en"],
                "emoji": d["emoji"],
                "stage": d.get("stage", "exposed"),
            })

        mem_copy = deepcopy(state.get("memory", {}))
        memory.sync_public_facts_projection(mem_copy)
        return {
            "profile": {
                "id": row["id"],
                "name": row["name"],
                "preset": row["preset"],
            },
            "revision": state["revision"],
            "core_mode": core_mode,
            "immersion_tier": cores.normalize_immersion_tier(state.get("immersion_tier")),
            "effective_immersion_tier": focus_preview.get("immersion_tier") if core_mode == cores.CORE_IMMERSION else None,
            "language_mode": state.get("language_mode", "bilingual"),
            "session": {
                "id": session["id"],
                "session_num": session["session_num"],
                "turn_count": session["turn_count"],
                "active_playlet": session.get("active_playlet"),
                "ui_cards": [] if core_mode == cores.CORE_IMMERSION else session.get("ui_cards", []),
                "reply": session["latest_reply"],
            },
            "stars": stars[-12:],
            "history": [
                {
                    "turn_index": t["turn_index"],
                    "user_text": t["user_text"],
                    "reply_text": t["reply_text"],
                    "move": t["move"],
                }
                for t in turns[-12:]
            ],
            "inspector": {
                "focus": focus_preview,
                "progress": progress,
                "memory": mem_copy,
            },
        }

    def cancel_turn(self, pid: str, turn_id: str) -> None:
        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            self._load(db, pid)
            db.execute(
                "INSERT OR REPLACE INTO cancellations(profile_id, turn_id, created_at) VALUES(?, ?, ?)",
                (pid, turn_id, time.time()),
            )
            db.execute(
                """
                DELETE FROM cancellations
                WHERE profile_id = ? AND turn_id NOT IN (
                    SELECT turn_id FROM cancellations WHERE profile_id = ? ORDER BY created_at DESC LIMIT 128
                )
                """,
                (pid, pid),
            )

    def ensure_not_cancelled(self, pid: str, turn_id: str) -> None:
        with self._conn() as db:
            self._load(db, pid)
            if db.execute("SELECT 1 FROM cancellations WHERE profile_id = ? AND turn_id = ?", (pid, turn_id)).fetchone():
                raise Conflict("本轮已打断取消。")

    def prepare_turn_context(self, pid: str, turn_id: str, user_text: str, signal: str = "speech") -> dict:
        with self._conn() as db:
            row, state = self._load(db, pid)
            if db.execute("SELECT 1 FROM cancellations WHERE profile_id = ? AND turn_id = ?", (pid, turn_id)).fetchone():
                raise Conflict("本轮已打断取消。")
            existing = db.execute("SELECT id FROM turns WHERE id = ? AND profile_id = ?", (turn_id, pid)).fetchone()
            if existing:
                return {"duplicate": True, "public": self.public_state(pid)}

        core_mode = cores.normalize_core_mode(state.get("core_mode"))
        curr = self._curr_for(state)
        session_num = state["active_session"]["session_num"]
        recent_turns = self.session_turns(pid, session_num, limit=10)
        focus = self._compute_focus_for(deepcopy(state), user_text, signal=signal)
        mem = state.get("memory", {})
        extra_hotwords = [
            *(d["zh"] for d in state.get("personal_lexicon", [])),
            *(mem.get("asr_boost_words") or []),
        ]
        return {
            "duplicate": False,
            "profile_name": row["name"],
            "core_mode": core_mode,
            "curriculum": curr,
            "signal": signal,
            "state_snapshot": state,
            "focus": focus,
            "memory": memory.context_snapshot(mem),
            "recent_turns": [
                {
                    "user": t["user_text"],
                    "sparky": t["reply_text"],
                    "move": t["move"],
                    "delivery": t["delivery"].get("delivery", "complete"),
                }
                for t in recent_turns[-8:]
            ],
            "last_reply_delivery": state["active_session"]["latest_reply"],
            "hotwords": curr.asr_hotwords(focus["active_unit"]["id"], extra_hotwords),
        }

    def commit_turn(
        self,
        pid: str,
        turn_id: str,
        user_text: str,
        source: str,
        reply_text: str,
        meta: dict,
        focus: dict,
        timing: dict | None = None,
    ) -> dict:
        reply_id = _uid()
        audio_script = str(meta.get("audio_script") or reply_text)
        clean_reply, extra_sfx = sfx.extract_sfx_tags(reply_text)
        all_sfx = list(dict.fromkeys([*(meta.get("sfx_played") or []), *extra_sfx]))
        segs = segments.make_segments(audio_script)
        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row, state = self._load(db, pid)
            if db.execute("SELECT 1 FROM cancellations WHERE profile_id = ? AND turn_id = ?", (pid, turn_id)).fetchone():
                raise Conflict("本轮已打断取消。")
            existing = db.execute("SELECT id FROM turns WHERE id = ? AND profile_id = ?", (turn_id, pid)).fetchone()
            if existing:
                return self.public_state(pid)

            core_mode = cores.normalize_core_mode(state.get("core_mode"))
            curr = self._curr_for(state)
            if core_mode == cores.CORE_IMMERSION:
                meta = cores.enrich_immersion_meta(curr, user_text, focus, meta)
            was_in_playlet = bool(state["active_session"].get("active_playlet") or focus.get("rhythm_mode") == "playlet_active")
            ui_cards, applied_obs = mastery.apply_turn_result(
                curr,
                state,
                reply_id=reply_id,
                reply_text=clean_reply,
                segments=segs,
                meta=meta,
            )
            if core_mode == cores.CORE_IMMERSION:
                ui_cards = []

            in_playlet = bool(was_in_playlet or state["active_session"].get("active_playlet") or meta.get("move") == "playlet_turn")
            added_facts = memory.apply_memory_notes(
                state.setdefault("memory", memory.initial_memory()),
                meta,
                state["active_session"]["session_num"],
                turn_id=turn_id,
                user_text=user_text,
                in_playlet=in_playlet,
            )
            if state["memory"].get("child_name") and row["name"] in {"Leo", "团团", "小朋友", "New Kid"}:
                db.execute("UPDATE profiles SET name = ? WHERE id = ?", (state["memory"]["child_name"], pid))

            session = state["active_session"]
            session["turn_count"] += 1
            session["ui_cards"] = ui_cards
            if core_mode == cores.CORE_IMMERSION:
                top_targets = focus.get("primary_targets") or []
                top_tid = top_targets[0]["id"] if top_targets else None
                if top_tid:
                    prev_dwell = session.get("immersion_dwell") or {}
                    if prev_dwell.get("target_id") == top_tid:
                        session["immersion_dwell"] = {"target_id": top_tid, "turns": int(prev_dwell.get("turns", 0)) + 1}
                    else:
                        session["immersion_dwell"] = {"target_id": top_tid, "turns": 1}
                    visited = session.setdefault("immersion_visited", [])
                    if top_tid not in visited:
                        visited.append(top_tid)
                if (
                    cores.normalize_immersion_tier(state.get("immersion_tier")) == cores.TIER_AUTO
                    and focus.get("immersion_tier") == cores.TIER_EXPLORER
                ):
                    session["auto_explorer_unlocked"] = True
            reply_obj = {
                "id": reply_id,
                "text": clean_reply,
                "sfx": all_sfx,
                "delivery": "pending",
                "segments": segs,
            }
            session["latest_reply"] = reply_obj
            state["revision"] += 1

            clean_meta = {k: v for k, v in meta.items() if k != "audio_script"}
            if all_sfx:
                clean_meta["sfx_played"] = all_sfx
            enriched_meta = {
                **clean_meta,
                "core_mode": core_mode,
                "applied_observations": applied_obs,
                "added_facts": added_facts,
            }
            with self._metrics_lock:
                early_metrics = self._pending_metrics.pop((pid, turn_id), {})
            merged_timing = {**early_metrics, **(timing or {})}
            db.execute(
                """
                INSERT INTO turns(
                    id, profile_id, session_num, turn_index, created_at,
                    user_text, source, reply_id, reply_text, move,
                    ui_cards_json, meta_json, focus_json, delivery_json, timing_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn_id,
                    pid,
                    session["session_num"],
                    session["turn_count"],
                    time.time(),
                    user_text,
                    source,
                    reply_id,
                    clean_reply,
                    str(meta.get("move") or "companionship_only"),
                    _dump(ui_cards),
                    _dump(enriched_meta),
                    _dump(focus),
                    _dump(reply_obj),
                    _dump(merged_timing),
                ),
            )
            self._save(db, pid, state)

        self._arm_idle_dream_timer(pid)
        return self.public_state(pid)

    def record_delivery(self, pid: str, reply_id: str, status: str, segment: int | None = None) -> None:
        if status not in {"started", "complete", "interrupted", "failed"}:
            return
        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            _, state = self._load(db, pid)
            reply_obj = state["active_session"]["latest_reply"]
            if reply_obj["id"] != reply_id:
                return
            if reply_obj["delivery"] == "complete":
                return

            segs = reply_obj.get("segments", [])
            if segment is None:
                reply_obj["delivery"] = status
                for s in segs:
                    if s["delivery"] != "complete":
                        s["delivery"] = status
            elif 0 <= segment < len(segs):
                if segs[segment]["delivery"] != "complete":
                    segs[segment]["delivery"] = status
                statuses = [s["delivery"] for s in segs]
                if all(st == "complete" for st in statuses):
                    reply_obj["delivery"] = "complete"
                elif "interrupted" in statuses:
                    reply_obj["delivery"] = "interrupted"
                elif "failed" in statuses:
                    reply_obj["delivery"] = "failed"
                elif "started" in statuses:
                    reply_obj["delivery"] = "started"

            mastery.reconcile_delivery(self._curr_for(state), state, reply_id, reply_obj)
            self._save(db, pid, state)
            db.execute(
                "UPDATE turns SET delivery_json = ? WHERE profile_id = ? AND reply_id = ?",
                (_dump(reply_obj), pid, reply_id),
            )

    def update_timing(self, pid: str, turn_id: str, metrics: dict) -> None:
        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT timing_json FROM turns WHERE id = ? AND profile_id = ?", (turn_id, pid)).fetchone()
            if not row:
                with self._metrics_lock:
                    key = (pid, turn_id)
                    self._pending_metrics[key] = {**self._pending_metrics.get(key, {}), **metrics}
                    if len(self._pending_metrics) > 256:
                        oldest = next(iter(self._pending_metrics))
                        self._pending_metrics.pop(oldest, None)
                return
            merged = {**json.loads(row["timing_json"]), **metrics}
            db.execute("UPDATE turns SET timing_json = ? WHERE id = ?", (_dump(merged), turn_id))

    def run_dream(
        self,
        pid: str,
        dreamer: Callable[[int, dict, list[dict], dict, dict], dict | None] | None = None,
        summarizer: Callable[[int, list[dict], dict], dict | None] | None = None,
        opening_generator: Callable[[dict, dict], tuple[str, list[str]]] | None = None,
    ) -> dict | None:
        """Execute out-of-band Copy-on-Write Dreaming consolidation & pre-bake Session N+1 opening."""
        self._cancel_idle_dream_timer(pid)
        with self._conn() as db:
            row, state = self._load(db, pid)
        current_session_num = state["active_session"]["session_num"]
        base_revision = state["revision"]
        session_turns = self.session_turns(pid, current_session_num, limit=50)
        if not session_turns:
            return None
        all_turns = self._all_profile_turns(pid, limit=120)

        preview_next = deepcopy(state)
        preview_next["active_session"] = _new_session_state(current_session_num + 1, "")
        next_focus_hint = self._compute_focus_for(preview_next, "")
        learner_stats = memory.compute_learner_stats(all_turns)

        dream_source = "offline_dream"
        dream_payload: dict | None = None
        override_episode: dict | None = None

        if dreamer is not None:
            try:
                cand = dreamer(current_session_num, state["memory"], session_turns, learner_stats, next_focus_hint)
                if isinstance(cand, dict):
                    dream_payload = cand
                    dream_source = "model_dream"
            except Exception as exc:
                diagnostics.note("dream_error", error=type(exc).__name__)

        if dream_payload is None:
            dream_payload = memory.offline_dream_consolidate(
                current_session_num,
                state["memory"],
                session_turns,
                all_turns,
                state.get("mastery_ledger", {}),
                state.get("personal_lexicon", []),
            )
            if summarizer is not None:
                override_episode = summarizer(current_session_num, session_turns, state["memory"])
                if override_episode:
                    dream_source = "model_summary"

        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row, latest_state = self._load(db, pid)
            # Abort stale background dream if session already moved on or new turns committed concurrently
            if (
                latest_state["active_session"]["session_num"] != current_session_num
                or latest_state["revision"] != base_revision
            ):
                return None

            valid_turn_ids = self._valid_turn_ids(db, pid)
            try:
                consolidated_mem, diff = memory.validate_and_build_snapshot(
                    latest_state["memory"],
                    dream_payload,
                    current_session_num,
                    valid_turn_ids,
                    all_turns,
                    override_episode=override_episode,
                )
            except ValueError:
                return None

            # Pre-bake Session N+1 opening using consolidated memory snapshot
            preview_after = deepcopy(latest_state)
            preview_after["memory"] = consolidated_mem
            preview_after["active_session"] = _new_session_state(current_session_num + 1, "")
            next_focus = self._compute_focus_for(preview_after, "")

            opening_text = ""
            card_ids: list[str] = []
            retractions = consolidated_mem.get("retractions", [])

            if opening_generator is not None:
                opening_text, card_ids = opening_generator(memory.context_snapshot(consolidated_mem), next_focus)
            elif isinstance(dream_payload.get("next_opening"), dict):
                raw_op = str(dream_payload["next_opening"].get("opening", "")).strip()
                if raw_op and not memory.is_retracted(raw_op, retractions) and not memory.contains_sensitive_pii(raw_op):
                    opening_text = raw_op
                    card_ids = [
                        str(c) for c in (dream_payload["next_opening"].get("cards") or []) if isinstance(c, str)
                    ][:2]

            if not opening_text or memory.is_retracted(opening_text, retractions) or memory.contains_sensitive_pii(opening_text):
                opening_text, card_ids = self._fallback_next_opening(row["name"], preview_after, next_focus)

            prebaked = {
                "for_session_num": current_session_num + 1,
                "based_on_session": current_session_num,
                "based_on_turn_count": len(session_turns),
                "opening": opening_text,
                "card_ids": card_ids[:2],
            }
            consolidated_mem["prebaked_next_opening"] = prebaked
            latest_state["memory"] = consolidated_mem
            latest_state["revision"] += 1

            if latest_state["memory"].get("child_name") and row["name"] in {"Leo", "小朋友", "New Kid"}:
                db.execute("UPDATE profiles SET name = ? WHERE id = ?", (latest_state["memory"]["child_name"], pid))

            db.execute(
                """
                INSERT OR REPLACE INTO memory_snapshots(
                    profile_id, version, session_num, created_at, source,
                    snapshot_json, diff_json, prebaked_opening_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    consolidated_mem["snapshot_version"],
                    current_session_num,
                    time.time(),
                    dream_source,
                    _dump(consolidated_mem),
                    _dump(diff),
                    _dump(prebaked),
                ),
            )
            self._save(db, pid, latest_state)
            return prebaked

    def start_next_session(
        self,
        pid: str,
        summarizer: Callable[[int, list[dict], dict], dict | None] | None = None,
        opening_generator: Callable[[dict, dict], tuple[str, list[str]]] | None = None,
        dreamer: Callable[[int, dict, list[dict], dict, dict], dict | None] | None = None,
    ) -> dict:
        """Launch Session N+1 instantaneously from pre-baked Dreaming cache (0ms), or consolidate on demand."""
        self._cancel_idle_dream_timer(pid)
        with self._conn() as db:
            row, state = self._load(db, pid)
        current_session_num = state["active_session"]["session_num"]
        turns = self.session_turns(pid, current_session_num, limit=50)

        prebaked = state["memory"].get("prebaked_next_opening")
        can_use_prebaked = (
            isinstance(prebaked, dict)
            and prebaked.get("for_session_num") == current_session_num + 1
            and prebaked.get("based_on_turn_count") == len(turns)
            and bool(prebaked.get("opening"))
            and summarizer is None
            and opening_generator is None
        )

        if turns and not can_use_prebaked:
            use_dreamer = dreamer if (dreamer is not None or summarizer is None) else None
            if use_dreamer is None and summarizer is None:
                use_dreamer = self.default_dreamer
            prebaked = self.run_dream(
                pid,
                dreamer=use_dreamer,
                summarizer=summarizer,
                opening_generator=opening_generator,
            )

        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            row, state = self._load(db, pid)
            next_num = state["active_session"]["session_num"] + 1
            preview_state = deepcopy(state)
            preview_state["active_session"] = _new_session_state(next_num, "")
            next_focus = self._compute_focus_for(preview_state, "")
            curr = self._curr_for(state)
            is_immersion = cores.normalize_core_mode(state.get("core_mode")) == cores.CORE_IMMERSION

            opening_text = ""
            card_ids: list[str] = []
            pb = state["memory"].get("prebaked_next_opening")
            if isinstance(pb, dict) and pb.get("for_session_num") == next_num and pb.get("opening"):
                opening_text = pb["opening"]
                card_ids = list(pb.get("card_ids") or [])[:2]
            else:
                if opening_generator:
                    opening_text, card_ids = opening_generator(
                        memory.context_snapshot(state.get("memory", {})),
                        next_focus,
                    )
                if not opening_text:
                    opening_text, card_ids = self._fallback_next_opening(row["name"], state, next_focus)

            state["memory"]["prebaked_next_opening"] = None
            cards = [] if is_immersion else [c for cid in card_ids[:2] if (c := curr.card_for(cid))]
            state["active_session"] = _new_session_state(next_num, opening_text, cards)
            state["revision"] += 1
            self._save(db, pid, state)

        return self.public_state(pid)

    def _fallback_next_opening(self, fallback_name: str, state: dict, next_focus: dict) -> tuple[str, list[str]]:
        mem = memory.ensure_memory_schema(state.get("memory", {}))
        name = mem.get("child_name") or fallback_name
        snowball = next_focus.get("snowball_familiar_bank", [])
        if cores.normalize_core_mode(state.get("core_mode")) == cores.CORE_IMMERSION:
            buddy_item = next((s for s in snowball if s.get("zh") and s["zh"] != "你好"), None)
            if buddy_item:
                sfx_id = buddy_item.get("sfx") or "happy_cheer"
                return f"[SFX:chime_hello] 你好呀{name}！ [SFX:{sfx_id}] 听，{buddy_item['zh']}又来陪你玩啦！", []
            return f"[SFX:chime_hello] 你好呀{name}！ [SFX:clap_beat] 来和小狐狸拍拍手吧！", []

        retractions = mem.get("retractions", [])
        greet_zh = "你好" if any(s["zh"].startswith("你好") for s in snowball) else None

        hook_memory = None
        active_threads = [t["text"] for t in mem.get("active_threads", []) if not memory.is_retracted(t["text"], retractions)]
        core_items = [c["text"] for c in mem.get("core_profile", []) if not memory.is_retracted(c["text"], retractions)]
        episodes = mem.get("episodic_summaries", [])
        last_highlights = [
            h for h in (episodes[-1].get("highlights") or [])
            if not memory.is_retracted(h, retractions)
        ] if episodes else []

        if last_highlights:
            hook_memory = last_highlights[0]
        elif core_items:
            hook_memory = core_items[-1]
        elif active_threads:
            hook_memory = active_threads[-1]

        prefix = f"{greet_zh}, {name}! " if greet_zh else f"Hey {name}, welcome back! "
        if hook_memory:
            body = f"I still remember what you shared last time ({hook_memory[:55]})! What's new with you today?"
        else:
            body = "So happy to hang out again! What fun thing happened today?"
        cards = ["voc_nihao"] if greet_zh else []
        return prefix + body, cards

    def mutate_memory(self, pid: str, op: str, value: str = "") -> dict:
        self._cancel_idle_dream_timer(pid)
        if op == "dream":
            self.run_dream(pid, dreamer=self.default_dreamer)
            return self.public_state(pid)

        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            _, state = self._load(db, pid)
            mem = state.setdefault("memory", memory.initial_memory())
            session_num = state["active_session"]["session_num"]
            if op == "add_fact" and value.strip():
                memory.add_manual_fact(mem, value.strip(), session_num)
            elif op == "remove_fact":
                memory.retract_fact(mem, value, session_num)
            elif op == "set_language" and value in {"bilingual", "english", "chinese"}:
                state["language_mode"] = value
            elif op == "set_core" and value in cores.VALID_CORES:
                state["core_mode"] = value
                state["active_session"]["active_playlet"] = None
                mem["prebaked_next_opening"] = None
                if value == cores.CORE_IMMERSION:
                    state["language_mode"] = "chinese"
                    state["active_session"]["ui_cards"] = []
                elif state.get("language_mode") == "chinese":
                    state["language_mode"] = "bilingual"
            elif op == "set_immersion_tier" and value in cores.VALID_IMMERSION_TIERS:
                state["immersion_tier"] = value
                state["active_session"]["auto_explorer_unlocked"] = value == cores.TIER_EXPLORER
                mem["prebaked_next_opening"] = None
            state["revision"] += 1
            self._save(db, pid, state)
        return self.public_state(pid)
