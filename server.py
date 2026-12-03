"""Sparky POC v2 Server: Streaming Cascade (ASR -> Streaming Brain -> Streaming PCM TTS)."""
from __future__ import annotations

import argparse
import base64
import json
import os
import queue
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from sparky import brain, cores, diagnostics, segments, sfx, speech
from sparky.curriculum import Curriculum, ROOT
from sparky.store import Conflict, Missing, Store


def _str(obj: dict, key: str, limit: int, allow_blank: bool = False) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or len(val) > limit or (not allow_blank and not val.strip()):
        raise ValueError(f"字段无效: {key}")
    return val.strip()


class SparkyHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def respond_json(self, status: int, data: object) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def respond_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _begin_ndjson(self) -> callable:
        self.protocol_version = "HTTP/1.1"
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store, no-transform")
        self.end_headers()
        write_lock = threading.Lock()

        def emit(payload: dict) -> None:
            raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            with write_lock:
                self.wfile.write(f"{len(raw):x}\r\n".encode("ascii") + raw + b"\r\n")
                self.wfile.flush()

        return emit

    def _finish_ndjson(self) -> None:
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def _stream_turn(self, body: dict) -> None:
        store: Store = self.server.store
        speech_key: str = self.server.speech_key
        pid = _str(body, "profile", 64)
        turn_id = _str(body, "turn", 100) if body.get("turn") else uuid.uuid4().hex
        core_mode = store.profile_core_mode(pid)
        raw_signal = str(body.get("signal") or "speech").strip()
        signal = raw_signal if raw_signal in {"speech", "babble", "silence_timeout"} else "speech"
        client_wants_audio = bool(body.get("want_audio", True))
        want_tts = bool(client_wants_audio and speech_key)
        want_audio_worker = bool(want_tts or (client_wants_audio and core_mode == cores.CORE_IMMERSION))

        # Apply piggybacked playback receipts from the previous reply first
        receipts = body.get("receipts") or []
        if isinstance(receipts, list):
            for rec in receipts[:64]:
                if isinstance(rec, dict) and isinstance(rec.get("reply"), str) and isinstance(rec.get("status"), str):
                    seg = rec.get("segment")
                    store.record_delivery(pid, rec["reply"], rec["status"], seg if type(seg) is int else None)

        store.ensure_not_cancelled(pid, turn_id)
        asr_stream_id = _str(body, "asr_stream", 100) if body.get("asr_stream") else ""
        has_audio = "audio" in body and body["audio"]
        if asr_stream_id or has_audio:
            encoded_audio = _str(body, "audio", 6 * 1024 * 1024) if has_audio else ""
            media = _str(body, "media", 100) if has_audio else ""
            user_text = ""
            source = "voice"
        elif signal in {"babble", "silence_timeout"}:
            encoded_audio = ""
            media = ""
            custom_txt = str(body.get("text") or "").strip()[:200]
            user_text = custom_txt or ("[宝宝开心发声]" if signal == "babble" else "[安静倾听留白]")
            source = signal
        else:
            encoded_audio = ""
            media = ""
            user_text = _str(body, "text", 800)
            source = "text"

        emit = self._begin_ndjson()
        turn_started = time.monotonic()
        timing: dict[str, float] = {}

        try:
            if asr_stream_id or has_audio:
                if not speech_key:
                    raise speech.SpeechError("服务端未配置 OpenAI 密钥，无法进行语音识别。")
                emit({"type": "stage", "stage": "asr"})
                t0 = time.monotonic()
                used_live_stream = False
                if asr_stream_id:
                    raw_vad_ms = body.get("vad_ms")
                    client_vad_ms = float(raw_vad_ms) if isinstance(raw_vad_ms, (int, float)) and 0 <= raw_vad_ms <= 60000 else 0.0
                    try:
                        user_text, live_asr_meta = speech.finish_asr_stream(asr_stream_id, vad_ms=client_vad_ms)
                        timing["asr_ms"] = diagnostics.elapsed(t0)
                        timing["asr_post_vad_ms"] = live_asr_meta.get("asr_post_vad_ms", timing["asr_ms"])
                        asr_mode = live_asr_meta.get("asr_mode", "live_stream")
                        used_live_stream = True
                    except speech.SpeechError:
                        if not has_audio:
                            raise
                if not used_live_stream:
                    pre_ctx = store.prepare_turn_context(pid, turn_id, "", signal=signal)
                    t0 = time.monotonic()
                    user_text = speech.transcribe(
                        speech_key,
                        encoded_audio,
                        media,
                        hotwords=pre_ctx.get("hotwords"),
                        core_mode=core_mode,
                    )
                    timing["asr_ms"] = diagnostics.elapsed(t0)
                    asr_mode = "batch_fallback" if asr_stream_id else "batch"
                store.ensure_not_cancelled(pid, turn_id)
                emit({"type": "transcript", "text": user_text, "asr_ms": timing["asr_ms"], "asr_mode": asr_mode})
                if core_mode == cores.CORE_IMMERSION and cores.should_promote_asr_to_babble(user_text):
                    signal = "babble"
                    source = "babble"
                    user_text = "[宝宝开心发声]"
                    emit({"type": "signal_promoted", "signal": "babble"})
                elif not user_text.strip():
                    emit({"type": "empty", "message": "没有听清，再说一次吧。"})
                    self._finish_ndjson()
                    return

            ctx = store.prepare_turn_context(pid, turn_id, user_text, signal=signal)
            if ctx.get("duplicate"):
                emit({"type": "state", "state": ctx["public"], "duplicate": True})
                self._finish_ndjson()
                return

            emit({"type": "stage", "stage": "thinking", "focus": ctx["focus"]})

            # Parallel 2-worker segment synthesis + ordered NDJSON audio emitter while Brain SSE streams!
            ordered_seg_queues: queue.Queue[tuple[int, queue.Queue] | None] = queue.Queue()
            cancelled_flag = threading.Event()
            tts_worker_error: list[str] = []
            early_sfx_emitted: list[str] = []
            tts_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sparky-tts") if want_audio_worker else None

            def _synthesize_segment(seg_idx: int, seg_text: str, seg_q: queue.Queue, skip_sfx: list[str]) -> None:
                seg_t0 = time.monotonic()
                remaining_skip = list(skip_sfx)
                logged_seg_first = False
                try:
                    store.ensure_not_cancelled(pid, turn_id)
                    atoms = sfx.split_audio_atoms(seg_text)
                    for atom_kind, atom_val in atoms:
                        if cancelled_flag.is_set():
                            seg_q.put(("cancelled", None))
                            return
                        store.ensure_not_cancelled(pid, turn_id)
                        if atom_kind == "sfx":
                            if remaining_skip and remaining_skip[0] == atom_val:
                                remaining_skip.pop(0)
                                continue
                            remaining_skip.clear()
                            pcm_bytes = sfx.pcm_for_sfx(atom_val)
                            if pcm_bytes:
                                seg_q.put(("sfx", atom_val))
                                seg_q.put(("pcm", "sfx", sfx.PCM_RATE, pcm_bytes))
                        elif atom_kind == "speech":
                            remaining_skip.clear()
                            if want_tts:
                                call_t0 = time.monotonic()
                                for pcm_chunk in speech.stream_tts_pcm(
                                    speech_key,
                                    atom_val,
                                    core_mode=core_mode,
                                    immersion_tier=ctx["focus"].get("immersion_tier", "sprout"),
                                ):
                                    if cancelled_flag.is_set():
                                        seg_q.put(("cancelled", None))
                                        return
                                    store.ensure_not_cancelled(pid, turn_id)
                                    if not logged_seg_first:
                                        logged_seg_first = True
                                        timing[f"tts_seg_{seg_idx}_first_chunk_ms"] = diagnostics.elapsed(call_t0)
                                    seg_q.put(("pcm", "voice", speech.PCM_RATE, pcm_chunk))
                    timing[f"tts_seg_{seg_idx}_ms"] = diagnostics.elapsed(seg_t0)
                    seg_q.put(("done", None))
                except Conflict:
                    cancelled_flag.set()
                    seg_q.put(("cancelled", None))
                except speech.SpeechError as exc:
                    seg_q.put(("error", str(exc)))

            def _emitter_worker() -> None:
                while not cancelled_flag.is_set():
                    seg_entry = ordered_seg_queues.get()
                    if seg_entry is None:
                        return
                    seg_idx, seg_q = seg_entry
                    while not cancelled_flag.is_set():
                        ev_type, *ev_data = seg_q.get()
                        if ev_type == "sfx":
                            emit({"type": "sfx", "segment": seg_idx, "sfx": ev_data[0]})
                        elif ev_type == "pcm":
                            audio_kind, rate, pcm_bytes = ev_data
                            now_ms = diagnostics.elapsed(turn_started)
                            timing.setdefault("server_first_pcm_ms", now_ms)
                            if audio_kind == "sfx":
                                timing.setdefault("server_first_sfx_ms", now_ms)
                            else:
                                timing.setdefault("server_first_voice_ms", now_ms)
                            emit(
                                {
                                    "type": "audio_pcm",
                                    "segment": seg_idx,
                                    "audio_kind": audio_kind,
                                    "rate": rate,
                                    "pcm": base64.b64encode(pcm_bytes).decode("ascii"),
                                }
                            )
                        elif ev_type == "done":
                            emit({"type": "segment_done", "segment": seg_idx})
                            break
                        elif ev_type == "error":
                            tts_worker_error.append(ev_data[0])
                            emit({"type": "tts_warning", "segment": seg_idx, "error": ev_data[0]})
                            return
                        elif ev_type == "cancelled":
                            return

            worker = threading.Thread(target=_emitter_worker, daemon=True) if want_audio_worker else None
            if worker:
                worker.start()

            seg_counter = 0
            final_reply = ""
            final_meta: dict = {}
            brain_stats: dict = {}

            try:
                for event_kind, *payload in brain.stream_turn(user_text, ctx):
                    store.ensure_not_cancelled(pid, turn_id)
                    if event_kind == "early_sfx":
                        sfx_id = payload[0]
                        if want_audio_worker:
                            pcm_bytes = sfx.pcm_for_sfx(sfx_id)
                            if pcm_bytes:
                                now_ms = diagnostics.elapsed(turn_started)
                                timing.setdefault("server_first_pcm_ms", now_ms)
                                timing.setdefault("server_first_sfx_ms", now_ms)
                                early_sfx_emitted.append(sfx_id)
                                emit({"type": "sfx", "segment": 0, "sfx": sfx_id})
                                emit(
                                    {
                                        "type": "audio_pcm",
                                        "segment": 0,
                                        "audio_kind": "sfx",
                                        "rate": sfx.PCM_RATE,
                                        "pcm": base64.b64encode(pcm_bytes).decode("ascii"),
                                    }
                                )
                    elif event_kind == "sentence":
                        sent_text = payload[0]
                        clean_sent, sent_sfx = sfx.extract_sfx_tags(sent_text)
                        emit(
                            {
                                "type": "sentence",
                                "segment": seg_counter,
                                "text": clean_sent,
                                **({"sfx": sent_sfx} if sent_sfx else {}),
                            }
                        )
                        if tts_pool and worker:
                            seg_q: queue.Queue = queue.Queue()
                            ordered_seg_queues.put((seg_counter, seg_q))
                            skip_list = list(early_sfx_emitted) if seg_counter == 0 else []
                            tts_pool.submit(_synthesize_segment, seg_counter, sent_text, seg_q, skip_list)
                        seg_counter += 1
                    elif event_kind == "done":
                        final_reply, final_meta, brain_stats = payload
            finally:
                if worker:
                    ordered_seg_queues.put(None)
                if tts_pool:
                    tts_pool.shutdown(wait=False)

            timing.update({k: v for k, v in brain_stats.items() if isinstance(v, (int, float))})
            committed_state = store.commit_turn(
                pid=pid,
                turn_id=turn_id,
                user_text=user_text,
                source=source,
                reply_text=final_reply,
                meta={**final_meta, "brain_source": brain_stats.get("source")},
                focus=ctx["focus"],
                timing=timing,
            )
            emit({"type": "state", "state": committed_state, "turn_id": turn_id})

            if worker:
                worker.join(timeout=45.0)
                if timing:
                    store.update_timing(pid, turn_id, timing)
            emit({"type": "complete", "turn_id": turn_id, "timing": timing})
        except Conflict as exc:
            cancelled_flag.set() if "cancelled_flag" in locals() else None
            emit({"type": "cancelled", "error": str(exc)})
        except (Missing, speech.SpeechError) as exc:
            emit({"type": "error", "error": str(exc), "code": 404 if isinstance(exc, Missing) else 502})
        except (ValueError, KeyError, TypeError) as exc:
            emit({"type": "error", "error": str(exc) or "输入参数无效。", "code": 400})
        except (BrokenPipeError, ConnectionResetError):
            return
        self._finish_ndjson()

    def _stream_greeting_speech(self, body: dict) -> None:
        store: Store = self.server.store
        speech_key: str = self.server.speech_key
        pid = _str(body, "profile", 64)
        state = store.public_state(pid)
        reply = state["session"]["reply"]
        has_any_sfx = any(seg.get("sfx") for seg in reply.get("segments", [])) or bool(reply.get("sfx"))
        if not speech_key and not has_any_sfx:
            return self.respond_json(503, {"error": "未配置语音合成密钥。"})
        emit = self._begin_ndjson()
        try:
            for seg in reply.get("segments", []):
                idx = seg["index"]
                emit(
                    {
                        "type": "sentence",
                        "segment": idx,
                        "text": seg["text"],
                        **({"sfx": seg.get("sfx")} if seg.get("sfx") else {}),
                    }
                )
                raw_script = seg.get("audio_script") or seg["text"]
                for atom_kind, atom_val in sfx.split_audio_atoms(raw_script):
                    if atom_kind == "sfx":
                        pcm_bytes = sfx.pcm_for_sfx(atom_val)
                        if pcm_bytes:
                            emit({"type": "sfx", "segment": idx, "sfx": atom_val})
                            emit(
                                {
                                    "type": "audio_pcm",
                                    "segment": idx,
                                    "audio_kind": "sfx",
                                    "rate": sfx.PCM_RATE,
                                    "pcm": base64.b64encode(pcm_bytes).decode("ascii"),
                                }
                            )
                    elif atom_kind == "speech" and speech_key:
                        for pcm_chunk in speech.stream_tts_pcm(
                            speech_key,
                            atom_val,
                            core_mode=state.get("core_mode", cores.CORE_BRIDGE),
                            immersion_tier=state.get("effective_immersion_tier") or "sprout",
                        ):
                            emit(
                                {
                                    "type": "audio_pcm",
                                    "segment": idx,
                                    "audio_kind": "voice",
                                    "rate": speech.PCM_RATE,
                                    "pcm": base64.b64encode(pcm_chunk).decode("ascii"),
                                }
                            )
                emit({"type": "segment_done", "segment": idx})
            emit({"type": "complete", "reply_id": reply["id"]})
        except speech.SpeechError as exc:
            emit({"type": "tts_warning", "error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            return
        self._finish_ndjson()

    def route(self) -> None:
        host = urlsplit("//" + self.headers.get("Host", "")).hostname or ""
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise PermissionError("此 POC 服务默认仅监听本机。")

        path = urlsplit(self.path).path
        store: Store = self.server.store
        curriculum: Curriculum = self.server.curriculum

        if self.command == "GET":
            if path == "/api/bootstrap":
                if self.server.prewarm and self.server.speech_key:
                    speech.warm(self.server.speech_key)
                profiles = store.list_profiles()
                if not profiles:
                    initial_state = store.create_profile("Leo", preset="fresh")
                    profiles = store.list_profiles()
                else:
                    initial_state = store.public_state(profiles[0]["id"])
                _, model_name, _ = brain.model_config()
                return self.respond_json(
                    200,
                    {
                        "profiles": profiles,
                        "state": initial_state,
                        "traces": store.recent_traces(initial_state["profile"]["id"], limit=20),
                        "curriculum": store.curricula.for_core(initial_state.get("core_mode")).summary(),
                        "curricula": {
                            cores.CORE_BRIDGE: store.curricula.bridge.summary(),
                            cores.CORE_IMMERSION: store.curricula.immersion.summary(),
                        },
                        "capabilities": {
                            "voice_enabled": bool(self.server.speech_key),
                            "sfx_enabled": True,
                            "brain_configured": brain.configured(),
                            "model": model_name if brain.configured() else "offline-fallback",
                            "asr_model": os.getenv("SPARKY_ASR_MODEL", speech.ASR_MODEL),
                            "tts_model": os.getenv("SPARKY_TTS_MODEL", speech.TTS_MODEL),
                        },
                    },
                )
            if m := re.fullmatch(r"/api/state/([a-f0-9]{32})", path):
                if self.server.prewarm and self.server.speech_key:
                    speech.warm(self.server.speech_key)
                pid = m.group(1)
                return self.respond_json(
                    200,
                    {
                        "state": store.public_state(pid),
                        "traces": store.recent_traces(pid, limit=25),
                    },
                )
            static_files = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/style.css": ("style.css", "text/css; charset=utf-8"),
                "/voice.js": ("voice.js", "application/javascript; charset=utf-8"),
                "/app.js": ("app.js", "application/javascript; charset=utf-8"),
            }
            if path in static_files:
                fname, mime = static_files[path]
                return self.respond_bytes(200, (ROOT / "web" / fname).read_bytes(), mime)
            raise Missing("路径不存在。")

        length = int(self.headers.get("Content-Length", "0"))
        max_len = 7 * 1024 * 1024 if path == "/api/turn" else (1024 * 1024 if path == "/api/asr/chunk" else 65536)
        if length <= 0 or length > max_len:
            raise ValueError("请求体长度无效。")
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象。")

        if path == "/api/warm":
            if self.server.speech_key:
                speech.warm(self.server.speech_key)
            return self.respond_json(200, {"ok": True, "voice_enabled": bool(self.server.speech_key)})
        if path == "/api/asr/chunk":
            if not self.server.speech_key:
                return self.respond_json(503, {"error": "未配置语音识别密钥。"})
            pid = _str(body, "profile", 64)
            stream_id = _str(body, "stream", 100)
            pcm_b64 = _str(body, "pcm", 700000)
            core_mode = store.profile_core_mode(pid)
            hotwords = None
            if body.get("seq", 0) == 0:
                pre_ctx = store.prepare_turn_context(pid, stream_id, "")
                hotwords = pre_ctx.get("hotwords")
            partial = speech.append_asr_stream_chunk(
                self.server.speech_key,
                stream_id,
                pcm_b64,
                hotwords=hotwords,
                core_mode=core_mode,
            )
            return self.respond_json(200, {"ok": True, "partial": partial})
        if path == "/api/asr/cancel":
            speech.cancel_asr_stream(_str(body, "stream", 100))
            return self.respond_json(200, {"ok": True})
        if path == "/api/turn":
            return self._stream_turn(body)
        if path == "/api/speech":
            return self._stream_greeting_speech(body)
        if path == "/api/profile":
            if self.server.prewarm and self.server.speech_key:
                speech.warm(self.server.speech_key)
            op = body.get("op", "create")
            if op == "delete":
                store.delete_profile(_str(body, "profile", 64))
                profiles = store.list_profiles()
                if not profiles:
                    state = store.create_profile("Leo", preset="fresh")
                    profiles = store.list_profiles()
                else:
                    state = store.public_state(profiles[0]["id"])
                return self.respond_json(200, {"profiles": profiles, "state": state, "traces": store.recent_traces(state["profile"]["id"])})
            preset = body.get("preset", "fresh")
            if preset not in {"fresh", "returning_dino", "immersion_toddler", "immersion_explorer"}:
                preset = "fresh"
            raw_core = body.get("core_mode")
            core_mode = raw_core if raw_core in cores.VALID_CORES else None
            raw_tier = body.get("immersion_tier")
            immersion_tier = raw_tier if raw_tier in cores.VALID_IMMERSION_TIERS else None
            name = str(body.get("name", "")).strip()[:32]
            state = store.create_profile(name, preset=preset, core_mode=core_mode, immersion_tier=immersion_tier)
            return self.respond_json(
                201,
                {
                    "profiles": store.list_profiles(),
                    "state": state,
                    "traces": store.recent_traces(state["profile"]["id"]),
                },
            )
        if path == "/api/session/next":
            pid = _str(body, "profile", 64)
            state = store.start_next_session(
                pid,
                summarizer=brain.summarize_session if not brain.configured() else None,
                opening_generator=brain.generate_session_opening if not brain.configured() else None,
                dreamer=brain.dream_consolidate if brain.configured() else None,
            )
            return self.respond_json(
                200,
                {
                    "profiles": store.list_profiles(),
                    "state": state,
                    "traces": store.recent_traces(pid, limit=25),
                },
            )
        if path == "/api/cancel":
            store.cancel_turn(_str(body, "profile", 64), _str(body, "turn", 100))
            return self.respond_json(200, {"ok": True})
        if path == "/api/delivery":
            seg = body.get("segment")
            store.record_delivery(
                _str(body, "profile", 64),
                _str(body, "reply", 64),
                _str(body, "status", 24),
                seg if type(seg) is int else None,
            )
            return self.respond_json(200, {"ok": True})
        if path == "/api/metrics":
            metrics = body.get("metrics")
            if not isinstance(metrics, dict):
                raise ValueError("无效指标。")
            clean_metrics = {k: round(float(v), 1) for k, v in metrics.items() if isinstance(v, (int, float)) and 0 <= v <= 300000}
            store.update_timing(_str(body, "profile", 64), _str(body, "turn", 100), clean_metrics)
            return self.respond_json(200, {"ok": True})
        if path == "/api/memory":
            pid = _str(body, "profile", 64)
            op = _str(body, "op", 32)
            val = str(body.get("value", ""))[:120]
            state = store.mutate_memory(pid, op, val)
            return self.respond_json(200, {"state": state})
        if path == "/api/curriculum/reload":
            store.curricula.reload()
            pid = body.get("profile")
            state = store.public_state(pid) if isinstance(pid, str) and len(pid) == 32 else None
            active_core = state.get("core_mode") if state else cores.CORE_BRIDGE
            summary = store.curricula.for_core(active_core).summary()
            return self.respond_json(200, {"curriculum": summary, "state": state})
        raise Missing("未知接口。")

    def handle_http(self) -> None:
        try:
            self.route()
        except Missing as exc:
            self.respond_json(404, {"error": str(exc) or "未找到资源。"})
        except Conflict as exc:
            self.respond_json(409, {"error": str(exc)})
        except PermissionError as exc:
            self.respond_json(403, {"error": str(exc)})
        except speech.SpeechError as exc:
            self.respond_json(502, {"error": str(exc)})
        except (ValueError, KeyError, TypeError) as exc:
            self.respond_json(400, {"error": str(exc) or "请求格式有误。"})
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = handle_http
    do_POST = handle_http


class SparkyServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_close(self) -> None:
        if getattr(self, "store", None):
            self.store.close()
        super().server_close()


def make_server(
    port: int,
    db_path: Path | str,
    curriculum: Curriculum | None = None,
    speech_key: str = "",
    prewarm: bool = False,
    idle_dream_seconds: float | None = None,
) -> SparkyServer:
    curr = curriculum or Curriculum()
    srv = SparkyServer(("127.0.0.1", port), SparkyHandler)
    srv.curriculum = curr
    srv.store = Store(
        db_path,
        curr,
        idle_dream_seconds=idle_dream_seconds,
        default_dreamer=brain.dream_consolidate if brain.configured() else None,
    )
    srv.speech_key = speech_key
    srv.prewarm = prewarm
    return srv


def main() -> None:
    parser = argparse.ArgumentParser(description="Sparky v2 双语陪伴+教学 POC 服务")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=ROOT / ".data" / "sparky_v2.sqlite3")
    parser.add_argument("--curriculum", type=Path, default=ROOT / "curriculum")
    parser.add_argument("--offline", action="store_true", help="强制离线规则模式（不调用 OpenAI）")
    args = parser.parse_args()

    key = ""
    if not args.offline:
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key and not brain.configured():
            try:
                from getpass import getpass

                entered = getpass("输入 OpenAI API Key（直接回车则使用本地离线演示模式）：").strip()
                if entered:
                    key = entered
            except (EOFError, KeyboardInterrupt):
                key = ""
        if key:
            os.environ.setdefault("OPENAI_API_KEY", key)
            os.environ.setdefault("SPARKY_MODEL_URL", "https://api.openai.com/v1/chat/completions")
            os.environ.setdefault("SPARKY_MODEL", "gpt-4.1")
            os.environ.setdefault("SPARKY_MODEL_KEY", key)
    else:
        os.environ["OPENAI_API_KEY"] = ""
        os.environ["SPARKY_MODEL_URL"] = ""

    idle_sec = float(os.getenv("SPARKY_DREAM_IDLE_SEC", "300"))
    srv = make_server(args.port, args.db, Curriculum(args.curriculum), speech_key=key, prewarm=bool(key), idle_dream_seconds=idle_sec)
    mode_label = "OpenAI Streaming Cascade (ASR -> GPT-4.1 -> PCM TTS)" if key else "Local Offline Fallback"
    print(f"Sparky POC v2 running at http://127.0.0.1:{srv.server_port}  [{mode_label}]", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
