# AGENTS.md — Xifeng

本地语音输入法。**Tauri/Rust 单进程 + PyO3 内嵌 CPython 3.11** + SenseVoice ASR（D28）。
运行时不再有 Python sidecar / stdio NDJSON；`legacy/ipc.py`、`--ipc` 仅作 CLI/测试兼容路径保留。
> **v2 设计（2026-12-11 已裁决，待实施）**：见 `docs/00-process/single-process-redesign.md`。
> 删除顶层 `crates/` 与 parity，业务收敛到 `runtime/xifeng/`；流程改为「按下即收音 + 弹窗 →
> 其他/组合键提交 → 可选 VAD → 可选 200ms 流式 → ASR → PRE/POST Hook → 注入 → 记账」；
> 安装目录改为 `python/ native/ runtime/ resources/` 四层。
> **本文件以下口径在 v2 代码同步完成前仍以 0.4.0 为准；不得把 v2 写成已实现。**
**端到端 P95 ≤ 1500ms 是硬指标**（历史双进程实测 P95 582ms；新测必须先判环境可信度）。

## 命令

```bash
# Python 命令在 runtime/ 下执行（uv 管理环境，Python 3.11，镜像已配清华源）
cd runtime
uv sync                                  # 首次/依赖变更后
uv run pytest                            # 单测（当前 0.4.0：422 个；Hook 链测试按 v2 增补）
uv run python run_spike.py --help        # 手动跑一次
uv run python bench.py --n 20            # 输出各阶段 P50/P95（自动判环境档位）
uv run python quality_check.py --wav-dir fixtures/quality   # 复算 CER
uv run python ptt_selftest.py            # PTT 时序自测（需 Medium 完整性）
uv run python run_spike.py --web         # 打开 Web 主界面（五页）
uv run python run_spike.py --tray        # 托盘常驻（默认按需开麦）
uv run python run_spike.py --language en # 指定识别语言（默认读配置）

# v2：先组装四层资源（python/ native/ runtime/），再打包
uv run python packaging/build_resources.py --clean    # 在 runtime/ 下执行
%TEMP%\vi-venv\Scripts\python.exe runtime\packaging\build.py

# 内嵌 Python 健康检查（无 sidecar；ready→bootstrap 同进程 FFI）
uv run python tools/ask_boot.py 9334     # 从 Tauri 窗口经 CDP 验证 py_call（需先起壳+调试端口）

# 前端 / 壳（pnpm workspace，命令都在仓库根执行）
pnpm install                             # 首次/依赖变更后（apps/* 一并装）
pnpm dev                                 # 仅前端（浏览器 + Python --web）
pnpm build                               # 前端产物 apps/desktop/dist
pnpm tauri:dev                           # 壳内跑（Rust + WebView2）
pnpm tauri:build                         # 出安装包

# Rust（唯一 Cargo 包 apps/desktop/src-tauri，工具链见 docs/02-guides/rust-env.md）
cd apps/desktop/src-tauri && cargo test   # 壳单测（v2 后不再有 -p ime-post/-p ime-vad）
```

> Python 环境 MUST 用 `uv`（`runtime/pyproject.toml` + `runtime/.venv`）。
> JS/TS 依赖 MUST 用 `pnpm`（`pnpm-workspace.yaml`，根 lockfile）；禁止 `npm install`。
> 禁止 `pip install` 到系统 Python；禁止提交 `.venv`、`node_modules` 与 `__pycache__`。
> 本仓库目录带 **Low 完整性标签**：从这里启动的 exe 收不到硬件按键（G21），
> 打包产物 MUST 落在仓库外的目录（G24）。

## 硬约束（违反即打回）

- 音频回调里 **禁止** IO、日志、推理、加锁；只允许"拷贝一块 → 入队/入环形缓冲"
- 音频/文本 **禁止** 离开本机；联网只有模型下载与版本检查（后者只取 release 元数据）
- 注入前 MUST 校验焦点仍在快照窗口；提权目标 MUST 显式失败，禁止静默
- 换行用 `VK_RETURN`，**禁止** 发送 Unicode `\n`
- 注入文本 MUST 经过 `postprocess`（v2：`postprocess` 是 POST_ASR Hook 链不可禁用的终 Hook）；**LLM 纠错/改写功能已移除**（0.4.0），术语/替换类纠错仅限确定性规则 Hook，不放开模型自由改写；空结果不注入
- 剪贴板兜底 MUST 恢复原内容；若期间剪贴板已被改写则 MUST NOT 覆盖
- 日志禁止记录识别文本全文，只记长度与 outcome
- 推理 MUST 在独立线程，**禁止** 在音频回调里调用 ASR
- 不录音时 **禁止** 占用麦克风：默认按下热键才 `LiveMic.start()`，松开后关闭；
  常驻只是用户显式开启的选项（设置「常驻麦克风」/ `resident_mic`，默认关，D24）
- 后处理 / VAD 规则 **只有一份实现**（v2 裁决）：`runtime/xifeng/postprocess.py` 与
  `runtime/xifeng/vad.py` 是唯一真源；旧 `crates/` 与 parity 双向同步要求已废止，
  parity 测试改为单实现回归测试；改规则必须跑 golden 用例
- 用户数据 MUST 落 `%LOCALAPPDATA%\Xifeng`（库 `xifeng.db`、日志 `xifeng.log`、
  **配置 `config.json`**）；旧 `VoiceIME` 目录只允许**一次性迁移 + 只读兜底**，
  禁止把新数据写回去（D21/G43）
- 自启 MUST 只写 `HKCU\...\Run\Xifeng`，旧值 `VoiceIME` 迁移后 MUST 删除
  （否则开机跑两个实例）；环境变量用 `XIFENG_*`，旧名只读兼容
- 设置 MUST 存 `config.json`（外置 JSON，用户要能看懂并手改）；**禁止**再写
  SQLite `settings` 表（只读用于一次性迁移）。写配置 MUST 原子（临时文件 + replace），
  坏文件 MUST 备份而不是让程序起不来
- 识别语言 MUST 显式指定（zh/en/ja/ko/yue）：`auto` 会把普通话判成粤语（G22）；
  换语言 MUST 重建 recognizer（language 是 sherpa 的构造参数），MUST 经
  `pipeline.set_language`（PyO3 同进程调用，无运行时 IPC），禁止静默忽略非法值
- 触发语义（v2 裁决）：其他/组合键 = **结束收音并提交处理**，`Esc` 仍是唯一取消；
  不再"作废不注入"（覆盖 G40 旧语义，P3 同步）
- VAD 可配置开关；**关闭 VAD 时仍保留极轻静音硬门**（`has_speech` 常驻），
  否则全静音喂 ASR 会产生幻觉；首段额外 300ms padding 不可省（G39）

## 架构

```
单一进程（xifeng.exe，v2 目标态）：
Rust 宿主: hotkey(WH_KEYBOARD_LL 状态机) → voice(事件编排) → capture(cpal+SPSC+200ms 切段)
        → PythonEngine(PyO3 唯一边界)
        → runtime/xifeng: PRE_ASR Hook → VAD(可选,静音硬门常驻) → SenseVoice ASR
        → POST_ASR Hook(术语/替换 → postprocess 必经 → 空结果门)
        → inject(焦点校验+SendInput) → session_record
        托盘/自启/浮窗(webview)/设置读取 都在壳里；业务规则不在壳里
内嵌 Python: pipeline / hooks / bridge / asr / vad / postprocess / config / store；
        PCM 以 numpy 只读视图零拷贝传入；correct_text 恒等 no-op 仅兼容；
        推理在 feeder/spawn_blocking 线程；音频回调只做「拷贝→入环」。
安装目录: python/ native/ runtime/ resources/ 四层；PYTHONHOME=python/，sys.path+=runtime/；
         根目录 python311.dll 是 python/python311.dll 的硬链接（PE 加载期解析）；
         native/ 由 bootstrap.py 在 import sherpa_onnx 前 add_dll_directory 注册。
无 crates/、无 xifeng_rs.pyd、无运行时 IPC/sidecar。
```

D16 后：触发链在壳里，**Python --ptt --tray 语音服务已退役**（spawn_voice_service 已删）；
托盘两项（显示主界面/退出）、开机自启写注册表值 `Xifeng`（HKCU\...\Run，指向壳 exe）、
录音浮窗是 `?window=overlay` webview 页（`voice://level` 音量事件）。
已知限制：设置热更分两类（D24/D25）——**构造参数**（语言/线程数/模型目录/ITN）在保存时
经 `AsrRuntime.apply_settings` 立即重建 recognizer；**其余项**在下一次语音会话
边界生效（会话中段不变）；统计/历史经 PyO3 直调（session_record），不再走 IPC；
LLM 纠错功能已移除（0.4.0），config 里旧的 `model_correct` / `correction_prompt` /
`correction_history_limit` 仅作兼容保留、不再生效；G7 提权目标已接反馈链
（voice://elevated → 主窗口 toast）；voice_test 仅 debug/e2e 构建可用。
`store_text=false` 时不读取历史。
界面下载模型仍在开发中，安装文档不得把它写成已交付能力。

旧口径（0.4.0，v2 已废止）：Rust 以 `xifeng_rs.pyd` 参与，双实现 parity 锁死。
v2 后文本/VAD 规则只有 `runtime/xifeng/` 一份实现，见 §9 裁决与重设计文档。

## 提交

**每完成一个阶段 MUST 提交一次**（一个阶段 = 一个可验证的闭环：能跑测试、能证明目标达成）。
提交前跑过该阶段的门禁命令（`uv run pytest`、`cargo test` 等），提交信息按 Conventional Commits，
正文写清「做了什么 / 怎么证明」。阶段内的小步可以攒，阶段结束不许留未提交改动。

## 常见错误（改这里之前先看）

- 不要用 `str` 逐字符注入 —— 必须 `encode("utf-16-le")`，否则 emoji 乱码
- 不要"按下才开流"却又想要零延迟 —— 旧 PortAudio 栈开流有 95–376ms 静默期，
  但壳侧 cpal **实测 play→首回调仅 17–24ms**（2026-11-14 复测），所以
  「按下即开流 + 立刻弹浮窗」本身就是零等待（G23）；想连这 20ms 抖动也消掉，
  只能让用户显式打开常驻麦克风（默认关，见 D24），**不要替所有人默认开启**
- 不要指望 VAD 只留 60ms padding —— Silero 起音判定有 100–250ms 延迟，
  首段 MUST 额外留 300ms，否则第一个音节的起音被切（「你好喂」→「好喂」，G39）
- 不要再提供"左右均可"的热键 —— 左右 MUST 互斥（默认右 Ctrl），旧值
  `ctrl`→右、`shift`→左；**150ms 观察窗已删除且不得恢复**（D28）。
  触发语义按 v2 裁决：其他/组合键 = **结束收音并提交处理**（不再作废），`Esc` 才是取消；
  历史依据 G40 文本已过时，以重设计文档 §9 C2 为准
- 不要把"浮窗慢"当成麦克风授权问题 —— Windows 没有按应用的授权弹窗，慢在
  `build_input_stream`（引擎空闲 >5s 就被回收：热 120–150ms、冷 450–800ms，G41）
- 弹窗 MUST 与开流**并行** —— 热键按下即 `show()`，禁止串行等 `mic.start()`
  返回（那是把 450–800ms 摆在用户面前）；`popup.join()` 回传的"组合键"判定
  必须采纳，`drain_presses` 是取走语义，不回传会让组合键中断静默失效（G42）
- 不要松手立刻关流 —— 会丢最后 150–300ms，必须 `drain_ms`（G23）
- 不要在托盘菜单里起 tkinter —— 主界面是 Web（`--web --tab`），`--gui` 只是旧版兜底
- 不要按次加载模型 —— 模型常驻，启动 warmup 一次
- 不要把模型放进仓库 —— 统一根是 `%LOCALAPPDATA%\Xifeng\models\{asr,vad}`（D15；
  v2 删除 `llm/`）；**安装器默认不带模型**，离线开箱包落到安装目录 `models/`
- 不要把 `python311.dll` 只放进 `python/` —— PE 加载期不搜子目录：根目录用硬链接指向
  `python/python311.dll`（或安装时把 `python\` 加 PATH，卸载清理）；`PYTHONHOME` 指向 `python/`，
  `sys.path` 追加 `runtime/`；`native/` 需在 import sherpa 前 `add_dll_directory`（重设计 §8 I1–I3）
- 不要用系统 Python 构建 pyo3 —— 必须设 `PYO3_PYTHON` 指向 **3.11** 解释器；否则链接到 3.13，
  安装版内嵌解释器变成 3.13.3，`xifeng.pipeline` 找不到（P5 实测）。命令：
  `$env:PYO3_PYTHON="<uv 3.11 base>\python.exe"; pnpm tauri:build`
- 不要在仓库目录构建 exe —— 产物继承 Low 标签，钩子失效（G24）
- 不要带着旧进程跑构建 —— `tauri build` 前先杀 `xifeng.exe`（它锁自己的产物，
  os error 5，G37）；NSIS 安装包装不上先复制出仓库剥 Low 标签（G38 真根因）
- 改 VAD 阈值 / 分词规则必须跑 golden 用例，否则会静默误伤
- 不要为了"便携"把 SQLite 放 exe 同级 —— 重建 dist 会清空（G25）
- 不要让小模型"自由改写" —— POST_ASR 的纠错只能是术语表/确定性替换 Hook（G32；v2 C3）
- 不要在 Rust 正则里写 lookahead —— `regex` crate 不支持 lookaround，用"吞边界再吐回"（历史提示，v2 无 Rust 规则）
- 不要再把 `xifeng_rs.pyd` 或 `crates/` 带进仓库 —— v2 已删除该扩展与构建链
- 不要删产物里的 `msvcp140.dll` 修崩溃 —— 用 `build.py` 按版本号覆盖成系统的新版（G33）
- 不要指望 DWM 亚克力能给 Tk 做毛玻璃 —— 浮窗是"截图 + 高斯模糊"（BitBlt 抓 300×32，G34）
- 不要全局杀 `msedge` 或复用用户的浏览器窗口 —— 验证 MUST 用独立 `--user-data-dir` + 独立调试端口 + `--new-window`，收尾只关自己启动的 PID/profile
- 不要往仓库根目录加文档 —— 除本文件外，文档一律进 `docs/`

## 文档

- 入口：`docs/llms.txt`
- **v2 重设计（红线/落地清单）**：`docs/00-process/single-process-redesign.md`
- 开发流程（闸门/DoD/反模式）：`docs/00-process/sdlc.md`
- 通用范式（跨项目参考）：`docs/reference/ai-native-sdlc-playbook.md`
- 改延迟相关代码前必读：`docs/01-overview/latency-budget.md`
- 改注入/音频/后处理前必读：`docs/05-gotchas.md`
- 打包/交付：`docs/02-guides/packaging.md`
- Rust 工具链 / PyO3 扩展怎么编：`docs/02-guides/rust-env.md`

## 目录约定

```
Xifeng/
├── AGENTS.md          # 只放这一个文档
├── package.json       # pnpm workspace 根（脚本入口，别在这加依赖）
├── pnpm-workspace.yaml
├── docs/
│   ├── llms.txt
│   ├── 00-process/    # intent / spec / plan / review / sdlc（SDLC 工件）
│   ├── 01-overview/   # architecture / latency-budget
│   ├── 02-guides/     # quickstart / configuration / packaging
│   ├── 03-core-concepts/
│   ├── 05-gotchas.md
│   └── reference/     # 闲聊.md 等原始素材
├── apps/
│   └── desktop/       # Tauri 壳 + Web 主界面（pnpm 包 @xifeng/desktop）
│       ├── src/       # React 五页 + 浮窗页
│       └── src-tauri/ # 唯一 Cargo 包：main/hotkey/voice/capture/python_engine/inject/ui/...
├── runtime/           # Python 核（uv 项目；安装到 runtime/）：xifeng/ tests/ tools/ packaging/
│   └── xifeng/        # pipeline / bootstrap / hooks / bridge / asr / vad / postprocess / ...
├── native/            # 原生 DLL 版本清单（二进制构建期抽取，不入库）
├── .staging/          # 构建暂存（不入库），结构与安装目录一一对应
├── packages/          # 预留共享 TS 包（见 packages/README.md）
# v2 已删：crates/、根 Cargo workspace、xifeng_rs.pyd、core/py/、core/.data/
```

安装目录（v2）：`xifeng.exe` + `python/` + `native/` + `runtime/` + `resources/` + `models/`；
用户数据仍在 `%LOCALAPPDATA%\Xifeng`。详见重设计文档 §7/§8。
