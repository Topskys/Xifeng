# Xifeng · 溪风

本地语音输入法（Windows）。**按住右 Ctrl 说话，松开就出字**，文字落在当前光标处。
识别、纠错、注入全程在本机完成——音频与文本不离开这台电脑。

0.4.0 起是**单进程**架构：Tauri/Rust 壳内通过 PyO3 内嵌 CPython 3.11，直接调用
`xifeng.pipeline`；不再有 `Xifeng-Core.exe` sidecar，也不再有运行时 stdio NDJSON IPC。

```
  按住右 Ctrl          说话            松开
     │                  │                │
     ▼                  ▼                ▼
┌──────────────────────────────────────────────────┐
│ xifeng.exe（唯一进程：Tauri 2 + Rust + 内嵌 CPython）│
│  热键状态机 → cpal 采集 → SPSC 无锁环形缓冲        │
│  → 喂送线程 → PyO3 零拷贝 ndarray → ASR/纠错       │
│  → ime-post 后处理 → 焦点校验 → SendInput 注入     │
└───────────────┬──────────────────────────────────┘
                ▼
       历史 / 统计 → xifeng.db
       设置        → config.json
```

历史实测基线 **P95 582 ms**（硬指标 ≤ 1500 ms）；单进程形态的 P95 需要重新测量，
本机基准 e2e P95 620ms（环境判档 pressure，**数字不可信**），不宣称性能提升、不复用旧数字。SenseVoice small int8 在 8 核 CPU 上推理。

---

## 30 秒上手

```powershell
# 1) 下载安装包并安装（安装包不含模型）
#    https://github.com/Topskys/Xifeng/releases → Xifeng_0.4.0_x64-setup.exe

# 2) 准备 ASR 模型（约 239 MB，一次性）
cd <仓库>/core
uv run python fetch_model.py --dir "$env:LOCALAPPDATA\Xifeng\models\asr\sensevoice-small-int8"

# 3) 打开任意输入框，按住右 Ctrl 说话，松开
```

新电脑**不需要装 Python / Node / Rust / Visual Studio**：内嵌解释器与依赖随程序一起分发。
唯一要单独准备的是模型。

---

## 特性

| | |
|---|---|
| **按住即说** | 默认**右 Ctrl**，左右互斥；组合键**即时中断**（不再有 150 ms 观察窗），不会误触发录音 |
| **零等待浮窗** | 按下瞬间浮窗与开麦**并行**，不串行等 WASAPI 建流（冷建流实测 450–800 ms）；松手后排空尾音再关麦 |
| **本地识别** | sherpa-onnx + SenseVoice small int8（约 239 MB），8 核 CPU 上 RTF ≈ 0.1，支持 zh/en/ja/ko/yue |
| **ITN 可配置** | 默认开启标点与数字改写；中英混排场景可关闭，修改后重建 recognizer |
| **可选纠错** | Qwen2.5-0.5B-Instruct（GGUF 约 491 MB）；可配最近 10 轮上下文与领域提示词（config.json 手改）；守卫拒绝删词/大改/解释性输出，**宁可漏改** |
| **可选流式** | 开启后**说一段停顿，那段先上屏**；按 VAD 切段逐段识别注入。⚠ 准确率明显下降，见[流式代价](#流式的真实代价) |
| **麦克风按需** | 默认不录音时**完全不占用麦克风**；可选常驻模式消除冷建流等待（代价：指示灯常亮） |
| **可靠注入** | `SendInput` Unicode 优先，目标不吃 `WM_CHAR` 时自动回退剪贴板并**恢复原内容**；换行用 `VK_RETURN` |
| **五页界面** | 统计 / 模型 / 配置 / 历史 / 关于，深浅色主题，Tauri 内嵌 webview；设置**自动保存**（400 ms 防抖） |
| **配置外置** | 全部设置存 `config.json`，用户可直接用记事本改；原子写、坏文件自动备份 |
| **托盘常驻** | 显示主界面 / 退出；开机自启写 `HKCU\...\Run\Xifeng`（免 UAC） |

---

## 安装

1. 从 [Releases](https://github.com/Topskys/Xifeng/releases) 下载 `Xifeng_0.4.0_x64-setup.exe`。
2. 默认安装到 `D:\Program Files (x86)\Xifeng`（无 D 盘时回退 `%LOCALAPPDATA%\Programs\Xifeng`）。
   「溪风」只是界面显示名，**安装目录名是 `Xifeng`**。安装包**默认不带模型**。
3. 准备模型（三选一）：
   - 「模型」页点卡片上的下载按钮（当前仅 **ASR**，走 HuggingFace 镜像，支持断点续传与校验）；
   - 已有模型目录 → 「模型」页「添加模型」，会自动登记进 `config.json`；
   - 手动放入 `%LOCALAPPDATA%\Xifeng\models\`（详见[配置与模型准备](docs/02-guides/configuration.md)）。
4. 需要 WebView2 运行时（Windows 10/11 一般已自带）。

> **VAD 与纠错模型目前需手动准备**——图形下载只覆盖 ASR。
> 卸载不会删除数据目录，历史与模型都保留。
> 0.4.0 已在本机打包并静默重装到 `D:\Program Files (x86)\Xifeng` 验收通过（单进程启动、`py_call` 通）；详见 [packaging.md](docs/02-guides/packaging.md)。

想免安装：解压 `Xifeng_0.4.0_x64-portable.zip` 到任意目录，同样需要先有模型。

---

## 使用

| 操作 | 说明 |
|---|---|
| 按住右 Ctrl 说话 | 开始录音，浮窗显示音量，松开发起识别并注入 |
| 录音中按 `Esc` | 取消本次，不注入 |
| 按住左 Ctrl | 不触发（左右互斥） |
| `Ctrl` + 其它键 | 不触发（组合键即时中断） |
| 单次录音上限 | 60 s，超出自动截断 |
| 按住不足 250 ms | 判定误触，整段丢弃 |
| 托盘图标 | 显示主界面 / 退出 |
| 配置页 | 热键、注入策略、录音段切分、纠错、流式、ITN、常驻麦克风、主题、开机自启 |

### 设置生效时机（重要）

| 类型 | 项 | 何时生效 |
|---|---|---|
| **构造参数** | 语言、ASR 线程数、模型目录、ITN | 保存时**立即重建** recognizer（数秒） |
| **其余开关** | 纠错、流式、常驻麦克风、注入策略、后处理规则 | **下一次语音会话**生效（会话中段不变） |

---

## 配置

全部设置在 `%LOCALAPPDATA%\Xifeng\config.json`，值统一用字符串编码（布尔是 `"0"`/`"1"`）。
配置页「配置文件 → 打开」可直达。非法值逐项回退默认，不会因为一个手滑让程序起不来。

```json
{
  "language": "zh",
  "use_itn": "1",
  "model_correct": "0",
  "correction_history_limit": "10",
  "correction_prompt": "项目名写作 Xifeng；技术术语保留英文原文。",
  "store_text": "1",
  "streaming_enabled": "0",
  "resident_mic": "0",
  "schema_version": 2,
  "models": {
    "current": { "asr": "…\\models\\asr\\sensevoice-small-int8", "llm": "…\\qwen2.5-0.5b-instruct-q4_k_m.gguf" },
    "list": [ { "path": "…", "kind": "ASR" }, { "path": "…", "kind": "llm" } ]
  }
}
```

完整配置项说明见 [docs/02-guides/configuration.md](docs/02-guides/configuration.md)。

---

## 架构

### 进程模型

| 进程 | 实现 | 职责 |
|---|---|---|
| `xifeng.exe`（唯一） | Tauri 2 + Rust + PyO3 内嵌 CPython 3.11 | 热键实时状态机（按下即开麦、组合键即时中断）、cpal 采集与 drain、`ime-post` 后处理、`SendInput` 注入、浮窗、托盘、自启；ASR/VAD/纠错经同进程 FFI 调用 `xifeng.pipeline` |

**没有第二个进程**：`Xifeng-Core.exe` sidecar 与 stdio NDJSON IPC 已退出运行时。
`core/xifeng/ipc.py` / `asr_runtime.py` / CLI `--ipc` 及相关 pytest 仍在，只是**测试/CLI 兼容路径**。
接口契约见 [ipc-contract.md](docs/03-core-concepts/ipc-contract.md)（PyO3 调用契约 + 遗留兼容层）。

### 数据流

```mermaid
flowchart LR
    H["WH_KEYBOARD_LL<br/>实时状态机 + 组合键即时中断"] --> V["voice 编排<br/>Tauri 壳"]
    V -->|按下即| M["cpal 开麦<br/>按需"]
    V -->|并行| O["录音浮窗<br/>?window=overlay"]
    M --> R["SPSC 无锁环形缓冲"]
    R --> T["喂送线程<br/>下混+重采样 16k"]
    T -->|"np.frombuffer 只读视图"| P["PythonEngine.transcribe<br/>xifeng.pipeline.transcribe_audio"]
    P -->|原始文本| Q["ime-post<br/>幻觉/语气词/归一化"]
    Q --> C["可选 Qwen 纠错<br/>G32 守卫"]
    C --> I["焦点校验 + SendInput 注入<br/>剪贴板兜底"]
    I --> D[("xifeng.db<br/>历史/统计")]
    E["py_call（Tauri 命令）<br/>spawn_blocking → pipeline 方法"] -.->|管理接口| P
```

### 线程模型

一次输入涉及的关键线程（完整清单见 [architecture.md](docs/01-overview/architecture.md)）：

```
Tauri 主线程   ─ 事件循环（窗口、命令）
钩子线程       ─ WH_KEYBOARD_LL 消息循环（只投递状态）
编排线程       ─ voice::run：等键 → drain → 推理 → 后处理 → 注入 → 记账
喂送线程       ─ 环形缓冲 → 重采样 → 零拷贝 ndarray → 推理（流式时在此逐段注入）
音频回调       ─ cpal/WASAPI 驱动：只做「转 i16 → 拷进环形缓冲」
spawn_blocking ─ 管理接口（py_call）/ on_utterance；持 GIL 调用 Python
────────────────────────────────────────────────
onnxruntime 池  ─ ASR 解码（num_threads=8，C 扩展内部释放 GIL）
llama.cpp 池    ─ 纠错推理（n_threads=8）
```

**硬约束塑造了这个形态**：音频回调里禁止 IO/加锁/推理/Python，所以所有重活都被赶到回调之外的线程；
环形缓冲用原子游标实现 SPSC，满了就丢新样本并计数。GIL 由 `Python::with_gil` 持有，
真正让出的范围由 numpy / sherpa-onnx / llama.cpp 自己释放；禁止 `allow_threads(with_gil(...))`。

> **崩溃风险**：单进程共享地址空间，原生段错误仍会带崩主进程。`catch_unwind`/看门狗属于
> 后续优化，尚未实现。

### 双实现 + parity 锁

`crates/ime-post`（文本规则）与 `crates/ime-vad`（VAD 算法）是 Rust 实现，
`core/xifeng/postprocess.py`、`vad.py` 是**行为基准**。两条路径都在用：

- 壳**直接 cargo 链接** `ime-post`（注入前清理不经过 Python）；
- Python 侧经 **PyO3**（`xifeng_rs.pyd`）用同一份 Rust 代码，无扩展时静默回退纯 Python。

规则改动 MUST 两边同步，由 `test_postprocess_parity.py` / `test_vad_parity.py`
（黄金用例 + 随机 fuzz × 多组配置）逐字节锁死。

---

## 延迟预算

| 阶段 | 预算 | 历史实测（旧形态） |
|---|---|---|
| 松键触发 → 尾音排空 | 120 ms（drain） | — |
| 切分 + 段重组 | < 5 ms | Rust 内存操作 |
| ASR（5 s 语音，8 核 int8） | ≤ 350 ms 空载 / 650 ms 带载 | P50 329 / P95 355（空载）；P50 485 / P95 648（带载） |
| 后处理 | < 1 ms | 实测 < 1 ms |
| 注入（50 字） | ≤ 10 ms | `unicode` 28–39 ms；`clipboard` 兜底约 500 ms |
| **合计** | **≤ 1500 ms（P95）** | **P95 582 ms（历史基线，单进程待重测）** |

**SLO：端到端 P95 ≤ 1500 ms。** 新增处理必须先在
[latency-budget.md](docs/01-overview/latency-budget.md) 登记额度，否则不得合入。
测量前必须判环境档位（CPU > 70% 或空闲内存 < 2 GB 时数字不可信，`bench.py` 会自动标注）。

### 流式的真实代价

流式不是免费的改进。5 句 golden 实测（ITN 开，两边同一 ASR 状态）：

| | 平均 CER | 首段出现 |
|---|---|---|
| 句级基线（不流式） | **17.4%** | 松手后 |
| 流式（当前参数） | **38.7%** | 按住期间约 3.4 s |

扫过 7 组收段/强制切参数，全部落在 35–52%，**没有一组接近句级**；且出字最早的配置
恰是准确率最差的。错误模式是**切点劈开音节**：

```
句级：今天下午3点开会，把班案发给我。        （仅"方案→班案"一处错）
流式：今天下午生。开会啊。烦是吧。          （"三点"塌成"生"、"把方案"变成"烦是吧"）
```

所以流式**默认关闭**，是"及时性换准确率"的显式取舍。单进程改造后流式参数保持不变
（`FEED_INTERVAL_MS=100ms` / `STREAM_EVAL_EVERY_FRAMES=200ms`）。要两者兼得得换支持流式解码的
ASR 后端，继续调这几个常量是徒劳。详见 [G47](docs/05-gotchas.md)。

---

## 数据与隐私

```
%LOCALAPPDATA%\Xifeng\
├── config.json                     # 外置设置（原子写、可手改、坏文件自动备份）
├── xifeng.db                       # 历史与统计（SQLite；不存设置）
├── xifeng.log                      # 只记长度与 outcome，不记识别全文
└── models\
    ├── asr\sensevoice-small-int8\  # model.int8.onnx + tokens.txt（必需，约 239 MB）
    ├── vad\silero_vad.onnx         # 可选，仅「录音段切分」需要
    └── llm\qwen2.5-0.5b-instruct-q4_k_m.gguf   # 可选，仅纠错需要
```

- 音频**从不落盘**，只在内存环形缓冲里；识别文本可用 `store_text=0` 拒绝入库。
- 联网只有两件事：**模型下载**与**版本检查**（后者只取 GitHub release 元数据，不含任何内容）。
- 日志禁止记录识别文本全文；卸载不删数据目录。
- 旧版 `VoiceIME` 数据首次启动时一次性迁移到 `Xifeng`（整目录 rename 优先），失败只告警不拦启动。

---

## 从源码构建

前置：Windows x64、[uv](https://docs.astral.sh/uv/)、Node/pnpm、Rust 工具链、WebView2。

```bash
# Python 侧
cd core
uv sync
uv run python tools/build_ext.py --release   # 编 Rust 扩展 xifeng_rs.pyd
uv run pytest                                # 422 个用例

# 遗留兼容冒烟（可选；非运行时架构）
uv run python tools/core_smoke.py

# 壳 + 前端（回仓库根）
cd ..
pnpm install
pnpm build                                   # 前端
pnpm tauri:build                             # → bundle/nsis/Xifeng_0.4.0_x64-setup.exe（已本机验收）
```

Rust 门禁：`cargo test -p ime-post -p ime-vad`（21 + 17）、
`cargo test --bin xifeng --manifest-path apps/desktop/src-tauri/Cargo.toml`。

开发时可直接跑 Python 调试界面：`uv run python run_spike.py --web`（五页）或 `--tray`。

> ⚠ 本仓库目录带 Windows **Low 完整性标签**：从这里启动的 exe 收不到硬件按键，
> 构建产物 MUST 复制到仓库外再运行/安装。详见 [G21/G24/G38](docs/05-gotchas.md)。

---

## 发版

版本号在**六处**必须一致，改一处要改全部：

```
Cargo.toml · apps/desktop/src-tauri/Cargo.toml · package.json
apps/desktop/src-tauri/tauri.conf.json · core/pyproject.toml · core/xifeng/__init__.py
```

```bash
pnpm version            # 重新生成 CHANGELOG 并 git add
git commit -m "chore(release): X.Y.Z"
git tag -a vX.Y.Z -m "Xifeng X.Y.Z"
git push origin main vX.Y.Z
pnpm release            # gh CLI 建 Release 并附两个资产
```

推送 `v*` tag 也会触发 [`.github/workflows/release.yml`](.github/workflows/release.yml)
在 Windows runner 上自动构建并发布。应用内「检查更新」依赖仓库为 **public** 且存在 Release。

---

## 目录

```
Xifeng/
├── apps/desktop/        # Tauri 壳 + React 五页（pnpm 包 @xifeng/desktop）
│   ├── src/             # 页面、hooks、lib、api（Tauri 命令 / HTTP 传输层）
│   └── src-tauri/       # Rust 壳：hotkey / voice / inject / python_engine / commands / ui / tray
│       └── src/py.rs    # 遗留 stdio NDJSON 桥，未接入 main.rs，非运行时
├── core/                # Python 核（uv 项目）
│   ├── xifeng/          # pipeline / bridge / asr / correction / vad / postprocess / ipc / config
│   ├── tests/           # pytest 422 个
│   └── packaging/       # build.py（独立 Python 包）/ build_core.py（遗留 core 资源脚本）
├── crates/              # ime-post / ime-vad / ime-py（PyO3 扩展）
└── docs/                # 架构、延迟预算、PyO3 契约、配置、打包、踩坑
```

## 文档

| 想做什么 | 读哪个 |
|---|---|
| 快速入口 | [`docs/llms.txt`](docs/llms.txt) |
| 改延迟相关代码（**必读**） | [`docs/01-overview/latency-budget.md`](docs/01-overview/latency-budget.md) |
| 改注入/音频/后处理（**必读**） | [`docs/05-gotchas.md`](docs/05-gotchas.md) |
| 理解进程与线程划分 | [`docs/01-overview/architecture.md`](docs/01-overview/architecture.md) |
| 配置项、纠错、模型准备 | [`docs/02-guides/configuration.md`](docs/02-guides/configuration.md) |
| 改壳与 Python 的接口 | [`docs/03-core-concepts/ipc-contract.md`](docs/03-core-concepts/ipc-contract.md) |
| 打包与交付 | [`docs/02-guides/packaging.md`](docs/02-guides/packaging.md) |
| 单进程迁移状态 | [`docs/00-process/single-process-migration.md`](docs/00-process/single-process-migration.md) |

---

## 已知限制

- 仅 Windows；安装包未签名，首次运行会被 SmartScreen 提示。
- **纠错**开启后延迟随文本长度与历史上下文增加（带 10 轮历史实测可达约 8 s），
  不承诺仍满足 P95 ≤ 1500 ms。
- **流式**开启后识别准确率明显下降（CER 17.4% → 38.7%），默认关闭；
  逐字流式上屏不支持（SenseVoice 是 offline recognizer）。
- 提权窗口（以管理员运行的程序）无法注入，界面显式提示而非静默失败。
- 终端/游戏等不吃 `WM_CHAR` 的目标需改用剪贴板注入（`auto` 只对可读文本的控件兜底）。
- 图形下载目前只覆盖 ASR 模型，VAD / 纠错 LLM 需手动准备。
- 模型不随安装包分发，首次使用需要联网下载。
- 单进程下原生段错误仍会带崩主进程；崩溃隔离属于后续优化，尚未实现。
- 0.4.0 打包与安装验收待主会话验证。

---

## 致谢

[SenseVoice](https://github.com/FunAudioLLM/SenseVoice)、[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、
[Silero VAD](https://github.com/snakers4/silero-vad)、[llama.cpp](https://github.com/ggerganov/llama.cpp)、
[Tauri](https://tauri.app/)、[cpal](https://github.com/RustAudio/cpal)。
