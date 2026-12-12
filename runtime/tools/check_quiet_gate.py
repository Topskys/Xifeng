"""轻声有效语音下 has_speech 是否误杀：误杀点 + CER 代价。

    uv run python tools/check_quiet_gate.py

方法：把 5 句真人录音按振幅系数缩放（模拟不同响度的说话），对每档测：
- has_speech / trim+has_speech 是否判空（判空 = 用户说的话被整段丢掉）
- 保留门：走 prepare_pcm + has_speech，被判空则 CER=100%
- 去掉门：原始 PCM 直达 ASR（编码硬切模式）
比较两者 CER，判断"去掉门"是否在轻声场景真正救回有效语音。

判读：
- 若某档 has_speech=False 但去掉门 CER 明显更低 → 门在该响度误杀，去门有道理；
  但注意去门同时在静音段注入幻觉（见 compare_vad_gates.py）。
- 若所有 realistic 档位（≥0.05）都没有误杀 → 门的误杀风险被夸大，
  正确做法是调阈值而非整道门去掉。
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
from xifeng import asr, audio, benv, paths, pipeline as pipeline_mod, vad as vadlib  # noqa: E402

SAMPLE_RATE = 16000
SCALES = (1.0, 0.5, 0.3, 0.2, 0.1, 0.05, 0.03, 0.02, 0.01)


def set_mode(engine: object, mode: str, base_trim: bool) -> None:
    """三臂都关 VAD 切段，只隔离 trim / has_speech。

    gates    = trim + has_speech（C4 原行为）
    no_trim  = 只去 trim，保留 has_speech（推荐折中）
    no_gates = trim + has_speech 全去（当前编码硬切）
    """
    engine.vad_enabled = False  # type: ignore[attr-defined]
    engine.streaming_enabled = mode != "gates" and mode != "no_trim"  # type: ignore[attr-defined]
    engine.trim_silence = base_trim if mode != "no_trim" else False  # type: ignore[attr-defined]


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
    args = ap.parse_args()

    env = benv.probe()
    print(f"[env] {env.line()}")
    print(f"[env] 档位={env.tier} 可信={env.trusted()}")
    print(f"[cfg] scales={SCALES} segment_ms={args.segment_ms} "
          f"language={asr.DEFAULT_LANGUAGE} itn={asr.DEFAULT_USE_ITN}")

    pipeline_mod.initialize(args.model_dir)
    engine = pipeline_mod._pipeline  # noqa: SLF001
    print(f"[asr] 后端={asr.backend()} ready={engine.ready}")
    if asr.backend() != "sherpa":
        print("[abort] 非 sherpa，CER 无意义")
        return 2

    fixtures = ROOT / "fixtures" / "quality"
    wavs = [fixtures / f"{i:02d}.wav" for i in range(1, 6)]
    originals = [(ref, audio.read_wav(p)[0]) for ref, p in zip(SENTENCES, wavs)
                 if p.exists()]
    if len(originals) != 5:
        print(f"[abort] 需要 5 个录音，实际 {len(originals)}")
        return 2

    # (scale) -> {has_speech count, CER(gates), CER(no_gates), dropped count}
    rows: dict[float, dict[str, object]] = {}
    n_seg = args.segment_ms * SAMPLE_RATE // 1000
    base_trim = bool(engine.trim_silence)  # noqa: SLF001

    for scale in SCALES:
        cer_g: list[float] = []
        cer_t: list[float] = []
        cer_n: list[float] = []
        speech_cnt = 0
        dropped_g = 0
        peaks: list[float] = []
        for ref, orig in originals:
            pcm = np.clip(np.round(orig.astype(np.float64) * scale), -32767, 32767).astype(np.int16)
            peaks.append(peak_rms(pcm))
            segs = [pcm[i : i + n_seg] for i in range(0, len(pcm), n_seg)]

            # 门是否判空（整句级，与 has_speech 调用口径一致）
            speech_cnt += int(vadlib.has_speech(pcm, vadlib.TrimConfig(), SAMPLE_RATE))

            for mode, sink in (("gates", cer_g), ("no_trim", cer_t), ("no_gates", cer_n)):
                set_mode(engine, mode, base_trim)
                text = "".join(engine.transcribe_audio(s, SAMPLE_RATE) for s in segs)
                if mode == "gates":
                    dropped_g += int(text == "")
                sink.append(cer(ref, text))

        rows[scale] = {
            "peak": statistics.fmean(peaks),
            "speech": speech_cnt,
            "cer_g": statistics.fmean(cer_g),
            "cer_t": statistics.fmean(cer_t),
            "cer_n": statistics.fmean(cer_n),
            "dropped": dropped_g,
        }
        print(f"  完成 scale={scale}")

    print("\n" + "=" * 84)
    print("轻声缩放 → has_speech 误杀点 / 保留门 vs 去掉门 CER")
    print("=" * 84)
    print(f"{'scale':>6} {'peakRMS':>9} {'有语音':>7} {'门丢句':>7} "
          f"{'CER保留门':>10} {'CER只去trim':>12} {'CER全去门':>10} {'去trim收益':>11}")
    print("-" * 84)
    for scale in SCALES:
        r = rows[scale]
        gain = (float(r["cer_g"]) - float(r["cer_t"])) * 100  # type: ignore[arg-type]
        flag = " ← 门误杀" if int(r["dropped"]) > 0 else ""
        print(f"{scale:>6.2f} {float(r['peak']):>9.0f} {int(r['speech']):>5}/5 "
              f"{int(r['dropped']):>5}/5 {float(r['cer_g'])*100:>9.1f}% "
              f"{float(r['cer_t'])*100:>11.1f}% {float(r['cer_n'])*100:>9.1f}% "
              f"{gain:>+10.1f}pp{flag}")

    print("\n判读：'CER只去trim' 若接近 'CER全去门' 且 'CER保留门' 明显更高 → "
          "伤轻声的是 trim，不是 has_speech；")
    print("      此时正确做法是去掉 trim、保留 has_speech（仍挡静音幻觉，符合 C4）。")
    print("      has_speech 的 abs_floor=200：peakRMS 低于 200 才会直接判无语音（≈scale 0.03）。")
    print("      静音段注入幻觉的代价见 tools/compare_vad_gates.py，未在此表计入。")
    pipeline_mod.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
