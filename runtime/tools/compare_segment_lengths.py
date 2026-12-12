"""整句 vs 固定长度分段：CER 与 ASR 延迟对照。

    uv run python tools/compare_segment_lengths.py

用 fixtures/quality 的 5 句真人录音，分别按 整句 / 2s / 5s / 8s / 10s / 15s / 20s
切段。每段走真实 _Engine.transcribe_audio（VAD + trim + has_speech 照常），
各段文本顺序拼接后算 CER；同时记录每段 ASR 耗时与切段数。

注意：录音实际时长 4.6–8.0s，所以 ≥10s 的档位对它们只有一个段，等同整句。
CER 是确定性的；ASR 延迟按 benv 档位标注可信度。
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
from xifeng import asr, audio, benv, paths, pipeline as pipeline_mod  # noqa: E402
from xifeng.trace import percentiles  # noqa: E402

SAMPLE_RATE = 16000
CONFIGS = [("整句", 0), ("2s", 2000), ("5s", 5000), ("8s", 8000),
           ("10s", 10000), ("15s", 15000), ("20s", 20000)]


def split(pcm: np.ndarray, segment_ms: int) -> list[np.ndarray]:
    if segment_ms <= 0:
        return [pcm]
    n = SAMPLE_RATE * segment_ms // 1000
    return [pcm[i : i + n] for i in range(0, len(pcm), n)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model-dir", default=str(paths.models_dir()))
    ap.add_argument("--threads", type=int, default=asr.DEFAULT_THREADS)
    args = ap.parse_args()

    env = benv.probe()
    print(f"[env] {env.line()}")
    print(f"[env] 档位={env.tier} 可信={env.trusted()} · {benv.TIER_NOTE[env.tier]}")
    print(f"[cfg] language={asr.DEFAULT_LANGUAGE} itn={asr.DEFAULT_USE_ITN} threads={args.threads}")
    trusted = env.trusted()

    pipeline_mod.initialize(args.model_dir)
    engine = pipeline_mod._pipeline  # noqa: SLF001
    print(f"[asr] 后端={asr.backend()} ready={engine.ready}")
    if asr.backend() != "sherpa":
        print("[abort] 非 sherpa，CER 无意义")
        return 2

    # 固定为文档默认口径，避免用户 config.json 的自定义值影响可比性
    engine.vad_enabled = True
    engine.trim_silence = True
    engine.gate_abs_floor = 100
    engine.trim_lead_ms = 200
    engine.trim_tail_ms = 300
    engine.vad_merge_gap_ms = 100
    engine.vad_min_speech_ms = 0
    print("[cfg] 固定默认：vad=on trim=on abs_floor=100 lead=200 tail=300 "
          "merge_gap=100 min_speech=0")

    fixtures = ROOT / "fixtures" / "quality"
    samples: list[tuple[str, np.ndarray]] = []
    for idx, ref in enumerate(SENTENCES, 1):
        path = fixtures / f"{idx:02d}.wav"
        if not path.exists():
            continue
        pcm, rate = audio.read_wav(path)
        if rate == SAMPLE_RATE:
            samples.append((ref, pcm))
            print(f"[wav] {idx:02d}.wav {len(pcm) / SAMPLE_RATE:.2f}s")
    if len(samples) != 5:
        print(f"[abort] 需要 5 个录音，实际 {len(samples)}")
        return 2

    results: list[tuple[str, list[float], list[int], list[int]]] = []
    for label, segment_ms in CONFIGS:
        cers: list[float] = []
        all_ms: list[int] = []
        seg_counts: list[int] = []
        for ref, pcm in samples:
            segs = split(pcm, segment_ms)
            texts: list[str] = []
            t0 = time.perf_counter()
            for seg in segs:
                texts.append(engine.transcribe_audio(seg, SAMPLE_RATE))
            all_ms.append(int((time.perf_counter() - t0) * 1000))
            seg_counts.append(len(segs))
            cers.append(cer(ref, "".join(texts)))
        results.append((label, cers, all_ms, seg_counts))
        print(f"  完成 {label}")

    print("\n" + "=" * 88)
    print("整句 vs 固定长度分段（5 句真人录音；每段真实 transcribe_audio 后拼接）")
    print("=" * 88)
    print(f"{'配置':>6} {'平均CER':>9} {'逐句CER':>26} {'平均段数':>9} "
          f"{'总耗时P50':>11} {'总耗时P95':>11}")
    print("-" * 88)
    for label, cers, ms, counts in results:
        p = percentiles(ms)
        tag = "" if trusted else " [不可信]"
        per = ",".join(f"{c * 100:.0f}" for c in cers)
        print(f"{label:>6} {statistics.fmean(cers) * 100:>8.1f}% {per:>26} "
              f"{statistics.fmean(counts):>9.1f} {p['p50']:>9}ms{tag} {p['p95']:>9}ms{tag}")

    print("\n注：录音 4.6–8.0s，≥10s 档位只切成 1 段，等同整句；CER 相同属预期。")
    print("    分段会引入词内切点，CER 上升是 G47 已有的权衡；时长越短切得越碎。")
    print("    总耗时 = 各段 ASR 串行耗时之和（含 VAD/trim 门），不含注入与 e2e 其余阶段。")

    # ---- 长录音：5 句拼接（句间 300ms 静音），让 10/15/20s 档位真正切到 ----
    gap = np.zeros(SAMPLE_RATE * 300 // 1000, dtype=np.int16)
    long_parts: list[np.ndarray] = []
    for _, pcm in samples:
        long_parts.append(pcm)
        long_parts.append(gap)
    long_pcm = np.concatenate(long_parts)
    long_ref = "".join(SENTENCES)
    print("\n" + "=" * 88)
    print(f"长录音对照：5 句拼接 + 句间 300ms 静音，共 {len(long_pcm) / SAMPLE_RATE:.1f}s")
    print("=" * 88)
    print(f"{'配置':>6} {'CER':>8} {'段数':>6} {'总耗时P50':>11} {'总耗时P95':>11}")
    print("-" * 88)
    for label, segment_ms in CONFIGS:
        segs = split(long_pcm, segment_ms)
        texts: list[str] = []
        times: list[int] = []
        for seg in segs:
            t0 = time.perf_counter()
            texts.append(engine.transcribe_audio(seg, SAMPLE_RATE))
            times.append(int((time.perf_counter() - t0) * 1000))
        score = cer(long_ref, "".join(texts))
        p = percentiles(times)
        tag = "" if trusted else " [不可信]"
        print(f"{label:>6} {score * 100:>7.1f}% {len(segs):>6} "
              f"{p['p50']:>9}ms{tag} {p['p95']:>9}ms{tag}")
    print("\n注：长录音是拼接样本（非自然连续说话），只用于量化各切段档位的行为差异。")
    pipeline_mod.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
