# 配置与模型准备

本文件描述当前源码实现。设置保存在外置 JSON，不再写入 SQLite `settings` 表。

## config.json

默认位置：`%LOCALAPPDATA%\Xifeng\config.json`；配置页「配置文件 → 打开」可定位。
开发环境在 `%LOCALAPPDATA%` 不可写时回退到 `core/.data/config.json`。

除 `schema_version` 等元数据外，设置值使用字符串编码：布尔值是 `"0"` / `"1"`，
数字也写成字符串。非法值逐项回退默认值；保存采用原子替换；坏 JSON 会备份后重建。

```json
{
  "language": "zh",
  "use_itn": "1",
  "resident_mic": "0",
  "store_text": "1",
  "streaming_enabled": "1",
  "schema_version": 2
}
```

保存后，语言、ASR 线程数、模型目录和 ITN 等**构造参数**会立即重建 recognizer；
其余开关在下一次语音会话生效。

### 常用项

| 键 | 默认 | 行为 |
|---|---|---|
| `language` | `zh` | 显式指定 zh/en/ja/ko/yue；不要使用 auto |
| `use_itn` | `1` | SenseVoice 标点与数字 ITN 打包开关，修改后重建 recognizer |
| `resident_mic` | `0` | 默认按需开麦；开启后跨会话占用麦克风以消除冷建流等待 |
| `store_text` | `1` | 关闭后只记录长度与结果，不保存识别文本 |

> **旧纠错字段（兼容保留，已不再生效）**：`model_correct`、`correction_history_limit`、
> `correction_prompt` 仍可存在于旧 `config.json`，但 LLM 纠错/改写功能已于 0.4.0 移除，
> 界面也不再提供相关开关。
| `streaming_enabled` | `1` | **流式识别开关**：开启后每会话按 VAD 切段、逐段识别并逐段注入；默认关，下一次说话生效 |

### ITN 的取舍

ITN 默认开启是用户明确决定，不代表它在所有文本上更准确。固定五句实测中，
ITN 开会把中文数字改成阿拉伯数字，并可能改变英文混排结果；中英术语较多时可关闭。
ITN 不是独立的数字开关，它与标点处理一起由 sherpa recognizer 在构造时决定。

## LLM 纠错已移除

LLM 纠错/改写功能已于 0.4.0 移除，无需任何纠错模型。旧配置字段仅作兼容保留。
> v2（已裁决待实施）：句级识别经 POST_ASR Hook 链（术语表 → 确定性替换 → `postprocess` 终 Hook）后注入；
> 新增 `vad_enabled` / `streaming_enabled` / `hooks.pre_asr` / `hooks.post_asr` 配置项，
> 详见 `../00-process/single-process-redesign.md` §5。纠错仅限确定性规则，不放开模型自由改写。

## 切段 / VAD 调参（仅手改 config.json，无界面）

`streaming_enabled=false`（默认）时这些值不生效——整句 trim 后一次 ASR，CER 最低
（G47 基线 17.4%）。开启流式后可手改以下键；**改动在下次会话生效**：

| 键 | 默认 | 范围 | 说明 |
|---|---|---|---|
| `stream_check_ms` | 200 | 50–1000 | 决策检查节奏。G47 实测 200ms 最优；50ms 只提前约 50ms 却占满解码线程 |
| `stream_min_segment_ms` | 2000 | 200–10000 | 流式最短切段。800ms/1s 只保证"能出字"，CER 约 45–47%；2s 是可用下限 |
| `stream_max_segment_ms` | 5000 | 200–20000 | 未闭合连续语音的强制切上限；超过 5s ASR 延迟明显上升 |
| `nonstream_segment_ms` | 5000 | 1000–20000 | **非流式**持续收音的自动分段阈值：攒够就切一段识别并暂存文本，**松手后一次性注入**；实现"一直收音 + 长音频分段识别" |
| `vad_close_ms` | 128 | 30–1000 | 流式 VAD 静音闭合毫秒（≈4 帧）。句级 512ms 太钝，说话中不闭合 |
| `vad_merge_gap_ms` | 100 | 0–2000 | 相邻语音段合并间隔；短于此的停顿**不切开**（VAD 内部切分用） |
| `vad_min_speech_ms` | 0 | 0–2000 | 有声段短于此才丢弃；**0 = 保留全部有声段（默认）**。改成 >0 才会丢短段 |
| `trim_lead_ms` | 200 | 0–2000 | 首尾裁剪时句首保留（防切起音） |
| `trim_tail_ms` | 300 | 0–2000 | 句尾保留（防切韵母） |
| `gate_abs_floor` | 100 | 0–1000 | `trim`/`has_speech` 共用的绝对底噪门限（int16）。原 200 会过度裁剪轻声（≈-26dB 就伤 CER）；100 仍挡 σ=80 底噪 |

`vad_enabled=false` 只关"按语音边界切段"；`trim` / `has_speech` 在 `prepare_pcm`
里是共用的音频质量门，**任何模式都过这两道门**（静音硬门常驻，符合 C4）。
实测权衡：2s/5s 约 35% CER、首段 3.5–4.5s；1s/1.2s 约 47% CER、首段约 2.2s。
SenseVoice 是 offline 模型，没有"又短又准"的切段长度。

**两层"切"不要混**（这是常见误解）：

| 层 | 在哪 | 做什么 | ASR 次数 |
|---|---|---|---|
| VAD 内部切分 | `vad.py` `segment()` / `_finalize()`，`prepare_pcm` 调用 | 在**一段音频内部**检测长静音、切出有声段、合并短间隔（<`vad_merge_gap_ms`）、加 padding，然后 `rebuild()` **拼回一条 PCM** | 该段仍只 ASR 一次 |
| 流式切段 | Rust `voice.rs` `spawn_feeder` | `streaming_enabled=true`：按 `stream_check_ms` 检查节奏、`stream_min_segment_ms`/`stream_max_segment_ms` **时间阈值**切段 | 每段各识别并注入一次 |
| 非流式自动分段 | 同一个 `spawn_feeder` | `streaming_enabled=false`：**一直收音**，pending 攒够 `nonstream_segment_ms`（默认 5s）就切一段识别、暂存文本；识别期间音频回调继续写 ring（65s 容量），不中断收音 | 每段各识别一次，但**松手后把各段文本按顺序拼好，只注入一次** |

也就是说：**VAD 不决定任何切段时点**。两种切段都由 Rust 侧按 pending 长度（时间）驱动，
没有把 VAD 边界信号回传给壳；VAD 只在每段送进 ASR 前做"段内清洗"（去长静音再拼回）。
`vad_close_ms` 只影响 VAD 段内静音判定（`end_frames`），不是切段时间。

非流式自动分段实现了 `latency-budget.md` 的 ">15s MUST 分段" 硬规则（默认 5s 更保守）：
长录音不再整段一次 ASR，而是边收音边分段识别，松手再一次性注入，避免单次超长推理与幻觉。
`Esc` 取消会丢弃所有暂存文本；焦点校验/注入只在松手时做一次。

### 场景建议值：关闭 VAD + 开启流式（编码硬切）

没有 VAD 就没有静音边界这个唯一能保住音节完整的信号，切点必然落在词内部，
所以**硬切比 VAD 切更需要长度补偿**：VAD 切 2s 够用，硬切建议 2.5s。推荐配置：

```json
{
  "vad_enabled": false,
  "streaming_enabled": true,
  "stream_check_ms": 200,
  "stream_min_segment_ms": 2500,
  "stream_max_segment_ms": 5000,
  "vad_min_speech_ms": 0,
  "vad_merge_gap_ms": 100
}
```

- **`stream_min_segment_ms: 2500`**：G47 准确率最好的流式组就是 2.5s 强切（CER 35.3%）；
  2s 是勉强可用下限，1s 以下 CER 约 47%。
- **`stream_max_segment_ms: 5000`**：对齐 5s 黄金用例，ASR 约 350ms，仍在 P95 ≤1500ms 预算内。
- **`stream_check_ms: 200`**：只决定何时检查 pending，不决定切片长度。

> 关 VAD 换不到更短的切段，只会丢掉边界信号；真要 1s 级切段还不出错，只能换流式 ASR 后端。

#### 门的最终处理：保留两门 + 调阈值（已回退"全绕过"）

曾短暂实现过"编码硬切全绕过 trim/has_speech"，实测后**已回退**：
- 去掉门**没有延迟收益**（语音段只省约 1.4ms，在噪声内），却在静音段把 0ms 的丢弃
  变成 ~520ms 的 ASR 调用并 10/10 注入幻觉文本（`我。`）。
- 轻声实测发现误杀有效语音的根因是 `trim` 的 `abs_floor=200` 过高，不是 `has_speech`
  该被拿掉。`abs_floor` 降到 **100** 后：救回 scale 0.03 的轻声，仍挡纯静音和 σ=80 底噪；
  scale 0.05 时 trim 的 CER 28.1%→19.0%（见下方两份实测）。

所以现在 `streaming_enabled`/`vad_enabled` 只管切段方式，**不再 bypass 音频质量门**；
`abs_floor` 由 `gate_abs_floor` 控制（默认 100），`vad.py` 的 `TrimConfig` 默认值也同步为 100。
静音硬门在所有模式常驻，恢复 v2 C4。

##### 实测：保留 vs 去掉 trim/has_speech（2026-12-12）

复现：`uv run python tools/compare_vad_gates.py --n 10`（真实 sherpa 模型，5 句真人
录音按 2.5s 硬切，两臂都关 VAD 切段以只隔离这两个门）。

| 指标 | 保留门 | 去掉门 | 说明 |
|---|---|---|---|
| 平均 CER（5 句） | 29.2% | **29.2%** | 逐句完全相同（50/20/30/17/29%）；这些片段都有声，门没改变任何一段文本 |
| 门开销（纯 CPU，可信） | 语音段 mean 1.41ms / P50 0.84ms；静音段 mean 0.38ms | 0 | 相对 ASR ~400ms 可忽略 |
| 语音段 transcribe P50/P95 | 378 / 708ms | 372 / 456ms | 差异在噪声内；**去掉门没有延迟收益** |
| 静音段 transcribe P50/P95 | **0 / 23ms**，0/10 出字 | **521 / 1142ms**，10/10 出字 | 去掉门反而慢 ~520ms，且 10/10 注入幻觉（首条 `我。`） |

环境：`CPU 60% · 空闲 1.0G/15.8G · 提交 29.3G`，档位 **pressure / 不可信**——绝对延迟
P95 虚高，但"静音段跳过 ASR vs 跑 ASR"是结构性差异，不受换页影响；CER 确定性有效。

**结论（已据此回退全绕过）**：去掉这两个门**没有换来任何延迟收益**（语音段省 ~1ms，在噪声内），
却在静音段把一次 0ms 的丢弃变成 ~520ms 的 ASR 调用并稳定注入幻觉文本。
轻声误杀的真正根因见下方 `check_quiet_gate.py` 实测——是 `trim` 的 `abs_floor` 过高，
调阈值（200→100）比整道门去掉更准且无幻觉。

> 局限：样本是 5 句正常音量录音 + 全零静音，未覆盖"很轻但有效的语音"——这正是
> has_speech 可能误杀的情形，见下一条实测。

##### 实测：轻声下两门的成本与阈值边界（2026-12-12）

复现：`uv run python tools/check_quiet_gate.py`（5 句录音按振幅系数缩放，
2.5s 硬切，三臂都关 VAD 切段）。`scale` 越小说得越轻，peakRMS 是 30ms 帧 RMS 峰值。

| scale | peakRMS | has_speech 判有声 | CER 保留两门 | CER 只去 trim | CER 全去门 |
|---|---|---|---|---|---|
| 1.00–0.20 | ≥1425 | 5/5 | 29.2% | 29.2% | 29.2% |
| 0.10 | 712 | 5/5 | 32.3% | **28.2%** | 28.2% |
| 0.05 | 356 | 5/5 | 46.4% | **34.0%** | 28.2% |
| 0.03 | 214 | 2/5 | 95.3% | 90.6% | **29.2%** |
| 0.02 / 0.01 | ≤142 | 0/5 | 100% | 100% | **≈30%** |

结论：

1. **正常音量（scale ≥0.2）三臂完全相同**，门不改变任何文本。
2. **轻声（0.05–0.10）伤 CER 的是 `trim`，不是 `has_speech`**：`trim` 的
   `abs_floor=200` 在 peakRMS 356 时已占峰值 56%，把有效语音当静音裁掉
   （整句裁掉 1670ms，CER 46.4%）。只去 trim 就收回 12.4pp。
3. **`has_speech` 只在 scale ≤0.03（≈-30dB，peakRMS ≤214）才误杀**——日常轻声够不到。
4. **去掉两门在轻声下 CER 稳定 ≈28–30%**，说明 ASR 本身对振幅鲁棒。

阈值扫描（`abs_floor` 取 200/100/50/20，1=判有声）：

| 输入 | 200 | 100 | 50 | 20 |
|---|---|---|---|---|
| 轻声 0.10 / 0.05 | 1 | 1 | 1 | 1 |
| 轻声 0.03 | **0** | 1 | 1 | 1 |
| 轻声 0.02 | **0** | **0** | 1 | 1 |
| 纯静音 | 0 | 0 | 0 | 0 |
| σ=80 底噪 | 0 | 0 | **1** | **1** |

`abs_floor=100` 是甜点：救回 scale 0.03 的轻声，仍挡住纯静音和 σ=80 底噪。
整句复测也确认：scale 0.05 时 `trim` 的 `abs_floor` 200→100 让 CER 28.1%→19.0%
（且优于不裁剪的 23.4%），因为少裁掉有效语音、又仍裁掉首尾静音。

> 注：噪声用例是单一合成 σ=80 种子，真实麦克风底噪因环境而异；100 是可调的折中值。
> **决策已落地**：`gate_abs_floor` 默认 100，`vad.py` 的 `TrimConfig.abs_floor` 同步为 100，
> "编码硬切全绕过" 已回退；所有模式保留 trim/has_speech，恢复 C4。

##### 实测：整句 vs 2/5/8/10/15/20s 切段（2026-12-12）

复现：`uv run python tools/compare_segment_lengths.py`（真实 sherpa 模型，
每段走真实 `transcribe_audio`，VAD+trim+has_speech 照常，默认 `abs_floor=100`）。

5 句真人录音（4.6–8.0s）逐句对照：

| 配置 | 平均 CER | 逐句 CER | 平均段数 |
|---|---|---|---|
| 整句 | 23.4% | 14/20/60/11/12 | 1.0 |
| 2s | **41.0%** | 36/40/60/22/47 | 3.6 |
| 5s | **20.8%** | 14/25/30/11/24 | 1.6 |
| 8s / 10s / 15s / 20s | 23.4% | 同整句 | 1.0（录音太短，切不动）|

为了真正测到 ≥10s 档位，把 5 句拼接成 31.4s 长录音（句间 300ms 静音）：

| 配置 | CER | 段数 | 总 ASR P50 | 总 ASR P95 |
|---|---|---|---|---|
| 整句（31.4s 一次 ASR） | 30.3% | 1 | **4126ms** | 4126ms |
| 2s | 39.3% | 16 | 299ms | 368ms |
| **5s** | **29.2%** | 7 | **631ms** | **829ms** |
| 8s | 33.7% | 4 | 1024ms | 1077ms |
| 10s | 34.8% | 4 | 997ms | 1241ms |
| 15s | 34.8% | 3 | 1530ms | 2019ms |
| 20s | 28.1% | 2 | 1592ms | 2398ms |

环境 `pressure / 不可信`（CPU 48%、空闲 2.6G、提交 29.6G）：绝对延迟偏高，但
"31.4s 一次 ASR ≈4.1s vs 5s 分段 ≈0.63s" 是结构性差异，不受换页影响；CER 确定性有效。

结论：

1. **整句送 31.4s ASR 耗时约 4.1s**，远超 1500ms 硬指标——这就是 `latency-budget.md`
   要求长音频必须分段的实证。
2. **5s 是甜点**：CER 29.2%（甚至略优于整句 30.3%），总 ASR 631/829ms，稳进预算。
   短录音上 5s 也把 CER 从 23.4% 降到 20.8%。
3. **2s 切得太碎**：CER 39–41%（G47 同款权衡），虽然延迟最低但不可用。
4. **≥8s CER 反弹、延迟逼近或超过 1500ms**（15s/20s 的 P95 达 2.0/2.4s）。
5. 2s 档位延迟异常低（299ms）是因为句间静音块被 `has_speech` 丢掉，没跑 ASR。

> 长录音是 5 句拼接样本（非自然连续说话），用于量化档位差异；延迟每档只有 1 个样本，
> 不用于统计显著性判断。默认 `nonstream_segment_ms=5000` 与实测甜点一致。

## 术语纠错表（确定性替换，无模型改写）

在 `config.json` 里手写 `hooks` 块即可生效（**无界面设置**）：

```json
"hooks": {
  "terminology": { "溪风": "Xifeng", "班案": "方案" },
  "replacement": { "语音输入法": "IME" },
  "post_asr": ["terminology", "replacement", "postprocess", "empty_drop"]
}
```

- `terminology`：专业术语表，**长词优先、纯字符串替换、确定性**，不做模型自由改写。
- `replacement`：同样的确定性替换表，用于通用词；两张表按 `post_asr` 顺序执行。
- `postprocess` 与 `empty_drop` 是**不可禁用**的终 Hook：即便 `post_asr` 里没写，
  也会按固定顺序补到末尾，保证"注入必经后处理、空结果不注入"。
- 不写 `post_asr` 时用默认链（即上面示例的顺序）。**非法 Hook 名会被过滤掉**、
  非字典的表会被丢弃——坏配置不会让后处理抛错或阻断注入。

生效路径：`config.json` → `get_settings_json()` → Rust 壳 `postprocess_text()`
→ `hooks.process_text()`。实测已端到端覆盖（`test_terminology_table_reaches_postprocess_from_config`）。

> LLM 纠错/改写已于 0.4.0 移除；旧字段 `model_correct` / `correction_prompt` /
> `correction_history_limit` 仅兼容保留，**不再生效**。术语/替换是唯一允许的"纠错"。

## 模型准备

统一根：`%LOCALAPPDATA%\Xifeng\models\{asr,vad}`。不要把模型提交进仓库。

### ASR（必需）

文件：`models\asr\sensevoice-small-int8\model.int8.onnx` 与 `tokens.txt`。
在 `runtime/` 中执行（PowerShell）：

```powershell
uv run python fetch_model.py --dir "$env:LOCALAPPDATA\Xifeng\models\asr\sensevoice-small-int8"
```

`fetch_model.py` 默认使用 HuggingFace 镜像，支持断点续传。也可以在「模型」页
选择已有的完整目录。模型目录不能只放压缩包或 WAV/MP3 文件。

### VAD（可选）

文件：`models\vad\silero_vad.onnx`。只有启用「录音段切分」才需要；
PTT 默认的能量静音裁剪不依赖该模型。

## 模型下载界面

**已实现基础功能，但仍在开发中。** 当前已实现：
- `models_download_start/status/cancel`：支持 HuggingFace 镜像、ModelScope、GitHub Release、本地源；后台异步下载、进度轮询、支持取消、断点续传、校验
- `models_add`：选择本地目录自动扫描、写入 config.json 的 models.list 并自动保存
- `models_find`：按目录名+文件清单在本机候选位置匹配模型目录

仍在完善：镜像映射（当前仅 hf-mirror 可用，ModelScope 暂映射到 hf-mirror）、冻结包脚本定位、页面恢复后状态恢复、专项测试与安装版冒烟通过、VAD 下载支持。

验收要求：真实 ModelScope/HuggingFace 源、正确统一根、断点续传、校验、明确失败、
进度/取消、页面恢复后状态一致、**单进程内可运行**（旧口径「sidecar 内可运行」已过时）、
专项测试与安装版冒烟通过。
在此之前，安装文档以本页的手动准备步骤为准。

## 流式识别

**后端已实现，前端仅保留开关。**

后端能力（**流式分段由 Rust 壳管理，参数保持不变**；以下 `asr_stream_*` 方法名是
`core/xifeng/asr_runtime.py` / `ipc.py` 的**遗留兼容路径**，仅 CLI/测试用，运行时不走 NDJSON）：
- `asr_stream_begin/feed/end/cancel` 四个方法完整实现
- 壳按 `FEED_INTERVAL_MS=100ms` 批次喂送；Python 每累积 `STREAM_EVAL_EVERY_FRAMES=3200` 帧（≈200ms）触发一次 VAD 切分
- 流式收段静音 **4 窗（Silero 32ms≈128ms）**、合并间隔 `STREAM_MERGE_GAP_MS=100ms`；
  句级路径仍用 16 窗（≈512ms），互不影响
- **连续说话也会出字**：VAD 只在停顿处闭合，一口气说下去原本要等到松手。
  未闭合段超过 `STREAM_MAX_SEGMENT_MS=1200ms` 时，在 `target±200ms` 内找能量
  最低的 20ms 帧强制切一刀，先转写前半段，后半段留到下一轮
- VAD 切分后，对每个**已闭合**语音段复用 `prepare_pcm` + `asr.transcribe` 并逐段下发
- `segments` 在 `asr_stream_feed` 的响应里同步返回；`on_segment` 回调供进程内调试
- `asr_stream_end` 把未闭合尾音转写作为最后一片段；**尾段是纯静音时不送 ASR**
  （能量判据：峰值低于 `TrimConfig.abs_floor` 或高能区不足 120ms 直接丢弃），
  否则句尾静音会被解码成「没。」这类幻觉
- `asr_stream_cancel` 丢弃缓冲并关闭会话
- 缓冲上限 60s（约 960000 帧），超出丢弃新数据并计一次警告日志

前端现状：
- 只在配置页保留 `streaming_enabled` 开关（`config.json` 的 `streaming_enabled`，默认关）
- `Streaming.tsx` 页面已删除，不提供逐字预览 UI
- `voice://stream/segment`、`voice://stream/end`、`voice://stream/cancelled` 事件照常发送，供未来扩展

**行为差异：**
- **准确率代价（实测）**：5 句 golden 上流式平均 CER **38.7%**，句级基线
  **17.4%**——分段解码丢掉上下文，切点落在词内部时模型会就地编一个通顺短句
  （`今天下午3点开会，把班案发给我` → `今天下午生。开会啊。烦是吧。`）。
  扫过 7 组收段/强制切参数，最差 35.3%、最好也 47.4%，**没有一组接近句级**；
  且出字最早的配置恰是准确率最差的。详见 `05-gotchas.md` G47。
  所以流式默认关闭，开启前需明确告知识别会明显变差。
- **逐段注入**：说话中途切窗口，后续段会跟着切注入目标（逐段重取焦点快照）
- **按住期间注入**：热键仍按着，壳在注入前会先抬起触发键（Ctrl/Shift），
  否则目标应用会把注入的字符当成 `Ctrl+W`/`Ctrl+A` 这类快捷键吞掉（G46）；
  不重新按下，松手时逻辑状态自然一致
- **分段独立**：后处理按段独立执行，跨段上下文覆盖不到
- **首段延迟**：≈ 说完停顿（流式收段 ≈128ms）+ 200ms 评估粒度 + 单段解码 ~150ms；
  连续说话时最迟 ≈ `STREAM_MAX_SEGMENT_MS`(1200ms) + 解码 ≈ 1.4s 出第一段
- **默认关闭**：配置默认 `"streaming_enabled": "0"`（句级输出是基线），打开后下一次说话生效

## 流式输出边界

SenseVoice 当前走 offline recognizer，不能把一次完整 decode 包装成"逐字流式"。后续若增加中间预览，必须保持：
最终句仍经 postprocess、焦点校验；不得反复向目标应用注入/删除未确认文本。