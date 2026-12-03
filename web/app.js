"use strict";

const $ = id => document.getElementById(id);

let appData = {
  profiles: [],
  state: null,
  traces: [],
  curriculum: null,
  capabilities: {},
};
let activeAbort = null;
let activeTurnId = null;
let pendingReceipts = [];
let doraSilenceTimer = null;
let consecutiveAutoSilenceTurns = 0;

const SFX_LABELS = {
  chime_hello: "🔔 开场铃 chime_hello",
  chime_bye: "🌙 晚安铃 chime_bye",
  happy_cheer: "🎉 欢呼音 happy_cheer",
  door_knock: "🚪 敲门声 door_knock",
  dog_bark: "🐶 小狗叫 dog_bark",
  cat_meow: "🐱 小猫叫 cat_meow",
  apple_crunch: "🍎 咔嚓咬 apple_crunch",
  water_gulp: "💧 咕噜喝 water_gulp",
  clap_beat: "👏 拍手鼓点 clap_beat",
  boing_jump: "🦘 弹跳音 boing_jump",
  dino_roar: "🦖 恐龙吼 dino_roar",
  gentle_snore: "💤 呼噜声 gentle_snore",
};

function clearDoraSilenceTimer() {
  if (doraSilenceTimer) {
    clearTimeout(doraSilenceTimer);
    doraSilenceTimer = null;
  }
}

function renderSfxPills(sfxIds) {
  const box = $("sfxPillList");
  if (!box) return;
  box.replaceChildren();
  const list = Array.isArray(sfxIds) ? sfxIds : [];
  if (!list.length) {
    const empty = document.createElement("span");
    empty.className = "sfx-pill";
    empty.textContent = "🔊 纯母语韵律陪伴";
    box.append(empty);
    return;
  }
  for (const id of list) {
    const pill = document.createElement("span");
    pill.className = "sfx-pill";
    pill.textContent = SFX_LABELS[id] || `🔊 ${id}`;
    box.append(pill);
  }
}

const status = msg => {
  $("statusLine").textContent = msg || "";
};

async function apiJson(path, body, signal) {
  const opts = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal }
    : { signal };
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "请求失败");
  return data;
}

function setStageVisual(mode, labelText) {
  $("companionStage").dataset.state = mode;
  const labels = {
    idle: "Ready to hang out",
    listening: "Listening to you…",
    thinking: "Sparky is thinking…",
    speaking: "Sparky is talking…",
  };
  $("stateLabel").textContent = labelText || labels[mode] || "Ready";
}

function renderHighlightedBubble(text) {
  const container = $("replyBubble");
  container.replaceChildren();
  const content = text || "Hey! What would you like to chat about today?";
  // Highlight contiguous Chinese character phrases (including middle punctuation like '，' inside short Chinese spans)
  const regex = /([\u3400-\u9fff]+(?:[，、][\u3400-\u9fff]+)*)/gu;
  let last = 0;
  for (const match of content.matchAll(regex)) {
    if (match.index > last) {
      container.append(document.createTextNode(content.slice(last, match.index)));
    }
    const chip = document.createElement("span");
    chip.className = "zh-chip";
    chip.textContent = match[0];
    container.append(chip);
    last = match.index + match[0].length;
  }
  if (last < content.length) {
    container.append(document.createTextNode(content.slice(last)));
  }
}

function renderCompanionScreen() {
  const state = appData.state;
  if (!state) return;

  const isImmersion = state.core_mode === "audio_immersion";
  const effTier = state.effective_immersion_tier || state.inspector?.focus?.immersion_tier || "sprout";
  voice.endpointOverrideMs = isImmersion ? (state.inspector?.focus?.vad_endpoint_ms || 1350) : null;

  $("sessionBadge").textContent = `Session ${state.session.session_num} · ${state.profile.name}`;
  const coreBadge = $("coreBadge");
  if (coreBadge) {
    coreBadge.dataset.core = state.core_mode || "bilingual_bridge";
    coreBadge.textContent = isImmersion
      ? effTier === "explorer"
        ? "Core B2 · 3.5-5岁故事闯关"
        : "Core B1 · 2-3.5岁萌芽律动"
      : "Core A · 5-8岁双语桥接";
  }
  const voiceTag = appData.capabilities.voice_enabled
    ? "OpenAI Cascade"
    : isImmersion
      ? "Offline + 24kHz SFX"
      : "Offline Demo";
  $("modeBadge").textContent = `${voiceTag} (${appData.capabilities.model || "local"})`;

  if ($("screenlessBanner")) $("screenlessBanner").hidden = !isImmersion;
  if ($("immersionSimBar")) $("immersionSimBar").hidden = !isImmersion;
  if (isImmersion) {
    renderSfxPills(state.session.reply?.sfx || []);
  }
  $("textInput").placeholder = isImmersion
    ? "模拟宝宝开口说中文或叠词（如：狗狗 / 汪汪 / 苹果 / 不要）…"
    : "也可以直接输入英文或中文和 Sparky 聊天（回车发送）…";

  renderHighlightedBubble(state.session.reply?.text);

  // Active Playlet Banner
  const playlet = state.session.active_playlet;
  if (playlet && !isImmersion) {
    $("playletBanner").hidden = false;
    $("playletTitle").textContent = `🎲 ${playlet.title}`;
  } else {
    $("playletBanner").hidden = true;
  }

  // Controllable Floating Visual Cards (形态 A — strictly disabled in Core B screenless mode)
  const cards = isImmersion ? [] : (state.session.ui_cards || []);
  const tray = $("cardTray");
  tray.replaceChildren();
  $("cardsArea").hidden = isImmersion || cards.length === 0;
  for (const card of cards) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "vocab-card";
    const speakSample = card.example || card.zh.replace(/…/g, "");
    btn.onclick = () => sendTurn(speakSample, false);

    const top = document.createElement("div");
    top.className = "card-top";
    const em = document.createElement("span");
    em.className = "emoji";
    em.textContent = card.emoji || "✨";
    const titles = document.createElement("div");
    const zh = document.createElement("div");
    zh.className = "zh";
    zh.textContent = card.zh;
    const py = document.createElement("div");
    py.className = "pinyin";
    py.textContent = card.pinyin;
    titles.append(zh, py);
    top.append(em, titles);

    const en = document.createElement("div");
    en.className = "en";
    en.textContent = card.en;
    btn.append(top, en);

    if (card.hook) {
      const hook = document.createElement("div");
      hook.className = "hook";
      hook.textContent = card.hook;
      btn.append(hook);
    }
    tray.append(btn);
  }

  // Collectible Chinese Stars Strip
  const stars = state.stars || [];
  $("starsBar").hidden = stars.length === 0;
  const starList = $("starList");
  starList.replaceChildren();
  for (const st of stars) {
    const pill = document.createElement("span");
    pill.className = "star-pill";
    pill.dataset.stage = st.stage;
    pill.title = `${st.en} (${st.stage})`;
    pill.textContent = `${st.emoji} ${st.zh}`;
    starList.append(pill);
  }
}

function renderInspector() {
  const state = appData.state;
  if (!state) return;

  // 1. Profiles
  const sel = $("profileSelect");
  sel.replaceChildren();
  for (const p of appData.profiles) {
    const opt = document.createElement("option");
    opt.value = p.id;
    const tag = p.core_mode === "audio_immersion" ? "Core B·无屏" : "Core A·双语";
    opt.textContent = `${p.name} [${tag} · S${p.session_num}]`;
    opt.selected = p.id === state.profile.id;
    sel.append(opt);
  }
  const isImmersion = state.core_mode === "audio_immersion";
  if ($("coreModeSelect")) $("coreModeSelect").value = state.core_mode || "bilingual_bridge";
  if ($("immersionTierRow")) $("immersionTierRow").hidden = !isImmersion;
  if ($("immersionTierSelect")) $("immersionTierSelect").value = state.immersion_tier || "auto";
  $("langModeSelect").value = state.language_mode || "bilingual";
  $("langModeSelect").disabled = isImmersion;

  // 2. SessionFocus
  const focus = state.inspector?.focus || {};
  const targetsTxt = (focus.primary_targets || [])
    .map(t => `${t.emoji} ${t.zh} [${t.current_stage} → ${(t.allowed_moves || []).join("/")}]`)
    .join(" · ") || "当前轮仅纯陪伴倾听";
  const snowballTxt = (focus.snowball_familiar_bank || []).map(s => s.zh).join("、") || "暂无熟词";
  const focusBox = $("focusSummary");
  focusBox.replaceChildren();
  const focusLines = [
    `当前激活内核: ${
      isImmersion
        ? `Core B · ${focus.immersion_tier_label || "2-5岁无屏纯语音沉浸"}`
        : "Core A · 英语桥接伴学 (5-8岁)"
    }`,
    ...(isImmersion
      ? [
          `微剧场节拍: ${focus.carousel_beat || "scene_setup"}${
            focus.transition_from ? ` (由「${focus.transition_from}」平滑转场)` : ""
          }`,
        ]
      : [`节奏档位: ${focus.rhythm_mode || "—"}`]),
    `当前主攻单元: ${focus.active_unit?.title || "—"}`,
    `本轮候选目标: ${targetsTxt}`,
    `滚雪球熟词池: ${snowballTxt}`,
  ];
  for (const line of focusLines) {
    const d = document.createElement("div");
    d.textContent = line;
    focusBox.append(d);
  }

  // 3. Syllabus & Mastery Map
  const prog = state.inspector?.progress || { units: [] };
  const tree = $("syllabusTree");
  tree.replaceChildren();
  for (const u of prog.units) {
    const box = document.createElement("div");
    box.className = "unit-block" + (u.active ? " active" : "");
    const title = document.createElement("div");
    title.className = "unit-title";
    const statusBadge = u.completed ? "✅ 已通关" : u.active ? "🎯 主攻中" : u.unlocked ? "🔓 已解锁" : "🔒 待解锁";
    title.innerHTML = `<span>${u.order}. ${u.title_zh}</span><span>${statusBadge}</span>`;
    const chips = document.createElement("div");
    chips.className = "target-chips";
    for (const t of u.targets) {
      const ch = document.createElement("span");
      ch.className = "t-chip";
      ch.dataset.stage = t.stage;
      ch.textContent = `${t.emoji}${t.zh} (${t.stage})`;
      chips.append(ch);
    }
    box.append(title, chips);
    tree.append(box);
  }
  if (prog.personal_lexicon?.length) {
    const pBox = document.createElement("div");
    pBox.className = "unit-block";
    const pt = document.createElement("div");
    pt.className = "unit-title";
    pt.textContent = "✨ 动态生成的孩子个人兴趣词库";
    const chips = document.createElement("div");
    chips.className = "target-chips";
    for (const d of prog.personal_lexicon) {
      const ch = document.createElement("span");
      ch.className = "t-chip";
      ch.dataset.stage = d.stage;
      ch.textContent = `${d.emoji}${d.zh} · ${d.en} (${d.stage})`;
      chips.append(ch);
    }
    pBox.append(pt, chips);
    tree.append(pBox);
  }

  // 4. Memory
  const mem = state.inspector?.memory || {};
  const memBox = $("memoryBox");
  memBox.replaceChildren();
  const nameLine = document.createElement("div");
  nameLine.textContent = `识别到的称呼: ${mem.child_name || "尚未告知"}`;
  memBox.append(nameLine);
  for (const f of mem.facts || []) {
    const row = document.createElement("div");
    row.className = "fact-row";
    const sp = document.createElement("span");
    sp.textContent = `• ${f.text} (S${f.session})`;
    const del = document.createElement("button");
    del.type = "button";
    del.className = "mini-link";
    del.textContent = "×";
    del.onclick = async () => {
      const res = await apiJson("/api/memory", { profile: state.profile.id, op: "remove_fact", value: f.id });
      appData.state = res.state;
      renderAll();
    };
    row.append(sp, del);
    memBox.append(row);
  }
  for (const ep of mem.episodic_summaries || []) {
    const epDiv = document.createElement("div");
    epDiv.style.fontSize = "12px";
    epDiv.style.color = "#536960";
    epDiv.textContent = `📖 S${ep.session_num} 归档: ${ep.summary}`;
    memBox.append(epDiv);
  }

  // 5. Turn Traces
  const traceList = $("traceList");
  traceList.replaceChildren();
  for (const tr of (appData.traces || []).slice(0, 12)) {
    const det = document.createElement("details");
    const sum = document.createElement("summary");
    const t = tr.timing || {};
    const firstVoice = t.client_first_voice_ms ?? t.server_first_voice_ms ?? "—";
    const firstSfx = t.client_first_sfx_ms ?? t.server_first_sfx_ms;
    const silenceToVoice = t.user_silence_to_voice_ms;
    const parts = [`S${tr.session_num}#${tr.turn_index}`, tr.move, `大脑 ${t.brain_ms ?? "—"}ms`];
    if (firstSfx != null) parts.push(`首音效 ${firstSfx}ms`);
    parts.push(`首人声 ${firstVoice}ms`);
    if (silenceToVoice != null) parts.push(`停口→人声 ${silenceToVoice}ms`);
    sum.textContent = parts.join(" · ");
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(
      {
        child: tr.user_text,
        source: tr.source,
        sparky: tr.reply_text,
        sfx: tr.meta?.sfx_played,
        fuzzy_recast: tr.meta?.fuzzy_recast,
        observations: tr.meta?.applied_observations,
        delivery: tr.delivery?.delivery,
        timing: tr.timing,
      },
      null,
      2
    );
    det.append(sum, pre);
    traceList.append(det);
  }
}

function renderAll() {
  renderCompanionScreen();
  renderInspector();
  updateMicButton();
}

function armDoraSilenceTimerIfNeeded() {
  clearDoraSilenceTimer();
  const state = appData.state;
  if (!state || state.core_mode !== "audio_immersion") return;
  if (!voice.active || !voice.handsFree || player.speaking || voice.processingTurn) return;
  if ($("autoDoraSilenceToggle") && !$("autoDoraSilenceToggle").checked) return;
  if (consecutiveAutoSilenceTurns >= 2) return;

  const waitMs = state.inspector?.focus?.silence_wait_ms || 2800;
  doraSilenceTimer = setTimeout(() => {
    doraSilenceTimer = null;
    if (!voice.active || !voice.handsFree || player.speaking || voice.processingTurn) return;
    if (voice.speechStartedAt > 0) return;
    consecutiveAutoSilenceTurns += 1;
    sendTurn("", false, "silence_timeout");
  }, waitMs);
}

const player = new PcmStreamPlayer({
  onSpeakingChange: speaking => {
    if (!speaking) {
      document.documentElement.style.setProperty("--mouth-open", "0px");
      if (voice.active) {
        setStageVisual("listening");
        voice.setProcessing(false);
        armDoraSilenceTimerIfNeeded();
      } else {
        setStageVisual("idle");
      }
    } else {
      clearDoraSilenceTimer();
      setStageVisual("speaking");
    }
    updateMicButton();
  },
  onLevel: level => {
    document.documentElement.style.setProperty("--mouth-open", `${Math.round(level * 14)}px`);
    document.documentElement.style.setProperty("--energy-scale", (1 + level * 0.25).toFixed(2));
  },
  onSegmentReceipt: (replyId, segment, phase) => {
    const pid = appData.state?.profile?.id;
    if (!pid || !replyId) return;
    pendingReceipts.push({ reply: replyId, segment, status: phase });
    apiJson("/api/delivery", { profile: pid, reply: replyId, segment, status: phase }).catch(() => {});
  },
});

let lastWarmAt = 0;
function triggerWarmup(force = false) {
  if (!appData.capabilities?.voice_enabled) return;
  const now = Date.now();
  if (!force && now - lastWarmAt < 6000) return;
  lastWarmAt = now;
  fetch("/api/warm", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).catch(() => {});
}

const voice = new VoiceController({
  player,
  onSpeechStart: () => triggerWarmup(false),
  onAsrChunk: async (streamId, seq, pcmB64) => {
    const pid = appData.state?.profile?.id;
    if (!pid || !appData.capabilities?.voice_enabled) return null;
    return apiJson("/api/asr/chunk", { profile: pid, stream: streamId, seq, pcm: pcmB64 });
  },
  onAsrCancel: streamId => {
    if (appData.capabilities?.voice_enabled) {
      apiJson("/api/asr/cancel", { stream: streamId }).catch(() => {});
    }
  },
  onPartialTranscript: partial => {
    if (partial) {
      $("heardPill").hidden = false;
      $("heardPill").textContent = `正在听："${partial}…"`;
    }
  },
  onUtterance: async (audioB64, media, vadMs, asrStream) => {
    consecutiveAutoSilenceTurns = 0;
    await sendTurn({ audio: audioB64, media, vadMs, asrStream }, true, "speech");
  },
  onBargeIn: () => {
    consecutiveAutoSilenceTurns = 0;
    cancelInFlightTurn();
    status("检测到你开口，已立即打断 Sparky 并继续听你说…");
  },
  onMicLevel: level => {
    if (level > 0.12) clearDoraSilenceTimer();
    if (!player.speaking) {
      document.documentElement.style.setProperty("--energy-scale", (1 + level * 0.28).toFixed(2));
    }
  },
  onStateChange: st => {
    if (st === "idle") clearDoraSilenceTimer();
    if (!player.speaking) setStageVisual(st);
    updateMicButton();
  },
  onError: err => {
    clearDoraSilenceTimer();
    status(err.message || "麦克风状态异常。");
    updateMicButton();
  },
});

function updateMicButton() {
  const btn = $("micBtn");
  const isImmersion = appData.state?.core_mode === "audio_immersion";
  if (!appData.capabilities.voice_enabled) {
    btn.textContent = isImmersion
      ? "🎙 未配置 OpenAI Key (可用下方奶音/留白按钮与文字加合成音效体验)"
      : "🎙 未配置 OpenAI Key (当前可用文字体验)";
    btn.disabled = true;
    return;
  }
  btn.disabled = false;
  if (player.speaking && voice.active) {
    btn.textContent = "✋ 打断并说话";
    btn.classList.add("active");
  } else if (voice.active) {
    btn.textContent = voice.handsFree ? "⏹ 停止语音监听" : "✅ 说完了（点击发送）";
    btn.classList.add("active");
  } else {
    btn.textContent = voice.handsFree ? "🎙 开启连续语音对话" : "🎙 点击开始说话";
    btn.classList.remove("active");
  }
}

function cancelInFlightTurn() {
  clearDoraSilenceTimer();
  player.stop(true);
  if (activeAbort) {
    activeAbort.abort();
    activeAbort = null;
  }
  if (activeTurnId && appData.state?.profile?.id) {
    const tid = activeTurnId;
    activeTurnId = null;
    apiJson("/api/cancel", { profile: appData.state.profile.id, turn: tid }).catch(() => {});
  }
}

async function refreshTraces() {
  const pid = appData.state?.profile?.id;
  if (!pid) return;
  try {
    const res = await apiJson(`/api/state/${pid}`);
    appData.state = res.state;
    appData.traces = res.traces;
    renderAll();
  } catch {}
}

async function sendTurn(input, isAudioPayload = false, signal = "speech") {
  const pid = appData.state?.profile?.id;
  if (!pid) return;
  if (signal !== "silence_timeout") consecutiveAutoSilenceTurns = 0;
  cancelInFlightTurn();

  const isImmersion = appData.state?.core_mode === "audio_immersion";
  const turnId = crypto.randomUUID();
  activeTurnId = turnId;
  const abortCtrl = new AbortController();
  activeAbort = abortCtrl;
  voice.setProcessing(true);

  const startedAt = performance.now();
  let firstAudioRecorded = false;
  let firstSfxRecorded = false;
  let firstVoiceRecorded = false;
  let metricsFlushed = false;
  const vadMs = isAudioPayload && input.vadMs != null ? Math.round(input.vadMs) : null;
  const turnMetrics = vadMs != null ? { vad_endpoint_ms: vadMs } : {};
  let streamingSentences = [];
  let liveSfxIds = [];
  const receipts = pendingReceipts.splice(0, pendingReceipts.length);

  function flushTurnMetrics() {
    if (metricsFlushed || Object.keys(turnMetrics).length === 0) return;
    metricsFlushed = true;
    apiJson("/api/metrics", { profile: pid, turn: turnId, metrics: turnMetrics }).catch(() => {});
  }

  const payload = {
    profile: pid,
    turn: turnId,
    signal,
    want_audio: Boolean(appData.capabilities.voice_enabled || isImmersion),
    receipts,
    ...(isAudioPayload
      ? {
          audio: input.audio,
          media: input.media,
          ...(vadMs != null ? { vad_ms: vadMs } : {}),
          ...(input.asrStream ? { asr_stream: input.asrStream } : {}),
        }
      : signal === "speech"
        ? { text: String(input) }
        : {}),
  };

  if (!isAudioPayload) {
    $("heardPill").hidden = false;
    if (signal === "babble") {
      $("heardPill").textContent = "🫧 宝宝开心发声/笑声（无识别词 → 触发情绪接纳与示范）";
    } else if (signal === "silence_timeout") {
      $("heardPill").textContent = "🤫 宝宝安静倾听 3秒（触发朵拉式自问自答续演）";
    } else {
      $("heardPill").textContent = `你说："${input}"`;
    }
  }
  setStageVisual("thinking");
  status(isAudioPayload ? "正在识别语音…" : "Sparky 正在思考…");
  player.beginTurn(null);

  try {
    const res = await fetch("/api/turn", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: abortCtrl.signal,
    });

    await readNdjsonStream(
      res,
      ev => {
        if (ev.type === "transcript") {
          $("heardPill").hidden = false;
          $("heardPill").textContent = ev.text ? `听到你说："${ev.text}"` : "听到宝宝发声…";
          status("Sparky 正在接话…");
        } else if (ev.type === "signal_promoted") {
          $("heardPill").hidden = false;
          $("heardPill").textContent = "🫧 检测到宝宝奶音/笑声（无须重说，直接欢乐回应！）";
        } else if (ev.type === "empty") {
          status(ev.message || "没听清，再说一次吧。");
          voice.setProcessing(false);
          setStageVisual(voice.active ? "listening" : "idle");
        } else if (ev.type === "sfx") {
          if (ev.sfx && !liveSfxIds.includes(ev.sfx)) {
            liveSfxIds.push(ev.sfx);
            renderSfxPills(liveSfxIds);
          }
        } else if (ev.type === "sentence") {
          if (ev.text) streamingSentences.push(ev.text);
          if (streamingSentences.length) renderHighlightedBubble(streamingSentences.join(" "));
        } else if (ev.type === "audio_pcm") {
          const arrivalMs = Math.round(performance.now() - startedAt);
          const audioKind = ev.audio_kind === "sfx" ? "sfx" : "voice";
          const playDelayMs = player.enqueuePcmBase64(ev.pcm, ev.rate || 24000, ev.segment ?? 0) || 0;
          if (!firstAudioRecorded) {
            firstAudioRecorded = true;
            turnMetrics.client_first_audio_ms = arrivalMs;
          }
          if (audioKind === "sfx" && !firstSfxRecorded) {
            firstSfxRecorded = true;
            turnMetrics.client_first_sfx_ms = arrivalMs;
          } else if (audioKind === "voice" && !firstVoiceRecorded) {
            firstVoiceRecorded = true;
            turnMetrics.client_first_voice_ms = arrivalMs;
            turnMetrics.submit_to_voice_play_ms = arrivalMs + playDelayMs;
            if (vadMs != null) {
              turnMetrics.user_silence_to_voice_ms = vadMs + arrivalMs + playDelayMs;
            }
          }
          status("");
        } else if (ev.type === "segment_done") {
          player.markSegmentStreamDone(ev.segment ?? 0);
        } else if (ev.type === "state") {
          appData.state = ev.state;
          player.attachReplyId(ev.state.session.reply.id);
          if (!appData.capabilities.voice_enabled && !firstAudioRecorded) {
            apiJson("/api/delivery", {
              profile: pid,
              reply: ev.state.session.reply.id,
              status: "complete",
            }).catch(() => {});
          }
          renderCompanionScreen();
          renderInspector();
        } else if (ev.type === "complete") {
          turnMetrics.client_stream_complete_ms = Math.round(performance.now() - startedAt);
          flushTurnMetrics();
        } else if (ev.type === "tts_warning") {
          status(`文字已更新（语音提示：${ev.error}）`);
        }
      },
      abortCtrl.signal
    );

    if (activeTurnId === turnId) {
      flushTurnMetrics();
      activeTurnId = null;
      activeAbort = null;
      if (!player.speaking) {
        voice.setProcessing(false);
        setStageVisual(voice.active ? "listening" : "idle");
        armDoraSilenceTimerIfNeeded();
      }
      await refreshTraces();
    }
  } catch (err) {
    if (err.name === "AbortError") return;
    status(err.message || "对话请求中断。");
    voice.setProcessing(false);
    setStageVisual(voice.active ? "listening" : "idle");
  }
}

async function speakCurrentReply() {
  const pid = appData.state?.profile?.id;
  const reply = appData.state?.session?.reply;
  const hasSfx = Boolean(reply?.sfx?.length);
  if (!pid || !reply?.id || (!appData.capabilities.voice_enabled && !hasSfx)) return;

  cancelInFlightTurn();
  const abortCtrl = new AbortController();
  activeAbort = abortCtrl;
  player.beginTurn(reply.id);
  status(appData.capabilities.voice_enabled ? "正在合成 Sparky 的语音与声音剧场…" : "正在播放 24kHz 声音锚点音效…");

  try {
    const res = await fetch("/api/speech", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: pid }),
      signal: abortCtrl.signal,
    });
    await readNdjsonStream(
      res,
      ev => {
        if (ev.type === "audio_pcm") {
          player.enqueuePcmBase64(ev.pcm, ev.rate || 24000, ev.segment ?? 0);
          status("");
        } else if (ev.type === "segment_done") {
          player.markSegmentStreamDone(ev.segment ?? 0);
        } else if (ev.type === "tts_warning") {
          status(ev.error || "");
        }
      },
      abortCtrl.signal
    );
  } catch (err) {
    if (err.name !== "AbortError") status(err.message);
  }
}

async function triggerNextSession() {
  const pid = appData.state?.profile?.id;
  if (!pid) return;
  cancelInFlightTurn();
  status("正在归档本场记忆与掌握度，准备开启下一场对话…");
  setStageVisual("thinking", "Archiving memory…");
  try {
    const res = await apiJson("/api/session/next", { profile: pid });
    appData.profiles = res.profiles;
    appData.state = res.state;
    appData.traces = res.traces;
    $("heardPill").hidden = true;
    renderAll();
    status(`已进入 Session ${res.state.session.session_num}！注意看 Sparky 如何结合上场记忆和熟词主动打招呼。`);
    if (appData.capabilities.voice_enabled || res.state.session.reply?.sfx?.length) {
      await speakCurrentReply();
    } else {
      setStageVisual("idle");
    }
  } catch (err) {
    status(err.message);
    setStageVisual("idle");
  }
}

// Wire UI Controls
$("handsFreeToggle").onchange = () => {
  voice.handsFree = $("handsFreeToggle").checked;
  if (voice.active) {
    voice.stop();
  }
  updateMicButton();
};

$("micBtn").onclick = async () => {
  player.ensureContext();
  if (player.speaking && voice.active) {
    cancelInFlightTurn();
    voice._beginSegmentRecorder(true);
    status("已打断，请直接说话…");
    return;
  }
  if (voice.active) {
    if (voice.handsFree) {
      voice.stop();
      status("语音监听已暂停。");
    } else {
      voice.finishUtterance();
    }
    return;
  }
  try {
    triggerWarmup(true);
    await voice.start();
    status(voice.handsFree ? "正在连续监听（说完停顿即自动发送，Sparky 说话时你可直接插话）" : "正在录音，说完再点一次发送。");
  } catch (err) {
    status(err.message);
  }
};

$("replayBtn").onclick = () => {
  player.ensureContext();
  if (appData.capabilities.voice_enabled || appData.state?.session?.reply?.sfx?.length) {
    speakCurrentReply();
  } else {
    status("离线演示模式下未启用云端语音合成。");
  }
};

if ($("simBabbleBtn")) {
  $("simBabbleBtn").onclick = () => {
    player.ensureContext();
    sendTurn("", false, "babble");
  };
}

if ($("simSilenceBtn")) {
  $("simSilenceBtn").onclick = () => {
    player.ensureContext();
    sendTurn("", false, "silence_timeout");
  };
}

$("textForm").onsubmit = ev => {
  ev.preventDefault();
  const val = $("textInput").value.trim();
  if (!val) return;
  $("textInput").value = "";
  player.ensureContext();
  sendTurn(val, false);
};

$("exitPlaylet").onclick = () => sendTurn("Let's stop the game and chat about something else.", false);
$("nextSessionQuick").onclick = triggerNextSession;
$("nextSessionBtn").onclick = triggerNextSession;

$("toggleInspector").onclick = () => $("layout").classList.toggle("inspector-closed");
$("closeInspector").onclick = () => $("layout").classList.add("inspector-closed");

$("profileSelect").onchange = async () => {
  cancelInFlightTurn();
  triggerWarmup(false);
  const pid = $("profileSelect").value;
  localStorage.setItem("sparky.v2.profile", pid);
  const res = await apiJson(`/api/state/${pid}`);
  appData.state = res.state;
  appData.traces = res.traces;
  $("heardPill").hidden = true;
  renderAll();
};

$("newFreshBtn").onclick = async () => {
  cancelInFlightTurn();
  const name = window.prompt("输入新测试儿童称呼：", "Leo");
  if (name === null) return;
  const res = await apiJson("/api/profile", { op: "create", name: name || "Leo", preset: "fresh" });
  appData.profiles = res.profiles;
  appData.state = res.state;
  appData.traces = res.traces;
  localStorage.setItem("sparky.v2.profile", res.state.profile.id);
  $("heardPill").hidden = true;
  renderAll();
  status("已创建零基础 Session 1 画像。");
};

$("newReturningBtn").onclick = async () => {
  cancelInFlightTurn();
  const res = await apiJson("/api/profile", { op: "create", name: "Maya", preset: "returning_dino" });
  appData.profiles = res.profiles;
  appData.state = res.state;
  appData.traces = res.traces;
  localStorage.setItem("sparky.v2.profile", res.state.profile.id);
  $("heardPill").hidden = true;
  renderAll();
  status("已加载回归老朋友 Maya (Session 2，已解锁第2单元『我喜欢…』且带恐龙记忆)！");
  if (appData.capabilities.voice_enabled) speakCurrentReply();
};

if ($("newImmersionBtn")) {
  $("newImmersionBtn").onclick = async () => {
    cancelInFlightTurn();
    player.ensureContext();
    const name = window.prompt("输入 2-3.5岁萌芽律动测试宝宝昵称：", "团团");
    if (name === null) return;
    const res = await apiJson("/api/profile", {
      op: "create",
      name: name || "团团",
      preset: "immersion_toddler",
      immersion_tier: "sprout",
    });
    appData.profiles = res.profiles;
    appData.state = res.state;
    appData.traces = res.traces;
    localStorage.setItem("sparky.v2.profile", res.state.profile.id);
    $("heardPill").hidden = true;
    renderAll();
    status("已创建 B1 萌芽律动画像（2-3.5岁）：慢速叠词儿向语 + 24kHz 声音锚点 + 近音容错！");
    speakCurrentReply();
  };
}

if ($("newExplorerBtn")) {
  $("newExplorerBtn").onclick = async () => {
    cancelInFlightTurn();
    player.ensureContext();
    const name = window.prompt("输入 3.5-5岁全中文故事闯关儿童昵称：", "果果");
    if (name === null) return;
    const res = await apiJson("/api/profile", {
      op: "create",
      name: name || "果果",
      preset: "immersion_explorer",
      immersion_tier: "explorer",
    });
    appData.profiles = res.profiles;
    appData.state = res.state;
    appData.traces = res.traces;
    localStorage.setItem("sparky.v2.profile", res.state.profile.id);
    $("heardPill").hidden = true;
    renderAll();
    status("已创建 B2 故事任务画像（3.5-5岁）：全中文零英语森林微绘本 + 趣味二选一 + 动作闯关！");
    speakCurrentReply();
  };
}

if ($("immersionTierSelect")) {
  $("immersionTierSelect").onchange = async () => {
    const pid = appData.state?.profile?.id;
    if (!pid) return;
    cancelInFlightTurn();
    const tierVal = $("immersionTierSelect").value;
    const res = await apiJson("/api/memory", { profile: pid, op: "set_immersion_tier", value: tierVal });
    appData.state = res.state;
    renderAll();
    status(`已更新 Core B 沉浸分档为：${res.state.inspector?.focus?.immersion_tier_label || tierVal}`);
  };
}

if ($("coreModeSelect")) {
  $("coreModeSelect").onchange = async () => {
    const pid = appData.state?.profile?.id;
    if (!pid) return;
    cancelInFlightTurn();
    const targetCore = $("coreModeSelect").value;
    const res = await apiJson("/api/memory", { profile: pid, op: "set_core", value: targetCore });
    appData.state = res.state;
    appData.profiles = appData.profiles.map(p => (p.id === pid ? { ...p, core_mode: res.state.core_mode } : p));
    renderAll();
    status(
      res.state.core_mode === "audio_immersion"
        ? "已无缝切换至 Core B（2-4岁无屏纯语音沉浸核）！底层已掌握词汇账本与长期记忆完整保留。"
        : "已无缝切换至 Core A（5-8岁英语桥接核）！底层沉浸习得的词汇账本已直接继承。"
    );
  };
}

$("deleteProfileBtn").onclick = async () => {
  const pid = appData.state?.profile?.id;
  if (!pid || !window.confirm("确定删除该测试档案吗？")) return;
  cancelInFlightTurn();
  const res = await apiJson("/api/profile", { op: "delete", profile: pid });
  appData.profiles = res.profiles;
  appData.state = res.state;
  appData.traces = res.traces;
  localStorage.setItem("sparky.v2.profile", res.state.profile.id);
  renderAll();
};

$("langModeSelect").onchange = async () => {
  const pid = appData.state?.profile?.id;
  if (!pid) return;
  const res = await apiJson("/api/memory", { profile: pid, op: "set_language", value: $("langModeSelect").value });
  appData.state = res.state;
  renderAll();
};

$("addFactForm").onsubmit = async ev => {
  ev.preventDefault();
  const val = $("factInput").value.trim();
  const pid = appData.state?.profile?.id;
  if (!val || !pid) return;
  $("factInput").value = "";
  const res = await apiJson("/api/memory", { profile: pid, op: "add_fact", value: val });
  appData.state = res.state;
  renderAll();
};

$("reloadCurrBtn").onclick = async () => {
  try {
    const res = await apiJson("/api/curriculum/reload", { profile: appData.state?.profile?.id });
    appData.curriculum = res.curriculum;
    if (res.state) appData.state = res.state;
    renderAll();
    status(`课程配置热重载成功 (digest: ${res.curriculum.digest})！`);
  } catch (err) {
    status(err.message);
  }
};

// Bootstrap
(async () => {
  try {
    const boot = await apiJson("/api/bootstrap");
    appData = boot;
    const saved = localStorage.getItem("sparky.v2.profile");
    if (saved && boot.profiles.some(p => p.id === saved) && saved !== boot.state.profile.id) {
      const switched = await apiJson(`/api/state/${saved}`);
      appData.state = switched.state;
      appData.traces = switched.traces;
    }
    renderAll();
    status(
      boot.capabilities.voice_enabled
        ? "点击「开启连续语音对话」直接开口，或在下方输入一句话体验陪伴+教学闭环。"
        : "当前未设置 OPENAI_API_KEY，已进入本地离线演示模式（可完整测试大纲进阶、词卡与跨场记忆）。"
    );
  } catch (err) {
    status("初始化失败：" + err.message);
  }
})();
