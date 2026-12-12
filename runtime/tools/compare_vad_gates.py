"""编码硬切对比：保留 vs 去掉 trim / has_speech 的延迟与准确率。

    uv run python tools/compare_vad_gates.py --n 10 [--abs-floor 200]

两臂直接调 vad + asr 模拟（引擎现已始终过门，不再有绕过开关）：
    gates    = trim + has_speech（C4 原行为）
    no_gates = 原始 PCM 直达 ASR
--abs-floor 默认 200 = 当初实测口径；生产默认已调到 100（见 configuration.md）。

准确率：fixtures/quality 的 5 句真人录音按 2.5s 硬切成段，逐段识别后拼接算 CER。
延迟分门开销（纯 CPU，可信）与含 ASR 的 transcribe（按 benv 档位标注）两类。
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
from xifeng import asr, audio, benv, paths, vad as vadlib  # noqa: E402
from xifeng.trace import percentiles  # noqa: E402

SAMPLE_RATE = 16000


def recognize(pcm: np.ndarray, gates: bool, cfg: vadlib.TrimConfig) -> tuple[str, int]:
    """gates=True 过 trim+has_speech；False 原始 PCM 直达 ASR。返回 (文本, 耗时ms)。"""
    t0 = time.perf_counter()
    if gates:
        data, _ = vadlib.trim(pcm, cfg, SAMPLE_RATE)
        if data.size == 0 or not vadlib.has_speech(data, cfg, SAMPLE_RATE):
            return "", int((time.perf_counter() - t0) * 1000)
    else:
        data = pcm
    text = str(asr.transcribe(data, SAMPLE_RATE).get("text", ""))
    return text, int((time.perf_counter() - t0) * 1000)


def hard_segments(pcm: np.ndarray, segment_ms: int) -> list[np.ndarray]:
    n = SAMPLE_RATE * segment_ms // 1000
    return [pcm[i : i + n] for i in range(0, len(pcm), n)]


def transcribe_segments(
    segments: list[np.ndarray], gates: bool, cfg: vadlib.TrimConfig
) -> tuple[str, list[int]]:
    texts: list[str] = []
    times: list[int] = []
    for seg in segments:
        text, ms = recognize(seg, gates, cfg)
        texts.append(text)
        times.append(ms)
    return "".join(texts), times


def gate_cost_ms(pcm: np.ndarray, n: int, cfg: vadlib.TrimConfig) -> dict[str, float]:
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
    ap.add_argument("--segment-ms", type=int, default=2500)
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--abs-floor", type=int, default=200, help="实测口径；生产默认 100")
    ap.add_argument("--model-dir", default=str(paths.models_dir()))
    ap.add_argument("--threads", type=int, default=asr.DEFAULT_THREADS)
    args = ap.parse_args()

    env = benv.probe()
    print(f"[env] {env.line()}")
    print(f"[env] 档位={env.tier} 可信={env.trusted()} · {benv.TIER_NOTE[env.tier]}")
    print(f"[cfg] segment_ms={args.segment_ms} n={args.n} abs_floor={args.abs_floor} "
          f"threads={args.threads} language={asr.DEFAULT_LANGUAGE} itn={asr.DEFAULT_USE_ITN}")
    trusted = env.trusted()

    asr.load(model_dir=args.model_dir, threads=args.threads, backend="auto",
             language=asr.DEFAULT_LANGUAGE, use_itn=asr.DEFAULT_USE_ITN)
    asr.warmup()
    print(f"[asr] 后端={asr.backend()}")
    if asr.backend() != "sherpa":
        print("[abort] 非 sherpa，CER 无意义")
        return 2

    cfg = vadlib.TrimConfig(abs_floor=args.abs_floor)
    fixtures = ROOT / "fixtures" / "quality"

    # 1. 准确率
    print("\n" + "=" * 72)
    print("准确率 CER（5 句真人录音，硬切成段 → 识别 → 拼接）")
    print("=" * 72)
    scores: dict[str, list[float]] = {"gates": [], "no_gates": []}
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
        row = {}
        for mode in ("gates", "no_gates"):
            text, _ = transcribe_segments(segs, mode == "gates", cfg)
            score = cer(ref, text)
            scores[mode].append(score)
            row[mode] = f"{score * 100:5.1f}% ({len(segs)}段)"
        print(f"[{idx}] gates {row['gates']:>14}  |  no_gates {row['no_gates']:>14}")
    print("-" * 72)
    for mode in ("gates", "no_gates"):
        vals = scores[mode]
        if vals:
            print(f"  平均 CER [{mode:8s}] = {statistics.fmean(vals) * 100:.1f}%")

    # 2. 门开销
    print("\n" + "=" * 72)
    print(f"门开销 trim+has_speech 单独计时（n={args.n * 20}，纯 CPU，可信）")
    print("=" * 72)
    speech_seg = hard_segments(audio.read_wav(fixtures / "01.wav")[0], args.segment_ms)[0]
    silence_seg = np.zeros(SAMPLE_RATE * args.segment_ms // 1000, dtype=np.int16)
    for label, seg in (("语音段", speech_seg), ("静音段", silence_seg)):
        c = gate_cost_ms(seg, args.n * 20, cfg)
        print(f"  {label}: mean {c['mean']:.3f}ms / P50 {c['p50']:.3f}ms / P95 {c['p95']:.3f}ms")

    # 3. 识别端到端
    print("\n" + "=" * 72)
    print(f"识别端到端（n={args.n}，含 ASR；{'可信' if trusted else '不可信，仅参考'}）")
    print("=" * 72)
    for label, seg in (("语音段", speech_seg), ("静音段", silence_seg)):
        for mode in ("gates", "no_gates"):
            times: list[int] = []
            texts: list[str] = []
            for _ in range(args.n):
                text, ms = recognize(seg, mode == "gates", cfg)
                texts.append(text)
                times.append(ms)
            non_empty = sum(1 for t in texts if t)
            print(f"  {label:4s} [{mode:8s}] {fmt_ms(times, trusted)} · 非空 {non_empty}/{args.n}"
                  f" · 首条={texts[0]!r}")

    print("\n注：gates 对静音在 has_speech 判空并跳过 ASR；no_gates 送进 ASR 会出幻觉且更慢。")
    asr.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
