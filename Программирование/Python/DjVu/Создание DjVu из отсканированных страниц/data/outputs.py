"""Выбор места итоговой книги DjVu."""

from __future__ import annotations

from pathlib import Path


def normalize_output_name(name: str) -> str:
    """Оставить безопасное имя файла и гарантировать расширение .djvu."""
    clean = Path((name or "book").strip().replace("\\", "/")).name or "book"
    for char in '<>:"|?*':
        clean = clean.replace(char, "_")
    clean = clean.rstrip(" .") or "book"
    if not clean.lower().endswith(".djvu"):
        clean += ".djvu"
    if clean.lower() == ".djvu":
        clean = "book.djvu"
    return clean


def build_output_path(
    program_dir: Path, input_path: Path, output_mode: str, output_name: str
) -> Path:
    """Вернуть output в папке программы или рядом с исходными изображениями."""
    clean_name = normalize_output_name(output_name)
    if output_mode == "images":
        folder = input_path.parent if input_path.is_file() else input_path
    else:
        folder = Path(program_dir) / "output"
    return folder / clean_name
