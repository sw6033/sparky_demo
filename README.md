# Sparky · 双核可切换儿童语言陪伴+教学伙伴 (POC v2)

面向 **2–8 岁不同语言起点儿童** 的双核可切换流式语音陪伴与中文习得验证原型（Demo POC）：

- **双核可切换教学引擎（Dual-Core Switchable Engine）**：
  - **Core A · 英语桥接伴学核（`bilingual_bridge`，5–8 岁英语母语儿童）**：以日常英语故事与聊天为主干，借孩子兴趣话头顺势切入中文浸润、二选一/半句留白引导（Cloze）与假装游戏（Playlets），配合可控双语灵感词卡（形态 A），遇阻即退、绝不强行打断孩子的聊天或听故事意图。
  - **Core B · 无屏纯语音沉浸核（`audio_immersion`，2–5 岁零英语基础/低龄儿童）**：针对**无屏幕、纯语音硬件约束**设计，全程 **100% 纯中文（零英语解释、屏蔽全部视觉词卡）**，用 **24kHz 具象声音锚点（`[SFX:...]` 敲门、狗叫、咬苹果、拍手鼓点）** 替代翻译与画面建立“听声懂义”；内置 **B1 萌芽律动档（2–3.5 岁慢速叠词儿向语）** 与 **B2 故事闯关档（3.5–5 岁全中文微绘本 + 动作闯关）** 自动/手动双档演进。
  - **跨核进度与记忆互通**：双核共享同一套底层 SQLite `mastery_ledger` 掌握度账本与长期记忆，孩子从低龄无屏沉浸（Core B）成长后可一键无缝切换至双语桥接（Core A），已习得词汇与伙伴记忆零丢失继承。
- **低龄无挫败交互与近音容错（Core B 专属）**：
  - **朵拉式三路不卡壳闭环**：同时接住 **开口说词（`speech`）**、**奶音/笑声/无识别词（`babble`，彻底取消“没有听清，再说一次吧”）** 与 **3 秒安静倾听留白（`silence_timeout`，温柔自问自答揭晓）**；配合**单目标最多停留 2 轮的微剧场旋转木马（Carousel）**防止原地复读。
  - **纯中文 ASR 锁定 + 幼童近音模糊匹配（Fuzzy Pinyin Recast）**：兼容平翘舌、前后鼻音与舌根音替代（如 *“小斗/小豆”→“小狗”*、*“平果/品朵”→“苹果”*、*“桶龙”→“恐龙”*），算作有效开口并自然重铸示范标准发音。
- **四层记忆漏斗与睡眠巩固（Memory & Dreaming）**：支持 L1–L4 分层记忆沉淀、异步 Copy-on-Write 快照归档与回滚、假装游戏事实隔离、删除墓碑防复活、PII 隐私过滤、儿童专属 `coach_playbook` 教学偏好提炼，以及 Session N+1 零延迟预烘焙开场白。
- **全流式低延迟语音链路**：`gpt-transcribe` 分核热词识别 → `gpt-4.1` 两段式流式生成 → `gpt-realtime-2.1-mini` 分档声线合成 + 24kHz 原生音效原子级混流（零第三方 Python 强制依赖即可运行）。

---

## 设计与工程文档索引

- 产品与运行时原始设计：[DESIGN_V2.md](./DESIGN_V2.md)
- 无屏纯语音双核可切换教学方案：[docs/dual_core_audio_plan.md](docs/dual_core_audio_plan.md)（[Word 版](docs/Sparky%20无屏纯语音双核可切换教学系统设计方案.docx)）
- 长期记忆与睡眠巩固升级方案：[docs/memory_upgrade_plan.md](docs/memory_upgrade_plan.md)（[Word 版](docs/Sparky%20POC%20v2%20长期记忆与自学习升级方案.docx) / [记忆细节](docs/memory.md)）
- 架构与系统提示词说明：[docs/architecture.md](docs/architecture.md)（[Word 版](docs/Sparky%20POC%20v2%20架构与系统提示词说明文档.docx)）
- 自动化评测集与迭代说明：[docs/eval_suite.md](docs/eval_suite.md)（[Word 版](docs/Sparky%20POC%20v2%20自动化评测集与自动迭代文档.docx) / [评测用法](evaluations/README.md)）

---

## 快速启动

需要 Python 3.10+（零第三方强制依赖，开箱即用）：

```sh
# 1. 静态校验 Core A 与 Core B 双套可配置教学大纲与掌握度规则
python3 -m sparky check

# 2. 启动 Web 模拟器与流式语音服务（默认监听 http://127.0.0.1:8765）
OPENAI_API_KEY="your-key" python3 server.py --port 8765
```

- 若未设置 `OPENAI_API_KEY`，启动时可直接回车进入 **本地离线规则演示模式**（无需联网亦可完整体验双核切换、24kHz 合成声音锚点播放、近音容错、大纲进阶与跨场记忆归档）。
- 打开浏览器访问 `http://127.0.0.1:8765/`：
  - **创建不同年龄/内核测试画像（右侧抽屉「1. 儿童画像与跨场验证」）**：
    - **`+ 5-8岁双语新画像 (Core A)`** / **`+ 恐龙迷老朋友 Maya (S2)`**：体验英语搭桥 + 双语灵感词卡 + 跨场回归记忆；
    - **`+ 🐣 2-3岁萌芽律动 团团 (B1)`**：体验无屏纯语音 + 24kHz 声音锚点 + 慢速叠词儿向语；
    - **`+ 🦊 4-5岁故事闯关 果果 (B2)`**：体验零英语全中文树屋微绘本 + 趣味二选一 + 动作闯关。
  - **一键热切核与分档（右侧抽屉「2. 教学内核与当轮切片」）**：
    - 随时切换 **`Core A ↔ Core B`** 验证共享词汇账本无缝继承；
    - 在 Core B 下可切换 **`🌱 自动演进 (Auto)` / `🐣 B1 萌芽档` / `🦊 B2 故事档`**（`Auto` 模式下通关第 1 单元或孩子说出 ≥6 字中文整句即自动升入 B2）。
  - **无屏低龄信号模拟栏（Core B 主舞台下方）**：可一键点击 **`🫧 模拟宝宝奶音/笑声`** 或 **`🤫 模拟 3秒安静留白续演`**，也可开启麦克风体验免按键 3 秒留白自动自问自答续演。

命令行快速演示：

```sh
python3 -m sparky demo
```

---

## 可配置双核教学大纲（`curriculum/`）

两套核心的教学法与内容均完全外置为 JSON 声明式配置，修改后可在右侧控制台点击 **「↻ 热重载配置」** 立即生效：

| 配置文件 | 所属内核 | 职责与核心配置项 |
| :--- | :--- | :--- |
| `curriculum/pedagogy.json` | **Core A（5–8 岁双语桥接）** | 热身轮数、呼吸间隔、冷却轮数、`mastery_ladder` 五阶梯及支架原则（支持 `story_fulfillment` 故事意图优先与防生硬注入） |
| `curriculum/syllabus.json` | **Core A（5–8 岁双语桥接）** | 4 个有序单元（问候、喜好、点心请求、色彩数字探险）、句块槽位 `patterns`、锚点词 `vocabulary` 与 `playlets` |
| `curriculum/immersion_pedagogy.json` | **Core B（2–5 岁无屏沉浸）** | `sprout` / `explorer` 双档节拍与句长配置、单目标最多停留 2 轮 `max_dwell_turns_per_target`、无屏声音锚点与近音重铸动作规则 |
| `curriculum/immersion_syllabus.json` | **Core B（2–5 岁无屏沉浸）** | 3 个全可听体感单元（森林敲门小剧场、野餐小厨房、身体律动大闯关），绑定 12 类 `[SFX:...]` 音效 ID、幼童叠词/拟声 `aliases` 与 B2 `explorer_hook` |
| `curriculum/sfx/*.wav` *(可选)* | **Core B 真实音效素材包** | 放入任意同名 `.wav` 录音（如 `dog_bark.wav`）即可自动重采样为 24kHz 覆盖内置合成音效，并自动追加 `220ms` 听觉呼吸气口 |

---

## 环境变量（可选）

- `OPENAI_API_KEY`：OpenAI API 密钥（仅服务端持有，永不下发浏览器）
- `SPARKY_MODEL` / `SPARKY_MODEL_URL` / `SPARKY_MODEL_KEY`：文本大脑配置（默认 `gpt-4.1` 流式 SSE）
- `SPARKY_ASR_MODEL`：语音转写模型（默认 `gpt-transcribe`；Core A 启用中英双语热词，Core B 自动锁死纯中文识别）
- `SPARKY_TTS_MODEL` / `SPARKY_TTS_VOICE`：流式语音合成配置（默认 `gpt-realtime-2.1-mini` + `marin` 音色，按核与 B1/B2 档位自动切换慢速儿向语或故事声线）
- `SPARKY_DREAM_IDLE_SEC`：会话空闲后自动触发后台睡眠记忆整理（Dreaming）的秒数（默认 `300`）

---

## 自动化评测与单元测试

```sh
# 1. 运行离线确定性回归评测集（覆盖双核、三路兜底、近音重铸、旋转木马转场与四层记忆）
python3 -m evaluations.run

# 2. 运行在线真实大模型 + LLM Judge 评测（需配置 OPENAI_API_KEY）
OPENAI_API_KEY="your-key" python3 -m evaluations.run --mode online --judge

# 3. 运行全量 Python 后端/流式服务测试与 Node 前端音频流测试
python3 -m unittest discover -s tests -v
node --test tests/*.test.cjs
```
