# -*- coding: utf-8 -*-
"""子进程启动辅助。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def project_python() -> str:
    """优先使用项目虚拟环境里的 python.exe，避免继承 GUI 启动器/pythonw 差异。"""
    candidates = [
        PROJECT_ROOT / ".venv" / "Scripts" / "python.exe",
        PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe",
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    return sys.executable


def clean_subprocess_env() -> dict[str, str]:
    """清理 PyQt/打包器可能污染 Playwright driver 的环境变量。"""
    env = os.environ.copy()
    for key in (
        "PYTHONHOME",
        "PYTHONPATH",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "PYQTGRAPH_QT_LIB",
    ):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
