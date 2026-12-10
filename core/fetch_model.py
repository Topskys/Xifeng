"""下载 SenseVoice int8 模型（sherpa-onnx 格式）——命令行入口。

    uv run python fetch_model.py                       # 默认 hf-mirror
    uv run python fetch_model.py --mirror hf           # 官方源（国内常不通）
    uv run python fetch_model.py --dir ../models/asr/sensevoice-small-int8

实现已收进 `xifeng/model_dl.py`（G50）：GUI 与 sidecar 需要 import 它，
而 PyInstaller 不收仓库根的散装脚本——原先 GUI 靠文件路径动态加载本文件，
安装版因此必然「下载脚本不存在」。本文件只保留 CLI 契约，
并 re-export `human`/`MIRRORS`/`FILES`/`remote_size` 供 `fetch_llm.py` 等既有引用。

支持断点续传：中断后重跑会从已有字节继续，不重下。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from xifeng import model_dl  # noqa: E402  冻结态与源码态同一条 import 路径

# 既有引用面（fetch_llm.py 用 human）：从实现层透传，不复制实现
human = model_dl.human
remote_size = model_dl.remote_size
MIRRORS = model_dl.MIRRORS
FILES = model_dl.FILES
DownloadError = model_dl.DownloadError

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "models" / "asr" / "sensevoice-small-int8"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="下载 SenseVoice int8（sherpa-onnx）")
    p.add_argument("--mirror", default="hf-mirror", choices=model_dl.available_mirrors())
    p.add_argument("--dir", default=str(DEFAULT_DIR))
    p.add_argument("--force", action="store_true", help="忽略已存在的文件，删除后重下")
    args = p.parse_args(argv)

    out = Path(args.dir)
    print(f"[fetch] {model_dl.resolve_mirror(args.mirror)}\n[dst]   {out}")
    if not (shutil.which("curl") or shutil.which("curl.exe")):
        print("[warn] 未找到 curl，退回 urllib（可能因证书失败）")

    def progress(pct, msg):
        print(f"[{pct if pct is not None else '—'}%] {msg}" if pct is not None else f"[..] {msg}")

    try:
        res = model_dl.fetch_model(args.mirror, out, force=args.force, on_progress=progress)
    except DownloadError as exc:
        raise SystemExit(str(exc))
    print(f"[done] {res['path']}（{human(res['size'])}）")
    print("       uv run python run_spike.py --seconds 3 --backend sherpa --no-inject --print-raw")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
