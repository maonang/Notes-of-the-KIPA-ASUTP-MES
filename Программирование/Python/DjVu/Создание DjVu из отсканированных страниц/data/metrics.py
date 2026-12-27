"""Декодирование готовых страниц и метрики качества (PSNR)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .tools import decode_error, run_quiet

Image.MAX_IMAGE_PIXELS = None


def load_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"))


def render_page(ddjvu: Path, src_djvu: Path, out_ppm: Path, page: int = 1) -> None:
    """Декодировать страницу DjVu в PPM через ddjvu."""
    proc = run_quiet(
        [str(ddjvu), "-format=ppm", f"-page={page}", str(src_djvu), str(out_ppm)], timeout=30.0
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ddjvu: {decode_error(proc)}")


def psnr_db(original: np.ndarray, decoded: np.ndarray) -> float:
    diff = original.astype(np.float32) - decoded.astype(np.float32)
    mse = float(np.mean(diff * diff))
    if mse == 0:
        return float("inf")
    return 10.0 * math.log10(255.0 * 255.0 / mse)


def ink_psnr_db(original: np.ndarray, decoded: np.ndarray) -> float:
    mask = original.min(axis=2) < 245
    if not mask.any():
        return psnr_db(original, decoded)
    diff = original[mask].astype(np.float32) - decoded[mask].astype(np.float32)
    mse = float(np.mean(diff * diff))
    if mse == 0:
        return float("inf")
    return 10.0 * math.log10(255.0 * 255.0 / mse)


def preview_pair(
    src: Path,
    page_djvu: Path,
    ddjvu: Path,
    work_dir: Path,
    max_width: int = 360,
    max_height: int = 540,
) -> dict[str, Any]:
    """Получить полноразмерные RGB-копии оригинала и декодированной страницы + PSNR."""
    dec_ppm = work_dir / f"{page_djvu.stem}_decoded.ppm"
    try:
        render_page(ddjvu, page_djvu, dec_ppm, 1)
        with Image.open(dec_ppm) as dec_im:
            dec_im = dec_im.convert("RGB")
            decoded = np.asarray(dec_im)
        with Image.open(src) as orig_im:
            orig_rgb = orig_im.convert("RGB")
            original = np.asarray(orig_rgb)
            if original.shape != decoded.shape:
                return {"error": "Размер декодированной страницы не совпал с исходником"}
            psnr = psnr_db(original, decoded)
            ink = ink_psnr_db(original, decoded)
            orig_copy = orig_rgb.copy()
            dec_copy = Image.fromarray(decoded)
        return {
            "original": orig_copy,
            "decoded": dec_copy,
            "psnr": psnr,
            "ink_psnr": ink,
            "width": orig_copy.width,
            "height": orig_copy.height,
        }
    finally:
        try:
            dec_ppm.unlink(missing_ok=True)
        except OSError:
            pass
