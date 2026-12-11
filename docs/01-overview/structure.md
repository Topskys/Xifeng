# 目录结构与安装包结构

> 口径：2026-12-10，0.4.0 单进程 PyO3 架构。按**本机实际目录**绘制（不是设计稿）。
> 目录用 `tree` 风格，每行注释为「作用」。

## 1. 源码仓库

```text
Xifeng/
├── AGENTS.md                    # 仓库硬约束与命令入口（唯一根目录文档规范）
├── README.md                    # 用户-facing 介绍、安装、使用
├── CHANGELOG.md                 # 版本变更记录（0.4.0 含纠错移除说明）
├── Cargo.toml / Cargo.lock      # crates 工作区（ime-post / ime-vad / ime-py）
├── package.json                 # pnpm workspace 脚本入口（不在此加依赖）
├── pnpm-workspace.yaml          # pnpm 工作区定义
├── rust-toolchain.toml          # Rust 工具链版本
├── .husky/                      # git hooks：commit-msg 单行 ≤50 字校验
├── .github/workflows/           # release.yml：打 v* tag 自动构建发布
├── bump_version.py              # 版本号批量修改脚本（6 处）
│
├── apps/desktop/                # 前端 + Tauri 壳（pnpm 包 @xifeng/desktop）
│   ├── index.html               # Vite 入口
│   ├── vite.config.ts           # 前端构建配置
│   ├── package.json             # dev / build / lint / tauri:* / check:transport
│   ├── dist/                    # 前端构建产物（tauri frontendDist）
│   ├── scripts/
│   │   └── transport-check.mjs  # 传输层四用例自检（HTTP / IPC / 错误 / Internals）
│   ├── src/                     # React 五页 + 浮窗
│   │   ├── main.tsx             # React 挂载入口
│   │   ├── App.tsx              # 主壳：bootstrap、主题、心跳、toast、浮窗分流
│   │   ├── index.css            # 全局样式（Tailwind）
│   │   ├── api/
│   │   │   ├── client.ts        # api.* 方法：按传输通道分发
│   │   │   ├── transport.ts     # Tauri IPC ↔ 本地 HTTP 双通道判定
│   │   │   ├── routes.ts        # 端点 → IPC 方法映射表
│   │   │   ├── types.ts         # 数据契约（旧纠错字段 @deprecated 仅兼容）
│   │   │   ├── labels.ts        # 枚举值 → 用户可见文案
│   │   │   └── index.ts         # 统一出口
│   │   ├── pages/
│   │   │   ├── Stats.tsx        # 统计页
│   │   │   ├── Models.tsx       # 模型页（LLM 选择已删除）
│   │   │   ├── Config.tsx       # 配置页（纠错开关已删除）
│   │   │   ├── History.tsx      # 历史页
│   │   │   ├── About.tsx        # 关于页（纠错文案已删除）
│   │   │   └── Overlay.tsx      # 录音浮窗：30fps 轮询 get_level 画音柱
│   │   ├── components/          # 标题栏、按钮、徽标等复用组件
│   │   ├── hooks/               # 防抖保存、重载、toast
│   │   └── lib/                 # 格式化、主题、工具函数
│   └── src-tauri/               # Rust 壳（唯一进程）
│       ├── Cargo.toml           # pyo3(auto-initialize, 非 abi3) + tauri + cpal
│       ├── build.rs             # tauri-build
│       ├── tauri.conf.json      # productName=Xifeng、窗口、NSIS、resources 映射
│       ├── icons/               # 应用图标
│       ├── capabilities/        # Tauri 权限配置
│       ├── nsis/hooks.nsh       # 安装落点 Xifeng、复制 python311.dll/Lib/DLLs 到根
│       ├── resources/core/      # 打包进安装包的运行时资源（见 §3）
│       │   ├── py/              # python311.dll + Lib + DLLs + site-packages
│       │   └── xifeng/          # Python 包源码（pipeline.py 等）
│       └── src/
│           ├── main.rs          # setup、PythonEngine 初始化、命令注册、LEVEL_FIXED
│           ├── voice.rs         # 编排：按下→开麦→喂送→识别→后处理→注入
│           ├── hotkey.rs        # WH_KEYBOARD_LL 实时状态机；会话开始清按键快照
│           ├── inject.rs        # 焦点快照、SendInput(UNICODE)、剪贴板兜底、key_up
│           ├── python_engine.rs # PyO3 边界：sys.path、with_gil、ndarray、session_record
│           ├── commands.rs      # py_call / on_utterance / get_engine_status
│           ├── ui.rs            # 浮窗 show/hide（句柄等待重试）
│           ├── tray.rs          # 托盘两项
│           ├── autostart.rs     # HKCU\Run\Xifeng + 旧值迁移
│           └── py.rs            # 遗留 NDJSON 桥，未接入 main.rs，仅参考
│
├── core/                        # Python 核（uv 项目，Python 3.11）
│   ├── pyproject.toml           # 依赖与版本 0.4.0
│   ├── xifeng/                  # 产品运行时代码
│   │   ├── pipeline.py          # PyO3 入口 9 函数；correct_text 恒等 no-op
│   │   ├── bridge.py            # np.frombuffer 零拷贝音频视图
│   │   ├── asr.py               # sherpa-onnx / SenseVoice 适配
│   │   ├── vad.py               # Silero/能量 VAD + trim + has_speech 静音门
│   │   ├── postprocess.py       # 文本规则基准（Rust ime-post 逐字节等价）
│   │   ├── config.py            # config.json 原子读写 + 坏文件备份
│   │   ├── settings.py          # 配置校验与类型转换
│   │   ├── store.py             # SQLite 历史/统计（%LOCALAPPDATA%）
│   │   ├── paths.py             # 数据/模型目录解析、旧版迁移
│   │   ├── ipc.py               # 遗留 NDJSON 方法表（仅 CLI/测试）
│   │   ├── asr_runtime.py       # 遗留会话运行时（流式常量所在，测试用）
│   │   ├── webgui.py            # --web 调试界面 / check_update
│   │   └── correction.py        # 已停用，文件保留兼容
│   ├── tests/                   # 422 用例（含 PyO3 契约、parity、IPC）
│   ├── tools/                   # build_ext.py / core_smoke.py / CDP/探针脚本
│   ├── packaging/               # build.py（独立包）/ build_core.py（旧 sidecar）
│   ├── fixtures/                # 测试音频（tts_short.wav 等）
│   ├── .venv/                   # uv 环境，不进仓库
│   └── .data/                   # 开发期数据目录，不进仓库
│
├── crates/                      # Rust 核心（PyO3 扩展）
│   ├── ime-post/src/lib.rs      # 文本后处理规则（注入前实际执行）
│   ├── ime-vad/src/lib.rs       # VAD 算法（Python 基准 parity）
│   └── ime-py/src/lib.rs        # xifeng_rs.pyd 转接层
│
├── docs/
│   ├── llms.txt                 # 文档入口索引
│   ├── 05-gotchas.md            # 踩坑合集（G21/G24/G40/G47 等）
│   ├── 00-process/              # SDLC 工件：intent/spec/plan/review/sdlc
│   │   ├── single-process-design.md     # 单进程设计/规格
│   │   ├── single-process-migration.md  # 迁移权威状态/交接
│   │   └── archive/             # 历史进度报告 + 设计 docx（不作事实依据）
│   ├── 01-overview/             # architecture / latency-budget / structure
│   ├── 02-guides/               # quickstart / configuration / packaging / rust-env / tauri-env
│   ├── 03-core-concepts/        # hotkey / injection / ipc-contract / pipeline / postprocess / storage
│   ├── 04-reference/            # metrics：Trace 字段与统计口径
│   └── reference/               # 原始素材（闲聊.md 等，不是工件）
│
└── packages/                    # 预留共享 TS 包
```

## 2. 源码 → 安装包的构建链

```text
core/xifeng/*.py ──────────────┐
uv Python 3.11 Lib/DLLs ──────┼──> resources/core/ ──┐
core/.venv/site-packages ─────┘                       │
apps/desktop/dist (pnpm build) ──────────────────────┼──> pnpm tauri:build
src-tauri/*.rs + nsis/hooks.nsh ─────────────────────┘        │
                                                             ▼
                        bundle/nsis/Xifeng_0.4.0_x64-setup.exe
                                    │ 复制出仓库（Low 完整性）
                                    ▼
                        静默安装 /S → D:\Program Files (x86)\Xifeng
```

## 3. 安装目录（本机实测）

```text
D:\Program Files (x86)\Xifeng\
├── xifeng.exe                   # 唯一进程：Tauri 壳 + 内嵌 CPython
├── python311.dll                # PyO3 链接的解释器（必须在 exe 同级）
├── python3.dll                  # CPython 稳定 ABI 转发
├── vcruntime140.dll             # MSVC 运行库
├── vcruntime140_1.dll
├── uninstall.exe                # NSIS 卸载器
├── EBWebView/                   # WebView2 运行时缓存（Tauri 自建）
├── Lib/                 39.8MB  # Python stdlib，启动早期按 exe 目录找
├── DLLs/                16.8MB  # Python 扩展 DLL，同上
└── core/
    ├── py/              207MB
    │   ├── python311.dll        # PYTHONHOME 指向的运行时副本
    │   ├── python3.dll
    │   ├── vcruntime140.dll
    │   ├── vcruntime140_1.dll
    │   ├── Lib/         39.8MB  # stdlib（与根目录重复）
    │   ├── DLLs/        16.8MB  # 扩展 DLL（与根目录重复）
    │   └── site-packages/ 145MB # numpy / sherpa-onnx / llama_cpp 等依赖
    ├── xifeng/           1.3MB  # pipeline.py / asr.py / vad.py / bridge.py ...
    └── .data/                   # 历史遗留数据目录，不该在安装目录（G25）
```

> 冗余：`Lib/` + `DLLs/` 在根目录和 `core/py/` 各一份，约 **57MB** 重复。
> 根目录那份用于 Python 初始化早于 `main()` 时按 exe 目录解析 prefix；
> `core/py/` 那份用于 `prepare_embedded_python()` 设置 `PYTHONHOME` 后的导入。
> 合并成一份是后续优化项。

## 4. 用户数据目录（与安装目录分离）

```text
%LOCALAPPDATA%\Xifeng\
├── config.json                  # 设置唯一真源（原子写、坏文件备份、可手改）
├── xifeng.db                    # 历史与统计（不存设置）
├── xifeng.db-shm / -wal         # SQLite 临时文件
├── xifeng.log                   # 只记长度与 outcome，禁止识别全文
└── models/                      # 统一根 D15；安装器默认不带模型
    ├── asr/sensevoice-small-int8/    # model.int8.onnx + tokens.txt（必需）
    ├── vad/silero_vad.onnx           # 可选
    └── llm/qwen2.5-0.5b-instruct-q4_k_m.gguf  # 纠错已移除，仅历史兼容
```

## 5. 语音处理流程图（0.4.0 当前实现）

```mermaid
flowchart TD
    A["用户按下右 Ctrl"] --> B["钩子状态机置位<br/>无 150ms 观察窗"]
    B --> C["wait_for_press 按下即返回"]
    C --> D["并行：show_overlay + mic.arm/start"]
    D --> E["mic.begin: collecting=true<br/>启动 feeder 线程"]
    E --> F["音频回调：i16 拷入 SPSC 环<br/>禁 IO/锁/日志/推理"]
    F --> G["feeder 每 100ms：下混/重采样<br/>算峰值→LEVEL_FIXED（浮窗轮询）<br/>累积 pending"]
    G --> H{"流式开启?"}
    H -->|"是"| I["每 200ms / 段超 1200ms<br/>切段转写并注入"]
    H -->|"否 默认"| J["只攒音频"]
    I --> K["等松开 / 组合键 / 60s 超时"]
    J --> K
    K --> L{"组合键?"}
    L -->|"是"| M["cancel=true 作废不注入"]
    L -->|"否"| N{"松手?"}
    N -->|"否"| K
    N -->|"是"| O["drain 120ms 尾音"]
    O --> P["end_feed: collecting=false<br/>join feeder → final flush"]
    P --> Q["LEVEL_FIXED=0 + hide_overlay"]
    Q --> R["evaluate_segment(pcm)"]
    R --> S["PyO3 with_gil → np.frombuffer<br/>pipeline.transcribe_audio"]
    S --> T["VAD + trim + has_speech 静音门"]
    T --> U["SenseVoice int8 解码"]
    U --> V{"原始文本为空?"}
    V -->|"是"| W["不注入"]
    V -->|"否"| X["ime_post::process 后处理"]
    X --> Y{"清理后为空?"}
    Y -->|"是"| W
    Y -->|"否"| Z{"有按下时焦点快照?"}
    Z -->|"否"| W
    Z -->|"是"| AA["key_up 热键（带 MAGIC）"]
    AA --> AB["snapshot_focus 焦点校验"]
    AB --> AC["inject_ex：Unicode / VK_RETURN / 剪贴板兜底"]
    AC --> AD{"注入成功?"}
    AD -->|"是"| AE["session_record → xifeng.db"]
    AD -->|"否"| W
    M --> AF["本轮结束"]
    W --> AF
    AE --> AF
```

> **历史 bug**：旧 `wait_for_press` 内层循环等到热键松开才返回，导致
> `mic.begin()`（feeder / 电平 / 识别）全部推迟到松手，表现为"动效松手才动"。
> 现在按下即返回，组合键与松手由 `run()` 的循环处理。

