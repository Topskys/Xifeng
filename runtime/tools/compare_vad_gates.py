"""编码硬切：保留 vs 去掉 has_speech / trim 的延迟与准确率对比。

    uv run python tools/compare_vad_gates.py [--segment-ms 2500] [--n 10]

方法（直接走 xifeng.pipeline._Engine.transcribe_audio 真实代码路径）：
- 用 hardcut_bypass_vad 开关切换两种模式：
    gates    = 保留 trim + has_speech（v2 C4 原行为）
    no_gates = 原始 PCM 直达 ASR（当前编码硬切行为）
- 准确率：fixtures/quality 的 5 句真人录音，按 segment_ms 硬切成段，逐段
  transcribe_audio 后拼接，与参考文本算 CER（quality_check.cer 口径）。
- 延迟分两类，分开标注可信度：
    门开销     纯 CPU，n 大、不受换页影响 → 数字可信
    transcribe 含 ASR 推理，受环境影响 → 按 benv 档位标注是否可信

环境不可信时只影响延迟数字，CER 是确定性的，仍然有效。
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quality_check import SENTENCES, cer  # noqa: E402
from xifeng import asr, audio, benv, paths, pipeline as pipeline_mod, vad as vadlib  # noqa: E402
from xifeng.trace import percentiles  # noqa: E402

SAMPLE_RATE = 16000


def hard_segments(pcm: np.ndarray, segment_ms: int) -> list[np.ndarray]:
    n = SAMPLE_RATE * segment_ms // 1000
    return [pcm[i : i + n] for i in range(0, len(pcm), n)]


def set_mode(engine: object, gates: bool) -> None:
    """隔离出 trim/has_speech 两个变量：两臂都关 VAD 切段。

    gates=True  → vad_enabled=False, streaming=False → hardcut_bypass_vad=False
                  → 走 prepare_pcm(use_vad=False, trim_silence=True) + has_speech
    gates=False → vad_enabled=False, streaming=True  → hardcut_bypass_vad=True
                  → 原始 PCM 直达 ASR
    """
    engine.vad_enabled = False  # type: ignore[attr-defined]
    engine.streaming_enabled = False if gates else True  # type: ignore[attr-defined]


def transcribe_segments(engine: object, segments: list[np.ndarray], gates: bool) -> tuple[str, list[int]]:
    set_mode(engine, gates)
    texts: list[str] = []
    times: list[int] = []
    for seg in segments:
        t0 = time.perf_counter()
        text = engine.transcribe_audio(seg, SAMPLE_RATE)  # type: ignore[attr-defined]
        times.append(int((time.perf_counter() - t0) * 1000))
        texts.append(text)
    return "".join(texts), times


def gate_cost_ms(pcm: np.ndarray, n: int) -> dict[str, float]:
    """单独计时 trim + has_speech（纯 CPU）。"""
    cfg = vadlib.TrimConfig()
    samples: list[float] = []
    for _ in range(n):
        t0 = time.perf_counter()
        trimmed, _ = vadlib.trim(pcm, cfg, SAMPLE_RATE)
        vadlib.has_speech(trimmed, cfg, SAMPLE_RATE)
        samples.append((time.perf_counter() - t0) * 1000)
    return {
        "mean": statistics.fmean(samples),
        "p50": percentiles([int(s * 1000) for s in samples])["p50"] / 1000,
        "p95": percentiles([int(s * 1000) for s in samples])["p95"] / 1000,
    }


def fmt_ms(values: list[int], trusted: bool) -> str:
    p = percentiles(values)
    tag = "" if trusted else " [不可信]"
    return f"P50 {p['p50']}ms / P95 {p['p95']}ms / mean {int(statistics.fmean(values))}ms{tag}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--segment-ms", type=int, default=2500, help="编码硬切段长（默认 2500）")
    ap.add_argument("--n", type=int, default=10, help="延迟重复次数（默认 10）")
    ap.add_argument("--model-dir", default=str(paths.models_dir()),
                    help="默认解析真实模型目录；绝不退回 mock（否则 CER 无意义）")
    ap.add_argument("--threads", type=int, default=asr.DEFAULT_THREADS)
    args = ap.parse_args()

    env = benv.probe()
    print(f"[env] {env.line()}")
    print(f"[env] 档位={env.tier} 可信={env.trusted()} · {benv.TIER_NOTE[env.tier]}")
    print(f"[cfg] segment_ms={args.segment_ms} n={args.n} threads={args.threads} "
          f"language={asr.DEFAULT_LANGUAGE} itn={asr.DEFAULT_USE_ITN}")
    trusted = env.trusted()

    pipeline_mod.initialize(args.model_dir)
    engine = pipeline_mod._pipeline  # noqa: SLF001
    print(f"[asr] 后端={asr.backend()} ready={engine.ready} model_dir={args.model_dir}")
    if asr.backend() != "sherpa":
        print("[abort] 后端不是 sherpa（模型目录无效），CER 无意义，拒绝继续。")
        return 2

    fixtures = ROOT / "fixtures" / "quality"

    # ---------- 1. 准确率（确定性，不受环境影响） ----------
    print("\n" + "=" * 72)
    print("准确率 CER（5 句真人录音，硬切成段 → 逐段 ASR → 拼接）")
    print("=" * 72)
    scores: dict[str, list[float]] = {"gates": [], "no_gates": []}
    asr_times: dict[str, list[int]] = {"gates": [], "no_gates": []}
    for idx, ref in enumerate(SENTENCES, 1):
        path = fixtures / f"{idx:02d}.wav"
        if not path.exists():
            print(f"[{idx}] 缺少 {path.name}，跳过")
            continue
        pcm, rate = audio.read_wav(path)
        if rate != SAMPLE_RATE:
            print(f"[{idx}] 采样率 {rate}≠16000，跳过")
            continue
        segs = hard_segments(pcm, args.segment_ms)
        row: dict[str, str] = {}
        for mode in ("gates", "no_gates"):
            text, times = transcribe_segments(engine, segs, mode == "gates")
            score = cer(ref, text)
            scores[mode].append(score)
            asr_times[mode].extend(times)
            row[mode] = f"{score * 100:5.1f}% ({len(segs)}段)"
        print(f"[{idx}] gates {row['gates']:>14}  |  no_gates {row['no_gates']:>14}   参考：{ref}")
    print("-" * 72)
    for mode in ("gates", "no_gates"):
        vals = scores[mode]
        if vals:
            print(f"  平均 CER [{mode:8s}] = {statistics.fmean(vals) * 100:.1f}%  "
                  f"(逐句 {', '.join(f'{v*100:.0f}' for v in vals)})")

    # ---------- 2. 门开销（可信） ----------
    print("\n" + "=" * 72)
    print(f"门开销 trim+has_speech 单独计时（n={args.n * 20}，纯 CPU，可信）")
    print("=" * 72)
    speech_seg = hard_segments(audio.read_wav(fixtures / "01.wav")[0], args.segment_ms)[0]
    silence_seg = np.zeros(SAMPLE_RATE * args.segment_ms // 1000, dtype=np.int16)
    for label, seg in (("语音段", speech_seg), ("静音段", silence_seg)):
        c = gate_cost_ms(seg, args.n * 20)
        print(f"  {label}: mean {c['mean']:.3f}ms / P50 {c['p50']:.3f}ms / P95 {c['p95']:.3f}ms")

    # ---------- 3. transcribe_audio 端到端（按环境标注可信度） ----------
    print("\n" + "=" * 72)
    print(f"transcribe_audio 端到端（n={args.n}，含 ASR；{'可信' if trusted else '不可信，仅参考'}）")
    print("=" * 72)
    for label, seg in (("语音段", speech_seg), ("静音段", silence_seg)):
        for mode in ("gates", "no_gates"):
            set_mode(engine, mode == "gates")
            times: list[int] = []
            texts: list[str] = []
            for _ in range(args.n):
                t0 = time.perf_counter()
                texts.append(engine.transcribe_audio(seg, SAMPLE_RATE))
                times.append(int((time.perf_counter() - t0) * 1000))
            non_empty = sum(1 for t in texts if t)
            sample = repr(texts[0]) if texts else ""
            print(f"  {label:4s} [{mode:8s}] {fmt_ms(times, trusted)} · 非空 {non_empty}/{args.n}"
                  f" · 首条={sample}")

    print("\n注：gates 模式对静音段会在 has_speech 处判空并跳过 ASR（快且无幻觉）；"
          "no_gates 会把静音送进 ASR（慢且可能出幻觉文本）。")
    print("    语音段两条路都跑 ASR，延迟差≈门开销；准确率差来自 trim 与静音段是否被丢。")
    pipeline_mod.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
