//! 按住说话（PTT）的全局按键采集：`WH_KEYBOARD_LL` 低级键盘钩子。
//!
//! 与 `voice.rs` 的分工：
//! - 钩子回调只做**原子状态翻转 + down 集合增删**，不做 IO/日志/推理；
//! - 实时状态机：`0=空闲 → 1=热键按下 → 2=组合键抢占`。
//!   组合键在回调当帧即被标记（没有"观察窗"），编排线程 poll 到立刻作废；
//! - 状态机线程（voice）用 `pressed/down_except/drain_presses` 驱动会话。
//!
//! 隐私：钩子会看到**所有**按键，但代码只把 vkCode 与白名单比对，
//! 不记录、不落盘、不外发。只忽略带 [`EXTRA_INFO_MAGIC`] 的**自己注入的**
//! 事件（G20：键盘重映射软件产生的真实按键也是 injected，不能一律忽略）。

use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU32, AtomicU64, AtomicU8, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::Duration;

use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::WindowsAndMessaging::{
    CallNextHookEx, DispatchMessageW, GetMessageW, PeekMessageW, PostThreadMessageW,
    SetWindowsHookExW, UnhookWindowsHookEx, HHOOK, KBDLLHOOKSTRUCT, MSG,
    PM_NOREMOVE, WH_KEYBOARD_LL, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP,
};

pub use crate::inject::EXTRA_INFO_MAGIC;

// 键位白名单（与 hotkey.py 的 KEYS 一致）
pub const VK_ESCAPE: u32 = 0x1B;
pub const VK_LSHIFT: u32 = 0xA0;
pub const VK_RSHIFT: u32 = 0xA1;
pub const VK_LCONTROL: u32 = 0xA2;
pub const VK_RCONTROL: u32 = 0xA3;

const LLKHF_INJECTED: u32 = 0x10;
const WM_QUIT: u32 = 0x0012;

/// PTT 状态机轮询周期（与 Python `DEFAULT_POLL_MS` 一致）。
pub const POLL_MS: u64 = 10;

/// 默认热键：右 Ctrl（左右互斥，默认不替用户改成左键或右 Alt）。
pub const VOICE_HOTKEY_VK: u32 = VK_RCONTROL;

/// 键位预设：vk 组合（与 hotkey.py 的 KEYS 一致）。
///
/// **左右互斥**：设置哪一侧就只认那一侧，按另一侧完全不触发。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct KeyPreset(&'static [u32]);

pub const KEY_LCTRL: KeyPreset = KeyPreset(&[VK_LCONTROL]);
pub const KEY_RCTRL: KeyPreset = KeyPreset(&[VK_RCONTROL]);
pub const KEY_LSHIFT: KeyPreset = KeyPreset(&[VK_LSHIFT]);
pub const KEY_RSHIFT: KeyPreset = KeyPreset(&[VK_RSHIFT]);

impl KeyPreset {
    pub fn vks(self) -> &'static [u32] {
        self.0
    }

    /// 从配置 `hotkey` 字段解析；旧值 `ctrl`→右 Ctrl、`shift`→左 Shift，
    /// 其它未知值退回右 Ctrl（绝不变成"左右均可"）。
    pub fn parse(s: &str) -> Self {
        match s {
            "lctrl" => KEY_LCTRL,
            "lshift" => KEY_LSHIFT,
            "rshift" => KEY_RSHIFT,
            "ctrl" => KEY_RCTRL,
            "shift" => KEY_LSHIFT,
            _ => KEY_RCTRL,
        }
    }
}

// 钩子回调拿不到上下文指针（LL 钩子不传用户数据），用进程级单例。
static HOOK_STATE: OnceLock<Arc<HookShared>> = OnceLock::new();

/// 当前配置的热键 vk（最多 4 个，每个占 16 bit）。回调里只读原子值。
static HOTKEY_MASK: AtomicU64 = AtomicU64::new(VOICE_HOTKEY_VK as u64);

#[inline]
fn mask_has(mask: u64, vk: u32) -> bool {
    if vk > u16::MAX as u32 {
        return false;
    }
    (0..4).any(|i| ((mask >> (i * 16)) & 0xFFFF) as u32 == vk)
}

/// 修饰键本身不构成"组合键意图"（Ctrl+Shift+C 里的 Shift）。
#[inline]
fn is_modifier(vk: u32) -> bool {
    matches!(vk, 0x10 | 0x11 | 0x12 | 0xA0..=0xA5 | 0x5B | 0x5C)
}

#[derive(Debug)]
pub struct HookShared {
    /// 当前按下的 vk 集合（回调线程写，状态机线程读）。
    down: Mutex<HashSet<u32>>,
    /// 自上次 drain 以来新按下的 vk（不漏极短敲击，组合键判定靠它）。
    new_presses: Mutex<Vec<u32>>,
    /// 实时状态机：0=Idle、1=热键按住、2=被组合键抢占。
    state: AtomicU8,
    total: AtomicU64,
    injected: AtomicU64,
    tid: AtomicU32,
    active: AtomicBool,
    error: AtomicI32,
}

impl HookShared {
    fn inert(code: i32) -> Arc<Self> {
        Arc::new(Self {
            down: Mutex::new(HashSet::new()),
            new_presses: Mutex::new(Vec::new()),
            state: AtomicU8::new(0),
            total: AtomicU64::new(0),
            injected: AtomicU64::new(0),
            tid: AtomicU32::new(0),
            active: AtomicBool::new(false),
            error: AtomicI32::new(code),
        })
    }

    /// 会话开始清空按键快照：上一次会话残留的 keyup 丢失/合成键会让
    /// `down_except` 看到"别的键还按着"，把正常会话当组合键作废。
    fn clear(&self) {
        self.down.lock().unwrap().clear();
        self.new_presses.lock().unwrap().clear();
        self.state.store(0, Ordering::SeqCst);
    }

    fn pressed(&self, vks: &[u32]) -> bool {
        let down = self.down.lock().unwrap();
        vks.iter().any(|vk| down.contains(vk))
    }

    /// 取走自上次调用以来新按下的 vk 列表（take 语义，不是读）。
    fn drain_presses(&self) -> Vec<u32> {
        std::mem::take(&mut *self.new_presses.lock().unwrap())
    }

    /// 当前按下的其它键（排除热键本身与 Esc）。
    ///
    /// 不能只看 `drain_presses`：`Ctrl+Shift+C` 里 Shift 可能早于 Ctrl
    /// 按下，那时它不在新按键队列里，但确实是组合键（G40）。
    fn down_except(&self, vks: &[u32]) -> Vec<u32> {
        let down = self.down.lock().unwrap();
        let mut out: Vec<u32> = down
            .iter()
            .copied()
            .filter(|vk| !vks.contains(vk) && *vk != VK_ESCAPE)
            .collect();
        out.sort_unstable();
        out
    }
}

/// 低级键盘钩子的持有者：`start()` 起线程装钩子，`stop()` 发 WM_QUIT 收线程。
pub struct Hook {
    shared: Arc<HookShared>,
    #[allow(dead_code)]
    thread: Mutex<Option<thread::JoinHandle<()>>>,
}

impl Hook {
    /// 启动钩子线程并等它就绪（超时 2s）。装不上时返回 inert 实例，
    /// `active()` 为 false、`error()` 带错误码，调用方据此降级。
    pub fn start() -> Arc<Self> {
        let (tx, rx) = channel();
        let spawned = thread::Builder::new()
            .name("ime-keyhook".into())
            .spawn(move || hook_thread(tx))
            .ok();

        let shared = match rx.recv_timeout(Duration::from_secs(2)) {
            Ok(Ok(shared)) => shared,
            Ok(Err(code)) => {
                eprintln!("[hotkey] SetWindowsHookExW 失败（error={code}）——\
                           全局钩子收不到按键（G21：Low 完整性 / 安全软件拦截）");
                HookShared::inert(code)
            }
            Err(_) => {
                eprintln!("[hotkey] 钩子线程 2s 内未就绪，按失败处理");
                HookShared::inert(-1)
            }
        };
        Arc::new(Hook { shared, thread: Mutex::new(spawned) })
    }

    pub fn active(&self) -> bool {
        self.shared.active.load(Ordering::SeqCst)
    }

    pub fn error(&self) -> i32 {
        self.shared.error.load(Ordering::SeqCst)
    }

    pub fn pressed(&self, vks: &[u32]) -> bool {
        self.shared.pressed(vks)
    }

    pub fn drain_presses(&self) -> Vec<u32> {
        self.shared.drain_presses()
    }

    pub fn down_except(&self, vks: &[u32]) -> Vec<u32> {
        self.shared.down_except(vks)
    }

    /// 更新钩子回调看到的热键集合（设置热更时调用，下一次会话生效）。
    pub fn set_hotkey_vks(&self, vks: &[u32]) {
        let mut mask = 0u64;
        for (i, vk) in vks.iter().take(4).enumerate() {
            if *vk <= u16::MAX as u32 {
                mask |= (*vk as u64) << (i * 16);
            }
        }
        if mask == 0 {
            mask = VOICE_HOTKEY_VK as u64;
        }
        HOTKEY_MASK.store(mask, Ordering::SeqCst);
    }

    /// 组合键抢占标志：回调当帧置位，编排线程 poll 到即静默作废。
    pub fn combo(&self) -> bool {
        self.shared.state.load(Ordering::SeqCst) == 2
    }

    /// 会话开始时清零状态机（组合键标志不能跨会话残留）。
    pub fn reset_state(&self) {
        self.shared.clear();
    }

    #[allow(dead_code)]
    pub fn event_count(&self) -> u64 {
        self.shared.total.load(Ordering::Relaxed)
    }

    #[allow(dead_code)]
    pub fn injected_count(&self) -> u64 {
        self.shared.injected.load(Ordering::Relaxed)
    }

    #[allow(dead_code)]
    pub fn stop(&self) {
        let tid = self.shared.tid.load(Ordering::SeqCst);
        if tid != 0 {
            unsafe {
                let _ = PostThreadMessageW(tid, WM_QUIT, WPARAM(0), LPARAM(0));
            }
        }
        if let Some(h) = self.thread.lock().unwrap().take() {
            let _ = h.join();
        }
    }
}

/// 兼容入口：main.rs 只需一个句柄。
pub fn install() -> Arc<Hook> {
    Hook::start()
}

unsafe extern "system" fn hook_proc(n_code: i32, w_param: WPARAM, l_param: LPARAM) -> LRESULT {
    if n_code == 0 {
        let info = &*(l_param.0 as *const KBDLLHOOKSTRUCT);
        let injected = (info.flags.0 & LLKHF_INJECTED) != 0;
        // 只忽略自己注入的事件（带 MAGIC）；其它 injected 照收（G20）。
        let ours = info.dwExtraInfo == EXTRA_INFO_MAGIC as usize;
        if let Some(shared) = HOOK_STATE.get() {
            if !ours {
                let vk = info.vkCode;
                let msg = w_param.0 as u32;
                let mask = HOTKEY_MASK.load(Ordering::SeqCst);
                let down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;
                let up = msg == WM_KEYUP || msg == WM_SYSKEYUP;

                // 实时状态机：只做原子读写，回调里不调用 voice/ui（无 IO、无推理）。
                if down {
                    if mask_has(mask, vk) {
                        shared.state.store(1, Ordering::SeqCst);
                    } else if shared.state.load(Ordering::SeqCst) == 1
                        && !is_modifier(vk)
                        && vk != VK_ESCAPE
                    {
                        shared.state.store(2, Ordering::SeqCst);
                    }
                } else if up && mask_has(mask, vk) {
                    shared.state.store(0, Ordering::SeqCst);
                }

                if down {
                    shared.down.lock().unwrap().insert(vk);
                    shared.new_presses.lock().unwrap().push(vk);
                    shared.total.fetch_add(1, Ordering::Relaxed);
                    if injected {
                        shared.injected.fetch_add(1, Ordering::Relaxed);
                    }
                } else if up {
                    shared.down.lock().unwrap().remove(&vk);
                    shared.total.fetch_add(1, Ordering::Relaxed);
                    if injected {
                        shared.injected.fetch_add(1, Ordering::Relaxed);
                    }
                }
            }
        }
    }
    CallNextHookEx(HHOOK::default(), n_code, w_param, l_param)
}

fn hook_thread(ready: Sender<Result<Arc<HookShared>, i32>>) {
    let shared = Arc::new(HookShared {
        down: Mutex::new(HashSet::new()),
        new_presses: Mutex::new(Vec::new()),
        state: AtomicU8::new(0),
        total: AtomicU64::new(0),
        injected: AtomicU64::new(0),
        tid: AtomicU32::new(0),
        active: AtomicBool::new(false),
        error: AtomicI32::new(0),
    });
    HOOK_STATE
        .set(Arc::clone(&shared))
        .expect("键盘钩子状态只允许初始化一次");

    let proc = hook_proc as unsafe extern "system" fn(i32, WPARAM, LPARAM) -> LRESULT;
    let tid = unsafe { GetCurrentThreadId() };
    shared.tid.store(tid, Ordering::SeqCst);

    unsafe {
        // 先强制创建本线程的消息队列，否则 LL 钩子可能一个事件都收不到。
        let mut msg = MSG::default();
        let _ = PeekMessageW(&mut msg, HWND::default(), 0, 0, PM_NOREMOVE);
        // LL 钩子的回调在本进程内执行，hMod 必须传 NULL。
        let hook = match SetWindowsHookExW(WH_KEYBOARD_LL, Some(proc), None, 0) {
            Ok(h) => h,
            Err(e) => {
                shared.error.store(e.code().0, Ordering::SeqCst);
                let _ = ready.send(Err(e.code().0));
                return;
            }
        };

        shared.active.store(true, Ordering::SeqCst);
        let _ = ready.send(Ok(Arc::clone(&shared)));

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, HWND::default(), 0, 0).as_bool() {
            let _ = DispatchMessageW(&msg);
        }

        let _ = UnhookWindowsHookEx(hook);
        shared.active.store(false, Ordering::SeqCst);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn presets_are_side_exclusive() {
        assert_eq!(KEY_LCTRL.vks(), &[VK_LCONTROL]);
        assert_eq!(KEY_RCTRL.vks(), &[VK_RCONTROL]);
        assert_eq!(KEY_LSHIFT.vks(), &[VK_LSHIFT]);
        assert_eq!(KEY_RSHIFT.vks(), &[VK_RSHIFT]);
    }

    #[test]
    fn parse_maps_legacy_values_to_one_side() {
        assert_eq!(KeyPreset::parse("lctrl").vks(), &[VK_LCONTROL]);
        assert_eq!(KeyPreset::parse("rctrl").vks(), &[VK_RCONTROL]);
        assert_eq!(KeyPreset::parse("ctrl").vks(), &[VK_RCONTROL]);
        assert_eq!(KeyPreset::parse("shift").vks(), &[VK_LSHIFT]);
        assert_eq!(KeyPreset::parse("rshift").vks(), &[VK_RSHIFT]);
        assert_eq!(KeyPreset::parse("bogus").vks(), &[VK_RCONTROL]);
    }

    #[test]
    fn realtime_state_mask_matches_only_configured_hotkey() {
        let mask = (VK_RCONTROL as u64) | ((VK_LSHIFT as u64) << 16);
        assert!(mask_has(mask, VK_RCONTROL));
        assert!(mask_has(mask, VK_LSHIFT));
        assert!(!mask_has(mask, 0xA5)); // 右 Alt 不是默认热键
        assert!(!mask_has(mask, 0x41)); // 'A'
    }

    #[test]
    fn modifier_keys_do_not_count_as_combo() {
        for vk in [0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C] {
            assert!(is_modifier(vk), "vk={vk:#x}");
        }
        assert!(!is_modifier(0x41)); // 'C' 是组合键意图
    }
}
