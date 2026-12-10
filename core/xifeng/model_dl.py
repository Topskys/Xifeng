"""SenseVoice int8 模型下载（sherpa-onnx 格式）——可冻结、可单测的实现层。

为什么单独成模块（G50）：原先下载逻辑住在 `core/fetch_model.py` 这个**散装脚本**里，
GUI 经 `importlib` + 文件路径动态加载它。PyInstaller 只收包内模块，不收仓库根的脚本，
于是安装版点「下载」必然报「下载脚本不存在」。把实现收进 `xifeng` 包，源码态与
冻结态走同一条 import 路径，这类"只在打包后复现"的差异就消失了。

`core/fetch_model.py` 保留为薄 CLI 壳（文档里的命令行契约不变）。

设计约束：
- **只用标准库**：sidecar 已带着 numpy/sherpa 等大件，下载不需要额外依赖。
- **优先 curl**：hf-mirror 的证书链在 Windows urllib 下校验失败
  （`CERTIFICATE_VERIFY_FAILED`），而系统自带的 curl 走 Schannel 正常。
  宁可换下载器，也**绝不关闭证书校验**。
- **HEAD 要跟随重定向**：hf-mirror 对 HEAD 返回 307，真实大小在最终 200 响应里；
  只看第一段会把跳转页的几百字节当文件大小。
- **断点续传**：已有部分从 `-C -` 继续，中断重跑不重下。
- **可取消**：轮询 `should_cancel`，终止子进程并保留已下部分供下次续接。
"""

from __future__ import annotations

import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
FILES = ("model.int8.onnx", "tokens.txt")

#: 实测可达的源。modelscope 曾列在此处，但其 URL 是按 HF 仓库名拼出来的，
#: 实测两个文件都返回 404（见 G50）——未经真实验证的源不进可选列表。
MIRRORS = {
    "hf-mirror": f"https://hf-mirror.com/{REPO}/resolve/main",
    "hf": f"https://huggingface.co/{REPO}/resolve/main",
}

#: 面向用户的别名：GitHub Release 实际指向 HuggingFace 官方源。
ALIASES = {"github": "hf"}

POLL_S = 1.0  # 进度/取消的轮询间隔


class DownloadError(RuntimeError):
    """下载失败（网络、退出码、大小不符、缺文件）。"""


class DownloadCancelled(DownloadError):
    """用户取消：已下载部分保留，下次从断点续传。"""


def resolve_mirror(name: str) -> str | None:
    """镜像名 → base URL；未知名字返回 None（调用方负责报错，不猜默认值）。"""
    key = (name or "").strip()
    if key in MIRRORS:
        return MIRRORS[key]
    if key in ALIASES:
        return MIRRORS[ALIASES[key]]
    return None


def available_mirrors() -> list[str]:
    """可供 UI 展示的源名（含别名），顺序稳定。"""
    return [*MIRRORS, *ALIASES]


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GiB"


def _curl_bin() -> str | None:
    return shutil.which("curl") or shutil.which("curl.exe")


def remote_size(url: str) -> int:
    """HEAD 取远端字节数；拿不到返回 0（调用方按"大小未知"处理，不影响下载）。"""
    curl = _curl_bin()
    if curl:
        # -I HEAD + -L 跟随 307/301；--ssl-no-revoke 绕开吊销列表的网络问题
        cmd = [curl, "-sIL", "--ssl-no-revoke", "--max-time", "20", url]
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return 0
        status = 0
        size = 0
        for raw in out.stdout.decode("utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line.upper().startswith("HTTP/"):
                parts = line.split()
                status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            elif line.lower().startswith("content-length:") and status == 200:
                # 只认最终 200 段：重定向段的 Content-Length 是跳转页大小，不是文件
                val = line.split(":", 1)[1].strip()
                size = int(val) if val.isdigit() else 0
        return size
    # 无 curl 的回退：urllib 在 hf-mirror 上可能因证书失败，失败即返回 0（不关校验）
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            val = r.headers.get("Content-Length", "0")
            return int(val) if val.isdigit() else 0
    except (urllib.error.URLError, TimeoutError, ValueError):
        return 0


def _check_cancel(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise DownloadCancelled("已取消")


def _size_of(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def download(
    url: str,
    dest: Path,
    expect: int = 0,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_tick: Callable[[int], None] | None = None,
) -> int:
    """下载单个文件到 dest，返回最终字节数。

    `expect` 非 0 时校验大小（已相等则跳过、超出则删除重下）；
    `on_tick(本次新增字节数)` 在下载期间被周期性调用，供上层累计进度。
    """
    start = _size_of(dest)
    if expect and start == expect:
        return start
    if expect and start > expect:
        dest.unlink()
        start = 0

    curl = _curl_bin()
    if curl:
        cmd = [
            curl, "-L", "--fail", "-sS", "--ssl-no-revoke",
            "--retry", "10", "--retry-delay", "2", "--retry-all-errors",
            "--speed-limit", "2048", "--speed-time", "30",
            "-o", str(dest),
        ]
        if start:
            cmd += ["-C", "-"]  # 断点续传
        cmd.append(url)
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        rc = None
        try:
            while True:
                _check_cancel(should_cancel)
                rc = proc.poll()
                if rc is not None:
                    break
                if on_tick is not None:
                    cur = _size_of(dest)
                    on_tick(max(0, cur - start))
                time.sleep(POLL_S)
        except DownloadCancelled:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise
        if rc != 0:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise DownloadError(f"curl 失败（exit {rc}）：{url} {err[:160]}")
    else:
        _download_urllib(url, dest, start, should_cancel=should_cancel, on_tick=on_tick)

    size = _size_of(dest)
    if expect and size != expect:
        raise DownloadError(f"大小不符：{size} != {expect}（{dest.name}）")
    return size


def _download_urllib(
    url: str,
    dest: Path,
    start: int,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_tick: Callable[[int], None] | None = None,
) -> None:
    """无 curl 时的退路：自己写循环，才能既报进度又支持取消。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"Range": f"bytes={start}-"} if start else {}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp, dest.open("ab") as f:
            while chunk := resp.read(1 << 20):
                _check_cancel(should_cancel)
                f.write(chunk)
                if on_tick is not None:
                    on_tick(max(0, f.tell() - start))
    except DownloadCancelled:
        raise
    except urllib.error.URLError as exc:
        raise DownloadError(
            f"下载失败：{exc}（hf-mirror 的证书链在本机 urllib 下校验失败，"
            "建议安装 curl 或改用 hf 源）"
        ) from exc


def fetch_model(
    mirror: str,
    dest: Path,
    *,
    force: bool = False,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int | None, str], None] | None = None,
) -> dict:
    """下载全部文件并校验完整性，返回 `{"path":…, "size":…}`。

    `on_progress(percent, message)`：percent 为 None 表示总大小未知
    （UI 显示不定进度，不假装是 0%）。
    `force=True` 先删已有文件重下——大小恰好对得上的损坏文件靠续传修不好。
    """
    base = resolve_mirror(mirror)
    if base is None:
        raise DownloadError(f"无效镜像源：{mirror}（可用：{', '.join(available_mirrors())}）")

    dest.mkdir(parents=True, exist_ok=True)
    if force:
        for name in FILES:
            (dest / name).unlink(missing_ok=True)

    # 远端大小只探测一次：既用于总量估算，也用于逐文件大小校验
    expect = {name: remote_size(f"{base}/{name}") for name in FILES}
    total = sum(expect.values())

    def on_disk() -> int:
        """当前已落地的总字节数。

        进度**直接读磁盘**而不是累加回调增量：续传起点、curl 重试、
        取消后保留的部分都自动被正确计入，不需要任何增量算术
        （增量写法极易双重计数）。
        """
        return sum(_size_of(dest / name) for name in FILES)

    def report(name: str) -> None:
        if on_progress is None:
            return
        got = on_disk()
        if total:
            pct = max(0, min(99, int(got / total * 100)))
            on_progress(pct, f"下载 {name}… {human(got)} / {human(total)}")
        else:
            on_progress(None, f"下载 {name}… {human(got)}")

    for name in FILES:
        try:
            download(
                f"{base}/{name}",
                dest / name,
                expect[name],
                should_cancel=should_cancel,
                on_tick=lambda _gained, _n=name: report(_n),
            )
        except DownloadCancelled:
            if on_progress is not None:
                on_progress(None, "已取消，已下载部分保留供续传")
            raise

    model, tokens = dest / "model.int8.onnx", dest / "tokens.txt"
    if not model.is_file() or not tokens.is_file():
        raise DownloadError("下载完成但缺少必要文件")
    size = model.stat().st_size + tokens.stat().st_size
    if on_progress is not None:
        on_progress(100, "下载完成")
    return {"path": str(dest), "size": size}
