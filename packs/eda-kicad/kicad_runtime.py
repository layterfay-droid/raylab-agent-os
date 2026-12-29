#!/usr/bin/env python3
"""
kicad_runtime.py - ABI-safe KiCad 10.0.6 Python 3.12 Runtime Helper.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Solves the Ubuntu 26.04 (Python 3.14 default) vs KiCad 10.0.6 (_pcbnew.kiface
linked to libpython3.12.so.1.0) ABI mismatch that causes bare `import pcbnew`
to segfault with exit code 139 (PROPERTY_ENUM assertion / ABI mismatch).
"""

import os
import sys
import shutil
import subprocess
from typing import Any, List, Optional, Tuple

EDA_DIR = os.path.dirname(os.path.abspath(__file__))
KICAD_PY_BIN = os.path.join(EDA_DIR, "bin", "kicad-py")
PCBNEW_PYTHON_VERSION = (3, 12)

_PCBNEW_CACHE: Optional[Tuple[Optional[Any], bool]] = None


def is_pcbnew_abi_compatible() -> bool:
    """Returns True only when the current interpreter matches KiCad 10's libpython3.12 ABI."""
    if os.environ.get("RAYLAB_FORCE_PCBNEW_IMPORT") == "1":
        return True
    return sys.version_info[:2] == PCBNEW_PYTHON_VERSION


def find_kicad_python() -> Optional[str]:
    """
    Finds a KiCad 10 pcbnew-compatible Python 3.12 runtime.
    Search order:
      1. RAYLAB_KICAD_PY environment variable (if executable)
      2. <eda>/bin/kicad-py (sanctioned dlopen launcher)
      3. `python3.12` on PATH
      4. Current `sys.executable` when already running Python 3.12
    """
    env_py = os.environ.get("RAYLAB_KICAD_PY")
    if env_py and os.path.isfile(env_py) and os.access(env_py, os.X_OK):
        return env_py

    if os.path.isfile(KICAD_PY_BIN) and os.access(KICAD_PY_BIN, os.X_OK):
        return KICAD_PY_BIN

    sys_py312 = shutil.which("python3.12")
    if sys_py312:
        return sys_py312

    if is_pcbnew_abi_compatible():
        return sys.executable

    return None


def safe_import_pcbnew(suppress_stderr: bool = True) -> Tuple[Optional[Any], bool]:
    """
    Safely imports `pcbnew` ONLY when the current interpreter is ABI-compatible.
    Returns (pcbnew_module_or_None, is_available). Never segfaults on Python 3.14.
    """
    global _PCBNEW_CACHE
    if _PCBNEW_CACHE is not None:
        return _PCBNEW_CACHE

    if not is_pcbnew_abi_compatible():
        _PCBNEW_CACHE = (None, False)
        return _PCBNEW_CACHE

    old_stderr = None
    stderr_fd = None
    try:
        if suppress_stderr:
            try:
                stderr_fd = sys.stderr.fileno()
                old_stderr = os.dup(stderr_fd)
                with open(os.devnull, "w") as devnull:
                    os.dup2(devnull.fileno(), stderr_fd)
            except Exception:
                old_stderr = None
                stderr_fd = None

        import pcbnew as _pcbnew
        _PCBNEW_CACHE = (_pcbnew, True)
    except Exception:
        _PCBNEW_CACHE = (None, False)
    finally:
        if old_stderr is not None and stderr_fd is not None:
            try:
                os.dup2(old_stderr, stderr_fd)
                os.close(old_stderr)
            except OSError:
                pass

    return _PCBNEW_CACHE


def run_pcbnew_python(
    code: Optional[str] = None,
    args: Optional[List[str]] = None,
    timeout: int = 120,
    check: bool = False,
    env: Optional[dict] = None,
) -> subprocess.CompletedProcess:
    """
    Executes Python code or script arguments using the KiCad-compatible Python 3.12 runtime.
    Pass dynamic paths via `args` (sys.argv[1:]) rather than interpolating strings into `code`.
    """
    kicad_py = find_kicad_python()
    if not kicad_py:
        raise RuntimeError(
            f"No KiCad-compatible Python 3.12 runtime found. Expected {KICAD_PY_BIN} or python3.12 on PATH."
        )

    cmd = [kicad_py]
    if code is not None:
        cmd.extend(["-c", code])
    if args:
        cmd.extend(args)

    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
        env=env,
    )
