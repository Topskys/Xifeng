"""PRE/POST ASR Hook 中间件链（v2 设计）。

ASR 前后各一条有序链表，功能以 Hook 增量添加，不改主链路：

- ``pre_asr``：在 PCM 域执行（VAD 门 / 静音硬门 / 首段 padding / 自定义处理）
- ``post_asr``：在文本域执行（专业术语 → 确定性替换 → ``postprocess`` → 空结果门）

顺序由 ``config.json`` 的 ``hooks.pre_asr`` / ``hooks.post_asr`` 列表决定；
``postprocess`` 与 ``empty_drop`` 是不可禁用的终 Hook，保证"注入必经后处理"。

"纠错"边界：仅术语表 + 确定性替换，不放开模型自由改写（LLM 纠错已于 0.4.0 移除）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import postprocess, vad as vadlib

DEFAULT_PRE_ASR = ["vad_gate"]
DEFAULT_POST_ASR = ["terminology", "replacement", "postprocess", "empty_drop"]
MANDATORY_POST_HOOKS = ("postprocess", "empty_drop")


@dataclass
class Context:
    """一次 Hook 链的上下文。Hook 原地修改并返回它。"""

    stage: str
    pcm: Any | None = None
    sample_rate: int = 16000
    text: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    drop: bool = False


class Hook(Protocol):
    name: str

    def __call__(self, ctx: Context, settings: dict[str, Any]) -> Context: ...


# ------------------------------------------------------------------ 内置 Hook


def _post_cfg(settings: dict[str, Any]) -> postprocess.PostConfig:
    """从设置字典挑出后处理参数；缺省值与 PostConfig 一致。"""
    cfg_keys = (
        "filler_level",
        "standalone",
        "repeat_limit",
        "final_punct",
        "space_between_cjk_latin",
    )
    kwargs = {k: settings[k] for k in cfg_keys if k in settings}
    return postprocess.PostConfig(**kwargs)


def terminology(ctx: Context, settings: dict[str, Any]) -> Context:
    """专业术语表：长词优先，纯字符串替换，确定性。"""
    if ctx.drop or ctx.text is None:
        return ctx
    table = settings.get("hooks", {}).get("terminology") or {}
    if not isinstance(table, dict) or not table:
        return ctx
    text = ctx.text
    for src in sorted((str(k) for k in table), key=len, reverse=True):
        if src:
            text = text.replace(src, str(table[src]))
    ctx.text = text
    return ctx


def replacement(ctx: Context, settings: dict[str, Any]) -> Context:
    """确定性替换表：字面量替换（非模型改写）。"""
    if ctx.drop or ctx.text is None:
        return ctx
    table = settings.get("hooks", {}).get("replacement") or {}
    if not isinstance(table, dict) or not table:
        return ctx
    text = ctx.text
    for src in sorted((str(k) for k in table), key=len, reverse=True):
        if src:
            text = text.replace(src, str(table[src]))
    ctx.text = text
    return ctx


def postprocess_text_hook(ctx: Context, settings: dict[str, Any]) -> Context:
    """必经终 Hook：幻觉过滤 / 语气词 / 归一化，沿用唯一实现。"""
    if ctx.drop or ctx.text is None:
        return ctx
    cleaned = postprocess.process(ctx.text, _post_cfg(settings))
    if cleaned is None or not cleaned.strip():
        ctx.drop = True
        ctx.text = ""
        return ctx
    ctx.text = cleaned
    return ctx


def empty_drop(ctx: Context, settings: dict[str, Any]) -> Context:
    if ctx.drop or ctx.text is None or not ctx.text.strip():
        ctx.drop = True
        ctx.text = ""
    return ctx


def vad_gate(ctx: Context, settings: dict[str, Any]) -> Context:
    """PRE_ASR：静音硬门常驻；VAD 开启时按语音段切分（段信息写 meta）。"""
    if ctx.drop or ctx.pcm is None:
        return ctx
    if not vadlib.has_speech(ctx.pcm, sample_rate=ctx.sample_rate):
        ctx.drop = True
        return ctx
    if settings.get("vad_enabled", settings.get("use_vad", True)):
        try:
            ctx.meta["segments"] = vadlib.segment(ctx.pcm)
        except Exception:  # noqa: BLE001 - 推理失败不拦主链路，落原文
            ctx.meta["segments"] = []
    return ctx


BUILTIN: dict[str, dict[str, Any]] = {
    "pre_asr": {"vad_gate": vad_gate},
    "post_asr": {
        "terminology": terminology,
        "replacement": replacement,
        "postprocess": postprocess_text_hook,
        "empty_drop": empty_drop,
    },
}


def _hook_names(stage: str, settings: dict[str, Any]) -> list[str]:
    configured = (settings.get("hooks") or {}).get(stage)
    if configured is None:
        return list(DEFAULT_PRE_ASR if stage == "pre_asr" else DEFAULT_POST_ASR)
    if not isinstance(configured, list):
        return list(DEFAULT_PRE_ASR if stage == "pre_asr" else DEFAULT_POST_ASR)
    names = [str(n) for n in configured]
    if stage == "post_asr":
        # 终 Hook 不可禁用：缺失则按固定顺序追加到末尾。
        for mandatory in MANDATORY_POST_HOOKS:
            if mandatory not in names:
                names.append(mandatory)
    return names


def run_hooks(stage: str, ctx: Context, settings: dict[str, Any] | None = None) -> Context:
    """按顺序执行一条 Hook 链；任一 Hook 置 drop 后提前终止。"""
    settings = settings or {}
    for name in _hook_names(stage, settings):
        hook = BUILTIN.get(stage, {}).get(name)
        if hook is None:
            raise ValueError(f"未知 {stage} Hook: {name}")
        ctx = hook(ctx, settings)
        if ctx.drop:
            break
    return ctx


def process_text(raw: str, settings: dict[str, Any] | None = None) -> str:
    """ASR 原文 → POST_ASR 链 → 最终文本；空结果返回空串（不注入）。"""
    ctx = run_hooks("post_asr", Context(stage="post_asr", text=raw), settings)
    return "" if ctx.drop else (ctx.text or "")
