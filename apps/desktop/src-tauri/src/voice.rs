//! 语音会话编排器：热键 → cpal 按需采集 → PyO3 直调推理 → 后处理 → 注入。
//!
//! 硬约束落点：
//! - 音频回调只把样本拷进 SPSC 环形缓冲，无 IO/日志/加锁/推理；
//! - 不录音时不占麦：默认按下热键才 `Mic::start()`，松开 drain 后关闭；
//! - 注入前抬热键（流式修饰键会把 Unicode 变成快捷键）、校验焦点快照；
//! - 纠错输出必须过守卫；空结果不注入；日志只记长度/outcome。
//!
//! 已提交的流式时序保持不变：喂送窗口 100ms，评估间隔 200ms，
//! 单段上限 1200ms（与 Python 侧 STREAM_END_FRAMES / MAX_SEGMENT_MS 对齐）。

use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter};

use crate::hotkey::{self, Hook, VK_ESCAPE};
use crate::inject::{
    inject_ex, snapshot_focus, FocusSnapshot, InjectConfig, InjectOutcome, InjectResult,
};
use crate::python_engine::PythonEngine;

const MAX_SECONDS: u64 = 60;
const DRAIN_MS: u64 = 120;
const SAMPLE_RATE: u32 = 16000;
const FEED_INTERVAL_MS: u64 = 100;
const STREAM_EVAL_MS: u64 = 200;
const STREAM_MAX_SEGMENT_MS: u64 = 1200;

// ---------------------------------------------------------------- 无锁环形缓冲

/// SPSC 环形缓冲（音频回调写、喂送线程读）；回调里只有原子游标读写。
pub struct Ring {
    cells: Box<[AtomicU16]>,
    cap: usize,
    head: AtomicUsize,
    tail: AtomicUsize,
    dropped: AtomicU64,
}

impl Ring {
    pub fn new(cap: usize) -> Self {
        Self {
            cells: (0..cap).map(|_| AtomicU16::new(0)).collect(),
            cap,
            head: AtomicUsize::new(0),
            tail: AtomicUsize::new(0),
            dropped: AtomicU64::new(0),
        }
    }

    pub fn push(&self, s: i16) {
        let head = self.head.load(Ordering::Relaxed);
        let tail = self.tail.load(Ordering::Acquire);
        if head - tail >= self.cap {
            self.dropped.fetch_add(1, Ordering::Relaxed);
            return;
        }
        self.cells[head % self.cap].store(s as u16, Ordering::Relaxed);
        self.head.store(head + 1, Ordering::Release);
    }

    pub fn drain(&self, max: usize, out: &mut Vec<i16>) {
        let head = self.head.load(Ordering::Acquire);
        let mut tail = self.tail.load(Ordering::Relaxed);
        let n = (head - tail).min(max);
        for _ in 0..n {
            out.push(self.cells[tail % self.cap].load(Ordering::Relaxed) as i16);
            tail += 1;
        }
        self.tail.store(tail, Ordering::Release);
    }

    fn clear(&self) {
        let head = self.head.load(Ordering::Acquire);
        self.tail.store(head, Ordering::Release);
    }

    fn reset_dropped(&self) {
        self.dropped.store(0, Ordering::Relaxed);
    }

    #[allow(dead_code)]
    fn dropped_count(&self) -> u64 {
        self.dropped.load(Ordering::Relaxed)
    }
}

// ---------------------------------------------------------------- 会话统计

#[derive(Default)]
struct StreamStats {
    segments: u64,
    chars: u64,
    ms_asr: u64,
    ms_post: u64,
    ms_inject: u64,
    fixes: u64,
    injected: bool,
    strategy: &'static str,
    raw: String,
    cleaned_stage: String,
    cleaned: String,
}

impl StreamStats {
    #[allow(clippy::too_many_arguments)]
    fn record_segment(
        &mut self,
        raw_text: &str,
        cleaned: &str,
        final_text: &str,
        seg_ms: u64,
        ms_post: u64,
        inject_ms: u64,
        fixes: u64,
        res: &InjectResult,
    ) {
        self.raw.push_str(raw_text);
        self.cleaned_stage.push_str(cleaned);
        self.cleaned.push_str(final_text);
        self.segments += 1;
        self.chars += final_text.chars().count() as u64;
        self.ms_asr += seg_ms;
        self.ms_post += ms_post;
        self.ms_inject += inject_ms;
        self.fixes += fixes;
        self.strategy = res.strategy;
        if res.outcome == InjectOutcome::Injected {
            self.injected = true;
        }
    }
}

// ---------------------------------------------------------------- G32 守卫

/// 纠错输出的 Rust 侧守卫（Python 侧 `correction.check` 是基准；这里做保守复核）。
/// 删词 / 大改 / 解释性输出一律丢弃，宁可漏改（G32）。
pub fn correction_acceptable(raw: &str, corrected: &str) -> bool {
    let raw = raw.trim();
    let corrected = corrected.trim();
    if corrected.is_empty() {
        return false;
    }
    const EXPLAIN: [&str; 7] = ["```", "<text>", "</text>", "解释:", "修改:", "翻译:", "原文:"];
    if EXPLAIN.iter().any(|p| corrected.contains(p)) {
        return false;
    }
    if corrected.contains('\n') && !raw.contains('\n') {
        return false;
    }
    let r = raw.chars().count();
    let c = corrected.chars().count();
    if c > r.saturating_mul(3).max(64) + 8 {
        return false;
    }
    // 丢字超过 20% 视为删词/大改；允许极小幅度的去空格与漏字补全。
    if r > 0 && c * 100 < r * 80 {
        return false;
    }
    true
}

// ---------------------------------------------------------------- 采集

struct Mic {
    ring: Arc<Ring>,
    stream: Mutex<Option<cpal::Stream>>,
    collecting: Arc<AtomicBool>,
    capturing: Arc<AtomicBool>,
    feeder: Mutex<Option<std::thread::JoinHandle<()>>>,
    native_rate: u32,
    native_channels: usize,
    stream_errors: Arc<AtomicU64>,
    stream_stats: Arc<Mutex<StreamStats>>,
}

impl Mic {
    /// 按需开流：只在按下热键后调用；回调只拷贝样本入环。
    fn start(&mut self) -> Result<(), String> {
        use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};

        let device = cpal::default_host()
            .default_input_device()
            .ok_or("找不到默认麦克风设备")?;
        let cfg = device
            .default_input_config()
            .map_err(|e| format!("读麦克风默认格式失败：{e}"))?;
        self.native_rate = cfg.sample_rate().0;
        self.native_channels = cfg.channels() as usize;

        self.ring = Arc::new(Ring::new(
            self.native_rate as usize * self.native_channels * 65,
        ));

        let ring = Arc::clone(&self.ring);
        let capturing = Arc::clone(&self.capturing);
        let stream_errors = Arc::clone(&self.stream_errors);
        let err = move |_e| {
            stream_errors.fetch_add(1, Ordering::Relaxed);
        };

        let stream = match cfg.sample_format() {
            cpal::SampleFormat::I16 => device.build_input_stream(
                &cfg.config(),
                move |d: &[i16], _| {
                    if !capturing.load(Ordering::Relaxed) {
                        return;
                    }
                    for &s in d {
                        ring.push(s)
                    }
                },
                err,
                None,
            ),
            cpal::SampleFormat::F32 => device.build_input_stream(
                &cfg.config(),
                move |d: &[f32], _| {
                    if !capturing.load(Ordering::Relaxed) {
                        return;
                    }
                    for &s in d {
                        ring.push((s.clamp(-1.0, 1.0) * 32767.0) as i16);
                    }
                },
                err,
                None,
            ),
            cpal::SampleFormat::U16 => device.build_input_stream(
                &cfg.config(),
                move |d: &[u16], _| {
                    if !capturing.load(Ordering::Relaxed) {
                        return;
                    }
                    for &s in d {
                        ring.push((s as i32 - 32768) as i16);
                    }
                },
                err,
                None,
            ),
            f => return Err(format!("不支持的麦克风采样格式：{f:?}")),
        }
        .map_err(|e| format!("打开麦克风失败：{e}"))?;

        stream.play().map_err(|e| format!("启动麦克风失败：{e}"))?;
        *self.stream.lock().unwrap() = Some(stream);
        Ok(())
    }

    fn begin(
        &mut self,
        engine: &Arc<PythonEngine>,
        app: &AppHandle,
        streaming: bool,
        post_cfg: ime_post::PostConfig,
        inject_cfg: InjectConfig,
        model_correct: bool,
        hotkey_vks: Vec<u32>,
        focus: Option<FocusSnapshot>,
        cancel: Arc<AtomicBool>,
    ) {
        self.collecting.store(true, Ordering::SeqCst);
        *self.stream_stats.lock().unwrap() = StreamStats::default();
        let handle = spawn_feeder(
            Arc::clone(&self.ring),
            Arc::clone(&self.collecting),
            cancel,
            self.native_rate,
            self.native_channels,
            Arc::clone(engine),
            app.clone(),
            streaming,
            post_cfg,
            inject_cfg,
            model_correct,
            hotkey_vks,
            focus,
            Arc::clone(&self.stream_stats),
        );
        *self.feeder.lock().unwrap() = Some(handle);
    }

    fn arm(&mut self) {
        self.ring.clear();
        self.ring.reset_dropped();
        self.capturing.store(true, Ordering::SeqCst);
    }

    fn disarm(&mut self) {
        self.capturing.store(false, Ordering::SeqCst);
    }

    fn end_feed(&mut self) {
        self.disarm();
        self.collecting.store(false, Ordering::SeqCst);
        if let Some(h) = self.feeder.lock().unwrap().take() {
            let _ = h.join();
        }
    }

    #[allow(dead_code)]
    fn end(&mut self) {
        self.end_feed();
        self.stop_stream();
    }

    fn running(&self) -> bool {
        self.stream.lock().unwrap().is_some()
    }

    fn stop_stream(&mut self) {
        let stream = self.stream.lock().unwrap().take();
        drop(stream);
    }
}

fn new_mic() -> Mic {
    Mic {
        ring: Arc::new(Ring::new(SAMPLE_RATE as usize * 65)),
        stream: Mutex::new(None),
        collecting: Arc::new(AtomicBool::new(false)),
        capturing: Arc::new(AtomicBool::new(false)),
        feeder: Mutex::new(None),
        native_rate: SAMPLE_RATE,
        native_channels: 1,
        stream_errors: Arc::new(AtomicU64::new(0)),
        stream_stats: Arc::new(Mutex::new(StreamStats::default())),
    }
}

// ---------------------------------------------------------------- 重采样

struct Resampler {
    step: f64,
    t: f64,
    prev: f32,
    channels: usize,
}

impl Resampler {
    fn new(rate: u32, channels: usize) -> Self {
        Self {
            step: rate as f64 / SAMPLE_RATE as f64,
            t: 0.0,
            prev: 0.0,
            channels,
        }
    }

    fn feed(&mut self, interleaved: &[i16], out: &mut Vec<i16>) {
        let ch = self.channels.max(1);
        let frames = interleaved.len() / ch;
        if frames == 0 {
            return;
        }
        let mono: Vec<f32> = (0..frames)
            .map(|f| {
                let mut acc = 0i32;
                for c in 0..ch {
                    acc += interleaved[f * ch + c] as i32;
                }
                acc as f32 / ch as f32
            })
            .collect();

        let n = mono.len();
        while self.t <= n as f64 {
            let j = self.t.floor() as usize;
            let frac = (self.t - j as f64) as f32;
            let a = if j == 0 { self.prev } else { mono[j - 1] };
            let b = if j == n { mono[n - 1] } else { mono[j] };
            let v = a + (b - a) * frac;
            out.push(v.clamp(-32767.0, 32767.0).round() as i16);
            self.t += self.step;
        }
        self.t -= n as f64;
        self.prev = mono[n - 1];
    }
}

// ---------------------------------------------------------------- 喂送线程

/// 一段音频 → 后处理 → 守卫 → 注入；返回是否真的注入了。
#[allow(clippy::too_many_arguments)]
fn evaluate_segment(
    engine: &PythonEngine,
    pcm: &[i16],
    post_cfg: &ime_post::PostConfig,
    inject_cfg: &InjectConfig,
    model_correct: bool,
    hotkey_vks: &[u32],
    focus: Option<&FocusSnapshot>,
    stats: &Mutex<StreamStats>,
) -> bool {
    let t0 = Instant::now();
    let raw_text = match engine.transcribe(pcm.to_vec(), SAMPLE_RATE) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("[voice] transcribe 失败：{e}");
            return false;
        }
    };
    let ms_asr = t0.elapsed().as_millis() as u64;
    if raw_text.is_empty() {
        return false;
    }

    let t_post0 = Instant::now();
    let Some(cleaned) = ime_post::process(&raw_text, post_cfg) else {
        return false;
    };
    if cleaned.is_empty() {
        return false;
    }
    let mut final_text = cleaned.clone();
    let mut fixes = 0u64;

    if model_correct {
        match engine.correct(cleaned.clone()) {
            Ok(corrected) if corrected != cleaned && correction_acceptable(&cleaned, &corrected) => {
                let normalized = ime_post::normalize(&corrected, post_cfg);
                final_text = ime_post::final_check(&normalized).unwrap_or(normalized);
                fixes = 1;
            }
            Ok(_) => {}
            Err(e) => eprintln!("[voice] correct 失败：{e}"),
        }
    }
    if final_text.is_empty() {
        return false;
    }
    let ms_post = t_post0.elapsed().as_millis() as u64;

    // 快照缺失时禁用注入：不能在没有"按下时焦点"的情况下声称焦点校验通过。
    let Some(snap) = focus else {
        eprintln!("[voice] 焦点快照缺失，跳过注入 len={}", final_text.chars().count());
        return false;
    };

    // 已提交的流式修复：注入前抬热键，避免 Ctrl/Shift 把注入文本变成快捷键。
    for &vk in hotkey_vks {
        crate::inject::key_up(vk as u16);
    }

    let snap_focus = snapshot_focus();
    let t_inj0 = Instant::now();
    let res = inject_ex(&final_text, Some(snap), inject_cfg);
    let inject_ms = t_inj0.elapsed().as_millis() as u64;
    // 日志只记长度和 outcome，禁止记识别文本全文。
    eprintln!(
        "[voice] 注入 outcome={} strategy={} len={} snap_hwnd=0x{:x} now_hwnd=0x{:x}",
        res.outcome.as_str(),
        res.strategy,
        final_text.chars().count(),
        snap.hwnd,
        snap_focus.as_ref().map(|s| s.hwnd).unwrap_or(0)
    );

    stats.lock().unwrap().record_segment(
        &raw_text,
        &cleaned,
        &final_text,
        ms_asr,
        ms_post,
        inject_ms,
        fixes,
        &res,
    );
    res.outcome == InjectOutcome::Injected
}

#[allow(clippy::too_many_arguments)]
fn spawn_feeder(
    ring: Arc<Ring>,
    collecting: Arc<AtomicBool>,
    cancel: Arc<AtomicBool>,
    rate: u32,
    channels: usize,
    engine: Arc<PythonEngine>,
    app: AppHandle,
    streaming: bool,
    post_cfg: ime_post::PostConfig,
    inject_cfg: InjectConfig,
    model_correct: bool,
    hotkey_vks: Vec<u32>,
    focus: Option<FocusSnapshot>,
    stats: Arc<Mutex<StreamStats>>,
) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        let mut rs = Resampler::new(rate, channels);
        let mut raw: Vec<i16> = Vec::new();
        let mut resampled: Vec<i16> = Vec::new();
        let mut pending: Vec<i16> = Vec::new();
        let interval = Duration::from_millis(FEED_INTERVAL_MS);
        let eval_every = Duration::from_millis(STREAM_EVAL_MS);
        let max_segment = SAMPLE_RATE as usize * STREAM_MAX_SEGMENT_MS as usize / 1000;
        let mut last_eval = Instant::now();

        loop {
            if cancel.load(Ordering::SeqCst) {
                break;
            }
            let window = Instant::now();
            raw.clear();
            ring.drain(rate as usize * channels / 2, &mut raw);

            if raw.is_empty() {
                if !collecting.load(Ordering::SeqCst) {
                    // 尾段：drain 结束后统一收口，非流式在这里做唯一一次识别。
                    if !pending.is_empty() && !cancel.load(Ordering::SeqCst) {
                        evaluate_segment(
                            &engine, &pending, &post_cfg, &inject_cfg, model_correct,
                            &hotkey_vks, focus.as_ref(), &stats,
                        );
                    }
                    break;
                }
                std::thread::sleep(interval);
                continue;
            }

            resampled.clear();
            rs.feed(&raw, &mut resampled);
            if resampled.is_empty() {
                continue;
            }
            pending.extend_from_slice(&resampled);

            // 音量指示（10ms 窗峰值），不在音频回调里做。
            if collecting.load(Ordering::SeqCst) {
                const WIN: usize = 160;
                let mut peak = 0.0f64;
                for chunk in resampled.chunks(WIN) {
                    let acc: f64 = chunk.iter().map(|&s| {
                        let v = s as f64 / 32768.0;
                        v * v
                    }).sum();
                    let r = (acc / chunk.len() as f64).sqrt();
                    if r > peak {
                        peak = r;
                    }
                }
                let _ = app.emit("voice://level", peak.min(1.0));
            }

            let final_flush = !collecting.load(Ordering::SeqCst);
            let due = streaming
                && (last_eval.elapsed() >= eval_every || pending.len() >= max_segment);
            if (due || final_flush) && !pending.is_empty() {
                if !cancel.load(Ordering::SeqCst) {
                    evaluate_segment(
                        &engine, &pending, &post_cfg, &inject_cfg, model_correct,
                        &hotkey_vks, focus.as_ref(), &stats,
                    );
                }
                pending.clear();
                last_eval = Instant::now();
            }

            let spent = window.elapsed();
            if spent < interval {
                std::thread::sleep(interval - spent);
            }
        }
    })
}

// ---------------------------------------------------------------- 编排器

fn wait_for_press(
    hook: &Arc<Hook>,
    vks: &[u32],
    mic: &mut Mic,
    app: &AppHandle,
    theme: &str,
    resident_mic: bool,
) -> Option<(Instant, Option<FocusSnapshot>)> {
    let poll = Duration::from_millis(hotkey::POLL_MS);
    loop {
        // 状态机从空闲开始；旧会话的组合键标志不能带进来。
        hook.reset_state();
        while !hook.pressed(vks) {
            let _ = hook.drain_presses();
            std::thread::sleep(poll);
        }
        let t_down = Instant::now();
        eprintln!("[voice] 检测到热键按下 vks={vks:?}");
        mic.arm();

        // 弹窗与开流并行：观察窗一过就 show()，不串行等 mic.start()。
        // popup.join() 回传的组合键判定必须采纳（G42）。
        let popup = {
            let hook = Arc::clone(hook);
            let vks = vks.to_vec();
            let app = app.clone();
            let theme = theme.to_string();
            std::thread::spawn(move || -> (bool, bool) {
                let shown = crate::ui::show_overlay(&app, &theme);
                let combo = hook.combo() || !hook.down_except(&vks).is_empty();
                (shown, combo)
            })
        };

        if !mic.running() {
            if let Err(e) = mic.start() {
                eprintln!("[voice] {e}");
            }
        }

        let mut combo = hook.combo();
        loop {
            // drain_presses 是 take 语义：这里消费，popup 线程只读 down_except。
            let fresh = hook.drain_presses();
            if fresh.iter().any(|vk| !vks.contains(vk) && *vk != VK_ESCAPE) {
                combo = true;
            }
            if combo || hook.combo() || !hook.down_except(vks).is_empty() {
                combo = true;
                break;
            }
            // 松开是正常 PTT 的结束信号：跳出内层观察即可，下面不再因为
            // "已松手"而作废（run() 的循环会继续 drain 尾音并收尾）。
            if !hook.pressed(vks) {
                break;
            }
            std::thread::sleep(poll);
        }
        let (popup_shown, popup_combo) = popup.join().unwrap_or((false, true));
        if !combo && !popup_combo {
            // 焦点快照在开麦/弹窗之后、注入之前取；注入前还会再次校验。
            return Some((t_down, snapshot_focus()));
        }

        // 组合键（或观察期内已松手）：静默作废，丢弃这段音频。
        eprintln!(
            "[voice] 会话作废：combo={combo} popup_combo={popup_combo} still_down={}",
            hook.pressed(vks)
        );
        while hook.pressed(vks) {
            std::thread::sleep(poll);
        }
        mic.disarm();
        if !resident_mic {
            mic.stop_stream();
        }
        if popup_shown {
            crate::ui::hide_overlay(app);
        }
    }
}

#[derive(Clone)]
pub struct VoiceSettings {
    pub vks: Vec<u32>,
    pub inject_cfg: InjectConfig,
    pub post_cfg: ime_post::PostConfig,
    pub model_correct: bool,
    pub resident_mic: bool,
    pub streaming_enabled: bool,
    pub theme: String,
}

impl VoiceSettings {
    pub fn load(engine: &PythonEngine) -> Self {
        let settings = engine.settings_json().ok();
        let value = settings.as_ref();
        let get_str = |key: &str| -> Option<&str> {
            value.and_then(|v| v.get(key)).and_then(|v| v.as_str())
        };
        let get_bool = |key: &str| -> Option<bool> {
            value.and_then(|v| v.get(key)).and_then(|v| v.as_bool())
        };
        let get_u64 = |key: &str| -> Option<u64> {
            value.and_then(|v| v.get(key)).and_then(|v| v.as_u64())
        };

        if settings.is_some() {
            eprintln!("[voice] 设置已加载");
        } else {
            eprintln!("[voice] ⚠ 设置加载失败，全部按默认值");
        }

        let key = get_str("hotkey")
            .map(hotkey::KeyPreset::parse)
            .unwrap_or(hotkey::KEY_RCTRL);
        let inject_cfg = InjectConfig {
            strategy: crate::inject::InjectStrategy::parse(
                get_str("inject_strategy").unwrap_or("auto"),
            ),
            restore_focus: get_bool("restore_focus").unwrap_or(false),
            clipboard_restore_ms: get_u64("clipboard_restore_ms").unwrap_or(500),
            ..InjectConfig::default()
        };
        let post_cfg = ime_post::PostConfig {
            filler_level: get_str("filler_level")
                .map(ime_post::FillerLevel::parse)
                .unwrap_or_default(),
            final_punct: get_str("final_punct")
                .map(ime_post::FinalPunct::parse)
                .unwrap_or_default(),
            space_between_cjk_latin: get_bool("space_between_cjk_latin").unwrap_or(true),
            ..ime_post::PostConfig::default()
        };
        let theme_raw = get_str("theme").unwrap_or("dark").trim().to_ascii_lowercase();
        let theme = if theme_raw == "light" { "light" } else { "dark" }.to_string();

        Self {
            vks: key.vks().to_vec(),
            inject_cfg,
            post_cfg,
            model_correct: get_bool("model_correct").unwrap_or(false),
            resident_mic: get_bool("resident_mic").unwrap_or(false),
            streaming_enabled: get_bool("streaming_enabled").unwrap_or(false),
            theme,
        }
    }
}

pub fn run(
    engine: Arc<PythonEngine>,
    hook: Arc<Hook>,
    app: AppHandle,
    cfg: Arc<Mutex<VoiceSettings>>,
) {
    eprintln!("[voice] 编排线程启动");
    {
        let mut slot = cfg.lock().unwrap();
        *slot = VoiceSettings::load(&engine);
        let s = &*slot;
        eprintln!(
            "[voice] 按住热键说话，松开输入；Esc 取消；{} \
             （热键按键={:?} 策略={:?} 填充词={:?} 纠错={} 流式={}）",
            if s.resident_mic { "常驻麦克风" } else { "按需开麦" },
            s.vks, s.inject_cfg.strategy, s.post_cfg.filler_level,
            if s.model_correct { "开" } else { "关" },
            if s.streaming_enabled { "开" } else { "关" }
        );
    }
    if !hook.active() {
        eprintln!("[voice] ⚠ 键盘钩子未就绪");
        return;
    }

    let mut mic = new_mic();
    let mut resident = cfg.lock().unwrap().resident_mic;
    if resident {
        match mic.start() {
            Ok(()) => eprintln!("[mic] 常驻流已就绪"),
            Err(e) => eprintln!("[mic] ⚠ 常驻流启动失败（{e}），退回按需开麦"),
        }
    }

    loop {
        let (vks, inject_cfg, post_cfg, model_correct, theme, resident_mic, streaming_enabled) = {
            let s = cfg.lock().unwrap();
            (
                s.vks.clone(),
                s.inject_cfg.clone(),
                s.post_cfg.clone(),
                s.model_correct,
                s.theme.clone(),
                s.resident_mic,
                s.streaming_enabled,
            )
        };
        hook.set_hotkey_vks(&vks);

        if resident_mic != resident {
            resident = resident_mic;
            if resident {
                if mic.running() {
                    eprintln!("[mic] 已切到常驻（流已在跑）");
                } else if let Err(e) = mic.start() {
                    eprintln!("[mic] ⚠ 切常驻失败（{e}），本次仍按需开麦");
                }
            } else {
                mic.stop_stream();
                eprintln!("[mic] 已切回按需开麦");
            }
        }

        let Some((t_press, snap)) =
            wait_for_press(&hook, &vks, &mut mic, &app, &theme, resident)
        else {
            continue;
        };
        crate::ui::show_overlay(&app, &theme);

        let cancel = Arc::new(AtomicBool::new(false));
        let snap_focus = snapshot_focus();
        eprintln!(
            "[voice] 会话开始 流式={} 前台=0x{:x}",
            if streaming_enabled { "开" } else { "关" },
            snap_focus.as_ref().map(|s| s.hwnd).unwrap_or(0)
        );

        if !mic.running() {
            if let Err(e) = mic.start() {
                eprintln!("[voice] {e}");
                crate::ui::hide_overlay(&app);
                mic.disarm();
                std::thread::sleep(Duration::from_millis(500));
                continue;
            }
        }

        let _ = hook.drain_presses();
        mic.begin(
            &engine,
            &app,
            streaming_enabled,
            post_cfg,
            inject_cfg,
            model_correct,
            vks.clone(),
            snap,
            Arc::clone(&cancel),
        );

        // 等热键松开；中途出现其它键（组合键）立即取消，不再注入。
        loop {
            std::thread::sleep(Duration::from_millis(hotkey::POLL_MS));
            let fresh = hook.drain_presses();
            let combo = hook.combo()
                || !hook.down_except(&vks).is_empty()
                || fresh.iter().any(|vk| !vks.contains(vk) && *vk != VK_ESCAPE);
            if combo {
                eprintln!("[voice] 组合键抢占，静默取消本段");
                cancel.store(true, Ordering::SeqCst);
                break;
            }
            if !hook.pressed(&vks) {
                break;
            }
            if t_press.elapsed() > Duration::from_secs(MAX_SECONDS) {
                eprintln!("[voice] 录音超时 {MAX_SECONDS}s，截断");
                break;
            }
        }

        if !cancel.load(Ordering::SeqCst) {
            // 松手后继续收 DRAIN_MS 尾音（G23），再关写入闸门。
            std::thread::sleep(Duration::from_millis(DRAIN_MS));
        }
        mic.end_feed();
        crate::ui::hide_overlay(&app);

        if !streaming_enabled {
            let summary = {
                let stats = mic.stream_stats.lock().unwrap();
                (
                    stats.injected,
                    stats.chars,
                    stats.cleaned.clone(),
                    stats.cleaned_stage.clone(),
                    stats.raw.clone(),
                    stats.ms_asr,
                    stats.ms_post,
                    stats.ms_inject,
                    stats.fixes,
                    stats.strategy,
                )
            };
            if summary.0 {
                // 字段名与 pipeline.session_record / AsrRuntime.session_record 一致。
                engine.record_session(serde_json::json!({
                    "outcome": "Injected",
                    "chars": summary.1,
                    "e2e_ms": t_press.elapsed().as_millis() as u64,
                    "ms_asr": summary.5,
                    "ms_post": summary.6,
                    "ms_inject": summary.7,
                    "speech_ms": t_press.elapsed().as_millis() as u64,
                    "strategy": summary.9,
                    "fixes": summary.8,
                    "error": "",
                    "text": summary.2,
                    "clean_text": summary.3,
                    "raw_text": summary.4,
                }));
            }
        }

        if !resident {
            mic.stop_stream();
        }
    }
}

// ---------------------------------------------------------------- e2e 辅助

/// 合成热键按下/松开：不带 MAGIC，走真实钩子链路（仅 debug/e2e 使用）。
pub fn send_ctrl(down: bool) {
    crate::inject::test_key(hotkey::VOICE_HOTKEY_VK as u16, down);
}

pub fn test_inject(text: &str) -> InjectResult {
    let cfg = InjectConfig::default();
    let cleaned = ime_post::process(text, &ime_post::PostConfig::default())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| text.to_string());
    let snap = snapshot_focus();
    inject_ex(&cleaned, snap.as_ref(), &cfg)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_drains_in_order_and_reports_overrun() {
        let ring = Ring::new(4);
        for i in 0..6 {
            ring.push(i);
        }
        let mut out = Vec::new();
        ring.drain(16, &mut out);
        // 满了就丢新样本（不覆盖未读的旧样本）
        assert_eq!(out, vec![0, 1, 2, 3]);
        assert_eq!(ring.dropped_count(), 2);
        ring.reset_dropped();
        assert_eq!(ring.dropped_count(), 0);
    }

    #[test]
    fn correction_guard_rejects_drop_explain_and_multiline() {
        assert!(correction_acceptable("今天天气不错", "今天天气不错呀"));
        assert!(!correction_acceptable("今天天气不错", ""));
        assert!(!correction_acceptable("今天天气不错", "今天")); // 删词
        assert!(!correction_acceptable("今天天气不错", "解释: 今天天气不错"));
        assert!(!correction_acceptable("今天天气不错", "今天\n天气不错"));
        assert!(!correction_acceptable("你好", &"你好呀".repeat(30)));
    }

    #[test]
    fn stream_constants_keep_committed_values() {
        assert_eq!(FEED_INTERVAL_MS, 100);
        assert_eq!(STREAM_EVAL_MS, 200);
        assert_eq!(STREAM_MAX_SEGMENT_MS, 1200);
    }
}
