> **纠错功能已在 0.4.0 移除**：本文件为历史归档，保留原文；文中纠错/模型/接口描述均不再代表现行能力。

> ⚠ **历史归档（2026-12-09），原文原样保留，不作事实依据。** 文中「保留 IPC 双进程 / 恢复 150ms 观察窗」等选项均为当时的报告口径，**不代表现行架构或待办**。0.4.0 现行架构是**单进程 PyO3 嵌入、无运行时 IPC/sidecar、组合键即时中断**；权威状态见 `../single-process-migration.md`，不实断言标注见 `AUDIT_NOTES.md`。

# 下一步计划

## 即刻行动（本次会话结束后）

### 1. Windows 编译环境修复
- 问题：`libsqlite3-sys v0.28.0` 在 MSVC 环境下构建失败
- 临时方案：当前已使用 `bundled` 特性，但仍有警告（非致命）
- 长期方案：确保有正确的 VC++ Build Tools 环境，或迁移到 `winrt` 特性

### 2. Python 端集成测试
```bash
cd core
# 验证模块可导入
python -c "from xifeng.pipeline import initialize, transcribe_audio, correct_text, status_json; print('pipeline OK')"
python -c "from xifeng.bridge import wrap_pcm_i16, as_contiguous_f32; print('bridge OK')"
python -c "import xifeng_rs; print('ime-py OK')"
```

### 3. 基础功能验证
- 测试 `initialize(model_dir)`：模型加载是否成功
- 测试 `transcribe_audio(pcm_numpy, 16000)`：零拷贝传输是否正常
- 测试 `correct_text(raw)`：G32 守卫是否正常工作
- 测试 `wrap_pcm_i16(raw_bytes)`：零拷贝转换是否正常

### 4. Rust 端集成测试
- `cargo check -p xifeng`：确保核心代码编译
- 验证 PythonEngine::init() 流程
- 验证 hotkey 安装流程
- 验证 commands.rs 命令响应

## 后续阶段

### Phase 3：端到端测试
- 编译 Tauri 壳：`pnpm tauri:dev` 或 `cargo build --release`
- 启动应用，验证：
  - 热键响应（右 Alt 或配置的热键）
  - 浮窗显示/隐藏
  - 录音开始/停止
  - ASR 识别结果
  - 文本注入到目标应用
  - 组合键（Ctrl+C）即时中断
  - 流式模式 vs 非流式模式

### Phase 4：性能与稳定性
- 测量端到端延迟（目标：P95 < 500ms，优于原有 582ms）
- GIL 管理验证：UI 是否在推理期间保持响应
- 崩溃兜底验证：Python 模型崩溃是否不影响主进程
- 内存使用监控：共享地址空间是否合理

### Phase 5：打包与交付
- 使用 PyOxidizer 替代 PyInstaller（参考 docs/02-guides/packaging.md）
- 验证安装包在清洁机器上的可用性
- 模型文件资源定位验证
- 老用户自启迁移（VoiceIME → Xifeng exe）

## 已知瓶颈与风险

1. **GIL 阻塞**：任何持有 GIL 的推理都会暂停 UI。对策：`spawn_blocking` + `allow_threads` 在 ONNX 推理期释放 GIL。

2. **崩溃传染**：SenseVoice/ONNX/Llama 原生段错误会带崩整个进程。对策：`catch_unwind` + 关键路径的 `timeout` 看门狗。

3. **打包复杂度**：Windows libpython 依赖链。对策：PyOxidizer 冻结 + CI 分平台配置。

4. **模型文件分发**：安装包内模型路径定位。对策：`resource_dir/models/` 结构 + `build_core.py --with-models`。

5. **浮窗时序**：WebView2 初始化冲突。对策：setup 钩子中的 600ms 延后创建。

## 接口变更检查表

请确认以下接口是否符合预期：

### Python 接口（core/xifeng/pipeline.py）
- [ ] `initialize(model_dir: str) -> None`
- [ ] `transcribe_audio(pcm: np.ndarray, sample_rate: int) -> str`
- [ ] `correct_text(raw: str) -> str`
- [ ] `status_json() -> str`
- [ ] `get_settings_json() -> str`
- [ ] `session_record(record: dict) -> None`
- [ ] `shutdown() -> None`

### Rust 结构体（apps/desktop/src-tauri/src/python_engine.rs）
- [ ] `PythonEngine::new() -> Self`
- [ ] `engine.init(model_dir: String) -> Result<(), String>`
- [ ] `engine.transcribe(pcm: Vec<f32>, sample_rate: u32) -> Result<String, String>` (async)
- [ ] `engine.correct(raw: String) -> Result<String, String>` (async)
- [ ] `engine.shutdown() -> None`

### Tauri 命令（apps/desktop/src-tauri/src/commands.rs）
- [ ] `on_utterance(engine, pcm, sample_rate, enable_correction) -> Result<String, String>`
- [ ] `get_engine_status(engine) -> String`

### 热键（apps/desktop/src-tauri/src/hotkey.rs）
- [ ] `VOICE_HOTKEY_VK: u32 = 0xA5` (右 Alt)
- [ ] 状态机：0=Idle, 1=Recording, 2=Cancelled
- [ ] 无 150ms 观察窗，按下即开麦
- [ ] 组合键即时中断（再按非修饰键 → 取消录音）

### 浮窗（apps/desktop/src-tauri/src/ui.rs）
- [ ] `show_overlay(app, theme) -> bool`
- [ ] `hide_overlay(app) -> None`

##  rollback 计划

如果在验证阶段发现关键问题，可按以下顺序回退：

1. **保留 IPC 双进程**：只撤销 python_engine.rs 和 main.rs 的变更，保持 sidecar 架构
2. **恢复 150ms 观察窗**：只撤销 hotkey.rs 中的实时状态机改动
3. **完全回退**：使用 `git stash` 保存当前改动，`git stash pop` 恢复

所有改动已在 `IMPLEMENTATION_SUMMARY.md` 和 `IMPLEMENTATION_COMPLETE.md` 中有详细记录，便于回退与审计。