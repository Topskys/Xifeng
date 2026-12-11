"""PRE/POST ASR Hook 链测试（v2）。"""

from __future__ import annotations

import numpy as np
import pytest

from xifeng import hooks


def test_default_post_asr_chain() -> None:
    assert hooks.run_hooks("post_asr", hooks.Context(stage="post_asr", text="呃，今天开会。")).text == "今天开会。"


def test_terminology_and_replacement_are_deterministic() -> None:
    settings = {
        "hooks": {
            "terminology": {"溪风": "Xifeng"},
            "replacement": {"嗯嗯": "嗯"},
        }
    }
    ctx = hooks.run_hooks(
        "post_asr",
        hooks.Context(stage="post_asr", text="溪风，嗯嗯，收到。"),
        settings,
    )
    assert ctx.drop is False
    # replacement 把「嗯嗯」改成「嗯」，终 Hook postprocess 再清掉孤立语气词
    assert ctx.text == "Xifeng，收到。"


def test_postprocess_is_mandatory_terminal_hook() -> None:
    # 即使配置里把 postprocess 删掉，也必须补回链尾。
    settings = {"hooks": {"post_asr": ["terminology"]}}
    ctx = hooks.run_hooks(
        "post_asr", hooks.Context(stage="post_asr", text="谢谢观看"), settings
    )
    assert ctx.drop is True  # 幻觉句被必经终 Hook 拦下
    assert ctx.text == ""


def test_empty_result_is_dropped() -> None:
    ctx = hooks.run_hooks("post_asr", hooks.Context(stage="post_asr", text="，。？！"))
    assert ctx.drop is True


def test_process_text_returns_empty_string_on_drop() -> None:
    assert hooks.process_text("谢谢观看") == ""
    assert hooks.process_text("呃，今天开会。") == "今天开会。"


def test_unknown_hook_name_fails_loudly() -> None:
    with pytest.raises(ValueError, match="未知 post_asr Hook"):
        hooks.run_hooks(
            "post_asr",
            hooks.Context(stage="post_asr", text="你好"),
            {"hooks": {"post_asr": ["not_exist"]}},
        )


def test_pre_asr_silence_gate_drops_all_silent_pcm() -> None:
    ctx = hooks.run_hooks(
        "pre_asr",
        hooks.Context(stage="pre_asr", pcm=np.zeros(16000, dtype=np.int16), sample_rate=16000),
    )
    assert ctx.drop is True


def test_pre_asr_keeps_voiced_pcm_and_records_segments() -> None:
    pcm = np.zeros(16000, dtype=np.int16)
    wave = np.where(np.arange(16000) % 2 == 0, 3000, -3000).astype(np.int16)
    pcm[4000:12000] = wave[4000:12000]
    ctx = hooks.run_hooks(
        "pre_asr", hooks.Context(stage="pre_asr", pcm=pcm, sample_rate=16000)
    )
    assert ctx.drop is False
    assert "segments" in ctx.meta
