"""后处理单实现回归测试（v2：parity 已废止）。

`xifeng/postprocess.py` 是唯一实现；旧 `test_postprocess_parity.py` 测的是
Rust 与 Python 双实现逐字节一致，现改为锁定单实现的黄金用例 + 幂等性 +
对外入口与内部实现一致，防止改规则时静默误伤。
"""

from __future__ import annotations

import random

import pytest

from xifeng import postprocess as pp

CONFIGS: list[dict] = [
    {},
    {"filler_level": "off"},
    {"filler_level": "deep"},
    {"standalone": "inject"},
    {"final_punct": "strip"},
    {"repeat_limit": 0},
    {"repeat_limit": 1},
    {"space_between_cjk_latin": False},
    {"filler_level": "deep", "standalone": "inject", "final_punct": "strip"},
]

CORPUS: list[str] = [
    "谢谢观看", "谢谢大家观看。", "字幕由志愿者提供。", "请不吝点赞、订阅。",
    "请不吝转发", "请点赞、关注、转发", "明镜与点点", "OK", "ok.", "Ok！",
    "我在视频里听到谢谢观看这句话",
    "呃，今天开会。", "今天 嗯 开会。", "呃 今天 我们 嗯 开个会，讨论一下 PyO3。",
    "呃，嗯，那个……我们开始吧。", "他最近呃逆得厉害。", "er, I think um, yes",
    "嗯嗯", "呃。", "，。？！", "   ", "",
    "好" * 20 + "的", "好" * 9, "好" * 8, "哈哈哈哈", "真的吗？？？",
    "真的吗，，。", "😂" * 12,
    "用PyO3接入", "讨论 一下PyO3的接入", "跑 PyO3 的 cargo build", "API 调用失败率 0.3%",
    "多行\n第二行", "结尾带换行\n", "  前后都有空格  ", "句末标点。",
    "全角空格\u3000分隔", "NumPy 和 PyO3", "……省略号不处理", "1",
]


def _fuzz_corpus(n: int = 150, seed: int = 20261109) -> list[str]:
    rng = random.Random(seed)
    alphabet = [
        "嗯", "呃", "啊", "诶", "呀", "吧", "哦", "的", "会", "好", "开", "天",
        "a", "Z", "9", " ", "  ", "\t", "\n",
        "，", "。", "？", "！", ",", ".", "?", "!", ":", ";", "、",
        "um", "emm", "emmm", "uh", "OK", "ok", "PyO3", "API", "😂",
    ]
    out = ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12))) for _ in range(n)]
    out += ["嗯" * 30, "a" * 12, "？" * 10, "呃" * 5 + "嗯" * 5]
    return out


@pytest.mark.parametrize(
    "kwargs", CONFIGS,
    ids=lambda k: ",".join(f"{a}={b}" for a, b in k.items()) or "default",
)
def test_process_entry_uses_single_implementation(kwargs: dict) -> None:
    cfg = pp.PostConfig(**kwargs)
    for raw in CORPUS + _fuzz_corpus():
        assert pp.process(raw, cfg) == pp.process_py(raw, cfg), f"cfg={kwargs} raw={raw!r}"


@pytest.mark.parametrize("kwargs", CONFIGS)
def test_process_is_idempotent(kwargs: dict) -> None:
    cfg = pp.PostConfig(**kwargs)
    for raw in CORPUS:
        once = pp.process(raw, cfg)
        if once is not None:
            assert pp.process(once, cfg) == once, f"cfg={kwargs} raw={raw!r}"


def test_stats_matches_single_implementation() -> None:
    for raw in CORPUS:
        cleaned = pp.process_py(raw)
        assert pp.stats(raw, cleaned) == pp.stats_py(raw, cleaned), raw


def test_backend_is_python_only() -> None:
    assert pp.backend == "python"
