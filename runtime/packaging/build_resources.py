"""v2：组装 Tauri 安装包所需的四层运行时资源。

产出 `apps/desktop/src-tauri/resources/`：

    python/   CPython 3.11（DLLs + Lib/site-packages，PYTHONHOME 指向此）
    native/   sherpa-onnx 原生 DLL
    runtime/  xifeng Python 业务包（不含 legacy 兼容文件）

与旧 `build_core.py`（PyInstaller sidecar）无关；单进程形态不再产出任何额外进程。

用法：
    cd runtime
    uv run python packaging/build_resources.py
    uv run python packaging/build_resources.py --clean
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[1]
REPO = RUNTIME.parent
VENV = RUNTIME / ".venv"
OUT = REPO / "apps" / "desktop" / "src-tauri" / "resources"
BASE = Path(sys.base_prefix)

# 兼容模块（ipc / asr_runtime / correction）虽非主链路，但 webgui 与
# pipeline.session_record 仍 import，必须随包，否则 py_call bootstrap 失败。
LEGACY_FILES: set[str] = set()
BASE_DLLS = ("python311.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll")

# 只服务开发/构建/已退役功能，不进安装包。Python 产物（build.py）不受影响。
# 实测：这些约占 site-packages 的 60MB，且 llama_cpp 是 0.4.0 已移除的 LLM 纠错链。
PRUNE_NAMES: set[str] = {
    "pip", "setuptools", "PyInstaller", "_pyinstaller_hooks_contrib", "altgraph",
    "pytest", "_pytest", "pluggy", "iniconfig", "pygments", "maturin",
    "packaging", "py.py", "llama_cpp", "bin", "lib", "include",
    "webview", "pythonnet", "pystray", "clr.py", "clr_loader", "proxy_tools",
    "pefile.py", "peutils.py", "ordlookup", "sounddevice.py", "_sounddevice.py",
    "_sounddevice_data", "_virtualenv.pth", "_virtualenv.py",
}
# 与 native/ 逐字节重复的 sherpa DLL：bootstrap.py 已先 add_dll_directory(native/)，
# 实测删掉后 import + 真实推理均正常。
SHERPA_DUP_DLLS = (
    "onnxruntime.dll", "sherpa-onnx-c-api.dll", "sherpa-onnx-cxx-api.dll",
)


def _prune_site_packages(site: Path) -> None:
    """从拷贝出的 site-packages 剔除开发/重复内容（原地操作，不改 uv 环境）。"""
    for child in list(site.iterdir()):
        name = child.name
        if name in PRUNE_NAMES or (
            name.endswith(".dist-info")
            and name.split("-")[0] in {n.split("-")[0] for n in PRUNE_NAMES}
        ):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    lib = site / "sherpa_onnx" / "lib"
    for dll in SHERPA_DUP_DLLS:
        (lib / dll).unlink(missing_ok=True)


def _rm(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def _copy_tree(src: Path, dst: Path) -> None:
    if not src.is_dir():
        raise SystemExit(f"[resources] 缺少源目录：{src}")
    shutil.copytree(src, dst, dirs_exist_ok=True)


def build(clean: bool) -> None:
    if clean:
        for name in ("python", "native", "runtime"):
            _rm(OUT / name)
    if not VENV.is_dir():
        raise SystemExit(f"[resources] 缺少 uv 环境：{VENV}（先 cd runtime && uv sync）")

    py = OUT / "python"
    py.mkdir(parents=True, exist_ok=True)
    for name in BASE_DLLS:
        src = BASE / name
        if src.is_file():
            shutil.copy2(src, py / name)
        else:
            print(f"[resources] ⚠ 缺少 {src}", file=sys.stderr)
    _copy_tree(BASE / "DLLs", py / "DLLs")
    _copy_tree(BASE / "Lib", py / "Lib")
    site = VENV / "Lib" / "site-packages"
    site_dst = py / "Lib" / "site-packages"
    _copy_tree(site, site_dst)
    _prune_site_packages(site_dst)  # 只改拷贝，不动 uv 环境

    native = OUT / "native"
    native.mkdir(parents=True, exist_ok=True)
    for pkg in ("sherpa_onnx", "sherpa_onnx_core"):
        lib_dir = site / pkg / "lib"
        if lib_dir.is_dir():
            for dll in lib_dir.glob("*.dll"):
                shutil.copy2(dll, native / dll.name)

    runtime_dir = OUT / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    src_pkg = RUNTIME / "xifeng"
    dst_pkg = runtime_dir / "xifeng"
    dst_pkg.mkdir(parents=True, exist_ok=True)
    for f in src_pkg.glob("*.py"):
        if f.name in LEGACY_FILES:
            continue
        shutil.copy2(f, dst_pkg / f.name)

    # 预编译 __pycache__：安装目录（Program Files）通常不可写，运行时无法生成 .pyc，
    # 30 个模块每次启动都现编译（实测 import 约 2s）。随包带上 cpython-311 字节码，
    # 启动直接加载，省掉这部分编译开销。
    import compileall
    if not compileall.compile_dir(str(dst_pkg), quiet=1, force=True):
        print("[resources] ⚠ 预编译失败，启动时会退回现编译", file=sys.stderr)

    print(f"[resources] 完成：{py.relative_to(REPO)} / {native.relative_to(REPO)} / {runtime_dir.relative_to(REPO)}")
    print("[resources] 根目录 python311.dll 由 NSIS 钩子硬链接到 python/python311.dll")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean", action="store_true")
    build(parser.parse_args().clean)
