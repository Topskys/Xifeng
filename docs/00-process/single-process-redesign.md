# 单进程 + Hook 中间件架构 · 规范化重设计（v2 · P1–P4 已实施，P5 待验收）

> **定位**：SDLC 设计工件（**P1–P4 已落地并提交：文档同步、core→runtime、删 crates/parity、
> Hook 链、事件编排、关闭 auto-init 与四层安装目录**；P5 真实 e2e/延迟待验收）。v2 按用户裁决重做：
> **删除顶层 `crates/`（ime-post / ime-vad / ime-py）**，文本与 VAD 处理回归 `runtime/xifeng/`，
> 采集/注入留在 Tauri 壳；处理流程改为「按下即收音 + 弹窗 → 事件驱动结束 → 可选 VAD 门 →
> 可选 200ms 流式 → ASR → **PRE/POST Hook 中间件** → 注入 → 记账」。
> 采用后需同步 `AGENTS.md`、`llms.txt`、`01-overview/architecture.md`、`01-overview/structure.md`、
> `03-core-concepts/*`，并按 §10 门禁逐项证明。
> P1–P4 已提交；`AGENTS.md`/`llms.txt`/架构与打包文档已同步。P5（真实键盘 e2e、延迟基准、
> `py_call` CDP 验证）尚未完成；CDP 9334 端口在安装包中未暴露，相关验证待补。
>
> **与 v1 的差异**：v1 保留 `crates/` 与 parity 约束；v2 全部移除，改用单实现 + Hook 链。
> 硬约束变更已在 §9 裁决，代码与文档同步待实施（§12）。

---

## 1. 规范化原则

| # | 原则 | 落地含义 |
|---|---|---|
| N1 | **一个进程、一个边界** | 只有 `xifeng.exe`；Rust↔Python 只经 `python_engine.rs` |
| N2 | **壳管机械、核管业务** | Rust 壳只做采集/切段/注入/浮窗/托盘；VAD、后处理、术语、Hook 全在 `runtime/xifeng/` |
| N3 | **回调零负担** | 音频回调只「拷贝 PCM → 入环」；无 IO、锁、日志、推理、Python 调用 |
| N4 | **配置与数据单一真源** | `config.json` 唯一可写；`xifeng.db` 只存历史/统计；日志只记长度与 outcome |
| N5 | **用户数据不进安装目录** | `%LOCALAPPDATA%\Xifeng` 与安装目录物理分离 |
| N6 | **运行时树无兼容垃圾** | 无 `crates/`、无 `xifeng_rs.pyd`、无 NDJSON 桥、无 sidecar、无 LLM 模型 |
| N7 | **中间件化** | ASR 前后各一条有序 Hook 链，功能以 Hook 增量添加，不改主链路 |
| N8 | **不宣称未验证的事** | 崩溃隔离、低延迟数字等仍属后续优化/待测 |

---

## 2. 总体架构

```mermaid
flowchart TB
    subgraph EXT["进程外"]
        KB["键盘 / 前台窗口"]
        MIC["麦克风"]
        MOD["模型<br/>%LOCALAPPDATA%\\Xifeng\\models"]
        DAT["config.json · xifeng.db · xifeng.log"]
    end

    subgraph P["xifeng.exe（唯一进程）"]
        direction TB
        subgraph R["Rust 壳 · 机械层"]
            HK["hotkey.rs<br/>状态机：按下即收音<br/>其他/组合键事件、Esc、60s"]
            CAP["capture.rs<br/>cpal + SPSC<br/>下混/重采样/电平/200ms 切段"]
            INJ["inject.rs<br/>焦点校验 · key_up(MAGIC)<br/>SendInput(UNICODE) · 剪贴板兜底"]
            UI["ui.rs · tray.rs · autostart.rs<br/>commands.rs · metrics.rs"]
        end
        subgraph B["PyO3 边界 · 唯一 FFI"]
            PE["python_engine.rs<br/>with_gil · ndarray 只读视图 · 串行化"]
        end
        subgraph Y["runtime/xifeng · 业务与推理"]
            PL["pipeline.py<br/>会话编排 / 段管理"]
            PH1["hooks.py · PRE_ASR 链"]
            VAD["vad.py<br/>可选 VAD 门 + trim + 静音硬门"]
            ASR["asr.py<br/>SenseVoice int8（独立线程）"]
            PH2["hooks.py · POST_ASR 链"]
            PP["postprocess.py<br/>术语 / 替换 / 归一化（必经终 Hook）"]
            CFG["config.py · settings.py · paths.py"]
            ST["store.py<br/>SQLite 历史/统计"]
        end
        R --> B --> Y
    end

    KB --> HK
    MIC --> CAP
    MOD --> ASR
    Y --> DAT
    INJ -->|"最终文本"| KB
    PL --> PH1 --> VAD --> ASR --> PH2 --> PP
```

**架构决策**

| ID | 决策 | 理由 / 约束 |
|---|---|---|
| D-V1 | **删除顶层 `crates/` 工作区**，`ime-post`/`ime-vad`/`ime-py` 不再存在；文本规则只有 `xifeng/postprocess.py`，VAD 只有 `xifeng/vad.py`，不再构建 `xifeng_rs.pyd` | 用户裁决：直接放 `core` 处理；少一套跨语言等价维护；parity 约束需同步废止（§9） |
| D-V2 | **PRE/POST 两条 Hook 链**取代写死的业务顺序 | 用户裁决：ASR 前后可插中间件，功能可增量添加 |
| D-V3 | Rust 壳只做机械工作，不写业务规则 | 热路径仍在 Rust；业务规则单点在 Python，改一处即可 |
| D-V4 | VAD 可配置开关；默认沿用现状（整句 VAD + 静音硬门） | 用户裁决：可关闭时 PCM 直达 ASR；关闭时仍保留极轻静音硬门防幻觉（§9 确认） |
| D-V5 | 流式默认关；开启后按 200ms 切段，独立段去重注入 | 用户裁决 + G47（流式有 CER 代价）；SenseVoice 是 offline 模型，不宣称逐字流式 |
| D-V6 | 组合键/其他键 = **结束收音并提交处理**（不再是"作废"） | 已裁决（§9 C2），覆盖 G40 旧语义；`Esc` 仍取消 |
| D-V7 | 关闭 pyo3 `auto-initialize`，解释器在 `PythonEngine::init` 显式初始化，`PYTHONHOME` 单点指向安装目录 `python/` | 消除双份 `Lib/`+`DLLs/`（约 57MB，现状根目录 + `core/py/`）；**需实测**（§8 I1/I5） |
| D-V8 | 构建产物落仓库外；`tauri build` 前先杀 `xifeng.exe` | G24/G37 |

---

## 3. 模块依赖

```mermaid
flowchart LR
    subgraph Shell["apps/desktop/src-tauri（单一 Cargo 包）"]
        main["main.rs"] --> voice["voice.rs 会话编排"]
        main --> hotkey["hotkey.rs"]
        main --> cmd["commands.rs"]
        voice --> cap["capture.rs 采集/切段"]
        voice --> py["python_engine.rs"]
        voice --> inject["inject.rs"]
        voice --> ui["ui.rs"]
        voice --> metrics["metrics.rs"]
        cmd --> py
    end
    subgraph Core["runtime/xifeng"]
        pipeline["pipeline.py"] --> hooks["hooks.py<br/>PRE/POST 链"]
        hooks --> vad["vad.py"]
        hooks --> asr["asr.py"]
        hooks --> pp["postprocess.py"]
        pipeline --> config["config.py → settings.py / paths.py"]
        pipeline --> store["store.py"]
    end
    py -->|"PyO3 调用"| pipeline
    config -->|"hooks.pre_asr / hooks.post_asr 列表"| hooks
```

无 `crates/`、无 PyO3 扩展 `.pyd`；`python_engine.rs` 直接 import `xifeng.pipeline`（0.4.0 本就如此）。

---

## 4. 处理流程（用户定义的事件驱动链路）

```mermaid
flowchart TD
    A["用户按下 Ctrl（左右互斥）"] --> B["并行：mic.start 开始收音 ∥ show_overlay 弹提示"]
    B --> C["会话循环：监听 其他/组合键、Esc、松手、60s 上限"]
    C --> D{"触发其他/组合键?"}
    D -->|是| E["结束收音 → 提交处理（commit）"]
    D -->|否| F{"松手?"}
    F -->|是| E
    F -->|否| G{"VAD 开启?"}
    G -->|是| H["实时 PCM → PRE_ASR：VAD 门<br/>切出语音段 / 静音边界"]
    G -->|否| I["PCM 直达 PRE_ASR（保留静音硬门）"]
    H --> J{"流式开启?"}
    I --> J
    J -->|是| K["每 200ms 切段 → ASR（段级注入）"]
    J -->|否| L["整段缓存，等 commit"]
    K --> C
    E --> M["final flush：join feeder + 收尾音频"]
    M --> N["PRE_ASR 链：VAD/trim/padding/自定义 Hook"]
    N --> O["ASR：SenseVoice int8（独立线程）"]
    O --> P["POST_ASR 链：专业术语 → 替换 → 归一化<br/>→ postprocess（必经终 Hook）→ 空结果门"]
    P --> Q{"文本为空 / drop?"}
    Q -->|是| R["Dropped：不注入，不计失败率"]
    Q -->|否| S["焦点仍在快照窗口? → key_up(MAGIC) → SendInput"]
    S --> T["session_record → xifeng.db + 日志（只记长度/outcome）"]
    T --> U["Idle"]
    R --> U
```

**时序要点**

1. **按下即并行**：`show_overlay` 不能等 `mic.start()` 返回（G42，建流 17–24ms 热 / 450–800ms 冷）。
2. **提交触发**：其他/组合键或松手都结束收音并提交；`Esc` 仍是唯一取消（不注入、不提示音）。
3. **VAD 路径**：开启时 PCM 实时过 PRE_ASR 的 VAD 门，按语音段边界切分；关闭时直达 ASR，但保留静音硬门。首段额外留 300ms padding（G39：Silero 起音有 100–250ms 延迟）。
4. **流式路径**：每 200ms 切段送 ASR，每段独立走 POST_ASR → 注入；`final flush` 只处理未提交的尾段，按段 id 去重，避免重复上屏。
5. **ASR 后处理**：术语/替换/纠错类 Hook 在 ASR 输出文本上执行，`postprocess` 作为不可禁用的终 Hook  guaranteed 执行；空结果不注入。
6. **注入**：焦点快照在按下瞬间取；注入前再校验；换行 `VK_RETURN`；提权目标显式失败 + toast；剪贴板兜底恢复原内容。

**状态机**：`Idle → Recording → (Decoding/Processing/Injecting 逐段或整段) → Idle`，终态 `Cancelled / Dropped / Failed`；录音上限 60s，ASR 超时 5s，按住 <250ms 判误触丢弃。

---

## 5. Hook 中间件机制

### 5.1 契约

```python
# runtime/xifeng/hooks.py
class Context:
    stage: str            # "pre_asr" | "post_asr"
    pcm: np.ndarray | None   # pre_asr：i16 只读视图
    sample_rate: int
    text: str | None         # post_asr：ASR 原始文本
    meta: dict               # 段 id、语言、焦点快照、时间戳、会话 id
    drop: bool = False       # 任一 Hook 置 True → 本段 Dropped，不再后续

class Hook(Protocol):
    name: str
    def __call__(self, ctx: Context) -> Context: ...

def run_hooks(stage: str, ctx: Context) -> Context: ...
```

- `pre_asr` 链在喂送线程的 PyO3 调用中执行（PCM 域）；`post_asr` 链在 ASR 返回后执行（文本域）。
- 链顺序由 `config.json` 的 `hooks.pre_asr` / `hooks.post_asr` 列表决定；内置 Hook 用名字引用，扩展 Hook 通过白名单模块路径加载。
- 每条链执行前深拷贝 `ctx.meta`；Hook 不得写文件、联网、改全局状态；单次 Hook 耗时需登记延迟预算。

### 5.2 内置 Hook

| 阶段 | 名称 | 作用 | 可否禁用 |
|---|---|---|---|
| pre_asr | `vad_gate` | 整句/实时 VAD 门 + 首尾裁剪 + 静音硬门 + 首段 300ms padding | 可（对应 VAD 开关） |
| pre_asr | `resample` / `downmix` | 由 `capture.rs` 预处理，Python 侧仅保留只读视图 | 否（机械步骤） |
| post_asr | `terminology` | 专业术语表映射（领域词、产品名、人名） | 可 |
| post_asr | `replacement` | 词典/正则替换（口头语、同音纠错） | 可 |
| post_asr | `postprocess` | 幻觉过滤、语气词三级清理、归一化 | **否（必经终 Hook）** |
| post_asr | `empty_drop` | 清理后为空 → `drop=True` | 否 |

**"纠错"边界**：用户所述纠错限定为**确定性词典/规则替换**（术语表 + 替换表），不是模型自由改写；LLM 纠错/改写仍按 0.4.0 决定保持移除（G32：小模型自由改写会删词/大改/解释性输出）。若需重开 LLM 路径须单独评审，不塞进默认链。

### 5.3 配置示例

```json
{
  "vad_enabled": true,
  "streaming_enabled": false,
  "stream_check_ms": 200,
  "stream_min_segment_ms": 2000,
  "stream_max_segment_ms": 5000,
  "nonstream_segment_ms": 5000,
  "vad_close_ms": 128,
  "vad_merge_gap_ms": 100,
  "vad_min_speech_ms": 0,
  "gate_abs_floor": 100,
  "trim_lead_ms": 200,
  "trim_tail_ms": 300,
  "hooks": {
    "pre_asr": ["vad_gate"],
    "post_asr": ["terminology", "replacement", "postprocess", "empty_drop"]
  }
}
```

> 切段/VAD 参数只手改 `config.json`，**无界面设置**。默认值按 G47 权衡：
> 200ms 只是检查节奏，真正切段 2–5s；200ms/800ms/1s 会让 CER 翻倍（见 §13）。

Hook 列表保存时校验名称合法；会话边界生效（`vad_enabled` / `streaming_enabled` 下一段立即生效）。

---

## 6. 线程与时序

```mermaid
sequenceDiagram
    participant K as 钩子线程
    participant V as voice 编排
    participant A as 音频回调
    participant F as feeder 线程
    participant P as PythonEngine(spawn_blocking)
    participant I as 注入路径
    participant U as 浮窗

    K->>V: key down（原子状态）
    par 并行
        V->>U: show_overlay（立即）
        V->>A: mic.start()
    end
    V->>V: snapshot_focus（按下瞬间）
    loop 每 100ms
        A->>F: PCM 入 SPSC（只拷贝）
        F->>U: LEVEL_FIXED 峰值
        F->>F: 下混/重采样 + 200ms 切段
    end
    K->>V: 其他/组合键 或 松手 → commit
    V->>A: drain 120ms
    V->>F: collecting=false，join → final flush
    F->>P: ndarray 视图 → run_hooks(pre_asr) → transcribe_audio
    P-->>F: 原始文本
    F->>P: run_hooks(post_asr)
    P-->>F: 最终文本 / drop
    F->>I: 焦点校验 → key_up(MAGIC) → inject_ex
    I-->>P: session_record
    V->>U: LEVEL_FIXED=0 + hide_overlay
```

纪律：回调不持锁、不调 Python；PRE/POST Hook 与 ASR 同在 feeder / `spawn_blocking` 线程，`Python::with_gil` 持 GIL，计算期由 C 扩展释放；禁止 `allow_threads(with_gil(...))`；UI 线程不触 Python；同一时刻一个会话。

---

## 7. 规范化项目目录结构

```text
Xifeng/
├── AGENTS.md                       # 仓库唯一根级文档（硬约束/命令入口）
├── README.md / CHANGELOG.md
├── pnpm-workspace.yaml
├── package.json                    # pnpm 脚本入口（不在此加依赖）
├── rust-toolchain.toml
├── bump_version.py
│
├── apps/desktop/                   # 前端 + Tauri 壳（唯一 Cargo 包）
│   ├── package.json / vite.config.ts / index.html
│   ├── dist/                       # 前端产物（不进仓库）
│   ├── scripts/transport-check.mjs
│   ├── src/                        # React 五页 + Overlay
│   │   ├── main.tsx / App.tsx / index.css
│   │   ├── api/ pages/ components/ hooks/ lib/
│   └── src-tauri/
│       ├── Cargo.toml              # tauri + cpal + pyo3（关闭 auto-initialize）
│       ├── Cargo.lock
│       ├── build.rs / tauri.conf.json
│       ├── capabilities/ icons/
│       ├── nsis/hooks.nsh
│       └── src/
│           ├── main.rs             # setup、PythonEngine::init、命令注册
│           ├── hotkey.rs           # 状态机：按下即收音 / 其他键 commit / Esc 取消
│           ├── voice.rs            # 会话编排（不含业务规则）
│           ├── capture.rs          # cpal + SPSC + 下混/重采样/电平/200ms 切段
│           ├── python_engine.rs    # 唯一 FFI 边界
│           ├── inject.rs           # 焦点校验 + SendInput + 剪贴板兜底
│           ├── ui.rs               # 主窗 + 浮窗（?window=overlay）
│           ├── tray.rs / autostart.rs
│           ├── commands.rs         # py_call / on_utterance / get_engine_status
│           └── metrics.rs          # e2e / ms_asr / ms_post / ms_inject 打点
│
├── runtime/                        # Python 业务核（uv 项目；安装到 runtime/）
│   ├── pyproject.toml
│   ├── xifeng/
│   │   ├── pipeline.py             # 会话编排入口（9 函数；correct_text 兼容 no-op）
│   │   ├── bootstrap.py            # 【新增】PYTHONHOME + native DLL 目录 + sys.path
│   │   ├── hooks.py                # 【新增】Hook 基类 / 链 / 注册表
│   │   ├── bridge.py               # np.frombuffer 零拷贝只读视图
│   │   ├── asr.py                  # SenseVoice int8（唯一 ASR 实现）
│   │   ├── vad.py                  # 【唯一 VAD 实现】原 ime-vad 逻辑回归
│   │   ├── postprocess.py          # 【唯一文本实现】原 ime-post 逻辑回归
│   │   ├── config.py / settings.py / paths.py
│   │   └── store.py                # SQLite 历史/统计
│   ├── tests/                      # Hook 链测试 + 单实现回归测试（原 parity 测试改此）
│   ├── tools/                      # core_smoke.py / CDP 探针（build_ext.py 删除）
│   ├── packaging/                  # 组装 python/ native/ runtime/ resources/ 的构建脚本
│   ├── fixtures/
│   ├── .venv/                      # 不进仓库
│   └── legacy/                     # 【不打包】ipc.py / asr_runtime.py / correction.py
│
├── native/                         # 原生 DLL 版本清单（二进制由构建期抽取，不入库）
│   ├── versions.json               # sherpa-onnx / llama.cpp DLL 名与版本
│   └── README.md                   # 从 uv site-packages / D:\env 复制 DLL 的规则
│
├── .staging/                       # 构建暂存（不入库）：结构与安装目录一一对应
│   ├── xifeng.exe · python311.dll(硬链接)
│   ├── python/ · native/ · runtime/ · resources/ · models/
│
├── docs/                           # llms.txt + 00-process / 01-overview / 02-guides /
│                                   # 03-core-concepts / 04-reference / 05-gotchas.md
└── packages/                       # 预留共享 TS 包
│
# 【已删除】crates/（ime-post / ime-vad / ime-py）、根 Cargo.toml/Cargo.lock workspace、
#           xifeng_rs.pyd 构建链、tools/build_ext.py
```

**清理对照**

| 现状 | 规范化后 | 动作 |
|---|---|---|
| `crates/ime-post` + `xifeng/postprocess.py` 双实现 + parity | 只留 `xifeng/postprocess.py` | 删 crates，parity 测试改单实现回归（§9 确认） |
| `crates/ime-vad` + `xifeng/vad.py` | 只留 `xifeng/vad.py` | 同上 |
| `crates/ime-py` → `xifeng_rs.pyd` | — | 删扩展与 `build_ext.py` |
| `src-tauri/src/py.rs` | — | 删（旧 NDJSON 桥） |
| `core/xifeng/ipc.py` 等 | `runtime/legacy/` | 移出运行时树，不打包 |
| `core/.data/`、`models/llm/` | — | 删（数据不进安装目录；纠错已移除） |

---

## 8. 规范化安装目录结构

```text
D:\Program Files (x86)\Xifeng\          # NSIS 实际落点
├── xifeng.exe                          # 唯一进程：Tauri + 链接 python311.dll
├── python311.dll                       # 【硬链接 → python/python311.dll】仅加载期解析，单一物理文件
├── vcruntime140.dll · vcruntime140_1.dll
├── uninstall.exe · EBWebView/
├── python/                             # 嵌入 CPython；PYTHONHOME 指向此处
│   ├── python311.dll                   # 实体（根目录为硬链接，无重复字节）
│   ├── python3.dll                     # 稳定 ABI 转发（兼容保留）
│   ├── DLLs/
│   └── Lib/
│       └── site-packages/              # numpy / sherpa-onnx /（llama_cpp 仅预留）
├── native/                             # 原生 DLL：sherpa-onnx /（llama.cpp 仅预留）
├── runtime/                            # xifeng Python 代码
│   └── xifeng/
│       ├── bootstrap.py · pipeline.py · hooks.py · bridge.py
│       ├── asr.py · vad.py · postprocess.py
│       ├── config.py · settings.py · paths.py · store.py
│       └── （无 legacy/、无 asr_runtime.py、无 .pyd）
├── resources/                          # Tauri 静态资源（前端 dist）
│   └── index.html · assets/
└── models/                             # 仅离线开箱包（--with-models），默认空
    ├── asr/sensevoice-small-int8/
    └── vad/silero_vad.onnx

%LOCALAPPDATA%\Xifeng\                  # 用户数据，与安装目录分离
├── config.json                         # 设置唯一真源（原子写、坏文件备份）
├── xifeng.db · xifeng.db-wal · xifeng.db-shm
├── xifeng.log                          # 只记长度与 outcome
└── models/{asr,vad}/                   # 模型统一根；无 llm/
```

**布局约束（实现前必读）**

| # | 约束 | 做法 |
|---|---|---|
| I1 | PE 导入表在 `main()` 前解析 `python311.dll`，Windows 只搜 exe 目录/系统目录/PATH，**不会进 `python/`** | NSIS 在根目录创建指向 `python/python311.dll` 的**硬链接**（同一物理文件、零重复）；备选：安装时把 `python\` 加入 PATH、卸载时清除。二者择一，需实测 |
| I2 | `PYTHONHOME` 指向 `python/`，`sys.path` 追加 `runtime/` | `runtime/xifeng/bootstrap.py` 在 `pipeline` import 前设置；关闭 pyo3 auto-init，由 `PythonEngine::init` 显式初始化（D-V7） |
| I3 | `native/` 里的 DLL 必须先注册搜索路径 | `bootstrap.py` 在 `import sherpa_onnx` 前调用 `os.add_dll_directory(<install>/native)`，否则加载失败 |
| I4 | `llama_cpp` / `llama.cpp` DLL **当前运行时不使用**（0.4.0 纠错已移除） | 目录预留但默认不打包；如需启用按 §9 C3 另评审 |
| I5 | 单份 CPython 资源 | 根目录不再放 `Lib/`、`DLLs/`，消除约 57MB 重复。**未经 `core_smoke.py` + 安装版 `py_call bootstrap` 实测前不得宣称已完成**；失败保留双份并记坑位 |
| I6 | 模型与用户数据 | `models/` 仅离线包；`%LOCALAPPDATA%\Xifeng` 是配置/库/日志/模型的唯一真源；`core/.data/`、`llm/`、`.pyd` 不进安装 |

---

## 9. 硬约束变更（2026-12-11 用户已裁决）

> 以下为**既定决策**，不是待确认项。实施时须同步修改 `AGENTS.md` / `llms.txt` / 相关文档；
> 同步完成前，现行口径仍以 0.4.0 为准，不得声称架构已变更。

| # | 原硬约束 | 裁决结果 | 同步动作 |
|---|---|---|---|
| C1 | `xifeng/postprocess.py` 与 `crates/ime-post` 逐字节等价；`tests/test_postprocess_parity.py` 必须绿；`cargo test -p ime-post -p ime-vad` | **删除 crates 与 parity**：只留 `postprocess.py` / `vad.py` 单实现，parity 测试改为单实现回归测试 | 删 `crates/`、`xifeng_rs.pyd`、`tools/build_ext.py`；删 AGENTS.md / llms.txt / 门禁中全部 parity 条款 |
| C2 | 组合键 = 即时中断 / 作废不注入（G40、`hotkey.md`、`pipeline.md`） | **改为「结束收音并提交处理」**；`Esc` 仍是唯一取消 | 改 `hotkey.rs` / `voice.rs` / `pipeline.md` / G40 / `05-gotchas.md` / 前端文案 |
| C3 | LLM 纠错/改写已移除（G32，模型自由改写必须拒绝） | **POST_ASR 的「纠错」仅限术语表 + 确定性替换 Hook**；不放开模型自由改写；如需 LLM 另评审 | 写入 `hooks.py` 与 `configuration.md`；`model_correct` 等旧字段继续仅兼容 |
| C4 | 流程固定整句 VAD + `has_speech` 静音硬门 | **VAD 可关；关闭时仍保留极轻静音硬门**（防全静音喂 ASR 幻觉） | `vad_enabled` 只控制 VAD 门，不控制 `has_speech` 静音硬门 |
| C4（实测后恢复） | — | 曾试"编码硬切全绕过两门"，实测无延迟收益且静音段 10/10 注入幻觉，**已回退**；改为调 `gate_abs_floor` 200→100 修轻声过度裁剪 | 所有模式保留 `trim`/`has_speech`；`vad.py` `TrimConfig.abs_floor` 默认 100；见 `configuration.md` 两份实测 |
| C5 | `pyo3 auto-initialize` + 双份 Lib/DLLs（现状打包口径） | 关闭 auto-init，单份资源（**待实测**） | 失败则保留双份并记入坑位（见 §8） |

---

## 10. 采用门禁（每步贴原始输出）

| # | 门禁 | 判据 |
|---|---|---|
| G1 | `cd core && uv run pytest` | 全绿；含 **Hook 链测试**与 postprocess/vad 单实现回归测试 |
| G2 | `cd apps/desktop/src-tauri && cargo test` / `cargo check` | 全绿（不再有 `-p ime-post/-p ime-vad`） |
| G3 | `pnpm build` + `pnpm check:transport` | 前端五页构建 + 传输四用例 |
| G4 | `pnpm tauri:build` | 先杀 `xifeng.exe`；产物复制出仓库（G24/G37） |
| G5 | NSIS 静默安装 + `py_call bootstrap` | 单进程启动、真实 `config.json`、`PYTHONHOME` 指向 `python/`、`sys.path` 含 `runtime/`、`native/` 已注册、安装目录四层齐全且无 `.pyd`/无 `crates`/无双份 `Lib`/`DLLs` |
| G6 | debug 壳 `voice_test down/up` 合成键 e2e | 开麦 → 浮窗 → PRE Hook → ASR → POST Hook → 焦点校验 → 注入 → 记账 |
| G7 | Hook 链专项 | 术语/替换生效；禁用 `postprocess` 失败（必经）；`drop` 不注入；顺序可配 |
| G8 | 事件专项 | 其他/组合键提交、Esc 取消、松手提交、60s 截断、组合键不误触发、按住 <250ms 丢弃 |
| G9 | `cd core && uv run python bench.py --n 20` | 先判环境可信度；**P95 ≤ 1500ms**；不复用 582ms 旧数字 |
| G10 | 不变量抽查 | 提权显式失败 / 剪贴板兜底恢复 / 日志无全文 / 换行 `VK_RETURN` |

**每完成一个可验证闭环按 `AGENTS.md` 提交一次**（Conventional Commits，正文写「做了什么 / 怎么证明」）。

---

## 11. 未决与风险（不得写成已解决）

| 项 | 状态 |
|---|---|
| §9 C1–C5 硬约束变更 | **已裁决**（2026-12-11）；代码与文档同步尚待实施，见 §12 |
| 崩溃隔离（看门狗 / 冷路径子进程） | 未落地；`catch_unwind` 兜不住原生段错误 |
| D-V7 消除双份 `Lib/`、`DLLs/` | 待实测；失败保留双份 |
| 全链路零拷贝 | 仅视图层；`astype(np.float32)` 有一次复制，未经 profiler 证实 |
| 流式 CER 代价（G47） | 200ms 切段会损失准确率；默认关，开启需 bench + 质量复核 |
| 延迟目标口径（<500ms / ≤450ms / 硬指标 1500ms） | 以硬指标 1500ms 为准；新基线待重测 |
| 真实键盘 e2e | 本工作区 Low 完整性收不到硬件按键（G21）；须 Medium 环境验证 |
| 界面下载模型 | 开发中，安装文档不得写成已交付能力 |

---

## 12. 实施路线图（待批准后执行）

> 每完成一个阶段（可验证闭环）按 `AGENTS.md` **提交一次**，Conventional Commits，
> 正文写「做了什么 / 怎么证明」。阶段内小步可攒，阶段结束不留未提交改动。

| 阶段 | 闭环产物 | 门禁 | 提交 |
|---|---|---|---|
| **P1 文档定稿** | 本文 + `AGENTS.md` / `llms.txt` 同步 §9 裁决；`llms.txt` 索引加入本文；`01-overview/architecture.md`、`structure.md`、`03-core-concepts/*` 更新口径 | 自检：文档无残留「crates parity / 双进程 / 组合键作废 / 纠错模型自由改写」口径 | 一次 |
| **P2 runtime 单实现 + Hook** | 删 `crates/` / `xifeng_rs.pyd` / `build_ext.py`；`core/` 改名 `runtime/` 并新增 `runtime/xifeng/hooks.py`（PRE/POST 链）；`postprocess.py`、`vad.py` 为唯一实现；parity 测试改单实现回归 | G1（pytest 全绿）+ G7（Hook 链专项） | 一次 |
| **P3 Rust 壳编排改造** | 组合键改提交；事件驱动会话循环；`vad_enabled` 开关 + 静音硬门常驻；200ms 流式段 + 段去重；`metrics.rs` 打点 | G2 + G8（事件专项） | 一次 |
| **P4 打包规范化** | 安装目录改 `python/ native/ runtime/ resources/` 四层；关 pyo3 auto-init + `bootstrap.py` 设 PYTHONHOME/`add_dll_directory`；根目录 `python311.dll` 硬链接；去 `.pyd`；`models/` 只 `{asr,vad}`；删 `core/.data/` | G4 + G5 + G6（含 I1–I6 逐条验证） | 一次 |
| **P5 验收** | 合成键 e2e、延迟基准、不变量抽查 | G9（P95 ≤ 1500ms）+ G10 | 一次 |

**执行顺序约束**：P1 是后续所有代码/文档改动的口径来源；P2 未绿不得进 P3；任何阶段失败按 `single-process-migration.md` §6 的局部回退思路处理（回退到 0.4.0 提交点，不恢复观察窗）。

---

## 13. P5 验收记录（2026-12-11）

| 项 | 结果 | 证据 |
|---|---|---|
| pytest | ✅ 439 passed | `cd runtime && uv run pytest -q` |
| Rust 单测 | ✅ 19 passed | `cd apps/desktop/src-tauri && cargo test` |
| 前端传输四用例 | ✅ 全过 | `pnpm check:transport` |
| 打包 | ✅ 产出 `Xifeng_0.4.0_x64-setup.exe`（44.48 MiB，含 `correction.py`） | `PYO3_PYTHON` 指向 3.11 后 `pnpm tauri:build`；先杀旧壳、产物复制出仓库 |
| 安装布局 | ✅ 四层齐全；根目录 `python311.dll` 与 `python/python311.dll` 为同一硬链接；`runtime/xifeng/correction.py` 已在包内 | 静默装到 `%TEMP%` 后 `Get-ChildItem -Force` + `fsutil hardlink list`；最终包重装后 `py_call bootstrap` 再验一次 OK |
| 安装版启动 | ✅ 进程常驻不再秒退（首次曾因缺 `prepare_freethreaded_python()` 崩溃，已修） | 启动 installed `xifeng.exe` 后 10s 进程仍在 |
| `py_call bootstrap` via CDP | ✅ **通过** | 用 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9334` 启动安装版（不是命令行参数），`tools/ask_boot.py 9334` 返回 `OK {...}`，`configPath` 指向真实 `%LOCALAPPDATA%\Xifeng\config.json` |
| 真实键盘链路 | ✅ **通过（触发层）** | 仓库外安装版为 Medium；用 Medium 解释器 `key_diag.py` 确认完整性 0x2000 + 钩子自检 PASS；`keybd_event` 合成三组事件，日志依次出现「检测到热键按下」「会话开始」「组合键提交本段」「Esc 取消本段」，且每次都进入 `transcribe_audio`（无麦克风音频，故 out_chars=0） |
| 麦克风出字 e2e | ⚠ **未验证** | 无真实语音输入/虚拟麦，只能证明触发与编排链路，不能证明识别文本注入 |
| 延迟 P95 ≤ 1500ms | ❌ **未达标** | `bench.py --n 20`：e2e P50 1331 / P95 2405 / mean 1493ms；环境判档 **pressure**（空闲内存 1.9G），脚本自述数字不可信，须在可信环境重测 |

**构建坑（已修）**：必须设 `PYO3_PYTHON` 指向 CPython 3.11；否则 pyo3 链接系统 3.13，
安装版报 `No module named 'xifeng.pipeline'`。另外 `webgui` / `asr_runtime` 仍 import
`correction.py`，打包时不能排除该兼容模块，否则 bootstrap 同样失败。两条已写入 `AGENTS.md`
与 `docs/02-guides/packaging.md`，`build_resources.py` 已把兼容模块一起打进 `runtime/`。

### 流式无输出的根因与修复（P5 后续）

- **症状**：非流式正常，流式没有任何文字。
- **根因**：feeder 每 200ms 清空一次 `pending` 送 ASR，200ms < `vad.min_speech_ms=250`，
  `vad.segment()` 把短段整段丢弃 → `prepare_pcm` 为空 → `transcribe_audio` 返回空串。
- **修复**：
  1. `voice.rs`：200ms 只作为**检查节奏**；新增 `STREAM_MIN_SEGMENT_MS=800`，
     攒够 800ms（或到 1200ms 上限）才切段送 ASR；`final_flush` 不受限。
  2. `vad.py`：`min_speech_ms` 默认改为 **0**，短段不再丢弃，空/幻觉由 POST_ASR
     的 `postprocess` 终 Hook 判掉；`trim()` 的 `lead_ms=200`/`tail_ms=300` 仍是代码内
     默认值（可经 `TrimConfig(...)` 覆盖，尚未接入 config.json）。
  3. 流式也走 `session_record` 记账（原代码 `if !streaming_enabled` 把流式历史漏掉）。
- 门禁：`uv run pytest` 全绿（短段相关 2 个用例改为断言"保留"）；`cargo test` 19 绿。
- 尚未做：真实麦克风下的流式出字验证（环境无语音输入）。

**结论**：P1–P4 完成并提交；P5 已通过静态门禁、安装布局、CDP 管理接口与真实键盘触发层。
**性能硬指标与麦克风出字 e2e 尚未通过**，不得宣称整体验收完成。
