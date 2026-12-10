"""零拷贝音频桥接：Rust 采集线程产出的原始 PCM 帧经 numpy 直传，无需 base64 编码/JSON 序列化。

契约（Rust PyO3 直接 import）：
    wrap_pcm_i16(raw: bytes, sample_rate: int = 16000) -> np.ndarray
    as_contiguous_f32(arr) -> np.ndarray

`wrap_pcm_i16` ** MUST 零拷贝 **：`np.frombuffer` 返回的是底层缓冲区的只读视图，
没有 astype/tobytes，也不会偷偷归一化。i16 → float32 的转换与连续化交给
`as_contiguous_f32`，而 SenseVoice 需要的 i16 → float32/32768 归一化统一在
`asr.transcribe` 内部完成（那里的 frombuffer 同样是视图）。这样热路径上
只有一次不可避免的数值转换，没有整段音频的字节复制。
"""

from __future__ import annotations

import numpy as np


def wrap_pcm_i16(raw: bytes, sample_rate: int = 16000) -> np.ndarray:
    """把 bytes 形式的 i16 LE PCM 包成**零拷贝只读** ndarray 视图。

    `sample_rate` 只用于接口对称/参数校验，不改变数据本身；VAD/ASR 的采样率
    由 `transcribe_audio(pcm, sample_rate)` 显式传入，禁止隐式假设。
    """
    if not isinstance(sample_rate, int) or isinstance(sample_rate, bool) or sample_rate <= 0:
        raise ValueError(f"sample_rate 必须是正整数，收到 {sample_rate!r}")
    # dtype '<i2' 显式小端；bytes 不可写 → frombuffer 视图天然只读，
    # 且与 raw 共享内存（np.shares_memory 为真），全程无字节复制。
    return np.frombuffer(raw, dtype="<i2")


def as_contiguous_f32(arr: np.ndarray) -> np.ndarray:
    """确保底层是连续 float32，避免 sherpa-onnx 收到非连续视图报错。

    已是连续 float32 时原样返回（不复制）；否则才做一次必要的转换。
    """
    if not isinstance(arr, np.ndarray):
        arr = np.asarray(arr)
    if arr.dtype == np.float32 and arr.flags["C_CONTIGUOUS"]:
        return arr
    return np.ascontiguousarray(arr, dtype=np.float32)
