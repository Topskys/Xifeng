"""轻声有效语音下 trim/has_speech 是否误杀：误杀点 + CER 代价。

    uv run python tools/check_quiet_gate.py [--abs-floor 200]

把 5 句真人录音按振幅系数缩放（模拟不同响度），三臂直接调 vad + asr 模拟：
    gates    = trim + has_speech（C4 原行为）
    no_trim  = 只去 trim，保留 has_speech（折中）
    no_gates = 两门全去（原编码硬切行为）
--abs-floor 默认 200 = 当初实测口径；生产默认已调到 100。
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quality_check import SENTENCES, cer  # noqa: E402
from xifeng import asr, audio, paths, vad as vadlib  # noqa: E402

SAMPLE_RATE = 16000
SCALES = (1.0, 0.5, 0.3, 0.2, 0.1, 0.05, 0.03, 0.02, 0.01)


def recognize(pcm: np.ndarray, mode: str, cfg: vadlib.TrimConfig) -> str:
    """mode: gates | no_trim | no_gates；返回识别文本（空 = 被门丢掉）。"""
    data = pcm
    if mode == "gates":
        data, _ = vadlib.trim(pcm, cfg, SAMPLE_RATE)
        if data.size == 0 or not vadlib.has_speech(data, cfg, SAMPLE_RATE):
            return ""
    elif mode == "no_trim":
        if not vadlib.has_speech(pcm, cfg, SAMPLE_RATE):
            return ""
    return str(asr.transcribe(data, SAMPLE_RATE).get("text", ""))


def peak_rms(pcm: np.ndarray) -> float:
    n = len(pcm) // 480
    if n == 0:
        return 0.0
    fr = pcm[: n * 480].reshape(n, 480).astype(np.float64)
    return float(np.sqrt(np.mean(fr**2, axis=1)).max())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model-dir", default=str(paths.models_dir()))
    ap.add_argument("--threads", type=int, default=asr.DEFAULT_THREADS)
    ap.add_argument("--segment-ms", type=int, default=2500)
    ap.add_argument("--abs-floor", type=int, default=200, help="实测口径；生产默认 100")
    args = ap.parse_args()

    print(f"[cfg] scales={SCALES} segment_ms={args.segment_ms} abs_floor={args.abs_floor} "
          f"language={asr.DEFAULT_LANGUAGE} itn={asr.DEFAULT_USE_ITN}")
    asr.load(model_dir=args.model_dir, threads=args.threads, backend="auto",
             language=asr.DEFAULT_LANGUAGE, use_itn=asr.DEFAULT_USE_ITN)
    asr.warmup()
    print(f"[asr] 后端={asr.backend()}")
    if asr.backend() != "sherpa":
        print("[abort] 非 sherpa，CER 无意义")
        return 2

    cfg = vadlib.TrimConfig(abs_floor=args.abs_floor)
    fixtures = ROOT / "fixtures" / "quality"
    wavs = [fixtures / f"{i:02d}.wav" for i in range(1, 6)]
    originals = [(ref, audio.read_wav(p)[0]) for ref, p in zip(SENTENCES, wavs) if p.exists()]
    if len(originals) != 5:
        print(f"[abort] 需要 5 个录音，实际 {len(originals)}")
        return 2

    rows: dict[float, dict[str, object]] = {}
    n_seg = args.segment_ms * SAMPLE_RATE // 1000
    for scale in SCALES:
        cers = {"gates": [], "no_trim": [], "no_gates": []}
        speech_cnt = 0
        dropped_g = 0
        peaks: list[float] = []
        for ref, orig in originals:
            pcm = np.clip(np.round(orig.astype(np.float64) * scale), -32767, 32767).astype(np.int16)
            peaks.append(peak_rms(pcm))
            segs = [pcm[i : i + n_seg] for i in range(0, len(pcm), n_seg)]
            speech_cnt += int(vadlib.has_speech(pcm, vadlib.TrimConfig(abs_floor=args.abs_floor), SAMPLE_RATE))
            for mode in cers:
                text = "".join(recognize(s, mode, cfg) for s in segs)
                if mode == "gates":
                    dropped_g += int(text == "")
                cers[mode].append(cer(ref, text))
        rows[scale] = {
            "peak": statistics.fmean(peaks),
            "speech": speech_cnt,
            "dropped": dropped_g,
            **{f"cer_{m}": statistics.fmean(v) for m, v in cers.items()},
        }
        print(f"  完成 scale={scale}")

    print("\n" + "=" * 84)
    print("轻声缩放 → has_speech 误杀点 / 三臂 CER")
    print("=" * 84)
    print(f"{'scale':>6} {'peakRMS':>9} {'有语音':>7} {'门丢句':>7} "
          f"{'CER保留门':>10} {'CER只去trim':>12} {'CER全去门':>10}")
    print("-" * 84)
    for scale in SCALES:
        r = rows[scale]
        flag = " ← 门误杀" if int(r["dropped"]) > 0 else ""
        print(f"{scale:>6.2f} {float(r['peak']):>9.0f} {int(r['speech']):>5}/5 "
              f"{int(r['dropped']):>5}/5 {float(r['cer_gates'])*100:>9.1f}% "
              f"{float(r['cer_no_trim'])*100:>11.1f}% {float(r['cer_no_gates'])*100:>9.1f}%{flag}")

    print("\n判读：'CER只去trim' 接近 'CER全去门' 且 'CER保留门' 更高 → 伤轻声的是 trim。")
    print("      abs_floor=100（生产默认）可救回 0.03 轻声且仍挡 σ=80 底噪，见 configuration.md。")
    asr.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
