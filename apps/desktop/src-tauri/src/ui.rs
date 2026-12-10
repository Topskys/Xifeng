//! 浮窗显示/隐藏工具

use tauri::{AppHandle, Emitter, Manager};

pub fn show_overlay(app: &AppHandle, theme: &str) -> bool {
    let Some(w) = app.get_webview_window("overlay") else {
        eprintln!("[overlay] ⚠ 浮窗句柄已丢失");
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