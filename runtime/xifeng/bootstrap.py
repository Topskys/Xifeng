"""嵌入式 Python 启动引导（v2）。

必须在 `xifeng.pipeline` 及其依赖（numpy / sherpa_onnx）import 之前执行：

- 把安装目录的 `runtime/` 加入 `sys.path`（业务包所在）
- 把 `native/` 注册为 DLL 搜索目录（sherpa-onnx 的 DLL 在这里）

`PYTHONHOME` 与 PATH 由 Rust 壳的 `prepare_embedded_python()` 在首次
`Python::with_gil` 之前设好；本模块不重复设置，避免与壳的口径冲突。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# xifeng/bootstrap.py → xifeng/ → runtime/ → 安装根目录
_INSTALL_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_DIR = _INSTALL_ROOT / "runtime"
_NATIVE_DIR = _INSTALL_ROOT / "native"


def prepare() -> None:
    """幂等：补 sys.path 与 native DLL 目录。"""
    runtime = str(_RUNTIME_DIR)
    if runtime not in sys.path:
        sys.path.insert(0, runtime)
    if _NATIVE_DIR.is_dir() and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(str(_NATIVE_DIR))
        except OSError:
            # 开发期没有 native/ 或系统不支持：不影响主链路
            pass


prepare()
