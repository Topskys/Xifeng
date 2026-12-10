# Tauri 开发环境（本机实测）

> 状态：**可用**（2026-11-09）。WebView2 / MSVC / rustc / cargo / Tauri CLI 全部 ✔。
> 唯一坑：Rust 装在 `D:\env\rust`，**不在默认 PATH**，每次开新终端都要先设环境。

## 一次性设置（当前 shell 会话）

```bat
REM 仓库根执行；会把 TEMP/TMP 指到仓库内 .cache\rust-temp，并设 WEBVIEW2_USER_DATA_FOLDER
core\tools\dev-env.cmd
```

它做的事（等价于手敲）：

```powershell
$env:PATH = "D:\env\rust\.cargo\bin;$env:PATH"
$env:RUSTUP_HOME = "D:\env\rust\.rustup"
$env:CARGO_HOME  = "D:\env\rust\.cargo"
# link.exe 在本机写默认 %TEMP% 会被拒（G35），必须改到仓库内可写的子目录
$env:TEMP = "<repo>\.cache\rust-temp"
$env:TMP  = $env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
```

为什么是 `.cache\rust-temp` 而不是 `%TEMP%` 的子目录：本机进程对 `%TEMP%` 本身
就不可写（G35），换个子目录同样不可写；仓库内目录实测可写，且 `.cache/` 已在
`.gitignore` 里。目录由脚本自动创建，不需要手工准备。

> 没有 `.ps1` 版本：本机 PowerShell 执行策略禁止未签名脚本，`.cmd` 是唯一可用形态
> （且 `.cmd` 只能通过 `call`/直接执行继承环境变量，不能 dot-source）。

## 验证

```powershell
# 仓库根执行
pnpm --filter @xifeng/desktop tauri info
```

应看到：

```
✔ WebView2: 157.0.4341.42
✔ MSVC: Visual Studio 生成工具 2022
✔ rustc: 1.99.1
✔ cargo: 1.99.1
✔ rustup: 1.29.3
✔ Rust toolchain: stable-x86_64-pc-windows-msvc
```

`tauri info` 若报 `rustc: not installed`，99% 是没设 PATH —— 不是真没装。

## 开发 / 打包

```powershell
# 仓库根执行（pnpm workspace 根脚本会转给 apps/desktop）
pnpm tauri:dev      # 开窗口 + 内嵌 Python 引擎（setup 阶段初始化，无子进程）
pnpm tauri:build    # 出 NSIS 安装包（0.4.0 单一可执行文件目标，待验证）
```

CLI 版本：`@tauri-apps/cli 2.12.4`（**pnpm 装，不要用 npm**，仓库已有 `pnpm-lock.yaml`）。

## 已知依赖

| 组件 | 本机状态 | 说明 |
|---|---|---|
| WebView2 运行时 | 157.0.4341.42 | Win10/11 一般自带；Win10 老版本需装 Evergreen |
| MSVC 生成工具 | VS 2022 BuildTools | 已在 `D:\env\vs\BuildTools` |
| NSIS | **v3.11 已装**（便携版 `D:\env\NSIS`） | `tauri build` 打安装包用；`core\tools\dev-env.cmd` 会把它加进 PATH |
| Rust toolchain | 1.99.1 stable-msvc | `rust-toolchain.toml` 已锁定 |

NSIS 不是 Node 包，**装不了** `pnpm add`。它是原生 `makensis.exe`，三条路：

1. **已装，直接用**（本机现状）：便携版在 `D:\env\NSIS`，`Bin\makensis.exe` + 同目录
   `zlib1.dll`。`core\tools\dev-env.cmd` 会自动把它加进 PATH，所以 `pnpm tauri:build` 能过。
2. `winget install NSIS.NSIS`（本机实测卡住无响应，不推荐）
3. 让 Tauri 自己下载：去掉 `--no-bundle` 跑一次 `tauri build`，CLI 会拉到
   `%LOCALAPPDATA%\tauri\NSIS`。

⚠ `makensis.exe` **不能单独拷出来**：它依赖同目录的 `zlib1.dll`，拷到别处直接
`0xC0000135`。所以别复制单文件，把整个 `Bin` 目录放进 PATH。

## 与 PyInstaller 的关系

- **现行运行时（0.4.0）**：`apps/desktop/src-tauri` 单进程，PyO3 内嵌 CPython，直接调
  `xifeng.pipeline`；无 Python 子进程、无 stdio NDJSON。
- **遗留/兼容**：`packaging/build.py` 仍用于单独交付 Python 运行时；`build_core.py`
  是遗留 core 资源脚本（旧口径产出 `Xifeng-Core.exe` onedir，不再被壳拉起）。

迁移决策见 `docs/00-process/plan.md` D28；打包状态见 `02-guides/packaging.md`（待验证）。

## 大坑：WebView2 创建失败 `HRESULT 0x800700AA`

**症状**：exe 一启动就 panic 退出：

```
Failed to setup app: runtime error: failed to create webview:
WebView2 error: WindowsError(Error { code: HRESULT(0x800700AA), message: "请求的资源在使用中。" })
```

**根因不是"资源被占用"，而是没有可写的用户数据目录**。本机沙箱进程对
`%LOCALAPPDATA%`、`%APPDATA%`、`%TEMP%` **全部无写权限**（实测三个目录写文件都
`PermissionError`），WebView2 无法在那里建默认 profile，于是报 ERROR_BUSY。

**解法**：把 WebView2 的用户数据目录指到可写位置（`core\tools\dev-env.cmd` 已内置）：

```powershell
$env:WEBVIEW2_USER_DATA_FOLDER = "<repo>\.cache\rust-temp\wv2"
```

设了之后窗口正常打开（标题 `Xifeng`），内嵌 Python 引擎也随之初始化（不会看到 `python.exe` 子进程）。

**验证成功的完整命令**：

```powershell
core\tools\dev-env.cmd                      # 已含 WEBVIEW2_USER_DATA_FOLDER
cd apps\desktop\src-tauri
$env:XIFENG_CORE_DIR = "D:\project\workspace\Xifeng\core"   # 可选：指定内嵌包路径
.\target\release\xifeng.exe
```

判据：窗口标题出现 `Xifeng`；stderr 出现 `[shell] setup` 与引擎初始化日志，
`Get-Process xifeng` 只有**一个**进程（不应有 `python.exe` / `Xifeng-Core.exe` 子进程）。

## 目录布局（重要）

`src-tauri/` MUST 在**运行 tauri 命令的目录**下。本项目放在 `apps/desktop/src-tauri`，
所以 Tauri CLI 的工作目录是 `apps/desktop`；仓库根脚本 `pnpm tauri:dev` 已自动
`--filter @xifeng/desktop`，在那里执行即可。手动直接跑 CLI 时：

```powershell
cd apps\desktop
pnpm tauri build
```

放在 `core/` 下会报
`Couldn't recognize the current folder as a Tauri project`。
同时根 `Cargo.toml` 的 `workspace.exclude` 要含 `apps/desktop/src-tauri`，
否则 `cargo metadata` 会报 "current package believes it's in a workspace when it's not"。

## 主窗口初始尺寸（1280×820）

`tauri.conf.json` 的 `app.windows[0]` 里定死 `width: 1280` / `height: 820`
（**不是**动态计算——那是另一回事，见下）。这个值是算出来的，不是拍脑袋：

**宽度下限 1136** = 侧栏 192（`w-48`）+ 页面左右留白 48（`p-6`）+ 内容最大宽 896
（`max-w-4xl`）。低于这个数，内容区会被挤窄、表格换行。

**宽度取 1280**：比下限宽 144px 余量，`max-w-4xl` 的内容能居中留白；
在 1440 宽的屏上左右各留 80px，不顶边。

**高度取 820**：本机工作区 1440×**912**（960 屏减去 48px 任务栏）。
820 留下 92px 余量（上下各 46），**无边框窗口的顶条（`h-10` = 40px）
不会压到任务栏**——这一点是硬要求：顶条是自绘的标题栏，压到任务栏上
拖拽和最小化按钮都会点不到。

> 用户估的 1328×887 在本机**过高**：887 距工作区上沿只剩 25px，
> 顶条会紧贴任务栏。所以取 1280×820。
> 1366×768 的笔记本工作区只有 728 高，Windows 会自动裁剪到能放下的尺寸，
> 不会出界（`center: true` 保持居中）。