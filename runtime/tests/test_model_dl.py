"""xifeng.model_dl 的单元测试：覆盖实现层，不打桩掉整个下载线程。

为什么要单独测这个模块（G50）：原先 GUI 的测试用 `fake_worker` 替换了
`_download_worker`，等于把实现层整个绕过——于是「冻结态找不到仓库根脚本」
「modelscope 源 404」这类真实故障在测试里永远是绿的。本文件直接测实现，
不联网（curl / urllib 全部打桩），验证的是编排与校验逻辑本身。
"""

from __future__ import annotations

import pytest

from xifeng import model_dl as md


# ---------------------------------------------------------------- 镜像源

def test_resolve_mirror_known_and_alias() -> None:
    assert md.resolve_mirror("hf-mirror").startswith("https://hf-mirror.com/")
    assert md.resolve_mirror("hf").startswith("https://huggingface.co/")
    # github 是 HF 官方源的别名（不是独立可达地址）
    assert md.resolve_mirror("github") == md.resolve_mirror("hf")


def test_resolve_mirror_rejects_unverified_sources() -> None:
    """modelscope / local 必须不可选。

    modelscope 的 URL 是按 HF 仓库名拼出来的，实测两个文件都 404；
    local 从来没有对应实现。留着它们只会让用户等到一个必然的失败。
    """
    assert md.resolve_mirror("modelscope") is None
    assert md.resolve_mirror("local") is None
    assert md.resolve_mirror("ftp") is None
    assert md.resolve_mirror("") is None
    assert "modelscope" not in md.available_mirrors()
    assert "local" not in md.available_mirrors()


def test_all_declared_mirrors_are_https_and_resolvable() -> None:
    for name in md.available_mirrors():
        url = md.resolve_mirror(name)
        assert url is not None, name
        assert url.startswith("https://"), name


# ---------------------------------------------------------------- 格式化

@pytest.mark.parametrize(
    ("n", "expect"),
    [(0, "0.0B"), (1023, "1023.0B"), (1024, "1.0KiB"), (5 * 1024**2, "5.0MiB"),
     (3 * 1024**3, "3.0GiB")],
)
def test_human(n: int, expect: str) -> None:
    assert md.human(n) == expect


# ---------------------------------------------------------------- remote_size 的重定向陷阱

def test_remote_size_uses_final_200_not_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    """hf-mirror 对 HEAD 先回 307，真实大小在最终 200 段。

    取错段会把跳转页的几百字节当模型大小，进度与校验全乱。
    """
    class FakeOut:
        stdout = (
            b"HTTP/1.1 307 Temporary Redirect\r\n"
            b"Content-Length: 324\r\n"
            b"\r\n"
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Length: 315894\r\n"
            b"\r\n"
        )

    monkeypatch.setattr(md.shutil, "which", lambda _n: "curl")
    monkeypatch.setattr(md.subprocess, "run", lambda *a, **k: FakeOut())
    assert md.remote_size("https://hf-mirror.com/x/tokens.txt") == 315894


def test_remote_size_zero_when_no_200(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeOut:
        stdout = b"HTTP/1.1 404 Not Found\r\nContent-Length: 1040\r\n\r\n"

    monkeypatch.setattr(md.shutil, "which", lambda _n: "curl")
    monkeypatch.setattr(md.subprocess, "run", lambda *a, **k: FakeOut())
    # 404 段的 Content-Length 不能当文件大小
    assert md.remote_size("https://modelscope.cn/models/x/tokens.txt") == 0


def test_remote_size_survives_curl_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """curl 超时/报错返回 0（大小未知），不抛异常打断下载流程。"""
    import subprocess

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="curl", timeout=1)

    monkeypatch.setattr(md.shutil, "which", lambda _n: "curl")
    monkeypatch.setattr(md.subprocess, "run", boom)
    assert md.remote_size("https://x/y") == 0


# ---------------------------------------------------------------- download 的短路/校验

def test_download_skips_when_size_matches(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已有文件大小恰好等于远端：跳过，不重复下载。"""
    f = tmp_path / "tokens.txt"
    f.write_bytes(b"x" * 100)
    called: list[str] = []
    monkeypatch.setattr(md, "_curl_bin", lambda: None)
    monkeypatch.setattr(md, "_download_urllib", lambda *a, **k: called.append("net"))

    assert md.download("https://x/tokens.txt", f, expect=100) == 100
    assert called == []


def test_download_redownloads_when_local_larger(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """本地比远端大 = 损坏/残留，删除重下而不是续传。"""
    f = tmp_path / "model.int8.onnx"
    f.write_bytes(b"x" * 500)
    seen: dict[str, object] = {}

    def fake_urllib(url, dest, start, **_kw):
        seen["start"] = start
        dest.write_bytes(b"y" * 100)

    monkeypatch.setattr(md, "_curl_bin", lambda: None)
    monkeypatch.setattr(md, "_download_urllib", fake_urllib)
    assert md.download("https://x/m", f, expect=100) == 100
    assert seen["start"] == 0, "超出远端大小必须先删再下"


def test_download_rejects_size_mismatch(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """下载完大小与远端不符必须报错，不能把半截文件当成功。"""
    f = tmp_path / "model.int8.onnx"

    def short(url, dest, start, **_kw):
        dest.write_bytes(b"x" * 10)

    monkeypatch.setattr(md, "_curl_bin", lambda: None)
    monkeypatch.setattr(md, "_download_urllib", short)
    with pytest.raises(md.DownloadError, match="大小不符"):
        md.download("https://x/m", f, expect=999)


def test_download_reports_resume_offset(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已有部分时把起点传给 urllib，走 Range 续传而不是重下。"""
    f = tmp_path / "model.int8.onnx"
    f.write_bytes(b"x" * 40)
    seen: dict[str, int] = {}

    def fake(url, dest, start, **_kw):
        seen["start"] = start
        dest.write_bytes(b"x" * 100)

    monkeypatch.setattr(md, "_curl_bin", lambda: None)
    monkeypatch.setattr(md, "_download_urllib", fake)
    md.download("https://x/m", f, expect=100)
    assert seen["start"] == 40


# ---------------------------------------------------------------- 取消

def test_cancel_propagates_and_keeps_partial(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """取消抛 DownloadCancelled，且已落地的部分保留供下次续传。"""
    f = tmp_path / "model.int8.onnx"
    f.write_bytes(b"x" * 30)
    monkeypatch.setattr(md, "_curl_bin", lambda: None)

    def partial(url, dest, start, *, should_cancel=None, on_tick=None):
        if should_cancel is not None:
            should_cancel()  # 触发 md._check_cancel → 抛 DownloadCancelled
        raise md.DownloadCancelled("已取消")

    monkeypatch.setattr(md, "_download_urllib", partial)
    with pytest.raises(md.DownloadCancelled):
        md.download("https://x/m", f, expect=100, should_cancel=lambda: True)
    assert f.exists() and f.stat().st_size == 30, "取消不该删掉已下载部分"


# ---------------------------------------------------------------- fetch_model 编排

def _stub_net(monkeypatch, sizes: dict[str, int]) -> None:
    """把远端大小与"下载"打桩成直接落指定字节数的文件。"""

    def fake_remote_size(url: str) -> int:
        return sizes[url.rsplit("/", 1)[-1]]

    monkeypatch.setattr(md, "remote_size", fake_remote_size)

    def fake_download(url, dest, expect=0, *, should_cancel=None, on_tick=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"z" * expect)
        if on_tick is not None:
            on_tick(expect)
        return expect

    monkeypatch.setattr(md, "download", fake_download)


def test_fetch_model_progress_is_monotonic_and_capped(tmp_path, monkeypatch) -> None:
    """进度单调不回退、最终 100，且续传起点算进进度。"""
    sizes = {"model.int8.onnx": 200, "tokens.txt": 100}
    _stub_net(monkeypatch, sizes)

    events: list[tuple[object, str]] = []
    res = md.fetch_model("hf-mirror", tmp_path, on_progress=lambda p, m: events.append((p, m)))

    assert res["size"] == 300
    assert res["path"] == str(tmp_path)
    assert events[-1][0] == 100
    pcts = [p for p, _ in events if p is not None]
    assert pcts == sorted(pcts), f"进度回退了：{pcts}"
    assert all(0 <= p <= 100 for p in pcts)


def test_fetch_model_counts_existing_bytes_in_resume(tmp_path, monkeypatch) -> None:
    """续传场景：已存在的 200 字节不该从 0% 重新爬（增量累加写法的典型错误）。"""
    sizes = {"model.int8.onnx": 200, "tokens.txt": 100}
    (tmp_path / "model.int8.onnx").write_bytes(b"z" * 200)  # 上次中断留下的
    _stub_net(monkeypatch, sizes)

    events: list[object] = []
    md.fetch_model("hf-mirror", tmp_path, on_progress=lambda p, _m: events.append(p))
    assert events[-1] == 100
    # 第一个文件的 200 字节已在盘上，进度起点不该是 0 之后才慢慢爬
    assert any(isinstance(p, int) and p >= 60 for p in events), events


def test_fetch_model_unknown_total_reports_none_not_zero(tmp_path, monkeypatch) -> None:
    """总大小探测失败时进度是 None（不定态），不能假装成 0%。"""
    monkeypatch.setattr(md, "remote_size", lambda _u: 0)

    def fake_download(url, dest, expect=0, *, should_cancel=None, on_tick=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"z" * 50)
        if on_tick is not None:
            on_tick(50)
        return 50

    monkeypatch.setattr(md, "download", fake_download)
    seen: list[object] = []
    res = md.fetch_model("hf-mirror", tmp_path, on_progress=lambda p, _m: seen.append(p))
    assert any(p is None for p in seen), seen
    assert res["size"] == 100


def test_fetch_model_rejects_bad_mirror_without_touching_disk(tmp_path, monkeypatch) -> None:
    """无效源立刻报错，不创建目录、不发网络请求。"""
    calls: list[str] = []
    monkeypatch.setattr(md, "remote_size", lambda _u: calls.append("net") or 0)
    target = tmp_path / "newdir"
    with pytest.raises(md.DownloadError, match="无效镜像源"):
        md.fetch_model("modelscope", target)
    assert calls == []
    assert not target.exists()


def test_fetch_model_force_redownloads(tmp_path, monkeypatch) -> None:
    """force=True 先删已有文件：大小恰好对得上的损坏文件靠续传修不好。"""
    sizes = {"model.int8.onnx": 200, "tokens.txt": 100}
    (tmp_path / "model.int8.onnx").write_bytes(b"bad" * 66)  # 大小对但内容坏
    _stub_net(monkeypatch, sizes)

    md.fetch_model("hf-mirror", tmp_path, force=True)
    assert (tmp_path / "model.int8.onnx").read_bytes() == b"z" * 200


def test_fetch_model_missing_file_is_failure(tmp_path, monkeypatch) -> None:
    """下载"成功"但缺必要文件必须报错，不能返回一个不可用的目录。"""
    monkeypatch.setattr(md, "remote_size", lambda _u: 10)

    def only_one(url, dest, expect=0, **_kw):
        if dest.name == "tokens.txt":
            dest.write_bytes(b"z" * 10)
        return 10

    monkeypatch.setattr(md, "download", only_one)
    with pytest.raises(md.DownloadError, match="缺少必要文件"):
        md.fetch_model("hf-mirror", tmp_path)
