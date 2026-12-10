//! 浮窗显示/隐藏工具

use tauri::{AppHandle, Emitter, Manager};

pub fn show_overlay(app: &AppHandle, theme: &str) -> bool {
    // 浮窗窗口在 setup 后延后 ~600ms 创建（避开 WebView2 双窗口冲突）。
    // 用户在启动后马上按住热键时，这里第一次拿不到句柄；旧版直接返回 false，
    // 于是按住期间浮窗不动、松手后 run() 第二次 show 才出来。等一小会儿即可。
    let mut w = app.get_webview_window("overlay");
    for _ in 0..40 {
        if w.is_some() {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
        w = app.get_webview_window("overlay");
    }
    let Some(w) = w else {
        eprintln!("[overlay] ⚠ 浮窗句柄丢失（已等待 2s）");
        return false;
    };
    
    // 每次重新置顶
    if let Err(e) = w.set_always_on_top(true) {
        eprintln!("[overlay] ⚠ 置顶失败：{e}");
    }
    
    let _ = app.emit("voice://theme", theme);
    
    if let Err(e) = w.show() {
        eprintln!("[overlay] ⚠ show 失败：{e}");
        return false;
    }
    
    match w.is_visible() {
        Ok(true) => {}
        Ok(false) => eprintln!("[overlay] ⚠ show 返回成功但 is_visible=false"),
        Err(e) => eprintln!("[overlay] ⚠ is_visible 查询失败：{e}"),
    }
    true
}

pub fn hide_overlay(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("overlay") {
        if let Err(e) = w.hide() {
            eprintln!("[overlay] ⚠ hide 失败：{e}");
        }
    }
}