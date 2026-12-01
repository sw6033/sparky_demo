import base64
import io
import json
import os
import struct
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from urllib import request

from server import make_server
from sparky import cores, sfx, speech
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

    def test_sfx_synthesizer_breathing_gap_and_external_wav_override(self):
        breath_samples = int(sfx.PCM_RATE * sfx.POST_SFX_BREATH_MS / 1000.0)
        for sfx_id in sfx.KNOWN_SFX:
            pcm = sfx.pcm_for_sfx(sfx_id)
            self.assertIsNotNone(pcm, f"Missing PCM for {sfx_id}")
            self.assertEqual(len(pcm) % 2, 0)
            sample_count = len(pcm) // 2
            samples = struct.unpack(f"<{sample_count}h", pcm)
            self.assertGreater(max(abs(x) for x in samples), 1500)
            # Verify 220ms post-SFX cognitive breathing silence tail so TTS never collides abruptly with SFX
            self.assertTrue(all(x == 0 for x in samples[-breath_samples:]))

        # Verify dropping a real recorded .wav asset overrides synthesized fallback and resamples to 24kHz
        custom_sfx_dir = Path(self.tmp.name) / "sfx_pack"
        custom_sfx_dir.mkdir()
        wav_file = custom_sfx_dir / "dog_bark.wav"
        with wave.open(str(wav_file), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(struct.pack("<" + "h" * 1600, *([12000] * 1600)))

        overridden = sfx.pcm_for_sfx("dog_bark", asset_dir=custom_sfx_dir)
        self.assertIsNotNone(overridden)
        # 0.1s @ 24kHz (2400 samples) + 220ms breath (5280 samples) = 7680 samples -> 15360 bytes
        self.assertEqual(len(overridden), (2400 + breath_samples) * 2)

        clean, found = sfx.extract_sfx_tags("[SFX:door_knock] 笃笃笃！ [SFX:dog_bark] 汪汪，小狗来啦！")
        self.assertEqual(clean, "笃笃笃！ 汪汪，小狗来啦！")
        self.assertEqual(found, ["door_knock", "dog_bark"])

    def test_immersion_curriculum_fuzzy_toddler_phonetics_and_aliases(self):
        bundle = cores.CurriculumBundle()
        imm = bundle.immersion
        self.assertEqual([u["id"] for u in imm.units], ["im1_knock_animals", "im2_yummy_crunch", "im3_rhythm_body"])
        all_en = {spec["en"].lower() for spec in imm.targets.values()}
        self.assertFalse({"red", "blue", "yellow", "green"} & all_en)

        # Exact sound & reduplicated alias
        self.assertEqual(cores.match_immersion_target(imm, "汪汪！")[0], (imm.target("voc_dog"), "onomatopoeia"))
        self.assertEqual(cores.match_immersion_target(imm, "狗狗")[0], (imm.target("voc_dog"), "word"))

        # Fuzzy toddler pronunciations (velar fronting g/k->d/t, nasal merge ing->in, retroflex sh->s)
        for mispronounced, expected_id in (
            ("小斗", "voc_dog"),
            ("小豆", "voc_dog"),
            ("平果", "voc_apple"),
            ("品朵", "voc_apple"),
            ("桶龙", "voc_dino"),
            ("喝岁", "voc_water"),
            ("拍拍守", "voc_clap"),
        ):
            hits = cores.match_immersion_target(imm, mispronounced)
            self.assertTrue(hits, f"Expected fuzzy hit for '{mispronounced}'")
            self.assertEqual(hits[0][0]["id"], expected_id)
            self.assertEqual(hits[0][1], "fuzzy")

    @patch("sparky.speech.connections.urlopen")
    def test_mandarin_locked_asr_and_motherese_tts_instructions_for_core_b(self, mock_urlopen):
        mock_urlopen.return_value = io.BytesIO(json.dumps({"text": "小狗"}).encode("utf-8"))
        out = speech.transcribe(
            "test-key",
            base64.b64encode(b"fake-webm").decode("ascii"),
            "audio/webm",
            hotwords=["小狗", "汪汪"],
            core_mode=cores.CORE_IMMERSION,
        )
        self.assertEqual(out, "小狗")
        req = mock_urlopen.call_args.args[0]
        # Core B sends ONLY `zh` (1 language field), never `en`!
        self.assertEqual(req.data.count(b'name="languages[]"'), 1)
        self.assertIn("幼儿中文口语".encode("utf-8"), req.data)

        sprout_inst = speech.tts_instructions_for(cores.CORE_IMMERSION, cores.TIER_SPROUT)
        explorer_inst = speech.tts_instructions_for(cores.CORE_IMMERSION, cores.TIER_EXPLORER)
        bridge_inst = speech.tts_instructions_for(cores.CORE_BRIDGE)
        self.assertIn("25% slower", sprout_inst)
        self.assertIn("Motherese", sprout_inst)
        self.assertIn("4-5 year old", explorer_inst)
        self.assertIn("bilingual", bridge_inst)

    def test_carousel_two_turn_max_dwell_and_explorer_tier_switch(self):
        st = self.store.create_profile("团团", preset="immersion_toddler")
        pid = st["profile"]["id"]

        # Turn 1 & Turn 2 passive silence stay on `voc_dog`; Turn 3 rotates smoothly to `voc_cat`!
        seen_targets = []
        seen_beats = []
        for idx in range(1, 4):
            ctx = self.store.prepare_turn_context(pid, f"sil-{idx}", "[安静倾听留白]", signal="silence_timeout")
            seen_targets.append(ctx["focus"]["primary_targets"][0]["id"])
            seen_beats.append(ctx["focus"]["carousel_beat"])
            raw_reply, meta = cores.offline_immersion_turn(ctx["curriculum"], "[安静倾听留白]", ctx)
            clean_reply, sfx_ids = sfx.extract_sfx_tags(raw_reply)
            meta["sfx_played"] = sfx_ids
            meta["audio_script"] = raw_reply
            self.store.commit_turn(pid, f"sil-{idx}", "[安静倾听留白]", "silence_timeout", clean_reply, meta, ctx["focus"])

        self.assertEqual(seen_targets, ["voc_dog", "voc_dog", "voc_cat"])
        self.assertEqual(seen_beats, ["scene_setup", "interactive_invite", "scene_transition"])

        # Explicit switch to B2 Explorer tier (3.5-5y)
        exp_state = self.store.mutate_memory(pid, "set_immersion_tier", cores.TIER_EXPLORER)
        self.assertEqual(exp_state["immersion_tier"], cores.TIER_EXPLORER)
        self.assertEqual(exp_state["effective_immersion_tier"], cores.TIER_EXPLORER)

    def test_seamless_core_switch_preserves_shared_mastery_ledger_and_memory(self):
        st = self.store.create_profile("团团", preset="immersion_toddler")
        pid = st["profile"]["id"]
        self.assertEqual(st["core_mode"], cores.CORE_IMMERSION)
        self.assertEqual(st["session"]["ui_cards"], [])

        self.store.mutate_memory(pid, "add_fact", "Loves plush puppies")

        for idx, utter in enumerate(("汪汪", "狗狗", "你好"), 1):
            ctx = self.store.prepare_turn_context(pid, f"t{idx}", utter, signal="speech")
            reply, meta = cores.offline_immersion_turn(ctx["curriculum"], utter, ctx)
            clean_reply, sfx_ids = sfx.extract_sfx_tags(reply)
            if sfx_ids:
                meta["sfx_played"] = sfx_ids
                meta["audio_script"] = reply
            after = self.store.commit_turn(pid, f"t{idx}", utter, "text", clean_reply, meta, ctx["focus"])
            self.assertEqual(after["session"]["ui_cards"], [])

        switched = self.store.mutate_memory(pid, "set_core", cores.CORE_BRIDGE)
        self.assertEqual(switched["core_mode"], cores.CORE_BRIDGE)
        self.assertEqual(switched["language_mode"], "bilingual")
        facts = [f["text"] for f in switched["inspector"]["memory"]["facts"]]
        self.assertIn("Loves plush puppies", facts)
        bridge_stages = {
            t["id"]: t["stage"]
            for u in switched["inspector"]["progress"]["units"]
            for t in u["targets"]
        }
        self.assertIn(bridge_stages["voc_nihao"], {"scaffolded", "practiced", "mastered"})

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

    def test_empty_or_english_gibberish_asr_becomes_babble_and_explorer_preset_works(self):
        created = self._post_json("/api/profile", {"op": "create", "name": "果果", "preset": "immersion_explorer"})
        pid = created["state"]["profile"]["id"]
        self.assertEqual(created["state"]["core_mode"], cores.CORE_IMMERSION)
        self.assertEqual(created["state"]["effective_immersion_tier"], cores.TIER_EXPLORER)

        # Simulate ASR returning random English noise ("oh yeah") on a toddler coo -> rescued into babble!
        with patch("server.speech.transcribe", return_value="oh yeah"), patch(
            "server.speech.stream_tts_pcm", return_value=iter([b"\x08\x00" * 60])
        ) as mock_tts:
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
        # Verify TTS received Core B + Explorer tier voice kwargs!
        self.assertEqual(mock_tts.call_args.kwargs.get("core_mode"), cores.CORE_IMMERSION)
        self.assertEqual(mock_tts.call_args.kwargs.get("immersion_tier"), cores.TIER_EXPLORER)


if __name__ == "__main__":
    unittest.main()
