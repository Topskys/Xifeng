//! Xifeng 桌面壳：Tauri 窗口 + 热键/采集/注入 + 嵌入式 Python 核心（单进程）。
//!
//! 职责边界（单进程架构）：
//! - 壳（Rust）：热键钩子、cpal 采集、SendInput 注入（后处理经 Python Hook）
//!   窗口与托盘；语音编排见 `voice.rs`；
//! - Python 核：ASR 推理，经 PyO3 同进程 FFI 调用（`python_engine.rs`）；
//!   LLM 纠错/改写已移除（0.4.0），不再加载纠错模型。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod autostart;
mod hotkey;
mod inject;
mod python_engine;
mod tray;
mod ui;
mod voice;
mod commands;

use std::sync::Arc;

#[cfg(windows)]
use std::os::windows::ffi::OsStrExt;

use python_engine::{py_to_json, PythonEngine};
use tauri::{Manager, State};

/// 让打包后的嵌入式解释器找到自己那一套 CPython 3.11。
///
/// 开发时 `XIFENG_CORE_DIR` 指向 uv 项目，外部已设好 `PYTHONHOME`，这里直接跳过。
/// v2 安装版把运行时放在 `python/`（PYTHONHOME 指向此）、业务包在 `runtime/`、
/// 原生 DLL 在 `native/`。必须**在第一次 `Python::with_gil` 之前**设好环境变量，
/// 否则 pyo3 会挑到系统里的其它版本（系统 3.13 + cp311 的 numpy → import 失败）。
/// pyo3 已关闭 `auto-initialize`，首次 `with_gil` 发生在 `PythonEngine::init`。
fn prepare_embedded_python(resource: &std::path::Path, core_dir: &std::path::Path) {
    let py = resource.join("python");
    if !py.join("python311.dll").is_file() && !py.join("Lib").is_dir() {
        return; // 开发期：外部（dev-env.cmd）已设好 PYTHONHOME
    }
    let runtime_dir = core_dir.to_path_buf(); // 业务包目录，进 PYTHONPATH
    #[cfg(windows)]
    {
        use windows::Win32::System::LibraryLoader::SetDllDirectoryW;
        use windows::core::PCWSTR;
        let wide: Vec<u16> = py.as_os_str().encode_wide().chain(std::iter::once(0)).collect();
        unsafe {
            let _ = SetDllDirectoryW(PCWSTR(wide.as_ptr()));
        }
    }
    // Tauri 的 resource_dir 可能带 `\\?\` 前缀，CPython 不认，会退回系统 3.13
    // 于是出现 "SRE module mismatch" / numpy cp311 对不上。必须剥掉。
    let plain = py.to_string_lossy().trim_start_matches(r"\\?\").to_string();
    if std::env::var_os("PYTHONHOME").is_none() {
        std::env::set_var("PYTHONHOME", &plain);
    }
    let site = std::path::PathBuf::from(&plain).join("Lib").join("site-packages");
    let mut paths = vec![runtime_dir, site];
    if let Some(old) = std::env::var_os("PYTHONPATH") {
        paths.push(std::path::PathBuf::from(old));
    }
    let joined = std::env::join_paths(paths)
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_default();
    std::env::set_var("PYTHONPATH", &joined);
    // 解释器 DLL 在 python/：PATH 前置保证链接器与 Python 自己都找到 3.11，
    // 不挑到系统 3.13（否则 SRE module mismatch）。
    let old_path = std::env::var_os("PATH").unwrap_or_default();
    let mut paths = vec![std::path::PathBuf::from(&plain)];
    paths.push(std::path::PathBuf::from(old_path));
    if let Ok(p) = std::env::join_paths(paths) {
        std::env::set_var("PATH", p);
    }

    // 方案 C：强制数据目录到 %LOCALAPPDATA%\Xifeng，绕过 Low IL 进程对 Medium 目录的写限制。
    // 必须在 Python 引擎初始化前设好（pipeline 启动时读 IME_DATA_DIR 定位库/日志/配置）。
    // WebView2 的 UDF 不放这里——主窗口与浮窗各自的 Builder 用 .data_directory() 显式指定
    // （见 resolve_webview_data_dir），避免与环境变量的优先级竞争。
    if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        let data_root = std::path::PathBuf::from(local).join("Xifeng");
        std::env::set_var("IME_DATA_DIR", &data_root);
        eprintln!("[shell] 数据目录：{}", data_root.display());
    }

    eprintln!("[shell] 嵌入 Python 运行时：{}", plain);
}

/// 设置热更：前端保存设置后调用，重新从核心读 settings。
/// 改动在**下一次语音会话开始**生效（会话中段换配置没有意义）；
/// 唯一的例外是主题：这里立即广播 `voice://theme`，浮窗随主界面同拍切换。
#[tauri::command]
async fn voice_reload_settings(
    engine: State<'_, std::sync::Arc<PythonEngine>>,
    cfg: State<'_, std::sync::Arc<std::sync::Mutex<voice::VoiceSettings>>>,
    app: tauri::AppHandle,
) -> Result<(), String> {
    let engine = std::sync::Arc::clone(engine.inner());
    let cfg = std::sync::Arc::clone(cfg.inner());
    tauri::async_runtime::spawn_blocking(move || {
        let settings = voice::VoiceSettings::load(&engine);
        use tauri::Emitter;
        let _ = app.emit("voice://theme", settings.theme.as_str());
        *cfg.lock().unwrap() = settings;
        eprintln!("[shell] 设置已热更（下一次语音会话生效；主题已即时广播）");
    })
    .await
    .map_err(|e| format!("设置热更异常：{e}"))?;
    Ok(())
}

/// Python 管理端点返回 JSON 字符串时，把它还原成 serde 对象再交给前端。
/// 非 JSON 字符串（纯文本/错误说明）保持原样，避免误吞信息。
fn unwrap_json_string(v: serde_json::Value) -> serde_json::Value {
    if let serde_json::Value::String(s) = &v {
        let t = s.trim();
        if t.starts_with('{') || t.starts_with('[') {
            if let Ok(parsed) = serde_json::from_str::<serde_json::Value>(t) {
                return parsed;
            }
        }
    }
    v
}

/// feeder 线程写入的当前电平（定点 1/10000）。浮窗用 get_level 轮询，
/// 不依赖 Tauri 事件——实测 feeder 线程 emit 到不了 webview 监听器。
static LEVEL_FIXED: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

#[tauri::command]
fn get_level() -> f64 {
    LEVEL_FIXED.load(std::sync::atomic::Ordering::Relaxed) as f64 / 10000.0
}

/// 引擎是否已完成初始化。纯 Rust 侧状态，不取 GIL——初始化期间也能立刻回答，
/// 前端据此显示"语音引擎加载中"而不是卡在 py_call 上。
#[tauri::command]
fn engine_ready(engine: State<'_, std::sync::Arc<PythonEngine>>) -> bool {
    engine.ready()
}

/// 前端唯一入口：把一次方法调用透传给 Python 核（用于设置/历史/模型等管理接口）。
#[tauri::command]
async fn py_call(
    _engine: State<'_, std::sync::Arc<PythonEngine>>,
    method: String,
    params: Option<serde_json::Value>,
) -> Result<serde_json::Value, String> {
    use pyo3::prelude::*;
    use pyo3::types::PyDict;

    // 初始化在后台线程进行，约需 5–6s（import + 模型加载 + warmup）。
    // 此时若让 py_call 进去拿 GIL，前端会一直挂住；直接回错误让调用方重试。
    if !_engine.ready() {
        return Err("ENGINE_INITIALIZING".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || -> Result<serde_json::Value, String> {
        Python::with_gil(|py| -> PyResult<serde_json::Value> {
            let pipeline = py.import("xifeng.pipeline")?;
            let kwargs = PyDict::new(py);
            if let Some(serde_json::Value::Object(obj)) = params.as_ref() {
                for (k, v) in obj {
                    kwargs.set_item(k, python_engine::json_to_py(py, v)?)?;
                }
            }
            let result = pipeline.call_method(&method, (), Some(&kwargs))?;
            // pipeline 的管理端点统一返回 **JSON 字符串**（config/settings 真源那层
            // 的历史契约）。py_to_json 会把它再 json.dumps 一次，前端就只拿到
            // 字符串，`b.settings.theme` 抛错 → 永远停在"正在连接本地服务"。
            // 这里把这种字符串解回对象；普通字符串/数字原样透传。
            Ok(unwrap_json_string(py_to_json(py, &result)?))
        })
        .map_err(|e| format!("Python 调用失败：{e}"))
    })
    .await
    .map_err(|e| format!("py_call 异常：{e}"))?
}

/// 无边框窗口的拖动：由前端标题栏 mousedown 触发。
#[tauri::command]
fn start_dragging(window: tauri::Window) -> Result<(), String> {
    window.start_dragging().map_err(|e| e.to_string())
}

#[tauri::command]
fn minimize(window: tauri::Window) -> Result<(), String> {
    window.minimize().map_err(|e| e.to_string())
}

#[tauri::command]
fn toggle_maximize(window: tauri::Window) -> Result<bool, String> {
    let maxed = window.is_maximized().map_err(|e| e.to_string())?;
    if maxed {
        window.unmaximize().map_err(|e| e.to_string())?;
    } else {
        window.maximize().map_err(|e| e.to_string())?;
    }
    Ok(!maxed)
}

#[tauri::command]
fn is_maximized(window: tauri::Window) -> Result<bool, String> {
    window.is_maximized().map_err(|e| e.to_string())
}

#[tauri::command]
fn close(window: tauri::Window) -> Result<(), String> {
    window.close().map_err(|e| e.to_string())
}

/// 合成按键驱动 e2e（仅沙箱验证用）：给真实钩子喂 Ctrl 按下/松开。
///
/// - `tap`：单击一次（按下→150ms→松开，作为双击的第一击）
/// - `down`/`up`：按住/松开（双击的第二击长按用 CDP 时序自己控制）
/// 事件走真实 WH_KEYBOARD_LL 链路（SendInput 不带 MAGIC），验得完整。
/// e2e 后门（tap|down|up|inject）：**只在 debug 或 `--features e2e` 构建可用**
/// （P2-③ 门控，收正式安装器的攻击面——release 产物里该命令显式报错）。
/// 便携 e2e 壳需 `cargo build --release --features e2e`。
#[cfg(any(debug_assertions, feature = "e2e"))]
#[tauri::command]
async fn voice_test(mode: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || match mode.as_str() {
        "tap" => {
            voice::send_ctrl(true);
            std::thread::sleep(std::time::Duration::from_millis(150));
            voice::send_ctrl(false);
            Ok(())
        }
        "down" => {
            voice::send_ctrl(true);
            Ok(())
        }
        "up" => {
            voice::send_ctrl(false);
            Ok(())
        }
        // 注入 smoke：把固定文本打到当前焦点（e2e 里焦点=壳自己的 webview）。
        // 同时验证 G20：注入事件带 MAGIC，自家钩子不把它当用户按键。
        "inject" => {
            let res = voice::test_inject("测试注入 e2e");
            eprintln!(
                "[voice] inject smoke：outcome={} strategy={}",
                res.outcome.as_str(),
                res.strategy
            );
            Ok(())
        }
        m => Err(format!("未知 voice_test 模式：{m}（tap|down|up|inject）")),
    })
    .await
    .map_err(|e| format!("voice_test 异常：{e}"))?
}

/// 正式（release 无 e2e）构建里的占位：显式报错，绝不静默。
#[cfg(not(any(debug_assertions, feature = "e2e")))]
#[tauri::command]
async fn voice_test(mode: String) -> Result<(), String> {
    let _ = mode;
    Err("voice_test 仅在 debug 或 e2e 构建可用（正式安装器不带此命令）".into())
}

/// 浮窗位置：主显示器底部居中（Win10/11 任务栏上方）。
pub(crate) fn overlay_position(app: &tauri::AppHandle) -> (f64, f64) {
    match app.primary_monitor().ok().flatten() {
        Some(m) => {
            let scale = m.scale_factor();
            let w = m.size().width as f64 / scale;
            let h = m.size().height as f64 / scale;
            ((w - 304.0) / 2.0, h - 130.0)
        }
        None => (200.0, 600.0),
    }
}

/// 录音浮窗：屏幕底部居中的小胶囊（304×36 逻辑像素），前端按
/// `?window=overlay` 渲染精简页（音量条），录音会话中由编排器 show/hide。
pub(crate) fn build_overlay(app: &tauri::AppHandle) -> Result<(), String> {
    let (x, y) = overlay_position(app);

    tauri::WebviewWindowBuilder::new(
        app,
        "overlay",
        tauri::WebviewUrl::App("index.html?window=overlay".into()),
    )
    .title("Xifeng 录音")
    .decorations(false)
    .transparent(true)
    .shadow(false)
    .always_on_top(true)
    .skip_taskbar(true)
    .resizable(false)
    .focused(false)
    // MUST：WS_EX_NOACTIVATE。会话开始时浮窗在焦点快照**之前** show（消延迟），
    // 不加这个 show 可能激活窗口、抢走目标应用焦点 → 注入校验恒失败。
    .focusable(false)
    .visible(false)
    .inner_size(304.0, 36.0)
    .position(x, y)
    // 与主窗口共用同一 WebView2 用户数据目录（同一 WebContext），否则浮窗会退回
    // 默认 UDF（exe 同级），在安装目录再造一层 EBWebView。
    .data_directory(resolve_webview_data_dir())
    .build()
    .map_err(|e| e.to_string())?;
    Ok(())
}

/// Python 业务包（含 `xifeng/pipeline.py`）的位置：环境变量优先，其次随包资源，
/// 最后才是开发期的 exe 同级 `runtime/`。v2 安装布局为 `runtime/`（旧 `core/` 已改名）。
fn resolve_core_dir(resource: &std::path::Path) -> String {
    if let Some(dir) = std::env::var_os("XIFENG_CORE_DIR") {
        return std::path::PathBuf::from(dir).to_string_lossy().to_string();
    }
    let packaged = resource.join("runtime");
    if packaged.join("xifeng").join("pipeline.py").is_file() {
        return packaged.to_string_lossy().to_string();
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            let dev = parent.join("runtime");
            if dev.join("xifeng").join("pipeline.py").is_file() {
                return dev.to_string_lossy().to_string();
            }
        }
    }
    packaged.to_string_lossy().to_string()
}

/// 模型统一根（D15）：`%LOCALAPPDATA%\Xifeng\models`，可用
/// `XIFENG_MODELS_DIR` 覆盖；安装器扁平结构退回 `resource_dir/models`。
/// 注意这里只读模型，不往里写用户数据。
fn resolve_model_dir(resource: &std::path::Path) -> String {
    if let Some(dir) = std::env::var_os("XIFENG_MODELS_DIR") {
        return std::path::PathBuf::from(dir).to_string_lossy().to_string();
    }
    // pipeline.initialize 会在根下探测 sensevoice/ 子目录与 silero/vad、qwen/llm，
    // 这里的候选顺序与它一致（统一根优先，打包资源兜底）。
    let mut candidates: Vec<std::path::PathBuf> = Vec::new();
    if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        candidates.push(std::path::PathBuf::from(local).join("Xifeng").join("models"));
    }
    candidates.push(resource.join("models"));
    candidates.push(resource.join("core").join("models"));
    if let Some(parent) = resource.parent() {
        candidates.push(parent.join("resources").join("models"));
    }
    for dir in candidates {
        if dir.is_dir() {
            return dir.to_string_lossy().to_string();
        }
    }
    resource.join("models").to_string_lossy().to_string()
}

/// WebView2 用户数据目录：`%LOCALAPPDATA%\Xifeng\EBWebView`。
///
/// 注意 WebView2 的语义是「传入的是**父目录**，真正 profile 落在其下的 `EBWebView` 子目录」
/// ——实测传 `…\Xifeng\EBWebView\data` 会得到 `…\data\EBWebView`（多套一层）。
/// 所以这里传 `%LOCALAPPDATA%\Xifeng`，最终 profile 才是干净的 `…\Xifeng\EBWebView`。
///
/// 安装目录若在 Low 完整性标签下（G24），写入受限，不能把 UDF 放 exe 同级；
/// 统一放用户数据区，且主窗口与浮窗共用同一路径（Tauri 按 data_directory 分 WebContext，
/// 相同路径才会复用同一个 WebView2 环境，不会在安装目录再造一层 `EBWebView`）。
fn resolve_webview_data_dir() -> std::path::PathBuf {
    let dir = if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        std::path::PathBuf::from(local).join("Xifeng")
    } else {
        std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|d| d.to_path_buf()))
            .unwrap_or_else(|| std::path::PathBuf::from("."))
    };
    let _ = std::fs::create_dir_all(&dir);
    dir
}

fn main() {
    // WebView2 用户数据目录由各窗口 Builder 的 .data_directory() 显式指定（见
    // resolve_webview_data_dir），这里不再设置 WEBVIEW2_USER_DATA_FOLDER 环境变量，
    // 避免与环境变量覆盖参数时的时序/优先级竞争。

    let engine = std::sync::Arc::new(PythonEngine::new());
    let hook = hotkey::install();

    let app = tauri::Builder::default()
        .manage(Arc::clone(&engine))
        .manage(Arc::clone(&hook))
        .invoke_handler(tauri::generate_handler![
            py_call,
            voice_test,
            get_level,
            engine_ready,
            voice_reload_settings,
            autostart::autostart_cmd,
            commands::on_utterance,
            commands::get_engine_status,
            start_dragging,
            minimize,
            toggle_maximize,
            is_maximized,
            close
        ])
        // 主窗口 × 不退出：隐藏到托盘（语音触发链要常驻后台）
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" {
                    let _ = window.hide();
                    api.prevent_close();
                }
            }
        })
        .setup({
            let engine = std::sync::Arc::clone(&engine);
            let hook = std::sync::Arc::clone(&hook);
            move |app| {
                // core 包路径 + 模型统一根（D15）。模型只加载，不往仓库写。
                let resource = app.path().resource_dir()?;
                let core_dir = resolve_core_dir(&resource);
                let model_dir = resolve_model_dir(&resource);
                prepare_embedded_python(&resource, std::path::Path::new(&core_dir));

                // 显式创建主窗口，指定 WebView2 用户数据目录到 %LOCALAPPDATA%\Xifeng\EBWebView\data
                // 这比环境变量更可靠，彻底避免安装目录双层 EBWebView
                tauri::WebviewWindowBuilder::new(
                    app.handle(),
                    "main",
                    tauri::WebviewUrl::App("/".into()),
                )
                .title("溪风")
                .inner_size(1280.0, 820.0)
                .min_inner_size(900.0, 600.0)
                .resizable(true)
                .center()
                .decorations(false)
                .transparent(false)
                .shadow(true)
                .theme(Some(tauri::Theme::Light))
                .data_directory(resolve_webview_data_dir())
                .build()?;

                // 初始化嵌入式解释器（首次加载 SenseVoice / Silero + warmup，约 5–6s）。
                // 放到后台线程：主窗口/托盘先起来（~1.5s），前端用 engine_ready 轮询，
                // 加载期间 py_call 直接回 ENGINE_INITIALIZING，不再让 UI 卡住。
                // 模型缺失时只降级报错，不阻断 UI / 托盘 / 设置（无模型不识别）。
                {
                    let engine = std::sync::Arc::clone(&engine);
                    let core_dir = core_dir.clone();
                    let model_dir = model_dir.clone();
                    std::thread::Builder::new()
                        .name("python-init".into())
                        .spawn(move || {
                            match engine.init(&core_dir, model_dir) {
                                Ok(()) => eprintln!("[shell] Python 引擎就绪"),
                                Err(e) => eprintln!(
                                    "[shell] ⚠ Python 引擎初始化失败：{e}（语音不可用，界面仍可用）"
                                ),
                            }
                        })
                        .ok();
                }

                // 录音浮窗（D16：webview 浮窗，Tk 截图模糊方案退役）：
                // 无边框、透明、置顶、不进任务栏，初始隐藏，录音会话中 show/hide。
                // 延后创建：setup 阶段连建两个 WebView2 会撞 0x800700AA（资源占用，
                // 环境未初始化完），等主窗口环境就绪后再建（Tauri 已知问题）。
                {
                    let app = app.handle().clone();
                    std::thread::spawn(move || {
                        std::thread::sleep(std::time::Duration::from_millis(600));
                        let _ = app.run_on_main_thread({
                            let app = app.clone();
                            move || {
                                if let Err(e) = build_overlay(&app) {
                                    eprintln!("[shell] 浮窗创建失败：{e}");
                                }
                            }
                        });
                    });
                }

                // 托盘两项：显示主界面 / 退出
                eprintln!("[shell] setup：安装托盘…");
                if let Err(e) = tray::install(app.handle()) {
                    eprintln!("[shell] 托盘安装失败：{e}");
                }
                eprintln!("[shell] setup：托盘就绪");

                // 老自启值迁移
                match autostart::migrate_legacy() {
                    Ok(Some(old)) => eprintln!("[shell] 已迁移旧版自启项 → 壳 exe（旧值：{old}）"),
                    Ok(None) => {}
                    Err(e) => eprintln!("[shell] ⚠ 旧版自启项迁移失败：{e}（可在设置里手动重开自启）"),
                }

                // 热键采集与语音编排迁入壳
                if hook.active() {
                    let app = app.handle().clone();
                    let hook = std::sync::Arc::clone(&hook);
                    // 设置共享格：voice::run 首次装载；voice_reload_settings 热更
                    let cfg = std::sync::Arc::new(std::sync::Mutex::new(voice::VoiceSettings::load(&engine)));
                    app.manage(std::sync::Arc::clone(&cfg));
                    let spawned = std::thread::Builder::new()
                        .name("voice-orchestrator".into())
                        .spawn(move || voice::run(std::sync::Arc::clone(&engine), hook, app, cfg));
                    if let Err(e) = spawned {
                        eprintln!("[shell] 起语音编排线程失败：{e}（语音功能不可用）");
                    }
                } else {
                    eprintln!(
                        "[shell] 键盘钩子装不上（error={}），语音功能不可用；\
                         需管理员/安全软件排查（G21/G24）",
                        hook.error()
                    );
                }
                Ok(())
            }
        })
        .build(tauri::generate_context!())
        .expect("Tauri 初始化失败");

    app.run(move |_app, event| match event {
        tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit => {
            _app.state::<std::sync::Arc<PythonEngine>>().shutdown();
        }
        _ => {}
    });
}