"""Встроенный движок DjVuLibre (относительно папки проекта) и запуск утилит."""

from __future__ import annotations

import subprocess
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TOOL_NAMES = ("c44", "cjb2", "djvm", "djvused", "ddjvu")
# Папка проекта определяется от расположения этого модуля, а не от текущего CWD:
# программа переносится на другое устройство целиком вместе с data/module/DjVuLibre.
DATA_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = DATA_DIR.parent
MODULE_DIR = DATA_DIR / "module"
BUNDLED_DJVULIBRE = MODULE_DIR / "DjVuLibre"


def _tool_in_dir(directory: Path, name: str) -> Path | None:
    for cand in (directory / f"{name}.exe", directory / name):
        if cand.is_file():
            return cand
    return None


def find_djvulibre(explicit_dir: str | None = None) -> dict[str, Path]:
    """Вернуть встроенные c44, cjb2, djvm, djvused, ddjvu из data/module/DjVuLibre.

    По умолчанию никакие системные установки, PATH и переменные окружения не
    опрашиваются: используется только копия внутри проекта. ``explicit_dir`` —
    явный необязательный override для отладки/нестандартной сборки.
    """
    directory = BUNDLED_DJVULIBRE
    if explicit_dir:
        directory = Path(explicit_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(
            f"Не найдена встроенная папка движка DjVuLibre: {directory}. "
            "Скопируйте проект целиком вместе с data/module/DjVuLibre."
        )
    found: dict[str, Path] = {}
    missing: list[str] = []
    for name in TOOL_NAMES:
        tool = _tool_in_dir(directory, name)
        if tool is None:
            missing.append(f"{name}.exe")
        else:
            found[name] = tool
    if missing:
        raise FileNotFoundError(
            f"Во встроенном движке {directory} отсутствуют файлы: {', '.join(missing)}"
        )
    return found


def run_quiet(
    cmd: list[str], *, timeout: float | None = None, cwd: str | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Запустить утилиту без лишнего окна консоли."""
    return subprocess.run(
        cmd,
        capture_output=True,
        timeout=timeout,
        cwd=cwd,
        creationflags=CREATE_NO_WINDOW,
    )


def decode_error(proc: subprocess.CompletedProcess[bytes]) -> str:
    err = proc.stderr.decode("utf-8", "replace").strip()
    return err or proc.stdout.decode("utf-8", "replace").strip()
