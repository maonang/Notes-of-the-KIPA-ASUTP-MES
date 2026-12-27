"""Фоновый расчёт живого предпросмотра одной страницы (без Tk-зависимостей)."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..codec import CodecOptions, encode_page
from ..images import page_features
from ..metrics import preview_pair
from ..tools import PROJECT_ROOT


@dataclass
class PreviewResult:
    """Результат пробного кодирования выбранной страницы."""

    source: str
    codec: str = ""
    page_bytes: int = 0
    psnr: float = 0.0
    ink_psnr: float = 0.0
    original: Any = None
    decoded: Any = None
    error: str = ""
    seconds: float = 0.0
    color_fill: float = 0.0
    color_present: bool = False


def render_preview(
    src: Path,
    opts: CodecOptions,
    tools: dict[str, Path],
    max_width: int = 210,
    max_height: int = 318,
) -> PreviewResult:
    """Реально закодировать страницу текущими параметрами, декодировать и измерить."""
    import time

    started = time.perf_counter()
    runtime_root = PROJECT_ROOT / ".runtime_tmp"
    runtime_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="preview_", dir=runtime_root))
    pages = work / "pages"
    tmp = work / "tmp"
    pages.mkdir()
    tmp.mkdir()
    page_path: Path | None = None
    try:
        features = page_features(src)
        rec = encode_page(1, src, pages, tmp, tools, opts)
        page_path = pages / rec["page_file"]
        pair = preview_pair(
            src, page_path, tools["ddjvu"], tmp, max_width=max_width, max_height=max_height
        )
        if pair.get("error"):
            return PreviewResult(source=src.name, error=pair["error"])
        return PreviewResult(
            source=src.name,
            codec=rec["codec"],
            page_bytes=int(rec["bytes"]),
            psnr=float(pair["psnr"]),
            ink_psnr=float(pair["ink_psnr"]),
            original=pair["original"],
            decoded=pair["decoded"],
            seconds=time.perf_counter() - started,
            color_fill=float(features.get("color_fill", 0.0)),
            color_present=bool(features.get("color_present", 0.0)),
        )
    except Exception as exc:  # noqa: BLE001
        return PreviewResult(source=src.name, error=str(exc))
    finally:
        if page_path is not None:
            try:
                page_path.unlink(missing_ok=True)
            except OSError:
                pass
        for folder in (tmp, pages, work):
            try:
                folder.rmdir()  # только пустые; без рекурсивного удаления
            except OSError:
                pass
        try:
            runtime_root.rmdir()
        except OSError:
            pass
