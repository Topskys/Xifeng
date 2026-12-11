# 架构与进程模型

本文件描述 Xifeng 的进程划分、模块归属与技术选型理由。变更架构前 MUST 先读本文件并同步更新。

> **现行架构（0.4.0，单进程 PyO3 嵌入）**：**Tauri/Rust 单一进程内通过 PyO3 内嵌 CPython 3.11。**
> 壳在 `setup` 阶段创建 `PythonEngine`（`python_engine.rs`），把 core 包路径注入 `sys.path`，
> 直接调用 `xifeng.pipeline` 的函数；**运行时不再有 stdio NDJSON IPC，也不再拉起 `Xifeng-Core.exe` sidecar**。
> 音频由 cpal 回调拷进 SPSC 无锁环形缓冲 → 喂送线程下混/重采样 → 经 numpy 只读视图零拷贝直传 Python；
> 推理在独立线程（`spawn_blocking`），模型常驻、启动 warmup 一次。
> 旧的 D14/D16 双进程口径与 150ms 组合键观察窗均为**历史文本**，见 `05-gotchas.md` G40 与
> `00-process/single-process-migration.md`。
>
> **v2 设计（已裁决待实施）**：`00-process/single-process-redesign.md`。删除 `crates/` 与 parity，
> 业务收敛 `runtime/xifeng/`；其他/组合键改为「结束收音并提交」（Esc 取消）；ASR 前后 PRE/POST Hook；
> 安装目录四层。本文以下 0.4.0 口径在 v2 同步完成前仍为现状。

## 进程模型（现状）

| 进程 | 实现 | 职责 | 崩溃策略 |
|---|---|---|---|
| `xifeng.exe`（唯一进程） | Tauri 2 + Rust 宿主 + PyO3 内嵌 CPython 3.11 | 热键状态机（按下即开麦 + 其他/组合键提交）、cpal 采集与 200ms 切段、`SendInput` 注入、录音浮窗、托盘、自启、设置读取；PRE/POST Hook、VAD/ASR/后处理经同进程 FFI 调用 `runtime/xifeng/` | 原生段错误（ONNX）仍会带崩主进程；`catch_unwind`/看门狗属于**后续优化，尚未实现** |

- 运行时**没有第二个进程**：`py.rs`（旧的 stdio NDJSON 子进程桥）仍留在源码树中，但 `main.rs`
  未再 `mod py`，不参与运行，仅作历史兼容参考；`core/xifeng/ipc.py`、`asr_runtime.py`、
  CLI `--ipc` 与相关 pytest 仍在（422 passed），但只是**测试/CLI 兼容路径，不是运行时架构**。
- 前端管理接口走 Tauri 命令 `py_call`：webview → Rust `spawn_blocking` → `Python::with_gil`
  内按方法名调用 `xifeng.pipeline.<method>(**kwargs)`，**不是** stdio NDJSON（契约见
  `03-core-concepts/ipc-contract.md`）。

```mermaid
flowchart TB
    subgraph P["xifeng.exe（单一进程）"]
        direction TB
        H["Rust 宿主层<br/>WH_KEYBOARD_LL 状态机 · cpal · SPSC · 200ms 切段<br/>SendInput · 浮窗/托盘/自启"]
        E["边界层 python_engine.rs<br/>Python::with_gil · 零拷贝 ndarray · 串行化"]
        Y["嵌入式 Python 层<br/>runtime/xifeng：PRE/POST Hook · VAD · SenseVoice ASR<br/>config.json · SQLite"]
        H --> E --> Y
    end
    M["模型统一根<br/>%LOCALAPPDATA%\\Xifeng\\models"]
    U["目标应用光标"]
    D["用户数据<br/>config.json · xifeng.db · xifeng.log"]
    Y --> M
    Y --> D
    H -->|"注入"| U
```

## 壳内模块（`apps/desktop/src-tauri/src/`）

| 文件 | 职责 | 关键约束 |
|---|---|---|
| `hotkey.rs` | `WH_KEYBOARD_LL` 钩子；左右互斥；状态机（按下即开麦、其他/组合键提交、`Esc` 取消）；忽略带魔数的自家注入 | 回调内不加锁、不做 IO（G20）；150ms 观察窗已删除且不得恢复 |
| `voice.rs`（v2 目标） | 编排：按下 → 弹浮窗 ∥ `mic.start()` → 事件循环（其他/组合键提交 / 松手 / 60s）→ drain → feeder → `PythonEngine` PRE Hook → VAD(可选) → ASR → POST Hook → 注入 → `session_record` | 浮窗与开流并行（D20）；200ms 流式段 + 段去重；`Esc` 唯一取消 |
| `inject.rs` | 焦点快照、`build_events`、SendInput(UNICODE)、剪贴板兜底、提权拒绝 | UTF-16 码元；换行 `VK_RETURN`（G2/G3/G7/G13） |
| `python_engine.rs` | 嵌入解释器生命周期；`init` 注入 `sys.path` 并 `pipeline.initialize` + warmup；`transcribe`/`status_json`/`settings_json`/`record_session`/`shutdown` | 推理在调用线程（`spawn_blocking`/feeder），**不得在音频回调里调用**；禁止 `allow_threads(with_gil(...))` |
| `main.rs` / `commands.rs` | 窗口、Tauri 命令注册、setup 初始化；`py_call`（管理接口透传）、`on_utterance`、`get_engine_status` | `py_call` 经 PyO3 直接调 `xifeng.pipeline`，无管道 |
| `ui.rs` / `tray.rs` | 无边框窗口与浮窗（`?window=overlay`）；托盘两项：显示主界面 / 退出 | 不起第二个实例 |
| `autostart.rs` | 写 `HKCU\...\Run\Xifeng`，删旧值 `VoiceIME` | 只写 HKCU，免 UAC |
| `py.rs` | **遗留**：旧 stdio NDJSON 子进程桥，已不在 `main.rs` 的 `mod` 列表 | 非运行时架构；不要据此写"现行架构是双进程" |

## Python 侧模块（`core/xifeng/`）

| 文件 | 职责 | 说明 |
|---|---|---|
| `pipeline.py` | **现行入口**：供 PyO3 直接 import 的顶层函数（`initialize`/`transcribe_audio`/`status_json`/`get_engine_status`/`get_settings_json`/`update_config`/`set_language`/`session_record`/`shutdown`；`correct_text` 为恒等 no-op，仅兼容旧调用方） | 模型常驻、启动 warmup 一次；管理接口返回 JSON 字符串，`session_record` 返回 dict |
| `bridge.py` | 零拷贝音频桥：`wrap_pcm_i16(raw, sample_rate)` 用 `np.frombuffer(raw, "<i2")` 返回只读视图 | 无 `astype`/`tobytes` 整段复制；i16→f32 归一化在 `asr.transcribe` 内部完成 |
| `asr.py` | sherpa-onnx / SenseVoice 适配（mock / auto 兜底） | 独立线程推理；语言显式指定，换语言重建 recognizer |
| `vad.py` | 能量/Silero VAD 与首尾裁剪，按**整句**调用一次 | 基准实现；热点可走 `xifeng_rs` |
| `postprocess.py`（v2） | 幻觉/语气词/归一化，唯一实现 | 是 POST_ASR Hook 链不可禁用的终 Hook；parity 与 `crates/ime-post` 已废止 |
| `store.py` | SQLite：历史 / 统计（G25） | 库在 `%LOCALAPPDATA%\Xifeng\xifeng.db`，由 `paths.db_path()` 解析 |
| `config.py` / `settings.py` | 外置 JSON 配置读写（原子写、坏文件备份、旧库迁移）与校验 | 文件在 `%LOCALAPPDATA%\Xifeng\config.json`，是设置的唯一真源 |
| `paths.py` | 数据/模型目录解析，旧 `VoiceIME` 迁移（D21/G43） | `XIFENG_*` 环境变量 |
| `ipc.py` / `asr_runtime.py` / `webgui.py` | **遗留兼容**：NDJSON 方法表与分发、会话运行时、HTTP 调试界面 + `check_update` | 仅 CLI/测试/`--web` 调试路径；运行时不走 |

`--gui`（tkinter）/ `--tray` / `--ipc` 仍可用，仅作源码调试与兼容验证；安装版不经过它们。

### 配置与语言（0.4.0 沿用 0.2.0 口径）

- **设置外置成 JSON**：`config.py` 负责原子读写、坏文件备份、旧库迁移；
  `settings.py` 只管校验与类型转换。用户在配置页就能看到文件路径并直接编辑。
- **识别语言显式指定**：`settings.language` ∈ {zh, en, ja, ko, yue}，绝不静默退回 `auto`。
  语言是 sherpa recognizer 的**构造参数**，改了必须重建模型（数秒）——
  保存时经 `pipeline.set_language` / `update_config` 重建（G22：`auto` 会把普通话判成粤语）。
- **ITN 默认开启**：`use_itn` 是 recognizer 构造参数，与语言/线程/模型目录一样保存时重建。
- **LLM 纠错已移除（0.4.0）**：config.json 中旧的 `model_correct` / `correction_prompt` /
  `correction_history_limit` 仅作兼容保留，不再生效；句级识别直接经 `postprocess` 注入。
  详见 `02-guides/configuration.md`。

## 线程模型

```mermaid
flowchart LR
    subgraph T["xifeng.exe 内的线程"]
        A["Tauri 主线程<br/>事件循环 / 窗口 / 命令"]
        K["钩子线程<br/>WH_KEYBOARD_LL<br/>只投递状态"]
        C["音频回调<br/>只拷贝 PCM 入 SPSC<br/>禁 IO/锁/日志/推理"]
        F["喂送线程<br/>下混/重采样 → ndarray → 推理"]
        B["spawn_blocking<br/>管理接口 / on_utterance"]
        O["注入路径<br/>POST Hook → SendInput"]
    end
    C --> F --> O
    K --> F
    B --> O
    A -.->|"py_call"| B
```

约束：

- 音频回调里 MUST NOT 持锁等待、MUST NOT 调用 Python、MUST NOT 做 IO/日志/推理
- 推理 MUST 在独立线程（`spawn_blocking` 或喂送线程），绝不在音频回调里调用 ASR
- **GIL 纪律**：PyO3 调用 Python 期间必须持 GIL（`Python::with_gil`），真正让出 GIL 的范围
  由 C 扩展（numpy / sherpa-onnx）自己释放；禁止把 `allow_threads` 与 `with_gil`
  嵌套成"看似释放、实则没放"的写法
- 同一时刻只允许一个语音会话；设置热更在会话边界生效（构造参数类
  ——语言/线程数/模型目录/ITN——在保存时立即重建，见 D24/D25）
- 常驻麦克风（`resident_mic`，默认关）是唯一允许跨会话保留音频流的形态：
  闲置期由**写入闸门**（原子布尔，回调里无锁读）挡住缓冲，会话边界 `clear()`

### 崩溃风险（不是已实现的隔离）

单进程共享地址空间：ASR 底层 C/C++ 段的原生段错误会直接带崩主进程（界面与语音一起挂）。
`catch_unwind` 只能兜 Rust panic，**兜不住原生段错误**；超时看门狗、冷路径子进程混合形态
属于**后续优化方向**，当前**尚未实现**，不要写成已有兜底。

## 数据流（一次输入）

```
热键按下（状态机即时判定，无 150ms 观察窗）
  → cpal 开流 → 环形缓冲 → 喂送线程（下混/重采样/100ms 切段）
  → PythonEngine（i16 → np.frombuffer 只读视图 → PRE_ASR Hook → VAD(可选) → ASR）
  → POST_ASR Hook（术语/替换 → postprocess 必经 → 空结果门）
  → snapshot_focus() 焦点校验 → inject_ex（UNICODE / 换行 VK_RETURN / 剪贴板兜底恢复）
  → pipeline.session_record → xifeng.db / 日志（只记长度与 outcome）
```

空结果不注入；提权目标显式失败；日志只记长度与 outcome。流式模式按 `FEED_INTERVAL_MS=100ms`
喂送、Python 侧每 `STREAM_EVAL_EVERY_FRAMES=200ms` 评估一次（参数未随单进程改造改变，见 G47）。

## 技术选型（已定，变更需评审）

| 点 | 选型 | 理由 | 备选 |
|---|---|---|---|
| ASR | SenseVoice-Small ONNX int8 | 中文强、自带标点/ITN、CPU RTF≈0.07 | Paraformer、Faster-Whisper |
| VAD | Silero v5（`xifeng/vad.py`，可走 `xifeng_rs`） | 按句调用一次，不进音频回调 | FSMN-VAD、纯能量 |
| 桥接 | **PyO3 同进程 FFI**（`python_engine.rs` → `xifeng.pipeline`） | 无管道、无 JSON/base64 往返；ndarray 只读视图零拷贝 | 遗留 stdio NDJSON（仅 CLI/测试）；Named Pipe、gRPC |
| 进程内热点 | v2：纯 Python（`runtime/xifeng`），无 `xifeng_rs` | 规则单点、无跨语言 parity 维护；Hook 链可插 | 旧 `xifeng_rs` Rust 扩展（已废止） |
| GUI | Tauri 2 内嵌 webview（五页） | 与壳同进程，无需本地端口；React 复用 | Edge `--app` + HTTP（仅调试） |
| 音频 | cpal + SPSC 环形缓冲 | 成熟、`play→首回调` 17–24ms | PortAudio（旧栈 95–376ms） |
| 注入 | SendInput (UNICODE) + 剪贴板兜底 | 正常情况免切输入法、不碰剪贴板；不吃 `WM_CHAR` 的目标自动降级 | 纯剪贴板、纯 IME |
| 托盘 | Tauri `tray-icon` | 与壳同进程，不引 pystray | pystray（Python 调试） |
| 开机自启 | `HKCU\...\Run\Xifeng` | 免 UAC、卸载删一个值即可 | 启动文件夹 .lnk |

## VAD 为什么按句做，而不是 30ms 流式

流式 VAD 每 30ms 一次，一天几千次调用；跨语言边界的固定开销会吃掉预算。当前实现是在
一次会话内对整段音频做 VAD 与首尾裁剪（O(n)，毫秒级），足够解决"长静音幻觉"和"首尾空白"。

v2："边录边切句"的 VAD 在 `runtime/xifeng/vad.py`（PRE_ASR Hook，唯一实现，无 parity）；
流式参数 `FEED_INTERVAL_MS=100ms` / `stream_chunk_ms=200ms`，默认关，CER 代价见 G47。
关闭 VAD 时仍保留 `has_speech` 静音硬门（防全静音幻觉）。
