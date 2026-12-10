//! Tauri 命令桥：前端管理接口 + 一次完整 utterance 的直调入口。
//!
//! 与 PTT 编排共用同一套硬约束：必经后处理、纠错守卫、焦点快照校验、
//! 空结果不注入、日志只记长度/outcome。

use std::sync::Arc;

use tauri::State;

use crate::inject::{inject_ex, snapshot_focus};
use crate::python_engine::PythonEngine;
use crate::voice::{self, correction_acceptable};

/// 前端显式调用的一次识别 + 注入（PTT 链路由 voice.rs 驱动，不走这里）。
#[tauri::command]
pub async fn on_utterance(
    engine: State<'_, Arc<PythonEngine>>,
    pcm: Vec<i16>,
    sample_rate: u32,
    enable_correction: bool,
) -> Result<String, String> {
    let engine = Arc::clone(engine.inner());
    tauri::async_runtime::spawn_blocking(move || -> Result<String, String> {
        let raw = engine.transcribe(pcm, sample_rate)?;
        if raw.is_empty() {
            return Ok(String::new());
        }

        let settings = voice::VoiceSettings::load(&engine);
        let mut text = raw.clone();
        if enable_correction {
            if let Ok(corrected) = engine.correct(raw.clone()) {
                if corrected != raw && correction_acceptable(&raw, &corrected) {
                    text = corrected;
                }
            }
        }

        let Some(cleaned) = ime_post::process(&text, &settings.post_cfg) else {
            return Ok(String::new());
        };
        if cleaned.is_empty() {
            return Ok(String::new());
        }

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
