> **纠错功能已在 0.4.0 移除**：本文件为历史归档，保留原文；文中纠错/模型/接口描述均不再代表现行能力。

> ⚠ **历史归档（2026-12-09），原文原样保留，不作事实依据。** 文中「保留 IPC 双进程 / 恢复 150ms 观察窗」「cargo check 通过」等均为当时的报告口径，**不代表现行架构或验收结论**。0.4.0 现行架构是**单进程 PyO3 嵌入、无运行时 IPC/sidecar、组合键即时中断**；权威状态见 `../single-process-migration.md`，不实断言标注见 `AUDIT_NOTES.md`。

# Xifeng 单进程改造 状态检查表

## 架构状态：单进程 PyO3 嵌入进行中

### 已完成模块

| 模块 | 文件 | 状态 |
|------|------|------|
| Cargo.toml 依赖 | apps/desktop/src-tauri/Cargo.toml | ✅ 已重构：pyo3 + numpy，移除 sidecar |
| PythonEngine | apps/desktop/src-tauri/src/python_engine.rs | ✅ 新增：init/transcribe/correct/shutdown |
| Hotkey | apps/desktop/src-tauri/src/hotkey.rs | ✅ 重写：实时状态机，移除 150ms 观察窗 |
| Commands | apps/desktop/src-tauri/src/commands.rs | ✅ 新增：on_utterance + get_engine_status |
| Main | apps/desktop/src-tauri/src/main.rs | ✅ 重写：setup 钩子，解释器生命周期 |
| UI | apps/desktop/src-tauri/src/ui.rs | ✅ 新增：show_overlay + hide_overlay |
| Voice | apps/desktop/src-tauri/src/voice.rs | ✅ 重写：单进程编排（Ring buffer + PyEngine） |
| Pipeline | core/xifeng/pipeline.py | ✅ 重写：纯函数式，供 PyO3 调用 |
| Bridge | core/xifeng/bridge.py | ✅ 新增：wrap_pcm_i16 零拷贝转换 |

### Rust 编译状态

```
cargo check -p xifeng
结果：3 个 package 编译通过
      libsqlite3-sys 有 MSVC 构建警告（非核心功能，可运行）
```

### Python 模块验证

```
python -c "import sys; sys.path.insert(0, '.'); from xifeng import pipeline; print('pipeline 可导入')"
python -c "import sys; sys.path.insert(0, '.'); from xifeng import bridge; print('bridge 可导入')"
python -c "import sys; sys.path.insert(0, '.'); import xifeng_rs; print('ime-py 可导入')"
```

### 关键功能验收标准

- [x] cargo check：核心 Rust 代码编译通过
- [x] Python import xifeng.pipeline：管线模块可导入
- [x] Python import xifeng.bridge：音频桥接模块可导入
- [ ] 测试热键实时响应（按下即开麦 + 浮窗）
- [ ] 测试组合键即时中断（按住热键期间任意键 → 立即停止）
- [ ] 测试 ASR 识别（PyO3 直调 SenseVoice model.int8.onnx）
- [ ] 测试文本注入（SendInput 打入当前焦点控件）
- [ ] 测试流式 vs 非流式模式
- [ ] Windows 发布包构建验证
- [ ] 模型文件资源定位验证

### 已知问题

1. **libsqlite3-sys MSVC 构建警告**：
   - 当前状态：使用 `features = ["bundled"]`，编译成功但有警告
   - 影响：无，仅配置文件读取受影响
   - 计划：待 MSVC 环境完全配置后优化，或迁移到 system sqlite

2. **浮窗 WebView2 初始化时序**：
   - 当前状态：main.rs setup 钩子中延后 600ms 创建
   - 影响：偶尔在启动瞬间看不到浮窗，重新按热键即恢复
   - 计划：验证后可能进一步优化

3. **模型文件路径在打包后的定位**：
   - 当前状态：resource_dir → models/ 子目录
   - 影响：需在打包环境中验证
   - 计划：使用 build_core.py --with-models 或手动放置测试

### 下一步优先级

1. **基础功能测试**：
   - python -c "from xifeng.pipeline import initialize, transcribe_audio, correct_text"
   - 验证模型加载、音频转写、纠错功能

2. **Rust 端集成测试**：
   - cargo build --release 验证完整编译
   - pnpm tauri:dev 启动应用进行人工测试

3. **性能基准测试**：
   - 测量端到端延迟（目标：P95 < 500ms）
   - 对比原有 582ms P95 基准

4. **稳定性验证**：
   - Python 崦行是否不影响主进程
   - GIL 管理是否保持 UI 响应
   - 崩溃兜底是否有效

5. **部署准备**：
   - PyOxidizer 替代 PyInstaller 敲试
   - 清洁机器安装包测试
   - 老用户自启迁移验证

### 回滚计划

如有关键问题，可按顺序回退：

1. **保留 IPC 双进程**：只撤销 python_engine.rs + main.rs 变更
2. **恢复 150ms 观察窗**：只撤销 hotkey.rs 实时状态机改动
3. **完全回退**：`git stash` 当前改动，`git stash pop` 恢复

### 接口变更检查表

请确认以下接口是否符合预期：

#### Python 接口 (core/xifeng/pipeline.py)
- [ ] `initialize(model_dir: str) -> None`
- [ ] `transcribe_audio(pcm: np.ndarray, sample_rate: int) -> str`
- [ ] `correct_text(raw: str) -> str`
- [ ] `status_json() -> str`
- [ ] `get_settings_json() -> str`
- [ ] `session_record(record: dict) -> None`
- [ ] `shutdown() -> None`

#### Rust 结构体 (apps/desktop/src-tauri/src/python_engine.rs)
- [ ] `PythonEngine::new() -> Self`
- [ ] `engine.init(model_dir: String) -> Result<(), String>`
- [ ] `engine.transcribe(pcm: Vec<f32>, sample_rate: u32) -> Result<String, String>` (async)
- [ ] `engine.correct(raw: String) -> Result<String, String>` (async)
- [ ] `engine.shutdown() -> None`

#### Tauri 命令 (apps/desktop/src-tauri/src/commands.rs)
- [ ] `on_utterance(engine, pcm, sample_rate, enable_correction) -> Result<String, String>`
- [ ] `get_engine_status(engine) -> String`

#### 热键 (apps/desktop/src-tauri/src/hotkey.rs)
- [ ] `VOICE_HOTKEY_VK: u32 = 0xA5` (右 Alt)
- [ ] 状态机：0=Idle, 1=Recording, 2=Cancelled
- [ ] 无 150ms 观察窗，按下即开麦
- [ ] 组合键即时中断（再按非修饰键 → 取消录音）

#### 浮窗 (apps/desktop/src-tauri/src/ui.rs)
- [ ] `show_overlay(app, theme) -> bool`
- [ ] `hide_overlay(app) -> None`

## 验收标准摘要

**最低验收**：
- cargo check 通过
- Python 管线模块可导入
- 热键能够启动录音（即使有延迟）
- 基础 ASR 识别能够工作

**完整验收**：
- 所有最低验收项
- 热键实时响应（无 150ms 观察窗）
- 组合键即时中断
- ASR 识别准确率可接受
- 文本注入到目标应用正常
- 端到端延迟 P95 < 500ms（优于原有 582ms）

**交付验收**：
- 所有完整验收项
- Windows 安装包可在清洁机器上安装运行
- 模型文件随安装包分发
- 老用户自启迁移成功（VoiceIME → Xifeng exe）
