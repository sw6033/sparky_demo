"""OpenAI Cascade speech layer: bilingual ASR + low-latency streaming PCM TTS."""
from __future__ import annotations

import base64
import io
import json
import os
import queue
import secrets
import socket
import threading
import time
import wave
from typing import Iterator
from urllib import error, parse, request

from . import connections

ASR_MODEL = "gpt-transcribe"
LIVE_ASR_MODEL = "gpt-live-transcribe"
TTS_MODEL = "gpt-realtime-2.1-mini"
DEFAULT_VOICE = "marin"
PCM_RATE = 24000
MAX_AUDIO_BYTES = 4 * 1024 * 1024
FORMATS = {
    "audio/webm": "webm",
    "audio/mp4": "mp4",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
}


class SpeechError(Exception):
    pass


def transcribe(
    key: str,
    encoded: str,
    media: str,
    hotwords: list[str] | None = None,
    core_mode: str = "bilingual_bridge",
) -> str:
    base_media = (media or "").split(";", 1)[0].strip().lower()
    if base_media not in FORMATS:
        raise ValueError("不支持的录音格式。")
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("无效录音数据。") from exc
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("录音为空或超过长度上限。")

    boundary = "sparky-" + secrets.token_hex(16)
    is_immersion = core_mode == "audio_immersion"
    fields = [("model", os.getenv("SPARKY_ASR_MODEL", ASR_MODEL))]
    if is_immersion:
        # Lock ASR strictly to Mandarin in Core B so 2-5yo toddler pronunciations are never hallucinated into random English words!
        fields.append(("languages[]", "zh"))
    else:
        fields.extend([("languages[]", "en"), ("languages[]", "zh")])

    if os.getenv("SPARKY_ASR_PROMPT", "1") != "0":
        if is_immersion:
            hw = "，".join((hotwords or [])[:16])
            hint = "幼儿中文口语与叠词发音：" + (hw if hw else "小狗，狗狗，汪汪，小猫，喵喵，你好，苹果，果果，喝水，拍拍手，恐龙")
            fields.append(("prompt", hint[:240]))
        elif hotwords:
            hint = "English and Mandarin child conversation. Mandarin words: " + ", ".join(hotwords[:14])
            fields.append(("prompt", hint[:240]))

    parts: list[bytes] = []
    for name, val in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode("utf-8"))
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="turn.{FORMATS[base_media]}"\r\n'
        f"Content-Type: {base_media}\r\n\r\n".encode("utf-8")
    )
    parts.extend([audio, f"\r\n--{boundary}--\r\n".encode("utf-8")])

    req = request.Request(
        "https://api.openai.com/v1/audio/transcriptions",
        data=b"".join(parts),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with connections.urlopen(req, timeout=35.0) as resp:
            result = json.loads(resp.read())
        text = result.get("text")
        if not isinstance(text, str) or len(text) > 1000:
            raise ValueError("Invalid ASR text")
        return text.strip()
    except error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise SpeechError(f"语音识别请求失败（HTTP {code}）。") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise SpeechError("语音识别暂时不可用，请重试或使用文字输入。") from None


def _connect_ws(url: str, key: str):
    """Use websocket-client if installed, otherwise fall back to zero-dependency StdlibWebSocket."""
    try:
        import websocket  # type: ignore

        return websocket.create_connection(
            url,
            header={"Authorization": f"Bearer {key}"},
            timeout=15,
            sslopt={"context": connections.tls_context()},
        )
    except ImportError:
        return connections.StdlibWebSocket.connect(
            url,
            headers={"Authorization": f"Bearer {key}"},
            timeout=15.0,
        )


def _asr_prompt_for(hotwords: list[str] | None, core_mode: str) -> str:
    if os.getenv("SPARKY_ASR_PROMPT", "1") == "0":
        return ""
    if core_mode == "audio_immersion":
        hw = "，".join((hotwords or [])[:16])
        return ("幼儿中文口语与叠词发音：" + (hw if hw else "小狗，狗狗，汪汪，小猫，喵喵，你好，苹果，果果，喝水，拍拍手，恐龙"))[:240]
    if hotwords:
        return ("English and Mandarin child conversation. Mandarin words: " + ", ".join(hotwords[:14]))[:240]
    return ""


def _set_ws_timeout(ws, timeout: float) -> None:
    if hasattr(ws, "settimeout"):
        ws.settimeout(timeout)
    elif hasattr(ws, "sock") and ws.sock is not None:
        ws.sock.settimeout(timeout)


def _open_realtime_asr(key: str):
    ws = _connect_ws("wss://api.openai.com/v1/realtime?intent=transcription", key)
    try:
        _set_ws_timeout(ws, 12.0)
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            ev = json.loads(ws.recv())
            if ev.get("type") == "session.created":
                return ws
            if ev.get("type") == "error":
                raise SpeechError("流式转写会话初始化失败。")
        raise SpeechError("流式转写握手超时。")
    except Exception:
        ws.close()
        raise


class LiveAsrSession:
    """Single-owner background WebSocket session streaming PCM16 to gpt-live-transcribe while user speaks."""

    def __init__(self, key: str, stream_id: str, hotwords: list[str] | None = None, core_mode: str = "bilingual_bridge"):
        self.key = key
        self.stream_id = stream_id
        self.hotwords = list(hotwords or [])
        self.core_mode = core_mode
        self.created_at = time.monotonic()

        self._lock = threading.Lock()
        self.deltas: list[str] = []
        self.last_delta_at: float = 0.0
        self.completed_transcript: str | None = None
        self.error_msg: str | None = None
        self.total_pcm_bytes = 0

        self._cmd_q: queue.Queue[tuple[str, bytes | None]] = queue.Queue()
        self._pending_appends = 0
        self._flushed_event = threading.Event()
        self._flushed_event.set()
        self._completed_event = threading.Event()
        self._thread = threading.Thread(target=self._io_loop, daemon=True, name=f"sparky-asr-{stream_id[:8]}")
        self._thread.start()

    def append_pcm(self, pcm_bytes: bytes) -> str:
        if not pcm_bytes:
            return self.partial_text()
        with self._lock:
            if self.error_msg:
                raise SpeechError(self.error_msg)
            self.total_pcm_bytes += len(pcm_bytes)
            if self.total_pcm_bytes > MAX_AUDIO_BYTES * 2:
                raise ValueError("流式录音超过长度上限。")
            self._pending_appends += 1
            self._flushed_event.clear()
        self._cmd_q.put(("append", pcm_bytes))
        return self.partial_text()

    def partial_text(self) -> str:
        with self._lock:
            return "".join(self.deltas).strip()

    def finish(self, vad_ms: float = 0.0) -> tuple[str, dict]:
        t0 = time.monotonic()
        self._flushed_event.wait(timeout=4.0)
        with self._lock:
            if self.error_msg:
                raise SpeechError(self.error_msg)
            has_deltas = bool("".join(self.deltas).strip())
            quiet_sec = (time.monotonic() - self.last_delta_at) if self.last_delta_at else 0.0
            total_bytes = self.total_pcm_bytes

        if total_bytes < 3200 and not has_deltas:
            self._cmd_q.put(("cancel", None))
            return "", {"asr_mode": "empty_short", "asr_post_vad_ms": round((time.monotonic() - t0) * 1000, 1)}

        # If deltas already arrived and user either paused through VAD (>=600ms) or deltas are already quiet (>=160ms),
        # confirm deltas stay quiet for >=160ms and harvest in ~0ms without paying a cross-ocean commit round trip!
        # If deltas are still actively arriving (e.g. instant push-to-talk release), fall through to explicit commit.
        if has_deltas and (vad_ms >= 600.0 or quiet_sec >= 0.16):
            settle_deadline = time.monotonic() + 0.18
            while time.monotonic() < settle_deadline:
                with self._lock:
                    q_now = (time.monotonic() - self.last_delta_at) if self.last_delta_at else 0.0
                if q_now >= 0.16:
                    break
                time.sleep(0.015)
            with self._lock:
                if self.error_msg:
                    raise SpeechError(self.error_msg)
                q_final = (time.monotonic() - self.last_delta_at) if self.last_delta_at else 0.0
                harvested = "".join(self.deltas).strip()
            if harvested and q_final >= 0.14:
                self._cmd_q.put(("clear_and_park", None))
                return harvested, {"asr_mode": "live_stream_harvest", "asr_post_vad_ms": round((time.monotonic() - t0) * 1000, 1)}

        # Fallback to explicit commit (e.g., instant push-to-talk release without trailing silence frames)
        self._cmd_q.put(("commit", None))
        if not self._completed_event.wait(timeout=6.0):
            self._cmd_q.put(("cancel", None))
            raise SpeechError("流式语音转写等待超时。")
        with self._lock:
            if self.error_msg:
                raise SpeechError(self.error_msg)
            final_txt = (self.completed_transcript if self.completed_transcript is not None else "".join(self.deltas)).strip()
        return final_txt, {"asr_mode": "live_stream_commit", "asr_post_vad_ms": round((time.monotonic() - t0) * 1000, 1)}

    def cancel(self) -> None:
        self._cmd_q.put(("cancel", None))

    def _configure_ws(self, ws) -> None:
        model = os.getenv("SPARKY_LIVE_ASR_MODEL", LIVE_ASR_MODEL)
        tx_cfg: dict[str, str] = {"model": model}
        if self.core_mode == "audio_immersion":
            tx_cfg["language"] = "zh"
        prompt = _asr_prompt_for(self.hotwords, self.core_mode)
        if prompt:
            tx_cfg["prompt"] = prompt
        _set_ws_timeout(ws, 10.0)
        ws.send(
            json.dumps(
                {
                    "type": "session.update",
                    "session": {
                        "type": "transcription",
                        "audio": {
                            "input": {
                                "format": {"type": "audio/pcm", "rate": PCM_RATE},
                                "transcription": tx_cfg,
                                "turn_detection": None,
                            }
                        },
                    },
                }
            )
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            ev = json.loads(ws.recv())
            if ev.get("type") == "session.updated":
                return
            if ev.get("type") == "error":
                raise SpeechError("流式转写参数配置被拒绝。")
        raise SpeechError("流式转写配置响应超时。")

    def _io_loop(self) -> None:
        pool_key = (self.key, "asr_transcription")
        ws = connections.asr_pool.take(pool_key)
        try:
            if ws is not None:
                try:
                    self._configure_ws(ws)
                except Exception:
                    try:
                        ws.close()
                    except Exception:
                        pass
                    ws = None
            if ws is None:
                ws = _open_realtime_asr(self.key)
                self._configure_ws(ws)

            deadline = time.monotonic() + 45.0
            while time.monotonic() < deadline:
                # 1. Drain outbound commands first
                while True:
                    try:
                        cmd, data = self._cmd_q.get_nowait()
                    except queue.Empty:
                        break
                    if cmd == "append" and data:
                        _set_ws_timeout(ws, 10.0)
                        ws.send(
                            json.dumps(
                                {
                                    "type": "input_audio_buffer.append",
                                    "audio": base64.b64encode(data).decode("ascii"),
                                }
                            )
                        )
                        with self._lock:
                            self._pending_appends = max(0, self._pending_appends - 1)
                            if self._pending_appends == 0:
                                self._flushed_event.set()
                    elif cmd == "commit":
                        _set_ws_timeout(ws, 10.0)
                        ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                    elif cmd == "clear_and_park":
                        _set_ws_timeout(ws, 4.0)
                        ws.send(json.dumps({"type": "input_audio_buffer.clear"}))
                        clr_deadline = time.monotonic() + 4.0
                        while time.monotonic() < clr_deadline:
                            ev = json.loads(ws.recv())
                            if ev.get("type") == "input_audio_buffer.cleared":
                                connections.asr_pool.put(pool_key, ws)
                                ws = None
                                return
                            if ev.get("type") == "error":
                                return
                        return
                    elif cmd == "cancel":
                        return

                # 2. Poll incoming delta / completed events with short non-blocking timeout
                _set_ws_timeout(ws, 0.025)
                try:
                    raw = ws.recv()
                except (TimeoutError, socket.timeout):
                    continue
                except Exception as exc:
                    if "timed out" in str(exc).lower():
                        continue
                    raise

                ev = json.loads(raw)
                ev_type = ev.get("type")
                if ev_type == "conversation.item.input_audio_transcription.delta":
                    delta = ev.get("delta") or ""
                    if delta:
                        with self._lock:
                            self.deltas.append(delta)
                            self.last_delta_at = time.monotonic()
                elif ev_type == "conversation.item.input_audio_transcription.completed":
                    with self._lock:
                        self.completed_transcript = ev.get("transcript", "")
                    self._completed_event.set()
                    connections.asr_pool.put(pool_key, ws)
                    ws = None
                    return
                elif ev_type == "error":
                    with self._lock:
                        self.error_msg = "流式语音转写服务返回错误。"
                    self._flushed_event.set()
                    self._completed_event.set()
                    return
        except Exception as exc:
            with self._lock:
                self.error_msg = str(exc) if isinstance(exc, SpeechError) else f"流式转写连接异常（{type(exc).__name__}）。"
                self._flushed_event.set()
                self._completed_event.set()
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass


_live_asr_lock = threading.Lock()
_live_asr_sessions: dict[str, LiveAsrSession] = {}


def _gc_live_asr_locked() -> None:
    now = time.monotonic()
    stale = [sid for sid, sess in _live_asr_sessions.items() if now - sess.created_at > 50.0]
    for sid in stale:
        sess = _live_asr_sessions.pop(sid, None)
        if sess:
            sess.cancel()


def append_asr_stream_chunk(
    key: str,
    stream_id: str,
    encoded_pcm: str,
    hotwords: list[str] | None = None,
    core_mode: str = "bilingual_bridge",
) -> str:
    try:
        pcm_bytes = base64.b64decode(encoded_pcm, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("无效 PCM 音频分片。") from exc
    if len(pcm_bytes) > 512 * 1024:
        raise ValueError("单次音频分片过大。")

    with _live_asr_lock:
        _gc_live_asr_locked()
        sess = _live_asr_sessions.get(stream_id)
        if sess is None:
            sess = LiveAsrSession(key, stream_id, hotwords=hotwords, core_mode=core_mode)
            _live_asr_sessions[stream_id] = sess
    return sess.append_pcm(pcm_bytes)


def finish_asr_stream(stream_id: str, vad_ms: float = 0.0) -> tuple[str, dict]:
    with _live_asr_lock:
        sess = _live_asr_sessions.pop(stream_id, None)
    if sess is None:
        raise SpeechError("未找到对应的流式语音会话。")
    return sess.finish(vad_ms=vad_ms)


def cancel_asr_stream(stream_id: str) -> None:
    with _live_asr_lock:
        sess = _live_asr_sessions.pop(stream_id, None)
    if sess is not None:
        sess.cancel()


def _open_realtime_tts(key: str, model: str, voice: str):
    url = "wss://api.openai.com/v1/realtime?model=" + parse.quote(model, safe="")
    ws = _connect_ws(url, key)
    try:
        ws.send(
            json.dumps(
                {
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "output_modalities": ["audio"],
                        "audio": {"output": {"format": {"type": "audio/pcm", "rate": PCM_RATE}, "voice": voice}},
                        "tools": [],
                    },
                }
            )
        )
        return ws
    except Exception:
        ws.close()
        raise


def tts_instructions_for(core_mode: str = "bilingual_bridge", immersion_tier: str = "sprout") -> str:
    if core_mode == "audio_immersion":
        if immersion_tier == "explorer":
            return (
                "You are Sparky（小狐狸）, an animated, warm Mandarin audio-storybook buddy for a 4-5 year old child. "
                "Read ONLY the exact 'script' value in the input JSON from first word to last. "
                "Never add extra greetings, explanations, or English words. "
                "Speak pure standard Mandarin about 15% slower than normal adult speech, with vivid storytelling prosody, "
                "playful suspense, and clear Mandarin tones."
            )
        return (
            "You are Sparky（小狐狸）, speaking warm, musical Mandarin Motherese (儿向语) to a 2-3 year old toddler. "
            "Read ONLY the exact 'script' value in the input JSON from first word to last. "
            "Never add extra greetings, explanations, or English words. "
            "Speak 25% slower than normal adult speech, with gentle joyful pitch contours, slightly elongated vowels on key nouns, "
            "crisp standard Mandarin tones, and a soft 250ms pause after exclamation marks and commas."
        )
    return (
        "You are a warm, expressive bilingual voice actor reading Sparky's line to a 5-8 year old child. "
        "Read ONLY the exact 'script' value in the input JSON from first word to last. "
        "Never add extra greetings, explanations, or translations. "
        "Pronounce English naturally in English and Chinese characters clearly with accurate Mandarin tones."
    )


def stream_tts_pcm(
    key: str,
    text: str,
    _fresh: bool = False,
    core_mode: str = "bilingual_bridge",
    immersion_tier: str = "sprout",
) -> Iterator[bytes]:
    """Stream raw 24kHz 16-bit mono PCM chunks immediately as OpenAI generates them."""
    clean_text = (text or "").strip()
    if not clean_text:
        return

    if os.getenv("SPARKY_TTS_BACKEND", "realtime") == "http":
        yield from _stream_http_speech_pcm(key, clean_text, core_mode=core_mode, immersion_tier=immersion_tier)
        return

    model = os.getenv("SPARKY_TTS_MODEL", TTS_MODEL)
    voice = os.getenv("SPARKY_TTS_VOICE", DEFAULT_VOICE)
    pool_key = (key, model, voice)
    ws = None if _fresh else connections.speech_pool.take(pool_key)
    reused = ws is not None
    yielded_any = False
    voice_instructions = tts_instructions_for(core_mode, immersion_tier)

    try:
        if not reused:
            ws = _open_realtime_tts(key, model, voice)
        deadline = time.monotonic() + 45.0
        requested = False
        total_bytes = 0

        while time.monotonic() < deadline:
            event = {"type": "session.updated"} if (reused and not requested) else json.loads(ws.recv())
            kind = event.get("type")
            if kind == "session.updated" and not requested:
                ws.send(
                    json.dumps(
                        {
                            "type": "response.create",
                            "response": {
                                "conversation": "none",
                                "input": [
                                    {
                                        "type": "message",
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": json.dumps({"script": clean_text}, ensure_ascii=False),
                                            }
                                        ],
                                    }
                                ],
                                "output_modalities": ["audio"],
                                "instructions": voice_instructions,
                            },
                        }
                    )
                )
                requested = True
            elif kind == "response.output_audio.delta":
                pcm = base64.b64decode(event["delta"], validate=True)
                if pcm:
                    total_bytes += len(pcm)
                    if total_bytes > 10 * 1024 * 1024:
                        raise SpeechError("语音输出超长已截断。")
                    yielded_any = True
                    yield pcm
            elif kind == "error":
                raise SpeechError("语音合成服务返回错误，请检查模型权限或额度。")
            elif kind == "response.done":
                status = (event.get("response") or {}).get("status")
                if status != "completed" or not yielded_any:
                    raise SpeechError("语音合成未返回音频。")
                connections.speech_pool.put(pool_key, ws)
                ws = None
                return
        raise SpeechError("语音合成超时。")
    except SpeechError:
        raise
    except Exception as exc:
        if reused and not yielded_any:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
                ws = None
            yield from stream_tts_pcm(
                key,
                clean_text,
                _fresh=True,
                core_mode=core_mode,
                immersion_tier=immersion_tier,
            )
            return
        raise SpeechError(f"语音合成连接中断（{type(exc).__name__}）。") from None
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def _stream_http_speech_pcm(
    key: str,
    text: str,
    core_mode: str = "bilingual_bridge",
    immersion_tier: str = "sprout",
) -> Iterator[bytes]:
    """Optional standard /v1/audio/speech PCM streaming backend."""
    speed = 1.0
    if core_mode == "audio_immersion":
        speed = 0.92 if immersion_tier == "explorer" else 0.86
    body = json.dumps(
        {
            "model": os.getenv("SPARKY_TTS_MODEL", "gpt-4o-mini-tts"),
            "voice": os.getenv("SPARKY_TTS_VOICE", "coral"),
            "input": text,
            "response_format": "pcm",
            "speed": speed,
            "instructions": tts_instructions_for(core_mode, immersion_tier),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = request.Request(
        "https://api.openai.com/v1/audio/speech",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with connections.open_response(req, timeout=35.0) as resp:
            while True:
                chunk = resp.read(8192)
                if not chunk:
                    resp.close()
                    break
                yield chunk
    except error.HTTPError as exc:
        raise SpeechError(f"语音合成请求失败（HTTP {exc.code}）。") from None
    except OSError:
        raise SpeechError("语音合成网络异常。") from None


def synthesize_wav(key: str, text: str) -> bytes:
    pcm = b"".join(stream_tts_pcm(key, text))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(PCM_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


_warm_lock = threading.Lock()
_warming_http: set[str] = set()
_warming_tts: dict[tuple, int] = {}
_warming_asr: dict[tuple, int] = {}
_last_http_warm: dict[str, float] = {}


def warm(key: str) -> None:
    if not key:
        return
    is_http_tts = os.getenv("SPARKY_TTS_BACKEND", "realtime") == "http"
    is_live_asr = os.getenv("SPARKY_LIVE_ASR", "1") != "0"
    model = os.getenv("SPARKY_TTS_MODEL", TTS_MODEL)
    voice = os.getenv("SPARKY_TTS_VOICE", DEFAULT_VOICE)
    pool_key = (key, model, voice)
    asr_pool_key = (key, "asr_transcription")
    now = time.monotonic()

    with _warm_lock:
        need_http = (key not in _warming_http) and ((now - _last_http_warm.get(key, 0.0)) >= 25.0)
        in_flight_tts = _warming_tts.get(pool_key, 0)
        missing_ws = 0 if is_http_tts else max(0, 2 - (connections.speech_pool.available(pool_key) + in_flight_tts))
        in_flight_asr = _warming_asr.get(asr_pool_key, 0)
        missing_asr = max(0, 1 - (connections.asr_pool.available(asr_pool_key) + in_flight_asr)) if is_live_asr else 0
        if not need_http and missing_ws <= 0 and missing_asr <= 0:
            return
        if need_http:
            _warming_http.add(key)
            _last_http_warm[key] = now
        if missing_ws > 0:
            _warming_tts[pool_key] = in_flight_tts + missing_ws
        if missing_asr > 0:
            _warming_asr[asr_pool_key] = in_flight_asr + missing_asr

    def _warm_http() -> None:
        try:
            req = request.Request("https://api.openai.com/v1/models", method="HEAD", headers={"Authorization": f"Bearer {key}"})
            with connections.urlopen(req, timeout=12.0) as resp:
                resp.read()
        except Exception:
            pass
        finally:
            with _warm_lock:
                _warming_http.discard(key)

    def _warm_ws() -> None:
        ws = None
        try:
            ws = _open_realtime_tts(key, model, voice)
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                ev = json.loads(ws.recv())
                if ev.get("type") == "session.updated":
                    connections.speech_pool.put(pool_key, ws)
                    ws = None
                    return
                if ev.get("type") == "error":
                    return
        except Exception:
            pass
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            with _warm_lock:
                rem = _warming_tts.get(pool_key, 1) - 1
                if rem <= 0:
                    _warming_tts.pop(pool_key, None)
                else:
                    _warming_tts[pool_key] = rem

    def _warm_asr_ws() -> None:
        try:
            ws = _open_realtime_asr(key)
            connections.asr_pool.put(asr_pool_key, ws)
        except Exception:
            pass
        finally:
            with _warm_lock:
                rem = _warming_asr.get(asr_pool_key, 1) - 1
                if rem <= 0:
                    _warming_asr.pop(asr_pool_key, None)
                else:
                    _warming_asr[asr_pool_key] = rem

    if need_http:
        threading.Thread(target=_warm_http, daemon=True).start()
    for _ in range(missing_ws):
        threading.Thread(target=_warm_ws, daemon=True).start()
    for _ in range(missing_asr):
        threading.Thread(target=_warm_asr_ws, daemon=True).start()
