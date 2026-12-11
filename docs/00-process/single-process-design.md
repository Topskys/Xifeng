# 单进程 PyO3 嵌入改造 · 设计 / 规格

> **定位**：SDLC 的 spec/设计决策工件（**已采用架构**、接口契约、线程模型、验收标准、回滚路径）。
> 架构方向已采用；**Python 侧已通过 422 用例，Rust 侧正在收尾**（最终门禁由主会话给出）。
> 唯一权威状态见 `single-process-migration.md`；
> 历史进度报告见 `archive/`（不实断言标注见 `archive/AUDIT_NOTES.md`）。
>
> **更新（0.4.0）**：LLM 纠错/改写功能已移除。下文涉及纠错的行均为设计稿当时的历史描述，
> `correct_text` 现为恒等 no-op，`model_correct` 等字段仅作兼容。
>
> **v2（2026-12-11 已裁决待实施）**：本文的 `crates/` / parity / 组合键作废口径已被
> `single-process-redesign.md` §9 覆盖；删 crates，业务收敛 `runtime/xifeng/` 单实现 +
> PRE/POST Hook，其他/组合键改为提交（`Esc` 取消）。未同步前本文仍是 0.4.0 规格。
>
> **来源**：`archive/Xifeng_单进程架构设计文档.docx`（两份SHA256 完全相同，重复件已删）、
> `archive/Xifeng_单进程重构代码.docx`、`archive/Xifeng_优化重构代码.docx`。
> 后两份是**代码清单**，本文只提炼接口契约、关键算法/不变量与 O1–O12 优化项；
> **完整代码见归档 docx**，不复制代码墙进 Markdown。
> 设计稿中的延迟数字（P95 < 500ms / ≤450ms / 「再降 20–40ms」）均为**目标或预期，非实测**。

---

## 1. 改造概述

已把 Python 解释器直接嵌入 Rust 主进程，用 PyO3 同进程 FFI 取代 stdin/stdout NDJSON 管道
与 base64 音频往返，目标是压缩端到端延迟、简化部署与生命周期管理。

| 维度 | 双进程（历史 D14/D16） | 单进程（已采用） |
|---|---|---|
| 进程模型 | Tauri 主进程 + PyInstaller `Xifeng-Core.exe` | 单一原生进程（Rust 宿主内嵌 CPython 3.11） |
| 通信 | stdio NDJSON + base64 音频 | PyO3 同进程 FFI 调 `xifeng.pipeline`；i16 bytes 经 `np.frombuffer` 只读视图直传 |
| 崩溃隔离 | sidecar 崩溃不影响界面 | 共享地址空间，原生段错误仍会带崩主进程；`catch_unwind`/看门狗属**后续优化，未实现** |
| 部署 | 安装包 + 外部 Core.exe | 0.4.0 安装包已在本机构建并静默重装验收：安装目录只有 `xifeng.exe` + Python 运行时资源，无外部 Core.exe |
| 启动 | spawn 子进程 + 管道握手 + 模型加载 | Tauri `setup` 阶段 `PythonEngine::init`，加载模型 + warmup 一次 |
| 热键 | 150ms 观察窗（历史口径） | 实时状态机——**用户主动删除观察窗**，见 §5.1 |

**非目标 / 范围说明**：D14/D16 双进程为历史架构，不再是现行口径。是否对冷路径
保留子进程混合形态属**未落地**的优化方向；运行时已无 sidecar（原冷路径之一是 LLM 纠错，已于 0.4.0 移除）。
`ipc.py` / `asr_runtime.py` / CLI `--ipc` 仅为测试/CLI 兼容路径。

## 2. 已采用架构

```mermaid
flowchart TB
    subgraph X["xifeng.exe（单一进程）"]
      A["Rust 宿主层<br/>WH_KEYBOARD_LL 热键 · cpal 采集 · SPSC 环形缓冲<br/>ime-post 后处理 · SendInput 注入 · 浮窗/托盘"]
      B["边界管理层（PyO3）<br/>PythonEngine · with_gil 调度<br/>catch_unwind/看门狗：后续优化，未实现"]
      C["嵌入式 Python 层<br/>VAD · SenseVoice ASR · SQLite · 配置"]
    end
    D["外部资源层<br/>模型（统一根 %LOCALAPPDATA%\\Xifeng\\models）"]
    A --> B --> C
    C --> D
    A -.->|"最终文本"| E["目标应用光标"]
```

### 2.1 分层职责

| 层 | 归属 | 关键组件 | 职责 |
|---|---|---|---|
| Rust 宿主层 | 编译进主二进制 | 热键 / cpal / 喂送线程 / `ime-post` / SendInput | 热路径全在此，不经 Python |
| 边界管理层 | Rust + PyO3 | `PythonEngine` | GIL 调度、生命周期；崩溃兜底属后续优化，未实现 |
| 嵌入式 Python 层 | 同进程 CPython 模块 | VAD / ASR / SQLite / 配置 | 只承担推理与状态 |
| 外部资源层 | 进程外文件 | 模型权重 | 统一根定位后注入路径 |

**设计纪律**：热路径下沉 Rust，Python 只做推理；删除运行时 IPC 层后由 Rust 直接 import
`xifeng.pipeline` 调函数；音频经 `np.frombuffer` 只读视图零拷贝传参；Python 侧用 `try/except`。
`catch_unwind` 只能兜 Rust panic，兜不住原生段错误，**不是已实现的兜底**。

### 2.2 端到端流程（设计稿 13 步）

| 步 | 层 | 动作 |
|---|---|---|
| ① | Rust | `WH_KEYBOARD_LL` 回调触发 |
| ② | Rust | 原设计含「观察窗 150ms」——**已由用户删除**（§5.1），改为实时状态机 |
| ③ | Rust | 浮窗与开麦并行，不串行等建流 |
| ④ | Rust | cpal 采集写入 SPSC 环形缓冲 |
| ⑤ | 边界 | PyO3 零拷贝送入 Python 推理线程 |
| ⑥ | Python | Silero / 能量法按句切分 |
| ⑦ | Python | SenseVoice int8 推理；PyO3 调用持 GIL，计算期由 C 扩展自己释放（禁止 `allow_threads(with_gil(...))`） |
| ⑨ | Python | 编辑距离/长度比/ASCII token 校验，不过退原文 |
| ⑩ | Rust | `ime-post` 后处理，与 Python 基准逐字节等价 |
| ⑪ | Rust | SendInput(UNICODE) / 剪贴板兜底 |
| ⑫ | 系统 | 字符落在当前光标处 |
| ⑬ | Python | 历史入库（同进程 SQLite） |

**流式分段**（设计稿 v0.3.0+）：⑥ 之后按停顿切段，每段单独走 ⑦→⑨→⑩→⑪ 立即上屏；
关闭时整段一次性处理。SenseVoice 当前是 offline recognizer，**不能宣称逐字流式**。

## 3. 线程模型与 GIL

| 线程 | 职责 | GIL 处理 |
|---|---|---|
| 主线程（Tauri UI） | 渲染 / 事件循环 | 不持有、不触碰 Python |
| 热键 / 音频回调 | 只做原子状态 + 拷贝 PCM 入环形缓冲 | 不进入 Python；禁止 IO/日志/推理/加锁 |
| spawn_blocking / 喂送线程 | ASR / VAD 推理 | `Python::with_gil` 持锁；计算期由 numpy / sherpa-onnx 的 C 扩展释放 |
| ONNX 内核 | 纯 C++ 计算 | C 扩展内部释放 GIL |

核心纪律：耗时推理必须离开 UI 线程，经 `PythonEngine` 串行化 GIL 访问，底层计算期释放 GIL。
设计稿中 `allow_threads` 内又重取 GIL 的写法自相矛盾，**不可照抄**；
现行 `python_engine.rs` 明确不再嵌套该写法。

## 4. 接口契约（Rust → Python）

现行契约为 PyO3 直接 import 的顶层函数（`core/xifeng/pipeline.py`），共 9 个主函数；
异常以 Python 异常抛出，由 Rust `map_err` 转字符串返回前端。完整签名与返回类型见
`03-core-concepts/ipc-contract.md`，此处只列要点。

| 接口 | 入参 | 返回 | 说明 |
|---|---|---|---|
| `initialize(model_dir)` | `str` | `None` | 加载 ASR / VAD，warmup 一次；模型常驻 |
| `transcribe_audio(pcm, sr)` | `np.ndarray`, `int` | `str` | VAD + ASR；i16 LE bytes → `np.frombuffer` 只读视图；ndarray 直传、**无 `.tobytes()`**；返回**原始文本**（后处理在 Rust） |
| `correct_text(raw)` | `str` | `str` | 已移除纠错（0.4.0）：恒等 no-op，仅兼容旧调用方 |
| `get_engine_status()` | — | `json str` | `status_json` 别名；模型加载状态 / 设置 |
| `update_config(json)` | `str \| dict` | `json str` | 写 `config.json`（唯一真源）+ 热更构造参数 |
| `status_json()` | — | `json str` | 兼容别名，被 `get_engine_status` 复用 |
| `get_settings_json()` | — | `json str` | 从 config.json 读设置并报告实际生效值 |
| `session_record(record)` | `dict` | **`dict`** | 记账，返回 `{"id": ...}`；**不是 JSON 字符串** |
| `shutdown()` | — | `None` | 关闭 ASR/VAD/历史库 |

另有 `set_language(language)`（G22 显式校验 + 重建 recognizer）与管理接口
（`bootstrap`/`stats`/`settings_save`/…），经 Tauri `py_call` 同进程派发，不是 stdio NDJSON。

**跨语言不变量**（来自归档 docx 的算法/约束，非实测结果）：

1. **零拷贝语义**：Rust `Vec<i16>`/`Vec<f32>` → numpy 只读视图；`bridge.py` 用
   `np.frombuffer` 复用底层内存。注意 `astype(np.float32)` 会产生一次复制，
   「全链路零拷贝」未经 profiler 证实。
2. **崩溃兜底**：Rust `catch_unwind` + Python `try/except`；原生段错误兜不住，
   需超时看门狗；冷路径子进程混合形态属未落地方向（原冷路径之一 LLM 纠错已移除）。
3. **无纠错路径**：LLM 纠错/改写已于 0.4.0 移除，句级识别直接经 `ime-post` 后处理注入。
4. **后处理 parity**：`crates/ime-post` 与 `xifeng/postprocess.py` 必须逐字节等价，
   parity 测试锁死；空结果不注入，换行用 `VK_RETURN`。
5. **注入纪律**：注入前校验焦点仍在快照窗口；提权目标显式失败；剪贴板兜底须恢复原内容；
   日志只记长度与 outcome，禁止记录识别文本全文。
6. **配置单一来源**：`%LOCALAPPDATA%\Xifeng\config.json`（原子写、坏文件备份）；
   `update_config` / `get_settings_json` 必须转发到它，**不得写回 SQLite `settings` 表**。
7. **模型统一根**：`%LOCALAPPDATA%\Xifeng\models\{asr,vad,llm}`（D15）；
   `resource_dir/models` 仅作为离线开箱包（`build_core.py --with-models`）的落点。
8. **推理独立线程**：音频回调绝不调用 ASR；设置热更分「构造参数立即重建」与
   「其余项下个会话边界生效」两类（D24/D25）。

## 5. 风险与用户决策

### 5.1 150ms 组合键观察窗（用户决策，非违规）

**用户本人主动删除了 150ms 观察窗**，改为「按下即开麦 + 组合键即时中断」的实时状态机，属设计变更。
`docs/llms.txt` / `docs/05-gotchas.md` G40 / `README.md` 的旧文本已标注「历史文本已过时/待同步」；
`AGENTS.md` 由主会话自行处理。**不要把「恢复观察窗」列为待办或回退修复项**。
状态机实现仍需保证组合键判定采纳回传（`drain_presses` 是取走语义，不回传会让防线静默失效），并保留左右互斥。

### 5.2 其他风险与对策

| 风险 | 对策 | 状态 |
|---|---|---|
| 崩溃传染（ONNX 段错误带崩 UI） | `catch_unwind` 只兜 Rust panic；看门狗 + 冷路径子进程混合 | **未落地（后续优化）**，不要写成已实现 |
| GIL 阻塞 UI | `spawn_blocking`/喂送线程 + C 扩展计算期释放；UI 线程不触 Python；禁止 `allow_threads(with_gil(...))` | 设计纪律已落实到 `python_engine.rs` |
| Windows libpython 依赖链 / 打包 | 构建时 `PYO3_PYTHON` 绑定 3.11（不用 abi3）；产物落仓库外、构建前杀旧壳 | ✅ 0.4.0 已验收：NSIS 钩子复制 DLL 到 exe 同级、`Lib/`/`DLLs/` 到安装根目录 |
| Rust/Python 混合栈调试难 | `pyo3` full 特性 + `RUST_BACKTRACE` + `faulthandler` | 待验证 |
| 模型资源定位 | 统一根优先（D15），安装器默认不带模型；`resolve_model_dir` 与统一根一致 | ✅ 安装版日志确认 `backend=sherpa language=zh`，模型从统一根加载 |
| 零收益风险 | 延迟目标口径不一致（<500ms vs ≤450ms），需先裁决再用 `bench.py` 判环境可信度；硬指标仍是 P95 ≤1500ms | 待裁决 |

## 6. O1–O12 优化项清单（提炼自《优化重构代码.docx》）

> 编号 / 收益 / 优先级 / 涉及文件均为**设计稿当时写法**；收益数字是预期，无实测支撑。
> **落地状态**是本轮按现行代码/文档核对的口径，只标事实，不把预期当实测。

| 编号 | 优化项 | 类别 | 核心收益（预期） | 优先级 | 主要涉及文件 | 落地状态 |
|---|---|---|---|---|---|---|
| O1 | 音频零拷贝全链路 | 延迟 | 省 base64 编解码，P95 再降 20–40ms | P1 | `voice.rs` / `pipeline.py` / `bridge.py` | **已落地（视图层）**：`wrap_pcm_i16` + `transcribe_audio(ndarray)`；「全链路零拷贝」未经 profiler 证实 |
| O2 | 推理崩溃隔离 | 稳定性 | ONNX 段错误不再带崩整 App | P0 | `python_engine.rs` | **未落地（后续优化）**：单进程共享地址空间 |
| O3 | 异步投机纠错（历史） | 延迟 | 原设想：ASR 原文先上屏、纠错原地替换 | P0 | `commands.rs` / `inject.rs` | **已取消**：LLM 纠错于 0.4.0 移除 |
| O4 | 注入焦点校验 + UIPI 降级 | 健壮性 | 前台失焦/提权窗口不再静默丢字 | P0 | `inject.rs` | **部分落地**：`snapshot_focus()` + 提权**显式失败**（非降级，符合硬约束） |
| O5 | 修饰键状态校正 | 健壮性 | 消除丢 keyup 导致的系统卡键 | P0 | `hotkey.rs` | **部分落地**：注入前抬触发键（G46）；丢 keyup 自愈待验证 |
| O6 | VAD 提前分段 + ASR 预热 | 延迟 | 首段更早吐字，消除首包抖动 | P1 | `vad` / `asr` / `voice.rs` | **部分落地**：启动 warmup 一次；流式分段参数保持 100ms/200ms（G47） |
| O7 | 热词 biasing | 准确率 | 人名/术语召回显著提升 | P2 | `asr.py` / `store` | **未落地（后续优化）** |
| O8 | 推理后端自适应 | 性能 | 有 GPU/NPU 自动切 EP，CPU 走 OpenVINO | P1 | `asr.py` | **未落地（后续优化）** |
| O9 | 延迟埋点看板 | 可观测 | 各阶段 P50/P95 运行时可视 | P1 | `trace.rs` / `stats` | **未落地（后续优化）**：`trace`/`bench.py` 是离线口径 |
| O10 | 历史库加密 / 无痕 | 隐私 | 本地口令加密或一键不写库 | P2 | `store.py` / `crypto` | **部分落地**：`store_text=false` 不写文本；加密未做 |
| O11 | 模型下载 SHA256 | 安全 | 防篡改，支持离线导入 | P1 | `downloader` / `model_dl.py` | **部分落地**：下载含校验（见 configuration.md）；SHA256 与离线导入待验证 |
| O12 | 组合键中断白名单 | 体验 | 游戏/IDE/远程桌面不误触发 | P2 | `hotkey.rs` / `config` | **未落地（后续优化）** |

**四阶段实施顺序（设计稿）**：① P0 稳定性 O2+O5+O4 → ② P0/P1 延迟 O1+O3 →
③ P1 性能/可观测 O6+O8+O9+O11 → ④ P2 增强 O7+O10+O12；O3 已随纠错移除而取消。
注意 O4 的「提权窗口一律剪贴板降级」与本仓库硬约束「提权目标 MUST 显式失败」冲突，
落地时须改为显式失败 + toast（见 §4 不变量 5）。

## 7. 验收标准

**分阶段（设计稿 Phase 1–4）**

| 阶段 | 任务 | 验收标准 | 当前状态 |
|---|---|---|---|
| Phase 1 | PyO3 跑通 `import xifeng` 并调 `pipeline` 函数 | 同进程调用返回，无 sidecar | **已落地**：`PythonEngine::init` 直接 import `xifeng.pipeline` |
| Phase 2 | ASR 改 PyO3 直调 | 识别延迟不劣于原值 | **已落地（代码层）**；延迟新基线待重测 |
| Phase 3 | VAD / SQLite 全走同进程，删除运行时 PythonBridge（原设计还含纠错，已移除） | 全链路单进程，无管道 | **已落地（代码层）**：Python 侧 422 用例通过；Rust 侧收尾中 |
| Phase 4 | 单一可执行文件替代 PyInstaller + 外部 Core.exe | 干净机器可安装即用 | ✅ 本机已构建 0.4.0 NSIS 安装包并静默重装；干净机器未验证 |

**量化与故障演练**

- 延迟：P95 582ms → < 500ms（优化稿另写 ≤450ms，口径不一致）；**必须先判环境可信度**
  再跑 `bench.py --n 20` 出 P50/P95。仓库硬指标仍是 **P95 ≤ 1500ms**。
- 三类故障演练：让推理 panic（看门狗 + 降级）、切到管理员窗口注入（显式失败 + toast）、
  远程桌面按热键（白名单不误触发）。
- 门禁：`cargo check -p xifeng` / `cargo build --release`、`cargo test --bin xifeng`、
  `cd core && uv run pytest`、`cargo test -p ime-post -p ime-vad`（parity）、
  `pnpm build` / `tauri:build`（仓库外产物）。

> 当前状态：**Python 侧已通过 422 用例；Rust 侧正在收尾**（最终门禁结果由主会话给出）。
> 延迟基准环境判档 pressure、故障演练未做，均不宣称通过；打包与安装已在本机验收。
> 历史审计证据见 `single-process-migration.md` §3。

## 8. 回滚路径（设计约束）

设计保留退回 D14/D16 双进程架构的能力；**具体步骤以 `single-process-migration.md` §6 为准**。
要点：局部回退热键 → 引擎层恢复 `py.rs` sidecar 生命周期与 NDJSON IPC → Python 侧恢复
`ipc.py` 事件循环 → 整体 `git stash -u` 回到 D14/D16 提交点；归档报告不是代码快照，不能当回滚依据。
整体回退到旧版时热键自然回到含 150ms 观察窗的实现，这属于**回到旧版本**，不是「在新设计里恢复观察窗」。
兼容文件 `ipc.py` / `asr_runtime.py` / `--ipc` 仍在，使回退路径不需从零恢复。
