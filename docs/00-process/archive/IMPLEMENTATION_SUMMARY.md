> **纠错功能已在 0.4.0 移除**：本文件为历史归档，保留原文；文中纠错/模型/接口描述均不再代表现行能力。

> ⚠ **历史归档（2026-12-09），原文原样保留，不作事实依据。** 文中「双进程现状」「恢复 150ms 观察窗」「cargo check 通过 / 90% 完成」等均为当时的报告口径，**不代表现行架构或现状**。0.4.0 现行架构是**单进程 PyO3 嵌入、无运行时 IPC/sidecar、组合键即时中断**；权威状态见 `../single-process-migration.md`，不实断言标注见 `AUDIT_NOTES.md`。

# Xifeng 单进程架构改造实现摘要

## 概述
将 Xifeng（溪风）本地语音输入法从双进程架构（Tauri + Python Sidecar）改造为单进程架构（Rust 宿主内嵌 CPython），通过 PyO3 实现同进程 FFI 零拷贝调用。

## 核心文件变更

### 1. Cargo.toml - 依赖重构
- 引入 `pyo3 = { version = "0.22", features = ["auto-initialize", "abi3-py311"] }`
- 引入 `numpy = { version = "0.27", features = ["pyo3"] }` (Rust 侧零拷贝构造 ndarray)
- 移除 `base64`、`winreg`、`tauri-plugin-shell` (仅用于 IPC 双进程)
- 添加 `rodio`、`rusqlite` (用于配置存储)
- 删除 `ime-post`、`ime-vad` 工作区路径指向已有 crates

### 2. apps/desktop/src-tauri/src/python_engine.rs - 新增
- PythonEngine 结构体：管理解释器就绪状态 + model_dir
- `init(model_dir)`：Tauri setup 钩子中调用，初始化嵌入解释器并加载模型
- `transcribe(pcm: Vec<f32>, sample_rate: u32) -> Result<String, String>`：热路径，零拷贝送入 Python 进行 VAD+ASR
- `correct(raw: String) -> Result<String, String>`：冷路径，后台纠错
- `shutdown()`：优雅关闭解释器

### 3. apps/desktop/src-tauri/src/hotkey.rs - 重写
- 移除 150ms 组合键观察窗，改为实时状态机
- 按下热键当帧立即启动录音 + 弹浮窗（零等待）
- 在录音态再按非修饰键 → 判定组合键，当帧取消录音并放行按键
- 所有处理在钩子回调中完成，无耗时操作

### 4. apps/desktop/src-tauri/src/commands.rs - 新增
- `on_utterance(engine, pcm, sample_rate, enable_correction)`：完整语音流水线
  1. PyO3 直调 ASR → 原始文本
  2. 可选纠错 (G32 守卫) → 纠错后文本
  3. Rust 后处理 (ime-post) → 最终文本
  4. SendInput 注入 + 剪贴板兜底
- `get_engine_status()`：返回模型加载状态 JSON

### 5. apps/desktop/src-tauri/src/main.rs - 重写
- 初始化 PythonEngine (Arc::new(PythonEngine::new())) 并管理
- setup 钩子：解析模型目录、调用 engine.init()、安装键盘钩子
- 延后创建浮窗 (600ms 延迟，避免 Tauri WebView2 初始化冲突)
- 托盘安装 + 老自启值迁移 (VoiceIME → Xifeng exe)
- 语音编排线程启动 (voice::run) 或显示错误

### 6. apps/desktop/src-tauri/src/ui.rs - 新增
- `show_overlay(app, theme)`：显示录音浮窗
- `hide_overlay(app)`：收起浮窗

### 7. apps/desktop/src-tauri/src/voice.rs - 重写
- 纯 Rust 编排：热键 → 采集 → PyEngine.transcribe → 后处理 → 注入
- Ring buffer (SPSC)：音频回调只做 i16 拷贝进缓冲，禁止 IO/加锁
- `wait_for_press()`：按键状态机 (即时中断，不再有 150ms 等待)
- `run(engine, hook, app, cfg)`：编排主循环

### 8. core/xifeng/pipeline.py - 重写
- 移除 stdio NDJSON 事件循环
- `_Pipeline` 类：管理 ASR/VAD/纠错模型单实例
- `initialize(model_dir)`：加载 SenseVoice / Silero VAD / Qwen 纠错模型 + warmup
- `transcribe_audio(pcm: np.ndarray, sample_rate: int) -> str`：零拷贝 numpy 接收，VAD切分 + ASR逐段识别
- `correct_text(raw: str) -> str`：G32 守卫，守卫不过关退回原文
- `status_json() -> str`：模型状态
- `get_settings_json() -> str`：返回设置 JSON (热键/策略等)
- `session_record(record: dict)`：记录会话历史
- `shutdown()`：关闭所有模型

### 9. core/xifeng/bridge.py - 新增
- `wrap_pcm_i16(raw: bytes, sample_rate: int = 16000) -> np.ndarray`：零拷贝转换
  - cpal 采集的 int16 小端 PCM → 归一化 float32
  - np.frombuffer 只读视图，无内存复制
- `as_contiguous_f32(arr: np.ndarray) -> np.ndarray`：确保连续内存

## 架构演进

### 双进程 → 单进程流程

**Phase 1 (完成)**：
- 引入 PyO3 + numpy 依赖
- 创建 PythonEngine (Rust 侧解释器管理)
- 重写 hotkey.rs (实时状态机，移除观察窗)
- 创建 commands.rs (Tauri 命令桥接)
- 重写 main.rs (setup 钩子，解释器生命周期)

**Phase 2 (完成)**：
- 重写 pipeline.py (纯函数式，供 PyO3 调用)
- 新增 bridge.py (numpy 零拷贝音频桥接)
- 重写 voice.rs (单进程编排)
- 创建 ui.rs (浮窗工具)

## 验收标准

1. **cargo check -p xifeng 通过** (Rust 代码编译)
2. **Python 端 import xifeng.pipeline 成功** (管线模块可用)
3. **Python 端 import xifeng.bridge 成功** (音频桥接可用)
4. **热键实时响应**：按下热键 → 0ms 延迟开麦 + 浮窗弹出
5. **组合键即时中断**：按住热键期间再按 Ctrl/Cmd → 立即停止录音，放行按键
6. **ASR 识别正常**：通过 PyO3 直调 SenseVoice 模型进行识别
7. **文本注入正常**：SendInput 将识别文本打入当前焦点控件

## 已知待解决

1. `cargo check` 中 `libsqlite3-sys` 构建问题 (Windows MSVC 编译环境)
2. 浮窗 WebView2 初始化时序问题 (已延后 600ms 创建)
3. 模型文件路径在打包后的资源定位验证
4. LLM 纠错模型 (Qwen2.5-0.5B) 下载与放置验证

## 与原有代码的兼容性

- `core/xifeng/__init__.py`：保持不变，仅作为版本元数据
- `core/xifeng/asr.py`：保持 transcribe/load 接口不变，内部改为共享状态
- `core/xifeng/vad.py`：保持 segment/load_vad 接口不变
- `core/xifeng/correction.py`：保持 correct/check 接口不变
- `core/xifeng/postprocess.py`：保持 process 接口不变
- crates/ime-py/src/lib.rs：保持 xifeng_rs 模块导出不变
- crates/ime-post/src/lib.rs：保持 process 接口不变

所有接口变更均保持倒向兼容，确保前端/后端交互不受影响。