# 目录结构与安装包结构

> 口径：2026-12-10，0.4.0 单进程 PyO3 架构。结构按**本机实际目录**绘制，不按旧设计稿。

## 1. 源码仓库结构

```mermaid
flowchart TB
    ROOT["Xifeng/ 仓库根"]

    ROOT --> AG["AGENTS.md · README.md · CHANGELOG.md"]
    ROOT --> CFG["Cargo.toml · Cargo.lock · package.json · pnpm-workspace.yaml"]
    ROOT --> HOOK[".husky/ · .github/workflows/ · rust-toolchain.toml"]

    ROOT --> APPS["apps/desktop/ 前端 + Tauri 壳"]
    APPS --> SRC["src/ React 页面"]
    SRC --> API["api/ client.ts transport.ts routes.ts types.ts"]
    SRC --> PAGES["pages/ Config Models History About Overlay 等"]
    SRC --> COMMON["components/ hooks/ lib/ App.tsx main.tsx"]
    APPS --> ST["src-tauri/ Rust 壳"]
    ST --> RS["src/ main.rs voice.rs hotkey.rs inject.rs python_engine.rs commands.rs ui.rs tray.rs autostart.rs py.rs 遗留"]
    ST --> CONF["tauri.conf.json · build.rs · Cargo.toml · icons/ · capabilities/"]
    ST --> NSIS["nsis/hooks.nsh 安装落点/DLL 复制"]
    ST --> RES["resources/core/ 打包资源"]
    RES --> RESPY["py/ python311.dll + Lib + DLLs + site-packages"]
    RES --> RESX["xifeng/ Python 包源码"]
    APPS --> DIST["dist/ 前端构建产物"]

    ROOT --> CORE["core/ Python 核 uv 项目"]
    CORE --> PKG["xifeng/ pipeline.py asr.py vad.py bridge.py config.py store.py ..."]
    CORE --> TESTS["tests/ 422 用例"]
    CORE --> TOOLS["tools/ · packaging/ · fixtures/"]
    CORE --> VENV[".venv/ 本地环境 不进仓库"]

    ROOT --> CRATES["crates/ PyO3 核心规则"]
    CRATES --> POST["ime-post/ 文本规则 基准"]
    CRATES --> VAD["ime-vad/ VAD 算法 基准"]
    CRATES --> PY["ime-py/ xifeng_rs.pyd 转接"]

    ROOT --> DOCS["docs/ 00-process 01-overview 02-guides 03-core-concepts 04-reference archive"]
    ROOT --> PKGS["packages/ 预留共享 TS 包"]
```

## 2. 从源码到安装包

```mermaid
flowchart LR
    subgraph SRCB["源码输入"]
        A["core/xifeng/*.py"]
        B["uv Python 3.11<br/>Lib + DLLs + python311.dll"]
        C["core/.venv/Lib/site-packages<br/>numpy / sherpa-onnx / llama-cpp"]
        D["apps/desktop/dist<br/>pnpm build"]
        E["Rust 壳<br/>pnpm tauri:build"]
    end

    A --> RES["resources/core/"]
    B --> RES
    C --> RES
    RES --> BUNDLE["tauri bundle NSIS"]
    D --> BUNDLE
    E --> BUNDLE
    BUNDLE --> SETUP["Xifeng_0.4.0_x64-setup.exe<br/>先复制到仓库外"]
    SETUP --> INST["静默安装 /S<br/>D:\Program Files (x86)\Xifeng"]
```

> ⚠ 产物 MUST 落在仓库外（目录带 Low 完整性标签，钩子收不到硬件按键 G21/G24/G38）。

## 3. 安装目录结构（实际）

```mermaid
flowchart TB
    INST["D:\Program Files (x86)\Xifeng"]

    INST --> EXE["xifeng.exe 唯一进程"]
    INST --> DLLROOT["python311.dll · python3.dll"]
    INST --> VCRT["vcruntime140.dll · vcruntime140_1.dll"]
    INST --> UNINST["uninstall.exe"]
    INST --> WEB["EBWebView/ WebView2 用户数据"]
    INST --> ROOTLIB["Lib/ 39.8MB · DLLs/ 16.8MB<br/>Python 初始化早于 main 按 exe 目录找 stdlib"]
    INST --> CORE["core/"]

    CORE --> COREPY["py/ 207MB"]
    COREPY --> PYDLL["python311.dll · python3.dll · vcruntime*.dll"]
    COREPY --> PYLIB["Lib/ + DLLs/ stdlib"]
    COREPY --> SITE["site-packages/ 145MB<br/>numpy · sherpa-onnx · llama-cpp"]

    CORE --> COREX["xifeng/ 1.3MB"]
    COREX --> PIPELINE["pipeline.py · asr.py · vad.py · bridge.py<br/>config.py · store.py · postprocess.py ..."]

    CORE --> LEAK[".data/ 历史遗留 不应在安装目录"]
```

**冗余**：`Lib/` 与 `DLLs/` 同时在根目录和 `core/py/` 各一份（约 57MB 重复）。
根目录那份是 Python 启动早期必需的（按 exe 目录推导 prefix），`core/py/` 那份供
`prepare_embedded_python()` 设置 `PYTHONHOME` 后用。理想形态是只留一份并通过
`PYTHONHOME`/`PYTHONPATH` 指向它，属于后续清理项。

## 4. 用户数据目录（与安装目录分离）

```mermaid
flowchart LR
    DATA["%LOCALAPPDATA%\Xifeng"]
    DATA --> CFG["config.json 设置唯一真源 原子写"]
    DATA --> DB["xifeng.db 历史/统计"]
    DATA --> LOG["xifeng.log 只记长度与 outcome"]
    DATA --> MODELS["models/<br/>asr/sensevoice-small-int8<br/>vad/silero_vad.onnx<br/>llm/qwen2.5-0.5b-instruct-q4_k_m.gguf"]
```

安装器默认不带模型；模型由用户放到统一根（D15）。卸载不删该目录。

## 5. 安装目录与用户数据的调用关系

```mermaid
flowchart TB
    EXE["xifeng.exe"]
    EXE -->|"加载"| DLL["根目录 python311.dll"]
    EXE -->|"sys.path[0]"| COREX["core/xifeng/pipeline.py"]
    EXE -->|"PYTHONHOME"| COREPY["core/py/ stdlib + site-packages"]
    EXE -->|"读写"| DATA["%LOCALAPPDATA%\Xifeng/config.json + xifeng.db"]
    EXE -->|"模型"| MODELS["%LOCALAPPDATA%\Xifeng/models"]
    EXE -->|"注入"| TARGET["目标应用输入框"]
```

> `AGENTS.md` G25：不要把 SQLite/配置放到 exe 同级；安装目录只放程序与运行时。

## 6. 一次语音会话时序（0.4.0 修正后）

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant HK as 钩子线程
    participant OR as 编排线程 voice::run
    participant OV as 浮窗 webview
    participant FD as 喂送线程
    participant PY as PythonEngine / pipeline
    participant IN as inject / ime-post

    U->>HK: 按下右 Ctrl
    HK->>OR: 状态机置位（原子）
    OR->>OR: wait_for_press 按下即返回
    par 并行
        OR->>OV: show_overlay
    and
        OR->>OR: mic.arm + mic.start 开麦
    end
    OR->>FD: mic.begin 启动 feeder
    U->>FD: 说话（音频持续入 SPSC 环）
    loop 每 100ms
        FD->>FD: 下混/重采样 → 算 10ms 窗峰值
        FD->>FD: LEVEL_FIXED = peak
        OV->>OR: 30fps get_level
        OR-->>OV: 当前电平 → 音柱动效
    end
    FD->>PY: transcribe_audio（numpy 只读视图）
    PY-->>FD: 原始文本
    FD->>IN: ime_post::process + 焦点校验 + inject_ex
    U->>HK: 松开右 Ctrl
    HK->>OR: 状态机复位
    OR->>OR: drain 120ms 尾音 → mic.end_feed
    OR->>FD: final flush → asr_end
    FD->>PY: 剩余尾音转写
    OR->>OV: hide_overlay + LEVEL_FIXED 归零
    OR->>PY: session_record → xifeng.db
```

> **历史 bug**：旧版 `wait_for_press` 内层循环一直等到热键松开才返回，
> 导致 `mic.begin()`（feeder / 电平 / 识别）全部推迟到松手，表现为"动效松手才动、
> 识别只在松手后发生"。现在按下即返回，组合键与松手由 `run()` 的循环处理。
