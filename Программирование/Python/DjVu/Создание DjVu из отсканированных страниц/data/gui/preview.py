"""Фоновый расчёт живого предпросмотра одной страницы (без Tk-зависимостей)."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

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
    prefetched: bool = False


@dataclass
class CachedPreview:
    """Сжатая копия предпросмотра для быстрого перелистывания страниц."""

    source: str
    codec: str
    page_bytes: int
    psnr: float
    ink_psnr: float
    seconds: float
    color_fill: float
    color_present: bool
    original_jpeg: bytes
    decoded_jpeg: bytes


def pack_preview(
    result: PreviewResult, max_width: int = 480, max_height: int = 720, quality: int = 88
) -> CachedPreview:
    """Уменьшить изображения предпросмотра и сжать их для памяти кэша."""

    def pack(image: Any) -> bytes:
        small = image.copy()
        small.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        small.save(buffer, format="JPEG", quality=quality, optimize=True)
        small.close()
        return buffer.getvalue()

    return CachedPreview(
        source=result.source,
        codec=result.codec,
        page_bytes=result.page_bytes,
        psnr=result.psnr,
        ink_psnr=result.ink_psnr,
        seconds=result.seconds,
        color_fill=result.color_fill,
        color_present=result.color_present,
        original_jpeg=pack(result.original),
        decoded_jpeg=pack(result.decoded),
    )


def unpack_preview(cached: CachedPreview) -> PreviewResult:
    """Восстановить изображения из кэша при переходе на страницу."""

    def unpack(data: bytes) -> Any:
        with Image.open(BytesIO(data)) as image:
            return image.convert("RGB")

    return PreviewResult(
        source=cached.source,
        codec=cached.codec,
        page_bytes=cached.page_bytes,
        psnr=cached.psnr,
        ink_psnr=cached.ink_psnr,
        original=unpack(cached.original_jpeg),
        decoded=unpack(cached.decoded_jpeg),
        seconds=cached.seconds,
        color_fill=cached.color_fill,
        color_present=cached.color_present,
        prefetched=True,
    )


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
