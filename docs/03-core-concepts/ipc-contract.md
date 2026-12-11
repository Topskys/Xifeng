# PyO3 调用契约 + 遗留 IPC 兼容层

> 状态：**现行契约为 `xifeng.pipeline` 的 PyO3 同进程调用**（0.4.0）。
> 本文前半部分是运行时契约，后半部分的 stdio NDJSON 方法表**仅 CLI/测试用，运行时不走**。
> 改接口先改这里，Rust（`python_engine.rs` / `main.rs` / `commands.rs`）与 Python（`pipeline.py`）同步后再提交。

## 1. 运行时：PyO3 同进程调用

### 传输与边界

- `PythonEngine::init`（`apps/desktop/src-tauri/src/python_engine.rs`）在 Tauri `setup` 阶段
  把 core 包目录插到 `sys.path[0]`，`py.import("xifeng.pipeline")` 后调用 `initialize(model_dir)`；
  模型常驻、启动 warmup 一次。
- 热路径：`PythonEngine::transcribe(pcm: Vec<i16>, sample_rate)` 先把 i16 LE 编码成 bytes
  （纯 Rust，拿 GIL 之前完成），`numpy.frombuffer(bytes, "<i2")` 得到**零拷贝只读视图**
  （等价于 `bridge.wrap_pcm_i16`），再调用 `pipeline.transcribe_audio(view, sample_rate)`。
  `transcribe_audio` 接受 ndarray，**不做 `.tobytes()` 整段复制**。
- 管理路径：Tauri 命令 `py_call(method, params)` 在 `spawn_blocking` 内 `Python::with_gil`，
  按方法名 `pipeline.call_method(method, (), Some(kwargs))`，返回值经 `json.dumps` 转 JSON。
  这是 webview → Rust → Python 的**同进程**派发，不是 stdio NDJSON。
- GIL 纪律：PyO3 调用期间必须持 GIL；真正让出 GIL 的范围由 numpy / sherpa-onnx
  等 C 扩展自己释放。禁止 `allow_threads(with_gil(...))` 这种等于没释放的写法。
- 推理 MUST 在独立线程（`spawn_blocking` 或 voice 喂送线程），绝不在音频回调里调用。

### 主表：`xifeng.pipeline` 的 9 个函数

| 函数签名 | 返回类型 | 责任 |
|---|---|---|
| `initialize(model_dir: str) -> None` | `None` | 单例 `_pipeline` 初始化：校验非空路径；从 config.json 取语言/线程/ITN（G22 显式合法 zh/en/ja/ko/yue）；加载 ASR/Silero VAD，warmup 一次；打开 `Store(paths.db_path())`。模型常驻，重复调用直接返回 |
| `transcribe_audio(pcm: np.ndarray, sample_rate: int) -> str` | `str`（原始文本，可为空串） | 校验 `sample_rate` 正整数；`_coerce_pcm` 把 ndarray/bytes 统一成连续 i16（bytes 走 zero-copy 视图）；`prepare_pcm`（VAD + 首尾裁剪）后 `asr.transcribe`；**ndarray 直传，无 `.tobytes()`**；只记长度/耗时/outcome，不记文本 |
| `correct_text(raw: str) -> str` | `str`（原样返回） | **已移除纠错**（0.4.0）：恒等 no-op，仅兼容旧调用方，不再加载模型、不再读历史或提示词 |
| `get_engine_status() -> str` | `str`（JSON） | `status_json` 的别名，设计文档五主接口之一；含 `ready`/`asr`/`vad`/`language`/`threads`/`use_itn`/`model_dir`/`init_error` |
| `update_config(config_json: str \| dict) -> str` | `str`（JSON） | 合并写入 `config.json`（原子写 + 坏文件备份），随后 `_apply_config` 热更：构造参数（语言/线程/模型目录/ITN）变了才重建 recognizer；返回 `{"ok": true, ...settings}` |
| `status_json() -> str` | `str`（JSON） | 引擎状态查询（兼容别名，被 `get_engine_status` 复用）；失败时 Rust 侧显式给出 `{"ready":false}`，不假装可用 |
| `get_settings_json() -> str` | `str`（JSON） | 从 config.json 读设置，并覆盖为当前实际生效的 `language`/`threads`/`use_itn`；前端设置页经 `py_call` 取用 |
| `session_record(record: dict) -> dict` | **`dict`**（不是 JSON 字符串） | 记账：复用 `AsrRuntime.session_record` 的校验/隐私语义；只接受白名单字段；`store_text=false` 时不写文本；DB/参数异常返回 `{"id": -1, "error": ...}`，绝不抛出影响已完成的注入 |
| `shutdown() -> None` | `None` | 关闭 ASR/VAD/历史库，释放常驻实例；Rust 侧再把 `ready` 置 false |

补充入口（不计入 9 个主函数）：

- `set_language(language: str) -> str`：G22 等价路径——显式校验、写 config.json、重建 recognizer，
  返回 `{"ok": true, "language": ..., "reloaded": true}`；非法值显式报错，绝不静默忽略。
- 管理接口仍由 `pipeline.py` 暴露供 `py_call` 派发：`bootstrap`、`stats`、`history`、
  `history_delete`、`settings_save`、`settings_reset`、`theme`、`models_use`、`models_find`、
  `models_add`、`models_download_start/status/cancel`、`autostart`、`prune`、`open`、
  `check_update`、`asr_stream_cancel`（单进程下返回 `managed_by="shell"`）。
  它们经 `webgui.Api` 复用同一份管理逻辑；**不是 stdio NDJSON 方法表**。

### 跨语言不变量

1. **零拷贝语义**：Rust i16 bytes → `np.frombuffer("<i2")` 只读视图 → `transcribe_audio(ndarray)`；
   无 base64、无 JSON 音频字段、无 `.tobytes()` 整段复制。
2. **设置单一真源**：`%LOCALAPPDATA%\Xifeng\config.json`（原子写、坏文件备份）；
   DB 走 `paths.db_path()` → `%LOCALAPPDATA%\Xifeng\xifeng.db`。禁止写回 SQLite `settings` 表。
3. **后处理归属（v2）**：ASR 只出原文；POST_ASR Hook 链在 Python 侧执行，
   `postprocess` 是不可禁用终 Hook；`crates/ime-post` 与 parity 已废止；
   空结果不注入，换行用 `VK_RETURN`。
4. **无纠错路径**：LLM 纠错/改写已于 0.4.0 移除；`correct_text` 恒等返回原文。
   v2：注入文本经 POST_ASR Hook（术语/替换 + `postprocess` 终 Hook），纠错仅限确定性规则。
5. **注入纪律**：注入前 `snapshot_focus()` 校验焦点仍在快照窗口；提权目标显式失败；
   剪贴板兜底恢复原内容；日志只记长度/耗时/outcome。
6. **语言显式**：zh/en/ja/ko/yue；换语言重建 recognizer。

## 2. 遗留 stdio NDJSON（**仅 CLI/测试用，运行时不走**）

> ⚠ 以下章节描述 0.3.0 及以前的**遗留兼容层**。0.4.0 运行时**不再** spawn
> `Xifeng-Core.exe`、不再有 stdio NDJSON 管道。`core/xifeng/ipc.py`、
> `asr_runtime.py`、`run_spike.py --ipc` 与相关 pytest 仍在（422 passed），
> 用于 CLI/测试与旧行为对照；**不要据此宣称现行架构是双进程**。
> `apps/desktop/src-tauri/src/py.rs` 也遗留未接入 `main.rs`，不参与运行。

### 遗留传输

- `python run_spike.py --ipc --db <path>`：stdin/stdout 行分隔 JSON（NDJSON），UTF-8 无 BOM。
- stdout 是协议专用通道，Python 侧日志 MUST 走 stderr。
- 请求 `{"id":1,"method":"bootstrap","params":{}}`；
  响应 `{"id":1,"ok":true,"result":{"version":"0.3.0",...}}` / `{"id":1,"ok":false,"error":"..."}`。
- 通知（无 id）：`ready`、`log`、`voice://level`、`voice://stream/segment`、
  `voice://stream/end`、`voice://stream/cancelled`、`python-exit`、`python-ready`。

### 遗留管理/运行时方法表（历史，仅兼容路径）

| 类别 | method | 参数 / 返回（摘要） |
|---|---|---|
| 管理 | `bootstrap` / `stats` / `history` / `history_delete` / `settings_save` / `settings_reset` / `theme` / `models_use` / `models_find` / `models_add` / `models_download_start/status/cancel` / `autostart` / `prune` / `open` / `check_update` / `shutdown` | 与 `webgui.Api` 一一对应；与现运行时的 `py_call` 派发同名同参 |
| 运行时 | `asr_begin` / `asr_feed` / `asr_end` / `asr_cancel` | `asr_feed` 收 16kHz 单声道 i16 LE 裸字节（base64），缓冲上限 60s；`asr_end` 返回 `{text, chars, ms}` 原始文本 |
| 流式 | `asr_stream_begin` / `asr_stream_feed` / `asr_stream_end` / `asr_stream_cancel` | `FEED_INTERVAL_MS=100ms`；`STREAM_EVAL_EVERY_FRAMES=200ms`；收段 4 窗≈128ms、合并 100ms、未闭合段 1200ms 强制切分（参数未变，见 G47） |
| 其他 | `correct` / `session_record` / `set_language` | `correct` 为旧纠错兼容字段（0.4.0 起恒等 no-op，不再加载模型）；`session_record` 写一条历史；`set_language` 显式校验并重建 recognizer |

遗留生命周期：spawn Python → 等 `ready`（30s）→ `bootstrap` → 退出前 `shutdown` + `kill` 兜底。
运行时生命周期：Tauri `setup` → `PythonEngine::init` → 直接函数调用 → `RunEvent::Exit` 时 `shutdown()`。

## 3. 版本历史

| 版本 | 变更 |
|---|---|
| 0.1.0 | 初版 NDJSON（14 个稳定方法） |
| 0.2.0 | D16 运行时方法 7 个 + 设置热更 + 语言切换 |
| 0.3.0 | 流式 4 方法 + 模型下载 4 方法 + `models_add`/`models_find`，方法表共 18 + 11 = 29 个 |
| **0.4.0** | **运行时改为 PyO3 同进程调用 `xifeng.pipeline`（本文 §1）；NDJSON 降为 CLI/测试兼容层（§2）；无运行时 IPC、无 sidecar；LLM 纠错移除，`correct_text`/`correct` 恒等兼容** |
