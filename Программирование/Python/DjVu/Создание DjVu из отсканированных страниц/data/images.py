"""Чтение исходных изображений, естественная сортировка и признаки страниц."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None
COLOR_PRESENCE_MIN = 0.001

SUPPORTED_EXT = {
    ".tif",
    ".tiff",
    ".png",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".ppm",
    ".pgm",
    ".pbm",
    ".webp",
}


def natural_key(path: Path) -> list[tuple[int, Any]]:
    """Естественный порядок: 0.jpg, 0001.tif, 0002.tif, …, 10.tif."""
    parts = re.split(r"(\d+)", path.name)
    return [(0, int(t)) if t.isdigit() else (1, t.casefold()) for t in parts]


def find_pages(input_path: Path, limit: int = 0) -> list[Path]:
    """Вернуть страницы: один файл-изображение либо файлы папки (без рекурсии)."""
    if input_path.is_file():
        files = [input_path] if input_path.suffix.lower() in SUPPORTED_EXT else []
    else:
        files = [
            f for f in input_path.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED_EXT
        ]
        files.sort(key=natural_key)
    if limit > 0:
        files = files[:limit]
    return files


def read_dpi(im: Image.Image, default: int = 300) -> int:
    dpi = im.info.get("dpi")
    try:
        value = int(round(float(dpi[0]))) if dpi else 0
    except (TypeError, ValueError, IndexError):
        value = 0
    return value or default


def probe_image(path: Path, default_dpi: int = 300) -> dict[str, Any]:
    with Image.open(path) as im:
        return {
            "width": im.width,
            "height": im.height,
            "dpi": read_dpi(im, default_dpi),
            "mode": im.mode,
        }


def _to_rgb(im: Image.Image) -> Image.Image:
    """Привести изображение к RGB; прозрачность положить на белый фон."""
    if im.mode == "RGB":
        return im.copy()
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        bg.alpha_composite(rgba)
        return bg.convert("RGB")
    return im.convert("RGB")


def prepare_ppm(src: Path, dst: Path, default_dpi: int = 300) -> dict[str, Any]:
    """Декодировать страницу в двоичный PPM (P6) без масштабирования."""
    with Image.open(src) as im:
        im.seek(0)
        w, h, dpi = im.width, im.height, read_dpi(im, default_dpi)
        rgb = _to_rgb(im)
        rgb.save(dst, format="PPM")
        rgb.close()
    return {"width": w, "height": h, "dpi": dpi}


def prepare_pbm(
    src: Path, dst: Path, threshold: int = 200, default_dpi: int = 300
) -> dict[str, Any]:
    """Перевести страницу в чёрно-белый PBM: pixels >= threshold — белые."""
    with Image.open(src) as im:
        im.seek(0)
        w, h, dpi = im.width, im.height, read_dpi(im, default_dpi)
        gray = np.asarray(im.convert("L"))
        bits = (gray >= int(threshold)).astype(np.uint8) * 255
        Image.fromarray(bits).convert("1", dither=Image.Dither.NONE).save(dst, format="PPM")
    return {"width": w, "height": h, "dpi": dpi}


def _box_mean(arr: np.ndarray, radius: int = 2) -> np.ndarray:
    """Точное среднее по квадратному окну (как cv2.blur) на NumPy."""
    k = 2 * radius + 1
    padded = np.pad(arr.astype(np.float64), radius, mode="edge")
    cs = np.cumsum(np.cumsum(padded, axis=0), axis=1)
    cs = np.pad(cs, ((1, 0), (1, 0)))
    total = cs[k:, k:] - cs[:-k, k:] - cs[k:, :-k] + cs[:-k, :-k]
    return (total / (k * k)).astype(np.float32)


def page_features(src: Path) -> dict[str, float]:
    """Признаки страницы: цветные объекты, гладкие полутоны, краска и фон."""
    with Image.open(src) as im:
        im.seek(0)
        small = _to_rgb(im).resize((429, 649), Image.Resampling.BOX)
        rgb = np.asarray(small).astype(np.float32)
    gray = rgb.mean(axis=2)
    chroma = rgb.max(axis=2) - rgb.min(axis=2)
    mean = _box_mean(gray)
    mean_sq = _box_mean(gray * gray)
    std = np.sqrt(np.maximum(mean_sq - mean * mean, 0.0))
    smooth = float(((mean > 90) & (mean < 238) & (std < 30)).mean())
    dark_smooth = float(((mean <= 90) & (std < 30)).mean())
    max_channel = rgb.max(axis=2)
    saturation = chroma / (max_channel + 1.0)
    color_mask = (chroma > 35) & (saturation > 0.20)
    density = _box_mean(color_mask.astype(np.float32), radius=4)
    color_fill = float((density > 0.35).mean())
    return {
        "shade": smooth + dark_smooth,
        "color": float((chroma > 25).mean()),
        "color_fill": color_fill,
        "color_present": 1.0 if color_fill >= COLOR_PRESENCE_MIN else 0.0,
        "smooth": smooth,
        "dark_smooth": dark_smooth,
        "ink": float((gray < 128).mean()),
        "mean": float(gray.mean()),
    }


def choose_codec(
    features: dict[str, float], shade_threshold: float = 0.01, color_threshold: float = 0.01
) -> str:
    """auto: гладкие серые/цветные участки → IW44, чистый текст → JB2."""
    if features["color"] > color_threshold:
        return "iw44"
    if features["shade"] > shade_threshold:
        return "iw44"
    return "jb2"
