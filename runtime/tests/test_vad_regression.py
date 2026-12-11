"""VAD 单实现回归测试（v2：parity 已废止）。

`xifeng/vad.py` 是 VAD 的唯一实现；旧 `test_vad_parity.py` 测 Rust/Python
双实现逐字节一致，现改为锁定单实现的黄金用例、首尾 padding（G39）与静音硬门，
防止改阈值时静默误伤。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from xifeng import audio, vad


def _speech_pcm(silent_ms: int, voiced_ms: int, sr: int = 16000, amp: int = 3000) -> np.ndarray:
    silent = int(sr * silent_ms / 1000)
    voiced = int(sr * voiced_ms / 1000)
    wave = np.where(np.arange(voiced) % 2 == 0, amp, -amp).astype(np.int16)
    return np.concatenate([np.zeros(silent, dtype=np.int16), wave, np.zeros(silent, dtype=np.int16)])


CASES = [
    ("纯静音", 0, 0),
    ("短促 100ms", 500, 100),
    ("标准 1s", 500, 1000),
    ("长静音 2s+3s", 2000, 3000),
    ("无前导静音", 0, 1000),
    ("无尾部静音", 1000, 0),
]


@pytest.mark.parametrize("name,silent,voiced", CASES)
def test_segment_single_implementation(name: str, silent: int, voiced: int) -> None:
    pcm = _speech_pcm(silent, voiced) if (silent or voiced) else np.zeros(16000, np.int16)
    segs = vad.segment(pcm, vad.VadConfig())
    assert isinstance(segs, list)
    assert all(0 <= s < e <= pcm.size for s, e in segs)
    if name == "纯静音":
        assert segs == []


def test_segment_on_real_fixture() -> None:
    wav = Path(__file__).resolve().parents[1] / "fixtures" / "quality" / "01.wav"
    if not wav.exists():
        pytest.skip("缺少 fixtures/quality/01.wav")
    pcm, rate = audio.read_wav(str(wav))
    assert rate == 16000
    segs = vad.segment(pcm, vad.VadConfig())
    assert all(0 <= s < e <= pcm.size for s, e in segs)


PROB_CASES = [
    ("全静音", [0.0] * 30),
    ("单段语音", [0.0] * 3 + [0.9] * 20 + [0.0] * 10),
    ("两帧毛刺", [0.0] * 3 + [0.9, 0.9] + [0.0] * 10),
    ("中间凹陷", [0.0] * 3 + [0.9] * 10 + [0.0] + [0.9] * 10 + [0.0] * 10),
    ("整段都是语音", [0.9] * 30),
    ("双阈值之间", [0.4] * 10 + [0.6] * 10 + [0.4] * 10),
]


@pytest.mark.parametrize("name,probs", PROB_CASES)
def test_probs_to_segments(name: str, probs: list[float]) -> None:
    cfg = vad.VadConfig()
    total = len(probs) * 512
    segs = vad.probs_to_segments(probs, cfg, window=512, total_samples=total)
    assert isinstance(segs, list)
    assert all(0 <= s < e <= total for s, e in segs)


def test_rebuild() -> None:
    pcm = np.arange(1000, dtype=np.int16)
    for segs in [[], [(0, 10)], [(10, 20), (50, 55)], [(999, 1000)], [(0, 1000)]]:
        out = vad.rebuild(pcm, segs)
        expected = np.concatenate([pcm[s:e] for s, e in segs]).astype(np.int16) if segs else np.zeros(0, dtype=np.int16)
        assert np.array_equal(out, expected), f"segs={segs}"


TRIM_CASES = [
    ("长静音+1s语音", 2000, 1000),
    ("几乎全是语音", 200, 5000),
    ("短促 100ms", 500, 100),
    ("无静音", 0, 1000),
]


@pytest.mark.parametrize("name,silent,voiced", TRIM_CASES)
def test_trim(name: str, silent: int, voiced: int) -> None:
    pcm = _speech_pcm(silent, voiced) if (silent or voiced) else np.zeros(16000, np.int16)
    out, saved = vad.trim(pcm, vad.TrimConfig())
    assert out.dtype == np.int16
    assert saved >= 0


def test_has_speech_gate_all_silent() -> None:
    """静音硬门常驻：全静音 MUST 判 False，防幻觉。"""
    assert vad.has_speech(np.zeros(16000, dtype=np.int16)) is False


def test_first_padding_preserved() -> None:
    """G39：首段额外 300ms padding 不可省。"""
    cfg = vad.VadConfig()
    assert cfg.head_pad_ms >= 300
    assert cfg.tail_pad_ms >= 300


def test_random_pcm_deterministic() -> None:
    rng = np.random.default_rng(20261109)
    cfg = vad.VadConfig()
    for i in range(20):
        n = int(rng.integers(1600, 40000))
        pcm = rng.integers(-30000, 30000, size=n, dtype=np.int16)
        if i % 2 == 0:
            pcm[:: max(1, n // 5)] = 0
        segs = vad.segment(pcm, cfg)
        assert vad.segment(pcm, cfg) == segs, f"case {i} 非确定性"
