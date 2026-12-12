"""管线：录音 → (VAD) → ASR → 文本清理 → 注入 → Trace。

M0 的串联顺序与 spec.md §1 状态机一致，不做的部分刻意留空：
- 无 VAD（默认 use_vad=False，对应偏离 D2）
- LLM 纠错/改写已移除（0.4.0）：correct_text 恒等返回原文，旧 config 键仅兼容保留
- 无 GUI（M3）

设计约束：
- 每步耗时都进 Trace，不许"顺手优化"而不留证据
- ASR 返回空文本是合法结果 → outcome=Dropped，不注入（G10）
- 注入失败必须改变 outcome，禁止当作成功
"""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import bootstrap  # noqa: F401 - 必须在 numpy/sherpa import 前注册 native DLL 目录
import numpy as np

from . import asr, bridge, config, hooks, inject as inject_mod, paths, postprocess, settings
from . import vad as vadlib
from .trace import Outcome, Trace, TraceSink


@dataclass
class PipelineConfig:
    sample_rate: int = 16000
    use_vad: bool = False
    do_inject: bool = True
    restore_focus: bool = False
    post: postprocess.PostConfig = field(default_factory=postprocess.PostConfig)
    vad: vadlib.VadConfig = field(default_factory=vadlib.VadConfig)
    # 兼容保留：LLM 纠错已移除（0.4.0），该键不再生效
    model_correct: bool = False
    # 首尾静音裁剪：治"按住不说话/说完还按着"导致的幻觉与额外 ASR 耗时
    trim_silence: bool = True
    trim: vadlib.TrimConfig = field(default_factory=vadlib.TrimConfig)
    # 注入策略：unicode（快、不动剪贴板）/ clipboard / auto（发完探测不到文本变化就兜底）
    inject_strategy: str = "auto"
    clipboard_restore_ms: int = 500
    # ASR 推理线程数与模型下载源（GUI 配置页同步）
    asr_threads: int = asr.DEFAULT_THREADS
    download_source: str = "modelscope"
    # 兼容保留：旧 config 键，LLM 纠错移除后不再生效
    correction_history_limit: int = 10
    correction_prompt: str = ""
@dataclass
class Result:
    trace: Trace
    text: str | None          # 清理后的文本（None = 不注入）
    raw: str = ""             # ASR 原文，仅调试用，禁止写日志
    cleaned: str = ""         # 纠错前、清理后的文本（GUI 三级对照的中间级）


def record_seconds(seconds: float, sample_rate: int = 16000) -> np.ndarray:
    """用默认输入设备录固定时长，返回 int16 单声道。

    回调里只 append 到 list（spike 允许一次分配）；正式实现 MUST 用预分配环形缓冲。
    """
    import sounddevice as sd

    frames = int(seconds * sample_rate)
    chunks: list[np.ndarray] = []

    def _cb(indata, frames_, time_, status):  # noqa: ANN001
        if status:
            pass  # 溢出/欠载：spike 只记录不处理
        chunks.append(indata.copy())

    with sd.InputStream(
        samplerate=sample_rate, channels=1, dtype="int16", callback=_cb, blocksize=1024
    ):
        sd.sleep(int(seconds * 1000))

    if not chunks:
        return np.zeros(0, dtype=np.int16)
    pcm = np.concatenate(chunks).reshape(-1).astype(np.int16)
    return pcm[:frames]


def record_interactive(sample_rate: int = 16000) -> np.ndarray:
    """回车开始、回车停止。spike 用，避免引入全局热键依赖。"""
    import sounddevice as sd

    input("按回车开始录音…")
    chunks: list[np.ndarray] = []

    def _cb(indata, frames_, time_, status):  # noqa: ANN001
        chunks.append(indata.copy())

    stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", callback=_cb, blocksize=1024)
    stream.start()
    input("录音中… 按回车停止")
    stream.stop()
    stream.close()

    if not chunks:
        return np.zeros(0, dtype=np.int16)
    return np.concatenate(chunks).reshape(-1).astype(np.int16)


def prepare_pcm(
    pcm: np.ndarray,
    *,
    use_vad: bool = False,
    vad: vadlib.SileroVad | None = None,
    vad_cfg: vadlib.VadConfig | None = None,
    trim_silence: bool = True,
    trim_cfg: vadlib.TrimConfig | None = None,
    sample_rate: int = 16000,
) -> tuple[np.ndarray, dict[str, int]]:
    """可选 VAD 切分 + 首尾静音裁剪：`process_pcm`（ptt_loop）与 IPC 运行时
    （D16，`asr_runtime.AsrRuntime`）共用的前半段。

    返回 `(处理后的 PCM, 耗时明细)`，明细键：`ms_vad` / `ms_trim` / `trimmed_ms`。
    全静音或切不出语音段时 PCM 为空数组，调用方按 Dropped 处理。
    算法不在这里实现：切分/重建/裁剪全部复用 `vad` 模块，只保证调用顺序与
    `process_pcm` 历史行为一致。
    """
    pcm = np.asarray(pcm, dtype=np.int16)
    timings = {"ms_vad": 0, "ms_trim": 0, "trimmed_ms": 0}

    # --- 可选 VAD（M1：Silero 双阈值切分；模型缺失回退能量法）
    if use_vad:
        t_vad = time.perf_counter()
        if vad is not None:
            segments = vad.segment(pcm, vad_cfg or vadlib.VadConfig())
        else:
            segments = vadlib.segment(pcm, vad_cfg)
        timings["ms_vad"] = max(0, int((time.perf_counter() - t_vad) * 1000))
        if not segments:
            return np.zeros(0, dtype=np.int16), timings
        # 外侧边界交给 trim：Silero 对弱起音/尾音不敏感，按它的段边界裁首尾
        # 会把字切掉（5 句 golden 实测掉字）；VAD 只负责剔除句中的长静音。
        # trim 关闭时仍按 VAD 边界裁，避免把长静音原样送进 ASR。
        if trim_silence:
            segments = (
                [(0, len(pcm))]
                if len(segments) == 1
                else [(0, segments[0][1]), *segments[1:-1], (segments[-1][0], len(pcm))]
            )
        pcm = vadlib.rebuild(pcm, segments)

    if len(pcm) == 0:
        return np.zeros(0, dtype=np.int16), timings

    # --- 首尾静音裁剪（在任何推理之前；省掉的不只是时间，还有幻觉）
    if trim_silence:
        t_trim = time.perf_counter()
        pcm, timings["trimmed_ms"] = vadlib.trim(pcm, trim_cfg, sample_rate)
        timings["ms_trim"] = max(0, int((time.perf_counter() - t_trim) * 1000))
        if len(pcm) == 0:
            return np.zeros(0, dtype=np.int16), timings

    # trim 在"全静音"时按保守原则原样返回，不能直接送 ASR：SenseVoice 会把
    # 静音/底噪解码成「没。」「嗯」这类幻觉（实测短静音会话注入了 2–4 个字）。
    if not vadlib.has_speech(pcm, trim_cfg, sample_rate):
        return np.zeros(0, dtype=np.int16), timings

    return pcm, timings


class Pipeline:
    def __init__(
        self,
        cfg: PipelineConfig | None = None,
        sink: TraceSink | None = None,
        history_provider: object | None = None,
    ) -> None:
        base = cfg or PipelineConfig()
        self.cfg = base
        self.sink = sink
        self.history_provider = history_provider
        self._counter = 0
        self._vad: vadlib.SileroVad | None = None

    # ------------------------------------------------------------ 生命周期

    def warmup(
        self,
        backend: str = "auto",
        model_dir: str | None = None,
        threads: int = asr.DEFAULT_THREADS,
        language: str = asr.DEFAULT_LANGUAGE,
        use_itn: bool = asr.DEFAULT_USE_ITN,
        download_source: str = "modelscope",
    ) -> None:
        """加载模型 + 空跑一次，消除首包冷启动（G8）。

        `download_source` 当前只记录用户选的模型下载源（M3 做真实下载前用
        来做模型目录提示），本版本模型需手动放置。
        """
        self.cfg.download_source = download_source
        asr.load(
            model_dir=model_dir,
            threads=threads,
            backend=backend,
            language=language,
            use_itn=use_itn,
        )
        asr.warmup()
        # 正则编译、字符串表等一次性开销也必须在 warmup 里付掉
        postprocess.process("嗯，预热一次。", self.cfg.post)
        # LLM 纠错/改写已移除（0.4.0）：不再加载 Qwen，也不再 warmup 纠错模型
        # VAD 模型常驻（G8 同理：禁止按次加载）；缺失则回退能量法
        self._vad = vadlib.load_vad()
        if self._vad is not None:
            print("[vad] Silero 已加载（双阈值滞回切分）", flush=True)
        else:
            print("[vad] Silero 模型缺失，回退能量法（放置 models/vad/silero_vad.onnx 启用）", flush=True)

    # ------------------------------------------------------------ 主链路

    def process_pcm(
        self,
        pcm: np.ndarray,
        snap: inject_mod.FocusSnapshot | None = None,
        t_start: float | None = None,
    ) -> Result:
        """对一段 PCM 跑完整链路。t_start 用于把"松键之前的等待"算进 e2e。"""
        cfg = self.cfg
        trace = Trace(id=self._next_id()).start()
        if t_start is not None:
            trace._t0 = t_start  # noqa: SLF001 - Trace 内部字段，spike 直连

        pcm = np.asarray(pcm, dtype=np.int16)
        trace.speech_ms = int(len(pcm) / cfg.sample_rate * 1000)

        # --- 可选 VAD + 首尾静音裁剪（与 IPC 运行时共用，见 prepare_pcm）
        pcm, prep = prepare_pcm(
            pcm,
            use_vad=cfg.use_vad,
            vad=self._vad,
            vad_cfg=cfg.vad,
            trim_silence=cfg.trim_silence,
            trim_cfg=cfg.trim,
            sample_rate=cfg.sample_rate,
        )
        trace.ms_vad = prep["ms_vad"]
        trace.ms_trim = prep["ms_trim"]
        trace.trimmed_ms = prep["trimmed_ms"]
        if len(pcm) == 0:
            trace.outcome = Outcome.DROPPED
            return self._finish(trace, None, "")

        # --- ASR
        t0 = time.perf_counter()
        try:
            res = asr.transcribe(pcm.tobytes(), cfg.sample_rate)
        except asr.AsrError as exc:
            trace.ms_asr = int((time.perf_counter() - t0) * 1000)
            trace.outcome = Outcome.FAILED
            trace.error = str(exc)[:120]
            return self._finish(trace, None, "")
        trace.ms_asr = int((time.perf_counter() - t0) * 1000)
        raw = str(res.get("text", ""))

        # --- 文本清理（LLM 纠错/改写已移除：不再有模型调用与守卫路径）
        t1 = time.perf_counter()
        cleaned = postprocess.process(raw, cfg.post)
        cleaned_stage = cleaned or ""      # 兼容旧字段：清理后的文本（原"纠错前"中间级）
        if cleaned is not None:
            cleaned = postprocess.final_check(cleaned)

        trace.ms_post = max(0, int((time.perf_counter() - t1) * 1000))

        if cleaned is None:
            trace.outcome = Outcome.DROPPED
            return self._finish(trace, None, raw, cleaned=cleaned_stage)

        trace.chars = len(cleaned)

        if not cfg.do_inject:
            # dry-run：outcome 仍是 Injected（"本可注入"），但 strategy=none 表明没真的发键
            trace.outcome = Outcome.INJECTED
            trace.injection_strategy = "none"
            return self._finish(trace, cleaned, raw, cleaned=cleaned_stage)

        # --- 注入
        t2 = time.perf_counter()
        res = inject_mod.inject_ex(
            cleaned,
            snap,
            inject_mod.InjectConfig(
                strategy=cfg.inject_strategy,
                restore_focus=cfg.restore_focus,
                clipboard_restore_ms=cfg.clipboard_restore_ms,
            ),
        )
        trace.ms_inject = int((time.perf_counter() - t2) * 1000)

        if res.outcome is inject_mod.InjectOutcome.INJECTED:
            trace.outcome = Outcome.INJECTED
        else:
            trace.outcome = Outcome.FAILED
            trace.error = res.outcome.value
        trace.injection_strategy = res.strategy
        return self._finish(trace, cleaned, raw, cleaned=cleaned_stage)

    # ------------------------------------------------------------ 采集 + 处理

    def run_live(self, seconds: float | None = None) -> Result:
        """录一段真实音频并跑完整链路。seconds=None 时用回车控制起止。"""
        snap = inject_mod.snapshot_focus() if self.cfg.do_inject else None
        t_start = None
        if seconds is None:
            pcm = record_interactive(self.cfg.sample_rate)
        else:
            pcm = record_seconds(seconds, self.cfg.sample_rate)
            t_start = None
        return self.process_pcm(pcm, snap, t_start)

    # ------------------------------------------------------------ 内部

    def _next_id(self) -> int:
        self._counter += 1
        return self._counter

    def _finish(
        self,
        trace: Trace,
        text: str | None,
        raw: str,
        *,
        cleaned: str = "",
    ) -> Result:
        trace.stop()
        if self.sink is not None:
            self.sink.write(trace)
        return Result(trace=trace, text=text, raw=raw, cleaned=cleaned)


# ===========================================================================
# 单进程 PyO3 接口（Rust 直接 import xifeng.pipeline 调用）
# ===========================================================================
#
# 上面保留的 Pipeline / prepare_pcm / record_* 是 IPC 与 CLI 的运行时契约
# （D16 的流式修复依赖 prepare_pcm），不能删。下面才是单进程的新入口：
# - 模型常驻：initialize 只加载一次 + warmup；推理线程绝不按次加载模型
# - 推理线程由 Rust 的 spawn_blocking 提供；这里用同一把锁串住加载/ASR
# - v2 文本后处理走 POST_ASR Hook 链（唯一实现），Python 只出 ASR 原文；LLM 纠错已移除
# - 日志只记长度/耗时/outcome，禁止记录识别文本全文
# - 设置单一真源是 config.json（settings/config），本文件不硬编码
# - py_call（main.rs:96）把返回值 extract::<String>() 当 JSON 解析，
#   所以所有管理接口都返回 **JSON 字符串**，不是 dict
#
# 设计文档（接口清单）的五个主接口：
#   initialize / transcribe_audio / correct_text（恒等 no-op）/ get_engine_status / update_config
# 进度报告中的 status_json / get_settings_json / session_record / shutdown 保留为
# 兼容别名，Rust 侧按设计文档调用即可。


def _log(msg: str) -> None:
    """日志只走 stderr —— stdout 仍是 IPC 协议专用通道（双进程兼容期）。"""
    try:
        print(f"[pipeline] {msg}", file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - stderr 不可写也不能影响推理
        pass


def _json(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def _hooks_from_config() -> dict[str, object]:
    """从 config.json 读 hooks 块，逐项校验后透传给 POST/PRE_ASR Hook 链。

    `Settings` dataclass 不存 hooks（避免把用户手写的字典塞进扁平设置页），
    所以这里单独从原始配置合并。非法值一律丢弃：一个坏表/坏 Hook 名
    不能让 postprocess 抛错、阻断注入（AGENTS.md：坏配置不该让程序起不来）。
    """
    raw, _ = config.load_raw()
    block = raw.get("hooks")
    if not isinstance(block, dict):
        return {}
    out: dict[str, object] = {}
    for key in ("terminology", "replacement"):
        table = block.get(key)
        if isinstance(table, dict):
            out[key] = {
                str(k): str(v) for k, v in table.items() if str(k) != ""
            }
    for stage in ("pre_asr", "post_asr"):
        names = block.get(stage)
        if isinstance(names, list):
            valid = [str(n) for n in names if str(n) in hooks.BUILTIN.get(stage, {})]
            if valid:
                out[stage] = valid
    return out


def _asr_model_dir(root: Path) -> str:
    """兼容两种布局：model.int8.onnx 直接在 root 下，或在 root/sensevoice 下。"""
    for cand in (root, root / "sensevoice", root / "asr" / "sensevoice-small-int8"):
        if (cand / "tokens.txt").is_file() and (
            (cand / "model.int8.onnx").is_file() or (cand / "model.onnx").is_file()
        ):
            return str(cand)
    return str(root)


def _vad_model_path(root: Path) -> Path:
    for cand in (
        root / "silero" / "silero_vad.onnx",
        root / "vad" / "silero_vad.onnx",
        root / "silero_vad.onnx",
    ):
        if cand.is_file():
            return cand
    return paths.vad_model_path()


def _coerce_pcm(pcm: object) -> np.ndarray:
    """把 ndarray / bytes 统一成连续 i16 ndarray；bytes 走 frombuffer 零拷贝视图。

    归一化 float32 数组（[-1,1]）只在确实像归一化值时乘 32767；Rust 直接
    交出的 f32 整值缓冲按原值转换。这里只处理"形状"，数值 Scaling 不改变
    ASR 语义（SenseVoice 内部再 /32768）。
    """
    if isinstance(pcm, np.ndarray):
        arr = pcm
        if arr.dtype.kind == "f" and arr.dtype != np.int16:
            scale = 1.0
            if arr.size:
                peak = float(np.max(np.abs(arr)))
                if peak <= 1.5:
                    scale = 32767.0
            arr = np.ascontiguousarray(arr * scale if scale != 1.0 else arr)
        if arr.dtype != np.int16:
            arr = np.ascontiguousarray(arr, dtype=np.int16)
        elif not arr.flags.c_contiguous:
            arr = np.ascontiguousarray(arr)
        return arr
    # bytes / bytearray / memoryview：frombuffer 是共享内存的只读视图
    return bridge.wrap_pcm_i16(pcm)  # type: ignore[arg-type]


class _Engine:
    """单进程推理引擎单例。所有耗时调用由 Rust 工作线程进入，此处只做串行化。"""

    #: session_record 接受的参数（与 AsrRuntime.session_record 签名一致）
    _SESSION_KEYS = frozenset({
        "outcome", "chars", "e2e_ms", "ms_asr", "ms_post", "ms_inject",
        "speech_ms", "strategy", "fixes", "error",
        "text", "raw_text", "clean_text",
    })

    def __init__(self) -> None:
        self.ready = False
        self.model_dir = ""
        self.language = asr.DEFAULT_LANGUAGE
        self.threads = asr.DEFAULT_THREADS
        self.use_itn = asr.DEFAULT_USE_ITN
        self.trim_silence = True
        self.vad_enabled = True  # v2：VAD 门开关（静音硬门始终生效）
        # v2：可手改 config.json 的切段/VAD 参数（无界面）
        self.stream_check_ms = 200
        self.stream_min_segment_ms = 2000
        self.stream_max_segment_ms = 5000
        self.vad_close_ms = 128
        self.vad_merge_gap_ms = 100
        self.vad_min_speech_ms = 0  # 0=保留全部有声段；>0 才丢弃更短的段
        self.trim_lead_ms = 200
        self.trim_tail_ms = 300
        # trim/has_speech 共用的绝对底噪门限（轻声实测：200 过度裁剪，100 是甜点）
        self.gate_abs_floor = 100
        self.model_correct = False   # 已忽略：兼容旧 config 的字段，不再触发任何模型加载
        self.store_text = True
        self.correction_history_limit = 10   # 已忽略：仅兼容保留
        self.correction_prompt = ""          # 已忽略：仅兼容保留
        self._lock = threading.RLock()
        self._vad: vadlib.SileroVad | None = None
        self._store: object | None = None
        self._init_error = ""

    # ------------------------------------------------------------ 设置（单一真源 config.json）

    def _settings(self) -> settings.Settings:
        return settings.load()

    def _apply_config(self, s: settings.Settings, *, model_dir: str | None = None) -> bool:
        """把 config.json 的构造参数同步进运行时；变了就重建 recognizer（D24/D25）。

        G22：language 必须显式且合法（zh/en/ja/ko/yue），绝不静默退回 auto。
        """
        lang = str(s.language or "").strip().lower()
        if lang not in settings.LANGUAGES:
            raise ValueError(
                f"不支持的识别语言：{s.language!r}（支持：{', '.join(settings.LANGUAGES)}）"
            )
        threads = int(s.threads)
        use_itn = bool(s.use_itn)
        new_dir = self.model_dir if model_dir is None else str(model_dir)
        changed = (
            lang != self.language
            or threads != self.threads
            or use_itn != self.use_itn
            or (model_dir is not None and new_dir != self.model_dir)
        )
        self.language, self.threads, self.use_itn = lang, threads, use_itn
        self.model_dir = new_dir
        self.trim_silence = bool(s.trim_silence)
        self.vad_enabled = bool(getattr(s, "vad_enabled", True))
        self.stream_check_ms = int(getattr(s, "stream_check_ms", 200))
        self.stream_min_segment_ms = int(getattr(s, "stream_min_segment_ms", 2000))
        self.stream_max_segment_ms = max(
            self.stream_min_segment_ms, int(getattr(s, "stream_max_segment_ms", 5000))
        )
        self.vad_close_ms = int(getattr(s, "vad_close_ms", 128))
        self.vad_merge_gap_ms = int(getattr(s, "vad_merge_gap_ms", 100))
        self.vad_min_speech_ms = int(getattr(s, "vad_min_speech_ms", 0))
        self.trim_lead_ms = int(getattr(s, "trim_lead_ms", 200))
        self.trim_tail_ms = int(getattr(s, "trim_tail_ms", 300))
        self.gate_abs_floor = int(getattr(s, "gate_abs_floor", 100))
        # 以下三项兼容保留：LLM 纠错已移除（0.4.0），config 键值不再生效
        self.model_correct = bool(s.model_correct)
        self.store_text = bool(s.store_text)
        self.correction_history_limit = int(s.correction_history_limit)
        self.correction_prompt = str(s.correction_prompt or "")[:2000]
        if changed and asr.backend() not in ("", "unloaded"):
            self._reload_asr()
        return changed

    def _reload_asr(self) -> None:
        """重建 recognizer：language/threads/model_dir/ITN 都是构造参数。"""
        with self._lock:
            asr.load(
                model_dir=_asr_model_dir(Path(self.model_dir)) if self.model_dir else None,
                threads=self.threads,
                backend="auto",
                language=self.language,
                use_itn=self.use_itn,
            )
            asr.warmup()
        _log(
            f"ASR 已重建 language={self.language} threads={self.threads} "
            f"use_itn={self.use_itn}"
        )

    # ------------------------------------------------------------ 生命周期

    def initialize(self, model_dir: str) -> None:
        if not isinstance(model_dir, str) or not model_dir.strip():
            raise ValueError("initialize.model_dir 必须是非空字符串")
        with self._lock:
            if self.ready:
                return
            self._apply_config(self._settings(), model_dir=model_dir)
            root = Path(model_dir)
            try:
                asr.load(
                    model_dir=_asr_model_dir(root),
                    threads=self.threads,
                    backend="auto",
                    language=self.language,     # G22：显式指定，不依赖默认值
                    use_itn=self.use_itn,
                )
            except asr.AsrError as exc:
                self._init_error = str(exc)
                _log(f"ASR 加载失败：{exc}")
                raise
            asr.warmup()                        # 一次，常驻；禁止按次加载
            self._vad = vadlib.load_vad(_vad_model_path(root))
            _log("VAD 已加载" if self._vad is not None else "VAD 模型缺失，回退能量法")
            # LLM 纠错/改写已移除（0.4.0）：initialize 不再加载 Qwen，也不再 warmup
            # D21：数据库 MUST 在 %LOCALAPPDATA%\Xifeng，绝不在 model_dir 下
            from .store import Store

            self._store = Store(paths.db_path(), store_text=self.store_text)
            self.ready = True
            self._init_error = ""
            _log(
                f"初始化完成 backend={asr.backend()} language={self.language} "
                f"threads={self.threads}"
            )

    def shutdown(self) -> None:
        with self._lock:
            if asr.backend() not in ("", "unloaded"):
                asr.close()
            if self._vad is not None:
                self._vad.close()
                self._vad = None
            if getattr(vadlib, "_SILERO", None) is not None:
                vadlib._SILERO = None  # noqa: SLF001 - 同包内释放常驻实例
            if self._store is not None:
                try:
                    self._store.close()  # type: ignore[attr-defined]
                except Exception as exc:  # noqa: BLE001
                    _log(f"关闭历史库失败：{type(exc).__name__}")
                self._store = None
            self.ready = False
            _log("已关闭")

    # ------------------------------------------------------------ 推理

    def transcribe_audio(self, pcm: object, sample_rate: int) -> str:
        if not self.ready:
            raise RuntimeError("engine not initialized")
        if not isinstance(sample_rate, int) or isinstance(sample_rate, bool) or sample_rate <= 0:
            raise ValueError(f"transcribe_audio.sample_rate 必须是正整数，收到 {sample_rate!r}")
        arr = _coerce_pcm(pcm)
        t0 = time.perf_counter()
        try:
            with self._lock:
                # VAD 常驻，按设计文档 §3.1 ⑥ 切分；prepare_pcm 保证只做一次
                # ASR 推理，与旧基准逐字节同源（tests/test_vad.py 覆盖）。
                # config.json 可调：静音闭合毫秒 → end_frames；合并间隔；裁剪保留。
                base_vad_cfg = vadlib.VadConfig()
                end_frames = max(1, round(self.vad_close_ms / base_vad_cfg.frame_ms))
                vad_cfg = vadlib.VadConfig(
                    sample_rate=sample_rate,
                    end_frames=end_frames,
                    merge_gap_ms=self.vad_merge_gap_ms,
                    min_speech_ms=self.vad_min_speech_ms,
                )
                trim_cfg = vadlib.TrimConfig(
                    lead_ms=self.trim_lead_ms,
                    tail_ms=self.trim_tail_ms,
                    abs_floor=self.gate_abs_floor,
                )
                prepared, _ = prepare_pcm(
                    arr,
                    use_vad=self.vad_enabled and self._vad is not None and sample_rate == 16000,
                    vad=self._vad,
                    vad_cfg=vad_cfg,
                    trim_silence=self.trim_silence,
                    trim_cfg=trim_cfg,
                    sample_rate=sample_rate,
                )
                # 静音硬门常驻（v2 C4）：VAD 可关，但全静音绝不送 ASR，防幻觉。
                if prepared.size == 0 or not vadlib.has_speech(prepared, trim_cfg, sample_rate=sample_rate):
                    text = ""
                else:
                    # ndarray 直传：np.frombuffer 内部是视图，没有 .tobytes() 整段复制。
                    res = asr.transcribe(prepared, sample_rate)
                    text = str(res.get("text", ""))
        except Exception as exc:
            _log(
                f"transcribe_audio 失败 in_frames={arr.size} "
                f"{type(exc).__name__}: {exc}"
            )
            raise
        ms = max(0, int((time.perf_counter() - t0) * 1000))
        _log(
            f"transcribe_audio 完成 in_frames={arr.size} out_chars={len(text)} "
            f"ms={ms} outcome={'ok' if text else 'empty'}"
        )
        return text

    def correct_text(self, raw: str) -> str:
        """已移除（0.4.0）：恒等返回原文，兼容旧调用方。

        不加载 Qwen、不调用 correction.correct、不读历史/自定义提示词。
        """
        return raw

    # ------------------------------------------------------------ 状态 / 设置 / 记账

    def status_json(self) -> str:
        cfg = asr.config()
        return _json({
            "ready": bool(self.ready),
            "asr": asr.backend(),
            "asr_backend": cfg.get("backend", ""),
            "asr_loaded": bool(cfg.get("backend") not in ("", "unloaded")),
            "vad": bool(self._vad is not None),
            "corrector": False,   # 已移除（0.4.0）：保留字段兼容前端
            "model_correct": bool(self.model_correct),
            "store": bool(self._store is not None),
            "language": self.language,
            "threads": self.threads,
            "use_itn": bool(self.use_itn),
            "model_dir": self.model_dir,
            "init_error": self._init_error,
        })

    def get_settings_json(self) -> str:
        """设置 JSON：从 config.json 读，不硬编码（py_call 设置页依赖此项）。"""
        s = self._settings()
        data = asdict(s)
        # 构造参数可能刚被热更，报告实际生效值
        data.update({
            "language": self.language,
            "threads": self.threads,
            "use_itn": self.use_itn,
        })
        # 兼容保留 model_correct / correction_prompt / correction_history_limit：
        # LLM 纠错已移除（0.4.0），这些键仍原样返回给旧前端，但不再生效。
        data["correction_removed"] = True
        # hooks 是用户手写块，不在 Settings dataclass 里；单独合并进 settings_json，
        # Rust 壳把它传给 postprocess_text() 才会让术语表真正生效。
        hooks_block = _hooks_from_config()
        if hooks_block:
            data["hooks"] = hooks_block
        return _json(data)

    def update_config(self, config_json: str | dict) -> str:
        """设计文档接口 update_config(json)：合并写 config.json 并热更构造参数。"""
        if isinstance(config_json, dict):
            changes = dict(config_json)
        elif isinstance(config_json, str):
            try:
                changes = json.loads(config_json)
            except json.JSONDecodeError as exc:
                raise ValueError(f"update_config 不是合法 JSON：{exc}") from exc
        else:
            raise ValueError("update_config 需要 JSON 字符串或对象")
        if not isinstance(changes, dict):
            raise ValueError("update_config 的 JSON 顶层必须是对象")
        if not config.save_raw(changes):
            raise RuntimeError(f"config.json 写入失败：{config.config_path()}")
        s = self._settings()
        self._apply_config(s)
        _log(f"设置已更新 language={self.language} threads={self.threads}")
        return _json({"ok": True, **asdict(s)})

    def set_language(self, language: str) -> str:
        """G22 等价路径：显式校验语言、写 config.json、重建 recognizer。"""
        if not isinstance(language, str) or language.strip().lower() not in settings.LANGUAGES:
            raise ValueError(
                f"不支持的识别语言：{language!r}（支持：{', '.join(settings.LANGUAGES)}）"
            )
        lang = language.strip().lower()
        if not config.save_raw({"language": lang}):
            raise RuntimeError(f"config.json 写入失败：{config.config_path()}")
        self._apply_config(self._settings())
        return _json({"ok": True, "language": self.language, "reloaded": True})

    def session_record(self, record: dict) -> dict:
        """记账：复用 AsrRuntime.session_record 的校验/隐私语义，返回 dict。"""
        if not isinstance(record, dict):
            raise ValueError("session_record.record 必须是对象")
        if self._store is None:
            return {"id": -1, "error": "no-store"}
        from .asr_runtime import AsrRuntime  # 延迟导入：asr_runtime 反向 import prepare_pcm

        runtime = AsrRuntime(
            store=self._store,
            autostart_warmup=False,
            language=self.language,
            threads=self.threads,
            use_itn=self.use_itn,
        )
        kwargs = {k: v for k, v in record.items() if k in self._SESSION_KEYS}
        try:
            return runtime.session_record(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 记账失败不影响已完成的注入
            _log(f"session_record 失败：{type(exc).__name__}")
            return {"id": -1, "error": type(exc).__name__}


_pipeline = _Engine()


# ---------------------------------------------------------------------------
# py_call 管理接口：main.rs 动态派发到本模块，一律返回 JSON 字符串
# ---------------------------------------------------------------------------


def _api() -> object:
    """构造 webgui.Api：设置/历史/模型等管理逻辑只有一份实现。"""
    from .webgui import Api

    if _pipeline._store is None:  # noqa: SLF001 - 同包内共享历史库
        from .store import Store

        _pipeline._store = Store(paths.db_path(), store_text=_pipeline.store_text)
    return Api(_pipeline._store)


def _api_call(name: str, *args: object, **kwargs: object) -> str:
    result = getattr(_api(), name)(*args, **kwargs)
    return result if isinstance(result, str) else _json(result)


def bootstrap() -> str:
    return _api_call("bootstrap")


def stats(period: str = "today") -> str:
    return _api_call("stats", period)


def history(period: str = "all", offset: int = 0, limit: int = 50) -> str:
    return _api_call("history", period, int(offset), int(limit))


def history_delete(id: int) -> str:  # noqa: A002 - 前端契约字段名就是 id
    return _api_call("history_delete", {"id": int(id)})


def settings_save(**changes: object) -> str:
    res = _api_call("settings_save", dict(changes))
    _pipeline._apply_config(_pipeline._settings())  # noqa: SLF001
    return res


def settings_reset() -> str:
    res = _api_call("settings_reset")
    _pipeline._apply_config(_pipeline._settings())  # noqa: SLF001
    return res


def theme(theme: str = "dark") -> str:  # noqa: A002 - 前端契约字段名
    res = _api_call("theme", {"theme": theme})
    _pipeline._apply_config(_pipeline._settings())  # noqa: SLF001
    return res


def models_use(path: str) -> str:
    res = _api_call("models_use", {"path": path})
    if Path(str(path)).is_dir():
        _pipeline.model_dir = str(Path(str(path)).resolve())
        if asr.backend() not in ("", "unloaded"):
            _pipeline._reload_asr()  # noqa: SLF001
    return res


def models_find(name: str, files: list) -> str:
    return _api_call("models_find", {"name": name, "files": files})


def models_add(name: str, files: list) -> str:
    return _api_call("models_add", {"name": name, "files": files})


def models_download_start(mirror: str = "hf-mirror", dir: str | None = None) -> str:  # noqa: A002
    body: dict[str, object] = {"mirror": mirror}
    if dir:
        body["dir"] = dir
    return _api_call("models_download_start", body)


def models_download_status(job_id: str) -> str:
    return _api_call("models_download_status", {"job_id": job_id})


def models_download_cancel(job_id: str) -> str:
    return _api_call("models_download_cancel", {"job_id": job_id})


def autostart(enabled: bool = False) -> str:
    return _api_call("autostart", {"enabled": enabled})


def prune() -> str:
    return _api_call("prune")


def open(path: str = "") -> str:  # noqa: A001 - 前端契约方法名
    return _api_call("open", {"path": path})


def check_update() -> str:
    return _api_call("check_update")


def asr_stream_cancel() -> str:
    """单进程下流式分段由壳侧管理；Python 侧无会话时显式说明，不假装取消成功。"""
    return _json({"ok": True, "managed_by": "shell", "active_stream": False})


# ---------------------------------------------------------------------------
# 供 PyO3 顶层 import 调用的函数接口
# ---------------------------------------------------------------------------


def initialize(model_dir: str) -> None:
    _pipeline.initialize(model_dir)


def transcribe_audio(pcm: np.ndarray, sample_rate: int) -> str:
    return _pipeline.transcribe_audio(pcm, sample_rate)


def correct_text(raw: str) -> str:
    """已移除（0.4.0）：恒等返回原文，兼容旧调用方；不加载模型、不改文本。"""
    return _pipeline.correct_text(raw)


def postprocess_text(raw: str, settings_json: str = "") -> str:
    """ASR 原文 → POST_ASR Hook 链 → 最终文本（v2，唯一后处理路径）。

    `settings_json` 由壳侧传入当前设置；留空时从 config.json 读取。
    Rust 壳不再内嵌 ime-post，注入前必经此函数；空结果返回空串（不注入）。
    """
    if not isinstance(raw, str):
        raise ValueError("postprocess_text.raw 必须是字符串")
    if settings_json:
        try:
            cfg = json.loads(settings_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"postprocess_text.settings_json 不是合法 JSON：{exc}") from exc
        if not isinstance(cfg, dict):
            raise ValueError("postprocess_text.settings_json 顶层必须是对象")
    else:
        cfg = asdict(_pipeline._settings())  # noqa: SLF001 - 同包内读取唯一真源
        hooks_block = _hooks_from_config()
        if hooks_block:
            cfg["hooks"] = hooks_block
    return hooks.process_text(raw, cfg)


def status_json() -> str:
    return _pipeline.status_json()


def get_engine_status() -> str:
    """设计文档五接口之一：status_json 的别名（py_call 也走这里）。"""
    return _pipeline.status_json()


def get_settings_json() -> str:
    return _pipeline.get_settings_json()


def update_config(config_json: str | dict) -> str:
    return _pipeline.update_config(config_json)


def set_language(language: str) -> str:
    return _pipeline.set_language(language)


def session_record(record: dict) -> dict:
    return _pipeline.session_record(record)


def shutdown() -> None:
    _pipeline.shutdown()
