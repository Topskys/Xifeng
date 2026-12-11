//! Tauri 命令桥：前端管理接口 + 一次完整 utterance 的直调入口。
//!
//! 与 PTT 编排共用同一套硬约束：必经后处理、焦点快照校验、
//! 空结果不注入、日志只记长度/outcome。

use std::sync::Arc;

use tauri::State;

use crate::inject::{inject_ex, snapshot_focus};
use crate::python_engine::PythonEngine;
use crate::voice;

/// 前端显式调用的一次识别 + 注入（PTT 链路由 voice.rs 驱动，不走这里）。
#[tauri::command]
pub async fn on_utterance(
    engine: State<'_, Arc<PythonEngine>>,
    pcm: Vec<i16>,
    sample_rate: u32,
) -> Result<String, String> {
    let engine = Arc::clone(engine.inner());
    tauri::async_runtime::spawn_blocking(move || -> Result<String, String> {
        let raw = engine.transcribe(pcm, sample_rate)?;
        if raw.is_empty() {
            return Ok(String::new());
        }

        let settings = voice::VoiceSettings::load(&engine);
        // LLM 纠错已移除（0.4.0）。v2：文本走 Python POST_ASR Hook 链。
        let cleaned = match engine.postprocess_text(&raw, &settings.settings_json) {
            Ok(text) if !text.is_empty() => text,
            _ => return Ok(String::new()),
        };

        let Some(snap) = snapshot_focus() else {
            return Err("没有前台窗口，拒绝注入".into());
        };
        for &vk in &settings.vks {
            crate::inject::key_up(vk as u16);
        }
        let res = inject_ex(&cleaned, Some(&snap), &settings.inject_cfg);
        eprintln!(
            "[commands] 注入 outcome={} strategy={} len={}",
            res.outcome.as_str(),
            res.strategy,
            cleaned.chars().count()
        );
        Ok(cleaned)
    })
    .await
    .map_err(|e| format!("on_utterance 异常：{e}"))?
}

#[tauri::command]
pub fn get_engine_status(engine: State<'_, Arc<PythonEngine>>) -> String {
    engine.status_json()
}
