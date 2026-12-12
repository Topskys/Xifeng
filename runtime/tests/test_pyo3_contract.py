"""PyO3 顶层接口契约探针。

不需要真实模型：用桩验证 Rust 直接 import 的函数全部可调用、返回类型正确、
语言显式传递、DB 落在 %LOCALAPPDATA%、LLM 纠错已移除（correct_text 恒等且不加载模型）、
日志不记录识别文本。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from xifeng import asr, bridge, config, correction, pipeline, settings, vad as vadlib


class _VadStub:
    cfg = vadlib.VadConfig()

    def segment(self, pcm: np.ndarray, cfg: object = None):  # noqa: ANN001
        return [(0, len(pcm))] if len(pcm) else []

    def close(self) -> None:
        pass


@pytest.fixture
def engine_stub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # noqa: ANN201
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    models = tmp_path / "models"
    models.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("IME_DATA_DIR", str(data))
    monkeypatch.setenv("IME_MODELS_DIR", str(models))
    monkeypatch.setenv("IME_VAD_MODEL", str(models / "silero_vad.onnx"))
    monkeypatch.setenv("IME_LLM_MODEL", str(models / "qwen.gguf"))
    monkeypatch.delenv("IME_DB", raising=False)
    monkeypatch.delenv("XIFENG_MOCK_TEXT", raising=False)

    # 真实 config.json：验证设置单一真源，而不是 pipeline 里的硬编码
    (data / "config.json").write_text(
        json.dumps({
            "language": "en",
            "threads": 2,
            "use_itn": False,
            "model_correct": True,
            "store_text": True,
        }),
        encoding="utf-8",
    )

    calls: dict[str, object] = {"load_kwargs": [], "asr_input": [], "correction_calls": []}
    state = {"backend": ""}

    def fake_load(**kwargs):  # noqa: ANN001, ANN202
        calls["load_kwargs"].append(kwargs)  # type: ignore[union-attr]
        state["backend"] = "stub"
        assert kwargs["language"] in settings.LANGUAGES  # G22：显式合法语言

    def fake_transcribe(pcm, sample_rate):  # noqa: ANN001, ANN202
        calls["asr_input"].append(pcm)  # type: ignore[union-attr]
        assert isinstance(pcm, np.ndarray), "必须直传 ndarray，不许 .tobytes() 复制"
        return {"text": "测试 文本", "lang": "en", "rtf": 0.0, "ms": 1}

    monkeypatch.setattr(asr, "load", fake_load)
    monkeypatch.setattr(asr, "warmup", lambda: None)
    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(asr, "backend", lambda: state["backend"])
    monkeypatch.setattr(asr, "close", lambda: state.update(backend=""))
    monkeypatch.setattr(asr, "config", lambda: {
        "backend": state["backend"], "language": "en", "use_itn": False, "model_dir": ""
    })
    monkeypatch.setattr(vadlib, "load_vad", lambda *_a, **_k: _VadStub())

    # LLM 纠错已移除（0.4.0）：任何加载/调用纠错模型的尝试都记为失败。
    # 注意 webgui.bootstrap 仍用 correction.available()/model_path() 报告模型目录，
    # 那两项是纯查询，不在禁用之列。
    def forbidden(name: str):  # noqa: ANN001, ANN202
        def _forbid(*_a, **_k):  # noqa: ANN001, ANN202
            calls["correction_calls"].append(name)  # type: ignore[union-attr]
            raise AssertionError(f"LLM 纠错已移除，不应调用 correction.{name}")
        return _forbid

    for _name in ("load", "loaded", "warmup", "correct", "close"):
        monkeypatch.setattr(correction, _name, forbidden(_name))

    yield calls  # type: ignore[misc]

    pipeline.shutdown()
    pipeline._pipeline.ready = False  # noqa: SLF001
    pipeline._pipeline._store = None  # noqa: SLF001


def test_initialize_status_and_settings(engine_stub: dict, capsys: pytest.CaptureFixture) -> None:  # noqa: ANN001
    pipeline.initialize("models")
    assert len(engine_stub["load_kwargs"]) == 1  # type: ignore[arg-type]
    assert engine_stub["load_kwargs"][0]["language"] == "en"  # type: ignore[index]

    st = json.loads(pipeline.status_json())
    assert st["ready"] is True
    assert st["language"] == "en"
    assert st["corrector"] is False   # LLM 纠错已移除（0.4.0）：恒为 false
    assert st["vad"] is True
    # config 里 model_correct=true 仍兼容保留，但绝不触发模型加载
    assert engine_stub["correction_calls"] == []
    assert json.loads(pipeline.get_engine_status()) == st

    cfg = json.loads(pipeline.get_settings_json())
    assert cfg["language"] == "en"
    assert cfg["threads"] == 2
    assert cfg["model_correct"] is True       # 兼容旧 config 的键，仍原样返回
    assert cfg["correction_removed"] is True  # 明确标注该键已忽略

    # 日志禁止记录识别文本全文（此时还没文本，后面再查一次）
    assert "测试 文本" not in capsys.readouterr().err


def test_transcribe_audio_accepts_ndarray_and_bytes(engine_stub: dict) -> None:  # noqa: ANN001
    pipeline.initialize("models")
    pcm = (np.sin(np.arange(4000) / 20) * 10000).astype(np.int16)
    assert pipeline.transcribe_audio(pcm, 16000) == "测试 文本"
    assert isinstance(engine_stub["asr_input"][0], np.ndarray)  # type: ignore[index]

    raw = np.arange(2000, dtype=np.int16).tobytes()
    assert pipeline.transcribe_audio(raw, 16000) == "测试 文本"


def test_streaming_vad_off_keeps_silence_gate(
    engine_stub: dict, tmp_path: Path  # noqa: ANN001
) -> None:
    """流式 + VAD 关也保留 trim/has_speech：全静音不送 ASR（C4 恢复）。"""
    (tmp_path / "data" / "config.json").write_text(
        json.dumps({
            "language": "en",
            "threads": 2,
            "use_itn": False,
            "streaming_enabled": True,
            "vad_enabled": False,
        }),
        encoding="utf-8",
    )
    pipeline.initialize("models")
    silence = np.zeros(16000, dtype=np.int16)
    assert pipeline.transcribe_audio(silence, 16000) == ""
    assert len(engine_stub["asr_input"]) == 0  # type: ignore[arg-type]


def test_gate_abs_floor_is_configurable(
    engine_stub: dict, monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: ANN001
) -> None:
    """gate_abs_floor 从 config.json 读进 TrimConfig（trim/has_speech 共用）。"""
    (tmp_path / "data" / "config.json").write_text(
        json.dumps({
            "language": "en",
            "threads": 2,
            "use_itn": False,
            "gate_abs_floor": 77,
        }),
        encoding="utf-8",
    )
    seen: list[int] = []
    original = vadlib.TrimConfig

    def capture(**kwargs):  # noqa: ANN001, ANN202
        cfg = original(**kwargs)
        seen.append(cfg.abs_floor)
        return cfg

    monkeypatch.setattr(vadlib, "TrimConfig", capture)
    pipeline.initialize("models")
    pcm = (np.sin(np.arange(4000) / 20) * 10000).astype(np.int16)
    pipeline.transcribe_audio(pcm, 16000)
    assert seen and all(v == 77 for v in seen)


def test_vad_segment_params_configurable(
    engine_stub: dict, monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: ANN001
) -> None:
    """vad_merge_gap_ms / vad_min_speech_ms 从 config.json 透传进 VadConfig。"""
    (tmp_path / "data" / "config.json").write_text(
        json.dumps({
            "language": "en",
            "threads": 2,
            "use_itn": False,
            "vad_merge_gap_ms": 88,
            "vad_min_speech_ms": 77,
        }),
        encoding="utf-8",
    )
    seen: list[vadlib.VadConfig] = []
    original = vadlib.VadConfig

    def capture(**kwargs):  # noqa: ANN001, ANN202
        cfg = original(**kwargs)
        if kwargs:  # 跳过 transcribe_audio 里的无参 base_vad_cfg
            seen.append(cfg)
        return cfg

    monkeypatch.setattr(vadlib, "VadConfig", capture)
    pipeline.initialize("models")
    pcm = (np.sin(np.arange(4000) / 20) * 10000).astype(np.int16)
    pipeline.transcribe_audio(pcm, 16000)
    assert seen
    assert all(cfg.merge_gap_ms == 88 for cfg in seen)
    assert all(cfg.min_speech_ms == 77 for cfg in seen)


def test_nonstream_segment_ms_reaches_settings_json(
    engine_stub: dict, tmp_path: Path  # noqa: ANN001
) -> None:
    """Rust feeder 从 settings_json 读该键：必须出现在 get_settings_json 里。"""
    (tmp_path / "data" / "config.json").write_text(
        json.dumps({"language": "en", "threads": 2, "use_itn": False,
                    "nonstream_segment_ms": 8000}),
        encoding="utf-8",
    )
    pipeline.initialize("models")
    cfg = json.loads(pipeline.get_settings_json())
    assert cfg["nonstream_segment_ms"] == 8000


def test_terminology_table_reaches_postprocess_from_config(
    engine_stub: dict, tmp_path: Path  # noqa: ANN001
) -> None:
    """config.json 的 hooks.terminology 必须真的改到注入文本（端到端）。"""
    (tmp_path / "data" / "config.json").write_text(
        json.dumps({
            "language": "en", "threads": 2, "use_itn": False,
            "hooks": {
                "terminology": {"\u6eaa\u98ce": "Xifeng", "\u73ed\u6848": "\u65b9\u6848"},
                "replacement": {"\u8bed\u97f3\u8f93\u5165\u6cd5": "IME"},
            },
        }),
        encoding="utf-8",
    )
    pipeline.initialize("models")
    cfg = json.loads(pipeline.get_settings_json())
    assert cfg["hooks"]["terminology"]["\u6eaa\u98ce"] == "Xifeng"

    src = "\u628a\u73ed\u6848\u53d1\u7ed9 \u6eaa\u98ce"
    # 壳侧传入的 settings_json 路径（真实运行时路径）
    out = pipeline.postprocess_text(src, pipeline.get_settings_json())
    assert "Xifeng" in out and "\u65b9\u6848" in out
    assert "\u6eaa\u98ce" not in out and "\u73ed\u6848" not in out
    # 空参路径（CLI / 其他调用方）也应读到同一张表
    out2 = pipeline.postprocess_text(src)
    assert out2 == out


def test_bad_hooks_config_does_not_break_postprocess(
    engine_stub: dict, tmp_path: Path  # noqa: ANN001
) -> None:
    """非法 Hook 名/非字典表被丢弃，不抛错、不阻断注入。"""
    (tmp_path / "data" / "config.json").write_text(
        json.dumps({
            "language": "en", "threads": 2, "use_itn": False,
            "hooks": {
                "terminology": "not-a-table",
                "post_asr": ["not_exist_hook", "terminology"],
            },
        }),
        encoding="utf-8",
    )
    pipeline.initialize("models")
    cfg = json.loads(pipeline.get_settings_json())
    assert "terminology" not in cfg.get("hooks", {})  # 非字典表丢弃
    assert cfg.get("hooks", {}).get("post_asr") == ["terminology"]  # 非法名过滤
    assert pipeline.postprocess_text("\u4f60\u597d") == "\u4f60\u597d"


def test_correct_text_is_identity_noop(engine_stub: dict) -> None:  # noqa: ANN001
    """LLM 纠错已移除：恒等返回原文，既不加载模型也不调用 correction.correct。"""
    pipeline.initialize("models")
    for raw in ("帮我把文件提交", "", "  voice i e  ", "测试 文本修正"):
        assert pipeline.correct_text(raw) == raw
    # 连 untypical 的调用路径也不得触碰纠错模型（桩一旦被调用会直接抛错）
    assert engine_stub["correction_calls"] == []


def test_session_record_returns_dict_and_no_text_in_logs(
    engine_stub: dict, capsys: pytest.CaptureFixture  # noqa: ANN001
) -> None:
    pipeline.initialize("models")
    res = pipeline.session_record({
        "outcome": "Injected", "chars": 4, "text": "测试 文本", "raw_text": "测试 文本"
    })
    assert isinstance(res, dict)
    assert res["id"] >= 1
    assert "测试 文本" not in capsys.readouterr().err


def test_update_config_and_set_language(engine_stub: dict) -> None:  # noqa: ANN001
    pipeline.initialize("models")
    res = pipeline.update_config('{"language":"ja"}')
    assert isinstance(res, str) and json.loads(res)["ok"] is True
    assert json.loads(pipeline.get_settings_json())["language"] == "ja"
    assert pipeline._pipeline.language == "ja"  # noqa: SLF001

    res2 = pipeline.set_language("ko")
    assert json.loads(res2)["language"] == "ko"
    assert config.config_path().read_text(encoding="utf-8").find('"ko"') >= 0

    with pytest.raises(ValueError, match="不支持的识别语言"):
        pipeline.set_language("auto")  # G22：auto 禁止


def test_shutdown_is_idempotent(engine_stub: dict) -> None:  # noqa: ANN001
    pipeline.initialize("models")
    pipeline.shutdown()
    assert json.loads(pipeline.status_json())["ready"] is False
    pipeline.shutdown()


def test_py_call_routes_return_json_strings(engine_stub: dict) -> None:  # noqa: ANN001
    pipeline.initialize("models")
    for name in ("bootstrap", "stats", "history", "settings_save", "settings_reset",
                 "theme", "models_find", "models_add", "models_use",
                 "models_download_start", "models_download_status",
                 "models_download_cancel", "autostart", "prune", "open",
                 "check_update", "asr_stream_cancel", "get_engine_status",
                 "update_config", "set_language"):
        assert callable(getattr(pipeline, name)), name
    assert json.loads(pipeline.asr_stream_cancel())["ok"] is True
    assert isinstance(pipeline.settings_save(language="zh"), str)
    assert json.loads(pipeline.get_settings_json())["language"] == "zh"


def test_bridge_wrap_is_zero_copy_readonly() -> None:
    raw = np.arange(10, dtype="<i2").tobytes()
    arr = bridge.wrap_pcm_i16(raw)
    assert arr.dtype == np.int16
    assert not arr.flags.writeable
    assert np.shares_memory(arr, np.frombuffer(raw, dtype="<i2"))
    assert arr.base is not None

    contiguous = bridge.as_contiguous_f32(arr)
    assert contiguous.dtype == np.float32 and contiguous.flags.c_contiguous
    assert bridge.as_contiguous_f32(contiguous) is contiguous

    with pytest.raises(ValueError):
        bridge.wrap_pcm_i16(raw, sample_rate=0)


def test_db_goes_to_data_dir_not_model_dir(engine_stub: dict) -> None:  # noqa: ANN001
    pipeline.initialize("models")
    import os

    expected = Path(os.environ["IME_DATA_DIR"]) / "xifeng.db"
    assert expected.is_file(), "数据库 MUST 落 %LOCALAPPDATA%\\Xifeng（D21）"
    assert not (Path("models") / "xifeng.db").exists()
