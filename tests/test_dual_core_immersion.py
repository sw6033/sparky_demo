import base64
import json
import os
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib import request

from server import make_server
from sparky import cores, sfx
from sparky.curriculum import Curriculum
from sparky.store import Store


class DualCoreImmersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "", "SPARKY_MODEL_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.curriculum = Curriculum()
        self.store = Store(Path(self.tmp.name) / "dual_core.db", self.curriculum)
        self.addCleanup(self.store.close)

    def test_sfx_synthesizer_and_atom_splitter(self):
        for sfx_id in sfx.KNOWN_SFX:
            pcm = sfx.pcm_for_sfx(sfx_id)
            self.assertIsNotNone(pcm, f"Missing PCM for {sfx_id}")
            self.assertEqual(len(pcm) % 2, 0)
            self.assertGreater(len(pcm), 2000)
            sample_count = len(pcm) // 2
            samples = struct.unpack(f"<{sample_count}h", pcm)
            self.assertGreater(max(abs(x) for x in samples), 1500)

        self.assertIsNone(sfx.pcm_for_sfx("unknown_effect"))

        clean, found = sfx.extract_sfx_tags("[SFX:door_knock] 笃笃笃！ [SFX:dog_bark] 汪汪，小狗来啦！")
        self.assertEqual(clean, "笃笃笃！ 汪汪，小狗来啦！")
        self.assertEqual(found, ["door_knock", "dog_bark"])

        atoms = sfx.split_audio_atoms("[SFX:door_knock] 笃笃笃！ [SFX:dog_bark] 小狗来啦！")
        self.assertEqual(
            atoms,
            [
                ("sfx", "door_knock"),
                ("speech", "笃笃笃！"),
                ("sfx", "dog_bark"),
                ("speech", "小狗来啦！"),
            ],
        )

    def test_immersion_curriculum_prunes_visual_only_concepts_and_matches_aliases(self):
        bundle = cores.CurriculumBundle()
        imm = bundle.immersion
        self.assertEqual([u["id"] for u in imm.units], ["im1_knock_animals", "im2_yummy_crunch", "im3_rhythm_body"])
        # Screenless curriculum must not include purely visual color concepts
        all_en = {spec["en"].lower() for spec in imm.targets.values()}
        self.assertFalse({"red", "blue", "yellow", "green"} & all_en)
        # Every concrete immersion vocab carries an acoustic SFX anchor
        for tid, spec in imm.targets.items():
            if spec["kind"] == "vocab":
                self.assertIn(spec.get("sfx"), sfx.KNOWN_SFX, f"{tid} missing valid sfx")

        hits_sound = cores.match_immersion_target(imm, "汪汪！")
        self.assertEqual(hits_sound[0][0]["id"], "voc_dog")
        self.assertEqual(hits_sound[0][1], "onomatopoeia")

        hits_alias = cores.match_immersion_target(imm, "狗狗")
        self.assertEqual(hits_alias[0][0]["id"], "voc_dog")
        self.assertEqual(hits_alias[0][1], "word")

    def test_seamless_core_switch_preserves_shared_mastery_ledger_and_memory(self):
        st = self.store.create_profile("团团", preset="immersion_toddler")
        pid = st["profile"]["id"]
        self.assertEqual(st["core_mode"], cores.CORE_IMMERSION)
        self.assertEqual(st["session"]["ui_cards"], [])
        self.assertIn("dog_bark", st["session"]["reply"]["sfx"])
        self.assertNotIn("[SFX:", st["session"]["reply"]["text"])

        # Add a durable parent/manual fact while in Core B
        self.store.mutate_memory(pid, "add_fact", "Loves plush puppies")

        # Practice shared vocab (`voc_dog` & `voc_nihao`) in Core B
        for idx, utter in enumerate(("汪汪", "狗狗", "你好"), 1):
            ctx = self.store.prepare_turn_context(pid, f"t{idx}", utter, signal="speech")
            reply, meta = cores.offline_immersion_turn(ctx["curriculum"], utter, ctx)
            clean_reply, sfx_ids = sfx.extract_sfx_tags(reply)
            if sfx_ids:
                meta["sfx_played"] = sfx_ids
                meta["audio_script"] = reply
            after = self.store.commit_turn(pid, f"t{idx}", utter, "text", clean_reply, meta, ctx["focus"])
            self.assertEqual(after["session"]["ui_cards"], [])

        # Switch profile from Core B (2-4y screenless immersion) -> Core A (5-8y bilingual bridge)!
        switched = self.store.mutate_memory(pid, "set_core", cores.CORE_BRIDGE)
        self.assertEqual(switched["core_mode"], cores.CORE_BRIDGE)
        self.assertEqual(switched["language_mode"], "bilingual")
        # Shared memory and shared target ID (`voc_nihao`) transfer with zero loss!
        facts = [f["text"] for f in switched["inspector"]["memory"]["facts"]]
        self.assertIn("Loves plush puppies", facts)
        bridge_stages = {
            t["id"]: t["stage"]
            for u in switched["inspector"]["progress"]["units"]
            for t in u["targets"]
        }
        self.assertIn(bridge_stages["voc_nihao"], {"scaffolded", "practiced", "mastered"})

        # Switch back to Core B -> `voc_dog` mastery is still preserved!
        back = self.store.mutate_memory(pid, "set_core", cores.CORE_IMMERSION)
        imm_stages = {
            t["id"]: t["stage"]
            for u in back["inspector"]["progress"]["units"]
            for t in u["targets"]
        }
        self.assertIn(imm_stages["voc_dog"], {"practiced", "mastered"})


class DualCoreServerStreamingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "", "SPARKY_MODEL_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

        self.server = make_server(
            port=0,
            db_path=Path(self.tmp.name) / "immersion_srv.db",
            curriculum=Curriculum(),
            speech_key="test-speech-key",
            prewarm=False,
        )
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)

    def _post_json(self, path: str, body: dict) -> dict:
        req = request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())

    def _post_ndjson(self, path: str, body: dict) -> list[dict]:
        req = request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with request.urlopen(req, timeout=8) as resp:
            lines = [line.strip() for line in resp.read().decode("utf-8").splitlines() if line.strip()]
        return [json.loads(line) for line in lines]

    def test_empty_asr_becomes_joyful_babble_in_immersion_core_and_streams_sfx_pcm(self):
        created = self._post_json("/api/profile", {"op": "create", "name": "团团", "preset": "immersion_toddler"})
        pid = created["state"]["profile"]["id"]
        self.assertEqual(created["state"]["core_mode"], cores.CORE_IMMERSION)

        # Simulate toddler giggle/babble where ASR returns "" -> Core B promotes to babble instead of "没有听清"!
        with patch("server.speech.transcribe", return_value=""), patch(
            "server.speech.stream_tts_pcm", return_value=iter([b"\x08\x00" * 60])
        ):
            events = self._post_ndjson(
                "/api/turn",
                {
                    "profile": pid,
                    "turn": "imm-babble-1",
                    "audio": base64.b64encode(b"webm-babble").decode("ascii"),
                    "media": "audio/webm",
                    "want_audio": True,
                },
            )

        types = [e["type"] for e in events]
        self.assertNotIn("empty", types)
        self.assertIn("signal_promoted", types)
        self.assertIn("sfx", types)
        self.assertIn("audio_pcm", types)
        sents = [e["text"] for e in events if e["type"] == "sentence"]
        self.assertTrue(all("[SFX:" not in s for s in sents))

        # Silence timeout signal also works without text/audio and streams SFX + clean Chinese sentences
        with patch("server.speech.stream_tts_pcm", return_value=iter([b"\x08\x00" * 60])):
            sil_events = self._post_ndjson(
                "/api/turn",
                {
                    "profile": pid,
                    "turn": "imm-silence-2",
                    "signal": "silence_timeout",
                    "want_audio": True,
                },
            )
        self.assertIn("sfx", [e["type"] for e in sil_events])
        state_ev = next(e["state"] for e in sil_events if e["type"] == "state")
        self.assertEqual(state_ev["session"]["ui_cards"], [])


if __name__ == "__main__":
    unittest.main()
