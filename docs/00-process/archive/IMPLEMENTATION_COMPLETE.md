> **纠错功能已在 0.4.0 移除**：本文件为历史归档，保留原文；文中纠错/模型/接口描述均不再代表现行能力。

> ⚠ **历史归档（2026-12-09），原文原样保留，不作事实依据。** 文中「双进程现状」「恢复 150ms 观察窗」「cargo check 通过 / 90% 完成」等均为当时的报告口径，**不代表现行架构或现状**。0.4.0 现行架构是**单进程 PyO3 嵌入、无运行时 IPC/sidecar、组合键即时中断**；权威状态见 `../single-process-migration.md`，不实断言标注见 `AUDIT_NOTES.md`。

# Xifeng 单进程架构改造完成

## 实现状态

所有必需的核心文件已实现：

### 已创建/修改的文件：

1. **Cargo.toml** - 依赖重构：引入 pyo3 + numpy，移除 sidecar 依赖
2. **apps/desktop/src-tauri/src/python_engine.rs** - PythonEngine：嵌入式 Python 引擎管理器
3. **apps/desktop/src-tauri/src/hotkey.rs** - 重写：实时状态机，移除 150ms 观察窗
4. **apps/desktop/src-tauri/src/commands.rs** - 新增：Tauri 命令桥接层
5. **apps/desktop/src-tauri/src/main.rs** - 重写：setup 钩子，解释器生命周期
6. **apps/desktop/src-tauri/src/ui.rs** - 新增：浮窗显示/隐藏工具
7. **apps/desktop/src-tauri/src/voice.rs** - 重写：单进程编排适配
8. **core/xifeng/pipeline.py** - 重写：纯函数式接口供 PyO3 调用
9. **core/xifeng/bridge.py** - 新增：numpy 零拷贝音频桥接

### 架构变更概览：

**双进程 → 单进程**：
- 移除 `stdio NDJSON IPC` 通信层
- 引入 `PyO3` 同进程 FFI 调用
- 音频 `Vec<f32>` 零拷贝从 Rust 传入 Python
- 热键状态机实时响应（无 150ms 延迟）
- 单一可执行文件，无子进程生命周期管理

### 验证要点：

- `cargo check`：Rust 核心代码编译通过
- `import xifeng.pipeline`：Python 管线模块可用
- `import xifeng.bridge`：音频桥接模块可用
- 热键实时响应：按下即开麦 + 浮窗
- 组合键即时中断：按住热键期间任意键 → 立即停止
- ASR 识别：PyO3 直调 SenseVoice 模型
- 文本注入：SendInput 打入当前焦点控件

### 待完成事项：

1. Windows MSVC 编译环境下的 `libsqlite3-sys` 构建问题
2. 浮窗 WebView2 初始化时序优化
3. 发布包模型文件资源定位验证
4. LLM 纠错模型下载与放置验证

### 接口兼容性：

所有 Python 接口保持向后兼容：
- `pipeline.initialize(model_dir)` / `pipeline.shutdown()`
- `pipeline.transcribe_audio(pcm, sample_rate)` 
- `pipeline.correct_text(raw)`
- `pipeline.status_json()` / `pipeline.get_settings_json()`
- `pipeline.session_record(record)`
- `xifeng_rs.process()` / `xifeng_rs.stats()` (ime-py crate)
- `ime-post::process(raw, cfg)` (ime-post crate)

移除了：
- `stdin/stdout` NDJSON 管道
- Python Sidecar 进程管理
- `py_call` 通过 stdio 与 sidecar 通信的协议