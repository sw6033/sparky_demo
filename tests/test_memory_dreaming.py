import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from sparky import memory
from sparky.curriculum import Curriculum
from sparky.store import Store


class MemoryAndDreamingTests(unittest.TestCase):
    def setUp(self):
        self.curriculum = Curriculum()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "dream.sqlite3", self.curriculum)
        self.addCleanup(self.store.close)

    def test_module1_four_layer_funnel_and_core_profile_anti_eviction(self):
        created = self.store.create_profile("Maya", preset="fresh")
        pid = created["profile"]["id"]

        # Seed 2 durable core profile facts manually
        self.store.mutate_memory(pid, "add_fact", "Has a golden retriever named DouDou")
        self.store.mutate_memory(pid, "add_fact", "Loves building Lego dinosaurs")

        # Live turn notes stay in Layer 2 `candidate_notes` and do NOT immediately pollute Layer 4 `core_profile`
        ctx1 = self.store.prepare_turn_context(pid, "t1", "I drew a rainbow rocket!")
        self.store.commit_turn(
            pid,
            "t1",
            "I drew a rainbow rocket!",
            "text",
            "A rainbow rocket sounds awesome!",
            {"move": "companionship_only", "memory_notes": ["Drew a rainbow rocket"]},
            ctx1["focus"],
        )
        ctx2 = self.store.prepare_turn_context(pid, "t2", "Next turn")
        self.assertEqual(
            ctx2["memory"]["core_profile"],
            ["Has a golden retriever named DouDou", "Loves building Lego dinosaurs"],
        )

        # Flood 10 turns of one-off daily chatter and creative notes; durable core profile items must survive!
        for i in range(3, 13):
            tid = f"t{i}"
            ctx = self.store.prepare_turn_context(pid, tid, f"Fun craft project #{i}")
            self.store.commit_turn(
                pid,
                tid,
                f"I painted craft project number {i}!",
                "text",
                "Nice painting!",
                {"move": "companionship_only", "memory_notes": [f"Painted craft project {i}"]},
                ctx["focus"],
            )

        self.store.run_dream(pid)
        snap = self.store.prepare_turn_context(pid, "t_check", "Hi!")["memory"]
        self.assertIn("Has a golden retriever named DouDou", snap["core_profile"])
        self.assertIn("Loves building Lego dinosaurs", snap["core_profile"])
        self.assertLessEqual(len(snap["core_profile"]), memory.MAX_CORE_PROFILE)
        # Compact Layer-4 budget check
        serialized = json.dumps(
            {k: snap[k] for k in ("core_profile", "active_threads", "recent_episodes", "coach_playbook")},
            ensure_ascii=False,
        )
        self.assertLess(len(serialized), 1100)

    def test_module2_async_dream_prebakes_zero_llm_next_session_and_guards_turn_ids(self):
        created = self.store.create_profile("Leo", preset="fresh")
        pid = created["profile"]["id"]
        self.store.mutate_memory(pid, "add_fact", "Toy fox is named Blue")

        # Turn 1: real correction; Turn 2: pretend play roleplay
        ctx1 = self.store.prepare_turn_context(pid, "real-t1", "Oops, my toy fox is named Scout, not Blue!")
        st1 = self.store.commit_turn(
            pid,
            "real-t1",
            "Oops, my toy fox is named Scout, not Blue!",
            "text",
            "Got it, Scout!",
            {"move": "companionship_only", "memory_notes": ["Toy fox is named Scout"]},
            ctx1["focus"],
        )
        old_blue_id = next(
            x["id"] for x in st1["inspector"]["memory"]["core_profile"] if "Blue" in x["text"]
        )

        ctx2 = self.store.prepare_turn_context(pid, "play-t2", "Pretend I am Captain Mars Pirate!")
        self.store.commit_turn(
            pid,
            "play-t2",
            "Pretend I am Captain Mars Pirate!",
            "text",
            "Aye aye Captain!",
            {"move": "playlet_turn", "memory_notes": ["Lives on Mars as a pirate"]},
            ctx2["focus"],
        )

        # Mock online Dreamer that ALSO attempts to sneak in an ungrounded hallucinated fact with fake turn_id!
        mock_dreamer = MagicMock(
            return_value={
                "child_name": "Leo",
                "promote_core": [
                    {"text": "Hallucinated pet elephant", "source_turn_ids": ["nonexistent-turn-999"]},
                ],
                "supersede_core": [
                    {"old_id": old_blue_id, "new_text": "Toy fox is named Scout", "source_turn_ids": ["real-t1"]},
                ],
                "resolved_thread_ids": [],
                "new_threads": [
                    {"text": "Ask what adventure Scout the fox went on", "source_turn_ids": ["real-t1"]},
                ],
                "episode": {
                    "summary": "Leo corrected his toy fox's name to Scout and played space pretend.",
                    "highlights": ["Toy fox is named Scout"],
                    "practiced_zh": [],
                },
                "coach_playbook": ["Loves imaginative pirate and animal adventures"],
                "asr_boost_words": ["恐龙"],
                "next_opening": {
                    "opening": "Hey Leo! Did Scout your toy fox go on any new adventures today?",
                    "cards": [],
                },
            }
        )

        # Run async background Dreaming while child is offline
        worker = self.store.run_dream_async(pid, dreamer=mock_dreamer)
        worker.join(timeout=3.0)
        self.assertEqual(mock_dreamer.call_count, 1)

        # Verify Python guard blocked the ungrounded hallucination and wrote Copy-on-Write snapshot v1
        snaps = self.store.memory_snapshots(pid)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["version"], 1)
        self.assertIn("Hallucinated pet elephant", snaps[0]["diff"]["blocked_ungrounded"])

        pub_mid = self.store.public_state(pid)
        fact_texts = [f["text"] for f in pub_mid["inspector"]["memory"]["facts"]]
        self.assertEqual(fact_texts, ["Toy fox is named Scout"])

        # Now start Session 2: must consume pre-baked opening with ZERO extra LLM calls!
        failing_dreamer = MagicMock(side_effect=AssertionError("Should not call LLM when pre-baked opening is ready!"))
        s2 = self.store.start_next_session(pid, dreamer=failing_dreamer)
        self.assertEqual(failing_dreamer.call_count, 0)
        self.assertEqual(s2["session"]["session_num"], 2)
        self.assertIn("Scout", s2["session"]["reply"]["text"])

    def test_module2_copy_on_write_rollback_restores_previous_snapshot(self):
        created = self.store.create_profile("Zoe", preset="fresh")
        pid = created["profile"]["id"]

        ctx1 = self.store.prepare_turn_context(pid, "s1-t1", "I love painting rockets!")
        self.store.commit_turn(
            pid, "s1-t1", "I love painting rockets!", "text", "Awesome!",
            {"move": "companionship_only", "memory_notes": ["Loves painting rockets"]}, ctx1["focus"],
        )
        self.store.start_next_session(pid)  # Creates snapshot v1

        ctx2 = self.store.prepare_turn_context(pid, "s2-t1", "I built a blue castle!")
        self.store.commit_turn(
            pid, "s2-t1", "I built a blue castle!", "text", "Cool castle!",
            {"move": "companionship_only", "memory_notes": ["Built a blue castle"]}, ctx2["focus"],
        )
        self.store.run_dream(pid)  # Creates snapshot v2

        self.assertEqual(len(self.store.memory_snapshots(pid)), 2)
        rolled = self.store.rollback_memory_snapshot(pid, 1)
        facts = [f["text"] for f in rolled["inspector"]["memory"]["facts"]]
        self.assertEqual(facts, ["Loves painting rockets"])

    def test_module3_coach_playbook_self_learning_without_touching_mastery_ledger(self):
        created = self.store.create_profile("Maya", preset="returning_dino")
        pid = created["profile"]["id"]

        # Simulate: `either_or_choice` -> child succeeds; `situational_invite` -> child declines!
        c1 = self.store.prepare_turn_context(pid, "m1", "Tell me Chinese!")
        self.store.commit_turn(pid, "m1", "Tell me Chinese!", "text", "恐龙 还是 熊猫?", {"move": "either_or_choice"}, c1["focus"])

        c2 = self.store.prepare_turn_context(pid, "m2", "恐龙!")
        self.store.commit_turn(
            pid, "m2", "恐龙!", "text", "Yeah, 恐龙!",
            {"move": "recast_expand", "observations": [{"target_id": "voc_dino", "outcome": "scaffolded_use"}]},
            c2["focus"],
        )

        c3 = self.store.prepare_turn_context(pid, "m3", "What next?")
        self.store.commit_turn(pid, "m3", "What next?", "text", "Say a full sentence on your own!", {"move": "situational_invite"}, c3["focus"])

        c4 = self.store.prepare_turn_context(pid, "m4", "No thanks, that's too hard.")
        st_before_dream = self.store.commit_turn(
            pid, "m4", "No thanks, that's too hard.", "text", "No problem at all!",
            {"move": "cooldown", "observations": [{"target_id": "general", "outcome": "declined"}]},
            c4["focus"],
        )
        stages_before = {
            t["id"]: t["stage"]
            for u in st_before_dream["inspector"]["progress"]["units"]
            for t in u["targets"]
        }

        self.store.run_dream(
            pid,
            dreamer=lambda *_: {
                "promote_core": [],
                "supersede_core": [],
                "resolved_thread_ids": [],
                "new_threads": [],
                "episode": {"summary": "Practiced dinosaur choices.", "highlights": ["Picked 恐龙"], "practiced_zh": ["恐龙"]},
                "coach_playbook": ["Best topic bridge: inventing armor for Lego dinosaurs"],
                "asr_boost_words": ["霸王龙"],
                "next_opening": {"opening": "你好 Maya! Ready to hang out?", "cards": ["voc_nihao"]},
            },
        )

        next_ctx = self.store.prepare_turn_context(pid, "m5", "Hi!")
        playbook = next_ctx["focus"]["coach_playbook"]
        self.assertTrue(any("either_or_choice" in h for h in playbook))
        self.assertTrue(any("dinosaurs" in h for h in playbook))
        self.assertIn("霸王龙", next_ctx["hotwords"])

        # Hard guardrail: Dreaming MUST NEVER alter mastery_ledger stages!
        st_after_dream = self.store.public_state(pid)
        stages_after = {
            t["id"]: t["stage"]
            for u in st_after_dream["inspector"]["progress"]["units"]
            for t in u["targets"]
        }
        self.assertEqual(stages_before, stages_after)

    def test_module4_tombstone_prevents_dream_resurrection_and_pii_is_blocked(self):
        created = self.store.create_profile("Leo", preset="fresh")
        pid = created["profile"]["id"]

        # Child shares a treehouse fact AND sensitive PII
        c1 = self.store.prepare_turn_context(pid, "p1", "I have a secret treehouse in Maple Park!")
        st1 = self.store.commit_turn(
            pid, "p1", "I have a secret treehouse in Maple Park!", "text", "Cool!",
            {
                "move": "companionship_only",
                "memory_notes": [
                    "Has a secret treehouse in Maple Park",
                    "Lives at 128 Oak Street",
                    " goes to Lincoln Elementary School",
                    "Mom phone 415-890-1234",
                ],
            },
            c1["focus"],
        )
        # PII notes were immediately blocked at Layer-2 intake!
        facts_now = [f["text"] for f in st1["inspector"]["memory"]["facts"]]
        self.assertEqual(facts_now, ["Has a secret treehouse in Maple Park"])

        # Parent deletes the treehouse fact -> creates retraction tombstone
        fact_id = st1["inspector"]["memory"]["facts"][0]["id"]
        self.store.mutate_memory(pid, "remove_fact", fact_id)

        # Even if an online Dreamer re-reads raw turn `p1` and tries to re-promote "treehouse in Maple Park",
        # the Python tombstone guard MUST block it from coming back!
        self.store.run_dream(
            pid,
            dreamer=lambda *_: {
                "promote_core": [
                    {"text": "Leo has a secret treehouse in Maple Park", "source_turn_ids": ["p1"]},
                    {"text": "Attends Lincoln Elementary School", "source_turn_ids": ["p1"]},
                ],
                "supersede_core": [],
                "resolved_thread_ids": [],
                "new_threads": [{"text": "Ask about the Maple Park treehouse", "source_turn_ids": ["p1"]}],
                "episode": {"summary": "Chatted with Leo.", "highlights": ["Secret treehouse in Maple Park"], "practiced_zh": []},
                "coach_playbook": [],
                "next_opening": {"opening": "Hey Leo! How is your treehouse in Maple Park?", "cards": []},
            },
        )

        s2 = self.store.start_next_session(pid)
        self.assertEqual(s2["inspector"]["memory"]["facts"], [])
        self.assertEqual(s2["inspector"]["memory"]["active_threads"], [])
        self.assertNotIn("treehouse", s2["session"]["reply"]["text"].lower())
        self.assertNotIn("maple park", s2["session"]["reply"]["text"].lower())


if __name__ == "__main__":
    unittest.main()
