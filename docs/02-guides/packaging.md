# 打包与交付

> **v2（2026-12-11 已裁决，代码已落地）**：安装目录改四层 `python/ native/ runtime/ resources/`；
> pyo3 关闭 `auto-initialize`，`PythonEngine::init` 显式 `prepare_freethreaded_python()`；
> `PYTHONHOME=python/`，`sys.path+=runtime/`，`native/` 由 `xifeng/bootstrap.py` 注册 DLL 目录；
> 根目录 `python311.dll` 是 `python/python311.dll` 的硬链接（NSIS 钩子创建，失败退回复制）。
> 资源由 `runtime/packaging/build_resources.py --clean` 组装；`pnpm tauri:build` 已实测产出安装包，
> 静默安装后四层布局与硬链接均验证通过。详见 `../00-process/single-process-redesign.md` §8。
>
> **现行目标形态（0.4.0，单进程 PyO3 嵌入）**：`xifeng.exe` 一个进程，启动时在 Rust 宿主内
> 初始化 CPython 并直接调用 `xifeng.pipeline`；**运行时不再 spawn `Xifeng-Core.exe` sidecar、
> 不再有 stdio NDJSON IPC**。
> **目标交付物：单一可执行文件（用户侧只看到一个程序）。**
> ✅ **2026-12-10 已在本机验收**：构建 0.4.0 安装包、复制出仓库、卸载旧版并静默重装到
> `D:\Program Files (x86)\Xifeng`；安装版单进程启动、`py_call bootstrap` 返回真实设置。
> 下文为打包口径与步骤（不再写「待验证」）。原文：
> 不写新的体积/P95 数字。旧的双进程实测数字仅作历史参考。工具链见 `tauri-env.md`。

## 前置

```bash
cd runtime
uv sync
uv run python packaging/build_resources.py --clean   # v2：组装四层资源
```

Tauri/壳侧仍用 `pnpm install` + `pnpm tauri:build`（仓库根执行）。
> **必须设 `PYO3_PYTHON` 指向 CPython 3.11**（如
> `$env:PYO3_PYTHON="C:\Users\<user>\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe"`）。
> 未设时 pyo3 链接系统 3.13，安装版内嵌解释器变成 3.13.3，`xifeng.pipeline` 导入失败（P5 实测）。

⚠ **必须在 Medium 完整性进程里构建**。本仓库目录带 Low 标签，目录内 `.venv\Scripts\python.exe`
也是 Low：产物落在仓库里会继承 Low，全局钩子收不到硬件按键（G21/G24）。构建前先杀旧壳（G37）。

```bat
taskkill //F //IM xifeng.exe 2>NUL
cd /d D:\project\workspace\Xifeng\core
uv venv %TEMP%\vi-venv --python 3.11
set PYTHONPATH=D:\project\workspace\Xifeng\core;D:\project\workspace\Xifeng\core\.venv\Lib\site-packages
%TEMP%\vi-venv\Scripts\python.exe packaging\build.py
```

## 交付形态（0.4.0 已本机验收）

单一可执行文件：Rust 壳 + 内嵌 CPython 解释器 + `xifeng` Python 包与依赖（numpy / sherpa-onnx
等）+ 前端资源。启动链路：

```
xifeng.exe（Tauri setup）
  → PythonEngine::init(core_dir, model_dir)
  → sys.path.insert(0, core_dir)
  → xifeng.pipeline.initialize(model_dir)  # 加载模型 + warmup 一次
  → 语音会话直接函数调用（无管道、无子进程）
```

壳侧 `main.rs::resolve_core_dir()` 依次查：`XIFENG_CORE_DIR` → 资源目录 `runtime/xifeng/pipeline.py`
→ exe 同级 `runtime/xifeng/pipeline.py`。`resolve_model_dir()` 依次查 `XIFENG_MODELS_DIR` →
`%LOCALAPPDATA%\Xifeng\models` → `resource_dir/models`（离线包兜底）。
**v2 资源布局（已实测）**：`python/{python311.dll,DLLs,Lib/site-packages}` +
`native/{sherpa DLL}` + `runtime/xifeng/*.py`（不含 legacy）；安装器钩子把根目录
`python311.dll` 硬链接到 `python/python311.dll`，其余 DLL 复制到 exe 同级。
根目录不再放 `Lib/`、`DLLs/`（约省 57MB）。

## core 资源构建（`packaging/build_core.py`，遗留用途保留）

`packaging/build_core.py` 仍存在，历史用途是把 Python 核心打成 PyInstaller onedir
（产物 `apps/desktop/src-tauri/resources/core/`，旧名 `Xifeng-Core.exe`），供旧壳按
`--ipc` 拉起。单进程下该二进制**不再被拉起**，但脚本仍在用，保留说明：

```bash
cd core
uv run python packaging/build_core.py          # 产出 apps/desktop/src-tauri/resources/core/
uv run python packaging/build_core.py --clean  # 先清旧产物
uv run python tools/core_smoke.py              # 独立 CLI 冒烟：ready→bootstrap→stats→shutdown
```

要点：

- 产物约 100MB+，已在 `.gitignore`，**绝不入库**（G24）。
- 旧口径「`py.rs` 按 `is_sidecar` 找 `Xifeng-Core.exe`、平铺/onedir 布局必须一致」是
  **历史兼容说明**：现行 `main.rs` 不再 `mod py`，壳不找该 exe。
- **CRT 版本覆写（G33）**：PyInstaller 可能收进旧 `MSVCP140.dll`（14.31），与较新工具链
  构建的 DLL 混用会在冻结态崩溃（历史触发点是已移除的纠错模型 `llama_backend_init()`）。
  `build.py` / `build_core.py` 用 `fix_msvc_runtime` 按版本号覆盖成系统新副本。**不要删这个 DLL 来修**。
- 旧的端到端验证 `tools/ask_boot.py <port>` 经 CDP 调 `py_call("bootstrap")` 返回
  `OK {...version...}` —— 该命令在 0.4.0 已变为 webview → Rust → `xifeng.pipeline` 的同进程派发，
  旧 `ready≈403ms` / `IPC 冒烟退出码 0` 是**双进程历史数字**，不是现行指标。

## `packaging/build.py`（独立 Python 包，仍在用）

`build.py` 打的是**完整可双击的 Python 产品**（含 GUI/托盘），与壳的交付形态不同；保留用于
单独交付 Python 运行时与调试。它的历史产物结构：

```
%LOCALAPPDATA%\Xifeng-build\dist\Xifeng\
├── Xifeng.exe          5.5 MB
├── Xifeng-Tray.cmd     双击启动托盘
└── _internal\           ~140 MB（python311 / onnxruntime / openblas / portaudio / …）
```

模型默认**不打进包**（ASR ≈239MB；LLM 纠错已于 0.4.0 移除）。`--noconfirm` 会重建 `dist\Xifeng`；
用户数据不在这里（库在 `%LOCALAPPDATA%\Xifeng\xifeng.db`，见 G25）。

## 模型放哪（D15，统一根）

**模型只有一个存放点**：`%LOCALAPPDATA%\Xifeng\models\{asr,vad}`
（即 `data_dir()/models`）。开发、调试、打包后的程序都从这一处读；
仓库里**不再放模型**（原 `models/` 已移除）。`XIFENG_MODELS_DIR` 可整体换根。

| 模型 | 环境变量（整体覆盖） | 统一根位置 |
|---|---|---|
| ASR（目录） | `XIFENG_MODELS_DIR` | `models\asr\sensevoice-small-int8` |
| VAD | `XIFENG_MODELS_DIR` | `models\vad\silero_vad.onnx` |

解析顺序：环境变量 → 统一根 → 旧布局兼容兜底（`<exe 同级>\models\…` → `<仓库根>\models\…`，
只在已有模型时生效）。统一根的探测是**只读**的。

**安装器默认不带模型**；要出离线开箱包时才把模型随资源一起放（历史入口
`build_core.py --with-models`）。VAD 模型缺失不致命：退化为能量裁剪，不影响识别。

## 数据与命令（打包后同样可用）

| 数据 | 位置 |
|---|---|
| 历史 / 统计 | `%LOCALAPPDATA%\Xifeng\xifeng.db`（由 `paths.db_path()` 解析，不可写时回退 `<exe 同级>\data`） |
| 设置 | `%LOCALAPPDATA%\Xifeng\config.json`（原子写、可手改；不再写 SQLite settings 表） |
| 模型 | `%LOCALAPPDATA%\Xifeng\models\{asr,vad,llm}`；离线包 `models/` 兜底 |
| 日志 | `%LOCALAPPDATA%\Xifeng\xifeng.log`（只记长度/结果/trace，不记识别全文） |
| 音频 | 从不落盘 |

CLI（`run_spike.py --ipc` / `--web` / `--tray` 等）仍是**调试与兼容路径**，不是运行时架构；
安装版由壳直接驱动。

## 安装目录与数据契约

- **安装目录名用 `Xifeng`**（与可执行名/数据目录一致）：例如
  `D:\Program Files (x86)\Xifeng`，无 D 盘回退 `%LOCALAPPDATA%\Programs\Xifeng`。
  「溪风」只是界面显示名（productName/窗口/快捷方式），**不是安装目录契约**。
- 用户数据**只**在 `%LOCALAPPDATA%\Xifeng`（`config.json` / `xifeng.db` / `models/` /
  `xifeng.log`），卸载不删。
- 旧 `VoiceIME` 目录一次性迁移 + 只读兜底；自启只写 `HKCU\...\Run\Xifeng`，写新删旧。
- 安装器默认 perUser 落点是 `$LOCALAPPDATA\${PRODUCTNAME}`，`nsis/hooks.nsh` 在
  `NSIS_HOOK_PREINSTALL` 里把默认值改成 `Xifeng` 下的程序目录（用户手选则尊重选择）。
- 静默安装 MUST 先把 setup.exe 复制出仓库（Low 标签下 `exit=2`，G38）。

> 重装/覆盖安装会沿用上次安装位置（Tauri 记在 `HKCU\Software\xifeng\Xifeng`），
> 钩子不会改默认路径；要换位置先卸载并删该键（或安装时手选）。

## 安装版验收清单（目标，待主会话验证）

| 检查 | 期望（0.4.0 本机实测） |
|---|---|
| 安装目录 | 名为 `Xifeng`；只有 `xifeng.exe` / 内嵌 core 资源 / `uninstall.exe` |
| 单一可执行文件 | 用户侧无 `Xifeng-Core.exe` 进程、无 sidecar 目录；任务管理器只见 `xifeng.exe` |
| 卸载项 | `HKCU\...\Uninstall\Xifeng` 的 `InstallLocation` = 实际目录 |
| 用户数据 | 仍在 `%LOCALAPPDATA%\Xifeng`（`xifeng.db` / `models/` / `xifeng.log`），没被搬 |
| 引擎状态 | `get_engine_status` / `py_call bootstrap` 返回 `version=0.4.0`、模型 `ready:true` |
| 更新检查 | `py_call check_update` 返回 `update:false`（仓库 public + Release 在） |
| 热键链路 | 人工按住右 Ctrl 说一句 → `history` 新增 `outcome=Injected`（合成键无效，G44） |

> 旧清单里的 `sidecar py_call bootstrap` / `stats 看到旧历史` 是 0.3.0 口径，
> 只作历史对照；0.4.0 的判定以上表为准。

## 发版（应用内「检查更新」依赖这一步）

版本号在**六处**必须一致：`apps/desktop/src-tauri/tauri.conf.json`、根 `Cargo.toml` +
`apps/desktop/src-tauri/Cargo.toml`、`package.json`、`runtime/pyproject.toml` +
`core/xifeng/__init__.py`。改一处要改全部，否则「关于」页与检查更新比对错。

```bash
# 以 0.4.0 为例；发版时把 X.Y.Z 换成目标版本
git tag -a v0.4.0 -m "Xifeng 0.4.0" && git push origin v0.4.0
```

然后在 GitHub 建 Release（tag 选 `v0.4.0`），附两个资产：
`Xifeng_0.4.0_x64-setup.exe` 与 `Xifeng_0.4.0_x64-portable.zip`（`tar -a -c -f` 打便携目录）。
产品显示名可为「溪风」，但**文件名与安装目录用 `Xifeng`**；壳二进制 `xifeng.exe`，
数据/自启标识仍为 `Xifeng`。

应用内 `check_update` 读 `api.github.com/repos/Topskys/Xifeng/releases/latest`：
仓库 MUST 是 public；版本按数字段比较（`0.10.0 > 0.9.0`）；无 Release 时提示「仓库暂无 Release」。

> 用脚本建 Release 时 MUST 按 UTF-8 发字节：`[Text.Encoding]::UTF8.GetBytes($json)` +
> `Content-Type: application/json; charset=utf-8`（PowerShell 5.1 直接传 `ConvertTo-Json`
> 字符串会把中文写成 `?`）。

## 已知限制

| 限制 | 影响 | 计划 |
|---|---|---|
| 打包/安装验收 | 0.4.0 已构建、复制出仓库、静默重装并单进程启动 | 2026-12-10 本机实测通过 |
| 单进程崩溃传染 | ONNX 原生段错误会带崩主进程 | `catch_unwind` + 看门狗属于后续优化，尚未实现 |
| 模型外置 | 复制目录时容易漏 | 离线开箱包随资源放模型 |
| 无代码签名 | SmartScreen 首次拦截 | 后续 |
| `auto` 只兜底可读控件 | 控制台/游戏/自绘控件读不到文本，不自动兜底（防重复注入） | 用显式剪贴板策略 |
| 剪贴板兜底短暂占用剪贴板 | 约 500ms 内其他程序的复制会丢 | 检测到被改写会跳过恢复 |

## 历史实测（0.3.0 双进程形态，非现行指标）

以下数字记录的是旧 sidecar + NDJSON 形态，**不得用作 0.4.0 的交付或性能结论**：

| 项 | 旧数字 |
|---|---|
| 构建耗时（`--clean`） | 34.4s（PyInstaller 6.22.3） |
| 程序体积（不含模型） | 145.7 MB / 1228 个文件；exe 5.5 MB |
| `--wav` 4.61s 音频 | ASR 352ms；模型加载约 2.6s（一次性） |
| 冻结包 `--correct` 崩溃 | 已由 CRT 覆写修复（G33） |
| `--tray` / `--web` / `--autostart` | PyInstaller 形态的历史验收路径 |
| `--inject auto` | 28–39ms；`clipboard` 兜底约 500ms |

现行形态的延迟基准 MUST 在打包落地后重跑 `bench.py --n 20`（先判环境可信度），
再与历史基线 582ms 对照；**不要复用上表数字宣称 0.4.0 性能**。
