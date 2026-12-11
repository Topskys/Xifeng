# 单进程 PyO3 嵌入迁移 · 权威状态（0.4.0，已安装验收）

> **v2（2026-12-11 已裁决待实施）**：本文仍是 0.4.0 权威状态；v2 的 crates/parity 废止、
> 组合键提交语义、目录四层见 `single-process-redesign.md`。代码/文档同步完成前不得声称 v2 已落地。
>
> **状态快照：2026-12-10。本文是该主题的唯一权威状态文档。**
> **最终验收**：0.4.0 已构建、复制出仓库、卸载旧版并静默重装到 `D:\Program Files (x86)\Xifeng`。
> 门禁实测：`pytest 422 passed`；`cargo check -p xifeng` 通过；`cargo test -p xifeng` 20 passed；
> `cargo test -p ime-post -p ime-vad` 21 + 17 passed；`pnpm build` 通过、`pnpm lint` 仅 warning；
> `pnpm tauri:build` 产出 `Xifeng_0.4.0_x64-setup.exe`（47.62 MiB）。
> 安装版实测：单一 `xifeng.exe`（无 `Xifeng-Core.exe` / `python.exe` 子进程）、
> 内嵌解释器 3.11.15、VAD/Sherpa 就绪、设置经 `py_call bootstrap` 返回真实 `config.json`。
> 合成键 e2e（debug 壳 `voice_test down/up`）实测完整链路：会话开始 → `transcribe_audio` →
> 后处理 → 焦点快照校验（`snap_hwnd == now_hwnd`）→ `inject outcome=Injected`。
> 前端 `pnpm check:transport` 四用例全过（HTTP/Tauri/错误信封/`__TAURI_INTERNALS__`）。
> 该 e2e 暴露并修复了一个真 bug：删掉 150ms 观察窗后，`wait_for_press` 仍把正常松手
> 当作废条件，导致会话根本到不了 `run()`；见 `4ca392f`。
> 界面与识别修复（2026-12-10 晚）：`py_call` 把 Python 管理端点的 JSON 字符串再
> 编码了一次，前端 `b.settings.theme` 抛错→永久卡"正在连接本地服务"（`a18ae3e`）；
> 浮窗延后创建导致按住期间 show 失败、松手才动，`show_overlay` 已加等待重试（`fb5fd50`）；
> `trim()` 全静音时原样返回使静音被送进 ASR 产生幻觉文字，新增 `vad.has_speech`
> 能量硬门（`53c9004`）。流式已按用户要求关回默认 `streaming_enabled=0`。
> 下文的 `❌ 未编译` 等是 2026-12-09 留档的历史审计事实，**不代表当前代码状态**。
> 历史进度报告已归档到 `00-process/archive/`（8 份原文，原样保留，不作事实依据；
> 逐条「已核实不实」标注见 `archive/AUDIT_NOTES.md`）。
> 设计草案来自 `docs/Xifeng_单进程架构设计文档*.docx`、`docs/Xifeng_单进程重构代码.docx`、
> `docs/Xifeng_优化重构代码.docx`（抽取文本临时件：
> `C:\Users\Topskys\AppData\Local\Temp\opencode\design_docs.txt`，DOC1–DOC4）。
>
> **阅读规则**：本文只把「有命令/产物/日期支撑」的结果写成事实；凡本报告声称但无原始输出、
> 或本轮未复核的，一律写「未验证」。任何「已完成 / 90% 完成」的说法都不构成验收证据。
> 当前工作区仍有并行代码改动（另两名 agent 在修 Rust / Python 代码），所有结论以重新跑门禁为准。

## 0. 一句话结论

**架构已重构为单进程 PyO3 嵌入（0.4.0），不再是「双进程 sidecar / stdio NDJSON」的现行架构。**
Python 侧 `pipeline.py` / `bridge.py` 通过 **422** 用例（含 PyO3 契约测试）；Rust 侧
`python_engine.rs` / `commands.rs` / `main.rs` / `hotkey.rs` 全部编译通过并通过 **20 + 21 + 17**
个单测；前端 `pnpm build` 通过。0.4.0 安装包已构建并在本机静默重装验收通过（详见文首）。
2026-12-09 留档的构建失败（`numpy` feature 解析冲突、`libsqlite3-sys` MSVC `cl D8050`）是
**历史审计事实**，见 §3；不要再把它们写成当前状态。版本统一为 **0.4.0**。
另需澄清：**150ms 组合键观察窗是用户本人主动删除的设计变更，不是违规**，已从冲突清单移除
（见 §4）；`docs/llms.txt` / `05-gotchas.md` G40 / `README.md` 的旧文本已标注「历史文本已过时/待同步」，
`AGENTS.md` 由主会话自行处理。这些改动均未提交。

---

## 1. 决策背景与目标

### 1.1 历史架构（D14/D16，已被 0.4.0 单进程取代）

D14（2026-11-09）/ D16（2026-11-13）曾定稿**双进程**形态，**现为历史口径**：

```
xifeng.exe（Tauri 壳，Rust）  ──stdio NDJSON──>  Xifeng-Core.exe（Python 3.11 sidecar）
  热键 / 采集 / VAD 裁剪 / 后处理 / 注入 / 托盘 / 浮窗        SenseVoice ASR / SQLite
```

现行架构（见 `01-overview/architecture.md`）：

```
xifeng.exe（唯一进程）
  Rust 宿主 + PyO3 内嵌 CPython 3.11 → xifeng.pipeline（直接函数调用）
  热键状态机 / cpal + SPSC / ime-post / SendInput / 托盘 / 浮窗
```

- 运行时**无** stdio NDJSON、**无** sidecar；`py.rs` 未接入 `main.rs`。
  `ipc.py` / `asr_runtime.py` / CLI `--ipc` / pytest 保留为**兼容路径**（Python 侧 422 用例通过）。
- 硬指标：端到端 **P95 ≤ 1500ms**；历史实测 **582ms**（2026-10-29，真人 4.61s 音频）；
  **单进程形态的 P95 待重测**，不复用旧数字。
- 进程内 PyO3 扩展 `xifeng_rs`（`ime-post` / `ime-vad`）仍在，Python 保留等价基准，
  parity 测试锁死逐字节等价。

### 1.2 设计文档提出的目标形态

将 CPython 直接嵌入 Rust 主进程，通过 PyO3 同进程 FFI 取代 stdin/stdout NDJSON：

| 维度 | 双进程（历史） | 单进程（已采用） |
|---|---|---|
| 通信 | NDJSON + base64 音频 | PyO3 同进程 FFI；i16 bytes → `np.frombuffer` 只读视图直传，无管道 |
| 进程 | 主进程 + sidecar | 单一原生进程（含 libpython） |
| 崩溃 | sidecar 崩溃不影响界面 | 共享地址空间，原生段错误仍带崩主进程；`catch_unwind`/看门狗属**后续优化，未实现** |
| 交付 | 安装包 + 外部 `Xifeng-Core.exe` | 目标单一可执行文件；打包与安装验收**待验证** |
| 热键 | 150ms 观察窗（历史文本） | **用户主动删除观察窗**，按下即开麦 + 组合键即时中断（设计变更，已从冲突清单移除） |
| 延迟 | P95 582ms（历史实测） | 设计稿写 **< 500ms**（优化稿另写 ≤450ms，口径不一致）；现行硬指标仍是 ≤1500ms，新基线待重测 |

**状态**：单进程已采用，版本 **0.4.0**。冷路径子进程混合形态属**未落地**方向，
不是现行架构；兼容文件保留使回退不需从零恢复。LLM 纠错已于 0.4.0 移除，
不再是冷路径候选，旧字段仅作兼容。

---

## 2. 设计文档中的验收项清单

| # | 来源 | 验收项 | 判据 / 证明方式 | 当前状态 |
|---|---|---|---|---|
| A1 | DOC2/DOC3 §6.3 Phase 1、DOC4 §10.3 | Rust 进程内 `import xifeng` 并调 `pipeline` 函数 | 同进程调用返回，无 sidecar 参与 | **已落地**：`PythonEngine::init` 直接 import `xifeng.pipeline` |
| A2 | DOC2/DOC3 Phase 2、DOC4 §10.3 | ASR 改为 PyO3 直调 | 识别延迟不劣于原值（需 bench 数字） | **代码层已落地**；延迟新基线**待重测** |
| A3 | DOC2/DOC3 Phase 3、DOC4 §10.3 | 迁移 VAD / SQLite（原设计还含纠错，已移除），消除运行时管道 | 全链路单进程，无管道；`uv run pytest` + parity 全绿 | **Python 侧已通过 422 用例**；Rust 侧收尾中，最终门禁待主会话 |
| A4 | DOC2/DOC3 Phase 4、DOC4 §10.3 | 单一可执行文件，干净机器安装即用 | 安装包 + 冷启动实测 | **待验证**（打包/安装验收由主会话执行） |
| A5 | DOC2/DOC3 §6.1、DOC4 §10.1 | 延迟 P95 582ms → < 500ms（优化稿 O1 写 ≤450ms） | `bench.py --n 20` 各阶段 P50/P95，且先判环境可信度 | **待重测**（设计稿目标口径本身不一致；硬指标仍是 ≤1500ms） |
| A6 | DOC1 §十三 | 四类故障演练：推理 panic、提权窗口注入、远程桌面按热键、组合键即时中断 | 降级不闪退 + 显式失败 | **待验证**（`catch_unwind`/看门狗未实现，不宣称通过） |
| A7 | DOC1 O1–O12 | 12 项优化 | 每项单独 PR + 门禁 | **部分落地**，逐项状态见 `single-process-design.md` §6 |
| A8 | 进度报告自列（**非设计原文**） | cargo check、pipeline/bridge import、热键即时响应、组合键中断、ASR、注入共 7 项 | 见 `archive/` 各报告 | 历史报告与留档日志**曾矛盾**，见 §3；以新门禁为准 |

> 注意：A7 的设计稿自称「可直接合入」「P95 再降 20–40ms」等数字均为**预期**，不是实测；
> 且 `bridge.py` 的 `astype(np.float32)` 会产生一次复制，「全链路零拷贝」未经 profiler 证实。

---

## 3. 实测状态表

> **本轮（2026-12-10）状态优先于下表历史记录**：
>
> | 项 | 当前口径 |
> |---|---|
> | Python 侧（`pipeline.py` / `bridge.py` / 契约） | ✅ **422 用例通过**（含 `test_pyo3_contract.py`） |
> | Rust 侧（`python_engine.rs` / `commands.rs` / `main.rs` / `hotkey.rs`） | ✅ `cargo check` + `cargo test -p xifeng` 20 passed + `cargo test -p ime-post -p ime-vad` 21/17 passed |
> | 前端 | ✅ `pnpm build` 通过；`pnpm lint` 仅 warning（fast-refresh 等，非错误） |
> | 版本 | ✅ **0.4.0**，6 处版本文件一致 |
> | 打包 / 安装 | ✅ `pnpm tauri:build` 产出 `Xifeng_0.4.0_x64-setup.exe`；复制出仓库后静默重装到 `D:\Program Files (x86)\Xifeng`，卸载项显示 0.4.0；安装版单进程启动、`py_call bootstrap` 返回真实设置 |
> | P95 | ⚠ `bench.py --n 20`：e2e P95 620ms、mean 560ms，**环境判档 pressure（空闲内存 2.0G），数字不可信**；不宣称性能提升，不复用 582ms 旧数字 |
>
> 下表 ❌ 的记录是 **2026-12-09 当时日志的事实**，不代表当前代码仍然失败；
> 也不要据下表写「未编译」——那不是现状。

**证据等级**：✅ 有命令 + 产物 + 日期；⚠ 报告声称但无原始输出；❌ 与留档产物矛盾；⬜ 未验证。

| 项 | 状态 | 命令 / 产物 / 日期 | 说明 |
|---|---|---|---|
| `cargo metadata` 解析依赖 | ❌ **失败**（当时） | 2026-12-09 21:39 `metadata.json`（未跟踪产物）：`ime-py` 依赖 `numpy ^0.30` 并声明 `feature = "pyo3"`，而该版本 numpy 无此 feature，解析失败 | 不是「警告」，是 hard error；代码随后被其他 agent 改动，需重跑 |
| `cargo check -p xifeng` | ❌ **失败**（当时） | 2026-12-09 22:02 `xifeng_check.txt`（未跟踪产物）：同上 numpy feature 冲突 | 与报告中「cargo check 通过 3 个 package / 1 个 package」直接矛盾；两说法彼此也不一致 |
| `cargo check` / `cargo build`（MSVC） | ❌ **失败**（当时，已核实） | 2026-12-09 22:15 `check_output.txt`、22:21 `build_output.txt`、22:30 `check_err.txt`（均在 `apps/desktop/src-tauri/`）：三份日志均为 `error: failed to run custom build command for libsqlite3-sys v0.28.0`，build-script `exit code: 1`；底层 `cl: error D8050: 无法执行 ...\c1.dll` / `cc-rs ... command did not execute successfully`；`target/debug/build/libsqlite3-sys-*/` 两个目录均**无 `output` 文件** | 报告称「cargo check 通过、仅 MSVC 警告、非核心功能可运行」**已核实不实**（`SESSION_NOTES.md:39-41`、`FINAL_REPORT.md:113-118`、`STATUS_CHECKLIST.md:22-25`）；`STATUS_SUMMARY.md` 自己承认 `pnpm tauri:dev` 失败，自相矛盾 |
| Rust 代码可编译（调用符号是否齐全） | ❌ **未编译通过**（已核实，与报告矛盾） | 2026-12-09 审计：`commands.rs` 第 4 行 `use ime_post::postprocess;`——`crates/ime-post` 实际只导出 `process`/`filter_hallucination`/… 无 `postprocess`；第 25 行 `inject::send_text(...)`——`inject.rs` 实际 API 是 `inject_ex(...)`；`main.rs` 第 27/28/48 行用 `State<'_, ...>` 但文件内无 `use tauri::State` | 报告「核心模块已实现并通过基本验证 / 90% 完成」**已核实不实**；正确口径是**未编译、主链路未接通**。代码正被并行 agent 修改，需重新 `cargo check -p xifeng` 确认 |
| 接口「字节级等价 / 向后兼容」 | ❌ **已核实不实**（审计时） | 审计当时 `core/xifeng/pipeline.py` 由 476 行删到 133 行，`core/xifeng/ipc.py` 仍在（未删除）；新接口 `transcribe_audio`/`correct_text`（后者已为兼容 no-op，纠错于 0.4.0 移除）/`status_json` 无 parity 或等价测试输出。本轮复核：工作区 `pipeline.py` 已被并行 agent 改为 355 行、`ipc.py` 350 行，仍在变动 | 「所有接口保持字节级等价」没有证据；行数剧变 + IPC 仍在本身就否定「已等价」；必须重跑 `tests/test_postprocess_parity.py` 与 VAD parity 才能重判 |
| Python 模块可导入（历史清单含已移除的 correction；vad/asr/bridge/postprocess + pipeline 7 函数） | ⚠ **报告声称，本轮未复核** | `FINAL_STATUS.md` §1 贴出成功输出；脚本 `verify_modules.py`（22:14）/`test_imports.py`（22:11）存在，但工作区无原始 stdout 存档；脚本用 `sys.path.insert` + 系统 Python，不是 `uv run` | 报告数字互相打架（「5 大模块 17 函数」vs「7 个函数」）；代码仍在改动，状态记 **未验证** |
| 热键按下即开麦 / 组合键即时中断 | ⬜ **未验证** | 无 Tauri e2e、无 `cargo test` 输出留档 | 报告里有的打 `[x]`、有的打 `⏳`；移除 150ms 观察窗是用户主动设计变更（不是违规），但新状态机同样没有运行时证据 |
| ASR 通过 PyO3 直调出字 | ⬜ **未验证** | 无模型加载日志、无 `asr_end` 结果 | 报告中也标为待办 |
| 文本注入（焦点校验 + SendInput / 剪贴板兜底） | ⬜ **未验证** | 无 e2e 注入记录（outcome / 焦点快照） | 必须复用现有 `inject.rs`，不得绕过焦点校验（§4） |
| 模型资源定位（`resource_dir/models`） | ⬜ **未验证** | 无打包产物 | 且与 D15 统一根 `%LOCALAPPDATA%\Xifeng\models` 冲突（§4） |
| Windows 安装包 / 清洁机器可用 / 自启迁移 | ⬜ **未验证** | 无 NSIS 产物、无迁移实测 | 设计稿的 PyOxidizer 方案未落地 |
| 端到端 P95 < 500ms | ⬜ **未验证** | 无 `bench.py` 输出；无「环境可信度」判定记录 | 唯一仍有效的实测基线是 **582ms**（2026-10-29，`plan.md` §0.21），硬指标是 **≤1500ms**；「预计提升 15–20%」不是测量值 |
| 崩溃隔离（catch_unwind / 看门狗）、GIL 不卡 UI | ⬜ **未验证** | 无故障演练记录 | `catch_unwind` 兜不住原生段错误，设计稿自己也承认 |
| `postprocess` / `vad` Rust↔Python parity | ⬜ **改造后未验证** | 历史基线：`cargo test -p ime-post` 21 绿、`-p ime-vad` 17 绿（plan.md D27）；改造后未重跑 | AGENTS.md 要求两边逐字节等价，必须重跑 `tests/test_postprocess_parity.py` |
| 仓库整体提交状态 | ✅ **未提交** | 2026-12-09 `git status`：8 份报告为 `??`，`python_engine.rs`/`commands.rs`/`ui.rs`/`bridge.py` 为 `??`，多份 Rust/Python 文件为 ` M` | 并行 agent 仍在改动；本文件不做 git add/commit |

> 上表中 ❌ 的记录是**当时日志的事实**，不代表当前代码仍然失败；但也没有任何新产物把状态翻成 ✅。

---

## 4. 与原仓库硬约束的冲突及折中方案

> 硬约束来源：`AGENTS.md`、`docs/llms.txt` §硬约束、`docs/05-gotchas.md` G40/G41/G42/G43、
> `docs/00-process/plan.md` D15/D16/D18/D20/D24/D25。
> **结论：折中方案已按硬约束落实。** 下表保留历史裁决记录。
> **150ms 观察窗那一行已从冲突清单移除**：删除观察窗是用户主动设计变更，不是违规，也不是回退项。
> `docs/llms.txt` / `05-gotchas.md` G40 / `README.md` 的旧文本已标注「历史文本已过时/待同步」；
> `AGENTS.md` 由主会话自行处理。

| 硬约束 | 设计草案的做法 | 冲突 | 折中方案 | 裁决 |
|---|---|---|---|---|
| **注入前校验焦点仍在快照窗口；提权目标 MUST 显式失败，禁止静默**（G7） | DOC1 O4 建议前台不可写 / 提权窗口一律降级剪贴板粘贴 | 向提权窗口发 `Ctrl+V` 同样被 UIPI 丢弃；静默降级会让用户以为成功 | 沿用现有 `inject.rs`：注入前校验 `FocusSnapshot`；`ElevatedTarget` 走**显式失败 + `voice://elevated` toast**；剪贴板兜底只用于非提权且不可写的目标，并恢复原剪贴板 | 不可协商 |
| **配置 MUST 存 `%LOCALAPPDATA%\Xifeng\config.json`（外置、原子写、坏文件备份）；禁止写 SQLite `settings` 表** | 设计稿 `update_config(json)` / `get_settings_json()` / `rusqlite`（「配置持久化」）；`pipeline.py` 自建 store | 重新引入第二处配置源，用户手改失效 | 让这些函数转发到 `core/xifeng/config.py`；`config.json` 是唯一可写源；SQLite `settings` 表只读用于一次性迁移 | 不可协商 |
| **推理 MUST 在独立线程；音频回调禁止 IO/日志/推理/加锁** | DOC4 `hotkey.rs` 回调里直接 `start_recording()` / `show_overlay()`；`transcribe` 虽用 `spawn_blocking`，但 `allow_threads` 内又重取 GIL | 回调里做重活；GIL 纪律自相矛盾 | 回调只做原子状态 + 投递事件；开流/弹窗/推理全部移到工作线程；推理线程唯一持 GIL，ONNX 计算期释放；UI 线程不触 Python | 不可协商 |
| **模型统一根 `%LOCALAPPDATA%\Xifeng\models\{asr,vad,llm}`（D15）；安装器默认不带模型** | 设计稿用 `resource_dir/models` 随安装包分发 | 与 D15 冲突；仓库内放模型/产物会继承 Low 标签（G24） | 统一根解析优先；`resource_dir/models` 只作为离线开箱包（`build_core.py --with-models`）的落点；安装器默认不带模型 | 按 D15 执行 |
| **`postprocess` 必须经 Rust `ime-post`，两侧逐字节等价；parity 测试必须绿** | FINAL_REPORT 称「删除 ime-post/ime-vad 工作区路径」 | 与硬约束和现有 crates 结构冲突 | 保留 `crates/ime-post` / `crates/ime-vad`；改造后重跑 parity；空结果不注入 | 不可协商 |
| **识别语言 MUST 显式指定（zh/en/ja/ko/yue），换语言重建 recognizer** | `pipeline.py` 草案把模型路径写死、无 language 字段 | 丢失 G22 修复（auto 会把普通话判成粤语） | 配置仍由 `config.json` 驱动；现行入口是 `pipeline.set_language` / `update_config`（同进程调用，**无运行时 IPC**），非法值显式报错 | 不可协商 |
| **日志禁止记录识别文本全文；只记长度与 outcome** | DOC1 O9 看板只记阶段耗时与 outcome（好）；`session_record` 写库 | 需区分「库」与「日志」 |看板/日志只记长度与 outcome；文本只进 `xifeng.db`（且 `store_text=false` 时不写） | 按既有规则 |
| **打包产物 MUST 落仓库外（G24）；构建前杀 `xifeng.exe`（G37）** | 设计稿 PyOxidizer 单一二进制 | 在仓库目录构建会继承 Low 标签、钩子失效 | 任何产物落到 `%TEMP%` / `D:\env` 等仓库外目录；`tauri build` 前先杀旧壳 | 按既有规则 |
| **崩溃传染没有天然隔离** | 设计稿依赖 `catch_unwind`，但承认兜不住原生段错误 | 单进程下 ONNX 段错误会带崩 UI | 混合形态（冷路径子进程）+ 超时看门狗属**未落地的后续优化**，不要写成「已解决」 | 后续优化 |

---

## 5. 剩余工作清单

> 角色为工作分工占位；**具体人选与优先级待主会话确认**。每项都必须贴出命令输出才算闭环。

| # | 负责角色（待确认） | 工作 | 怎么证明（必跑命令 / 证据） |
|---|---|---|---|
| W1 | Rust（主会话收尾中） | Rust 侧最终门禁：依赖解析、MSVC 构建与符号引用收尾 | `cargo metadata --format-version 1`、`cargo check -p xifeng`、`cargo build --release` 全绿，贴原始 stdout/stderr |
| W2 | Rust（主会话收尾中） | 验证无 150ms 观察窗的实时状态机（**不要恢复观察窗**）；保留左右互斥、焦点快照校验、提权显式失败；组合键判定采纳回传 | `cargo test --bin xifeng` 全绿 + 便携壳 e2e：组合键不误触发、无残留会话 |
| W3 | Python ✅ | `pipeline.py` / `bridge.py` 与 `config.json` 对接，语言显式指定与重建入口；不写 SQLite `settings` | ✅ **`uv run pytest` 422 用例通过**（含 PyO3 契约）；`tests/test_postprocess_parity.py` 绿 |
| W4 | Rust + Python agent 联合 | 重跑 parity（后处理/VAD）；确认 `xifeng_rs.pyd` 仍由 `tools/build_ext.py` 生成、不入库 | `cargo test -p ime-post -p ime-vad`（21 + 17 绿）+ `uv run pytest` parity 子项 |
| W5 | 主会话 | 已采用 0.4.0 单进程（D28）；冷路径混合形态属后续优化；确认延迟目标口径（<500ms / ≤450ms / 硬指标 1500ms）；`AGENTS.md` 的 G40 文本由主会话同步（`llms.txt`/G40/`README` 已标注过时） | `docs/00-process/plan.md` D28；本文 §4 的 150ms 冲突行已移除 |
| W6 | 主会话（待 W1–W4 后） | 真实端到端验证：模型加载、出字、焦点校验、组合键、浮窗时序 | 便携壳（仓库外产物）+ e2e 脚本 + 日志留痕；`core_smoke` 等价检查 |
| W7 | 主会话（待 W6 后） | 延迟基准：先判环境可信度，再出 P50/P95；与 582ms 基线对照 | `cd core && uv run python bench.py --n 20`，输出存档；不达标则按 `latency-budget.md` 降级 |
| W8 | 部署负责人 | 打包路径（PyOxidizer 或维持 PyInstaller + Tauri）、模型统一根、自启迁移、清洁机器安装 | 仓库外安装包 + 冷启动实测；模型只在 `%LOCALAPPDATA%\Xifeng\models`；`Run\Xifeng` 写新删旧 |
| W9 | 本会话（文档 agent） | 本文 + 设计文档 `single-process-design.md` + 8 份报告归档 + `archive/AUDIT_NOTES.md` + `llms.txt` 三处索引 | 三层文件齐备；归档 docx 与设计 md 的「完整代码见归档 docx」引用成立 |

> 每完成一个可验证闭环，按 `AGENTS.md` 要求**提交一次**并更新本文状态表；不要攒着不提交。

---

## 6. 回滚路径

改动**全部未提交**（2026-12-09 `git status`），且另有 agent 并行修改，回滚前先与主会话确认，
避免误丢别人的工作。按「局部 → 整体」顺序，且每步都跑一次门禁：

1. **热键/触发层回退**：整体退回已交付的旧版触发行为时，`hotkey.rs` 会自然回到含 150ms
   观察窗的 D18 实现——这是**回退到旧版本**，不是「在新设计里恢复观察窗」；用户删除观察窗
   的决定不因回退而撤销。证明：`cargo test --bin xifeng` 绿 + 组合键不误触发。
2. **引擎层回退**：撤销 `python_engine.rs` / `commands.rs` / `main.rs` 中的嵌入解释器初始化，
   恢复 `py.rs` 的 sidecar 生命周期与 NDJSON IPC（D14/D16 **历史架构**，兼容文件仍在）。
   证明：`core_smoke.py`（ready→bootstrap→shutdown）+ 便携壳 e2e 出字。
3. **Python 侧回退**：撤销 `pipeline.py` 去 IPC 化与 `bridge.py`；
   恢复 `ipc.py` 事件循环与 `process_pcm()`。证明：`uv run pytest` 全绿。
4. **整体回退**：`git stash`（含未跟踪文件需 `git stash -u`）后回到 D14/D16 提交点；
   `git stash pop` 可恢复现场。**不要**把归档的 8 份进度报告当回滚依据——它们不是代码快照。

> 构建产物清理：`target/`、临时 `check_*.txt` / `build_output.txt` / `metadata.json`
> 属未跟踪日志，回滚时一并确认是否保留；不要 git add。

---

## 7. 历史报告与证据索引

- **设计/规格（先看）**：`00-process/single-process-design.md`（验收标准、线程模型、接口契约、
  O1–O12 优化项、回滚路径；完整代码见归档 docx）。
- **历史报告（原文，不作事实依据）**：`00-process/archive/` 下 8 份：
  `FINAL_REPORT.md`、`FINAL_STATUS.md`、`IMPLEMENTATION_COMPLETE.md`、
  `IMPLEMENTATION_SUMMARY.md`、`NEXT_STEPS.md`、`SESSION_NOTES.md`、
  `STATUS_CHECKLIST.md`、`STATUS_SUMMARY.md`；逐条不实标注见 `archive/AUDIT_NOTES.md`。
- **设计草案原件（归档）**：`00-process/archive/Xifeng_单进程架构设计文档.docx`
  （两份逐字节相同，重复件已删）、`Xifeng_单进程重构代码.docx`、`Xifeng_优化重构代码.docx`。
- **当时构建日志（未跟踪，可能随时被清理）**：`metadata.json`、`xifeng_check.txt`
  （仓库根）；`apps/desktop/src-tauri/{check_output,check_err,build_output}.txt`。
- **基线数据**：`docs/00-process/plan.md`（实测表、D1–D27）、
  `docs/01-overview/latency-budget.md`、`docs/05-gotchas.md`（G40/G41/G42）。
