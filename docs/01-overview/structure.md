# 目录结构与安装包结构

> 口径：**v2 规范化设计（2026-12-11 已裁决，代码待实施）**，见
> `../00-process/single-process-redesign.md` §7/§8。本文是目标态；代码同步完成前，
> 0.4.0 现状仍以 `00-process/single-process-migration.md` 为准。
> 目录用 `tree` 风格，每行注释为「作用」。

---

## 1. 源码仓库（目标态）

```text
Xifeng/
├── AGENTS.md                    # 仓库硬约束与命令入口（唯一根级文档）
├── README.md / CHANGELOG.md
├── pnpm-workspace.yaml / package.json
├── rust-toolchain.toml
├── bump_version.py
│
├── apps/desktop/                # 前端 + Tauri 壳（pnpm 包 @xifeng/desktop）
│   ├── package.json / vite.config.ts / index.html
│   ├── dist/                    # 前端构建产物（frontendDist，不进仓库）
│   ├── scripts/transport-check.mjs
│   ├── src/                     # React 五页 + 浮窗
│   │   ├── main.tsx / App.tsx / index.css
│   │   ├── api/ pages/ components/ hooks/ lib/
│   └── src-tauri/               # 唯一 Cargo 包（唯一进程）
│       ├── Cargo.toml / Cargo.lock
│       ├── build.rs / tauri.conf.json
│       ├── capabilities/ icons/
│       ├── nsis/hooks.nsh       # 安装落点 + 四层资源组装 + DLL 硬链接
│       └── src/
│           ├── main.rs          # setup、PythonEngine::init（关闭 auto-init）、命令注册
│           ├── hotkey.rs        # WH_KEYBOARD_LL；其他/组合键提交；Esc 取消
│           ├── voice.rs         # 会话编排（不含业务规则）
│           ├── capture.rs       # cpal + SPSC + 下混/重采样/电平/200ms 切段
│           ├── python_engine.rs # 唯一 FFI 边界：with_gil / ndarray 只读视图
│           ├── inject.rs        # 焦点快照 + SendInput(UNICODE) + 剪贴板兜底
│           ├── ui.rs            # 主窗 + 浮窗（?window=overlay）
│           ├── tray.rs / autostart.rs
│           ├── commands.rs      # py_call / on_utterance / get_engine_status
│           └── metrics.rs       # e2e / ms_asr / ms_post / ms_inject 打点
│
├── runtime/                     # Python 业务核（uv 项目；安装到 runtime/）
│   ├── pyproject.toml
│   ├── xifeng/
│   │   ├── pipeline.py          # 会话编排入口（9 函数；correct_text 兼容 no-op）
│   │   ├── bootstrap.py         # PYTHONHOME / sys.path / os.add_dll_directory(native)
│   │   ├── hooks.py             # PRE_ASR / POST_ASR Hook 链与注册表
│   │   ├── bridge.py            # np.frombuffer 零拷贝只读视图
│   │   ├── asr.py               # SenseVoice int8（唯一 ASR 实现）
│   │   ├── vad.py               # 唯一 VAD 实现 + trim + has_speech 静音硬门
│   │   ├── postprocess.py       # 唯一文本实现（POST_ASR 终 Hook）
│   │   ├── config.py / settings.py / paths.py
│   │   └── store.py             # SQLite 历史/统计
│   ├── tests/                   # Hook 链 + 单实现回归（原 parity 测试改此）
│   ├── tools/                   # ask_boot / CDP 探针（build_ext.py 已删）
│   ├── packaging/               # 组装 python/ native/ runtime/ resources/ 的脚本
│   ├── fixtures/ .venv/
│   └── legacy/                  # 【不打包】ipc.py / asr_runtime.py / correction.py
│
├── native/                      # 原生 DLL 版本清单（二进制构建期抽取，不入库）
│   ├── versions.json            # sherpa-onnx（llama.cpp 预留，默认不打包）
│   └── README.md
│
├── .staging/                    # 构建暂存（不入库），结构同安装目录
│   ├── xifeng.exe · python311.dll(硬链接)
│   └── python/ native/ runtime/ resources/ models/
│
├── docs/                        # llms.txt + 00-process / 01-overview / 02-guides / ...
└── packages/                    # 预留共享 TS 包
```

**v2 已删除**：顶层 `crates/`（ime-post / ime-vad / ime-py）、根 Cargo workspace、
`xifeng_rs.pyd` 与 `tools/build_ext.py`、`py.rs`、`core/py/`、`core/.data/`。

---

## 2. 源码 → 安装包构建链

```text
runtime/xifeng/*.py ─────────────┐
uv Python 3.11 Lib/DLLs/site-packages ─┼─> .staging/python/
native/versions.json 抽取 DLL ─────────┼─> .staging/native/
runtime/xifeng/（去掉 legacy/）────────┼─> .staging/runtime/
apps/desktop/dist (pnpm build) ────────┼─> .staging/resources/
src-tauri/*.rs + nsis/hooks.nsh ───────┼─> .staging/xifeng.exe
                                       ▼
                      复制出仓库（Low 标签，G24）→ NSIS 静默安装 →
                      D:\Program Files (x86)\Xifeng
```

> `tauri build` 前先杀 `xifeng.exe`（G37：旧壳锁产物 os error 5）。

---

## 3. 安装目录（目标态）

```text
D:\Program Files (x86)\Xifeng\
├── xifeng.exe                   # 唯一进程：Tauri + 链接 python311.dll
├── python311.dll                # 硬链接 → python/python311.dll（PE 加载期解析，单一物理文件）
├── vcruntime140.dll · vcruntime140_1.dll
├── uninstall.exe · EBWebView/
├── python/                      # 嵌入 CPython；PYTHONHOME 指向此处
│   ├── python311.dll · python3.dll
│   ├── DLLs/
│   └── Lib/site-packages/       # numpy / sherpa-onnx（llama_cpp 仅预留，默认不打包）
├── native/                      # 原生 DLL：sherpa-onnx（llama.cpp 预留）
├── runtime/                     # xifeng Python 代码
│   └── xifeng/
│       ├── bootstrap.py · pipeline.py · hooks.py · bridge.py
│       ├── asr.py · vad.py · postprocess.py
│       └── config.py · settings.py · paths.py · store.py
├── resources/                   # Tauri 静态资源（前端 dist）
│   └── index.html · assets/
└── models/                      # 仅离线开箱包（--with-models），默认空
    ├── asr/sensevoice-small-int8/
    └── vad/silero_vad.onnx
```

**加载期约束**：PE 导入表在 `main()` 前解析 `python311.dll`，Windows 只搜 exe 目录/系统目录/PATH，
不搜 `python/`。方案：根目录建硬链接（零字节重复）；备选安装时把 `python\` 加入 PATH（卸载清理）。
`bootstrap.py` 设 `PYTHONHOME=python/`、`sys.path+=runtime/`，并在 `import sherpa_onnx` 前
`os.add_dll_directory(<install>/native)`。关闭 pyo3 auto-init 后根目录不再需要 `Lib/`、`DLLs/`，
消除约 57MB 重复——**未经 `ask_boot` + 安装版实测不得宣称已消除**。

---

## 4. 用户数据目录（与安装目录分离）

```text
%LOCALAPPDATA%\Xifeng\
├── config.json                  # 设置唯一真源（原子写、坏文件备份、可手改）
├── xifeng.db · xifeng.db-wal · xifeng.db-shm
├── xifeng.log                   # 只记长度与 outcome
└── models/                      # 模型统一根（D15）
    ├── asr/sensevoice-small-int8/
    └── vad/silero_vad.onnx
    # 无 llm/（纠错已移除）
```

旧 `VoiceIME` 目录只允许一次性迁移 + 只读兜底；不得把新数据写回去（D21/G43）。

---

## 5. 一次会话流程（v2）

```mermaid
flowchart TD
    A["按下右 Ctrl"] --> B["并行：mic.start 收音 ∥ show_overlay"]
    B --> C["事件循环：其他/组合键、Esc、松手、60s"]
    C --> D{"其他/组合键?"}
    D -->|是| E["结束收音 → 提交"]
    D -->|否| F{"松手?"} -->|是| E
    F -->|否| G{"VAD 开启?"}
    G -->|是| H["PRE_ASR：VAD 门切语音段"] --> J{"流式?"}
    G -->|否| I["PCM 直达（静音硬门常驻）"] --> J
    J -->|是| K["200ms 切段 → ASR 段级注入"] --> C
    J -->|否| C
    E --> M["final flush → PRE_ASR → ASR"]
    M --> N["POST_ASR：术语 → 替换 → postprocess(必经) → 空结果门"]
    N --> Q{"为空/drop?"} -->|是| R["Dropped 不注入"]
    Q -->|否| S["焦点校验 → key_up(MAGIC) → SendInput"]
    S --> T["session_record → xifeng.db + 日志"]
    T --> U["Idle"]
    R --> U
```

> 历史 bug：旧 `wait_for_press` 内层等到松手才返回，动效松手才动；现按下即返回，
> 提交/取消由会话循环处理（组合键语义 v2 改为提交，不再是取消）。
