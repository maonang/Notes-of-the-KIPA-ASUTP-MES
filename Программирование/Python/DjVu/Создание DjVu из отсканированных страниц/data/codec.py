"""Кодирование одной страницы: IW44 (c44) и JB2 (cjb2), выбор кодека."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import BookError
from .images import choose_codec, page_features, prepare_pbm, prepare_ppm
from .profiles import CHROMA_FLAGS
from .tools import decode_error, run_quiet


@dataclass
class CodecOptions:
    """Все параметры кодирования страницы (c44 и cjb2)."""

    codec: str = "auto"  # auto | iw44 | jb2
    preset: str = "balanced"
    rate_args: list[str] | None = None  # аргументы c44 (-slice, -bpp, …)
    described_rate: str = ""
    dpi_override: int = 0
    default_dpi: int = 300
    gamma: float = 2.2
    chroma: str = "normal"
    crcb_delay: int | None = None
    dbfrac: float | None = None
    timeout: float = 600.0
    shade_threshold: float = 0.01
    color_threshold: float = 0.01
    bw_threshold: int = 200
    bw_losslevel: int = 100

    def __post_init__(self) -> None:
        if self.rate_args is None:
            self.rate_args = []


def c44_command(c44: Path, opts: CodecOptions, ppm: Path, out: Path, dpi: int) -> list[str]:
    args: list[str] = [str(c44), *opts.rate_args]
    if opts.dbfrac is not None:
        args += ["-dbfrac", str(opts.dbfrac)]
    args += ["-dpi", str(dpi), "-gamma", str(opts.gamma), CHROMA_FLAGS[opts.chroma]]
    if opts.crcb_delay is not None and opts.chroma in ("normal", "half"):
        args += ["-crcbdelay", str(opts.crcb_delay)]
    args += [str(ppm), str(out)]
    return args


def cjb2_command(cjb2: Path, opts: CodecOptions, pbm: Path, out: Path, dpi: int) -> list[str]:
    args: list[str] = [str(cjb2), "-dpi", str(dpi)]
    if opts.bw_losslevel > 0:
        args += ["-lossy", "-losslevel", str(opts.bw_losslevel)]
    args += [str(pbm), str(out)]
    return args


def encode_page(
    index: int,
    src: Path,
    pages_dir: Path,
    temp_dir: Path,
    tools: dict[str, Path],
    opts: CodecOptions,
) -> dict[str, Any]:
    """Закодировать страницу; вернуть запись для отчёта."""
    page_name = f"page_{index:04d}.djvu"
    page_path = pages_dir / page_name
    started = time.perf_counter()
    ppm = temp_dir / f"page_{index:04d}.ppm"
    pbm = temp_dir / f"page_{index:04d}.pbm"
    actual = opts.codec
    try:
        if opts.codec == "auto":
            actual = choose_codec(page_features(src), opts.shade_threshold, opts.color_threshold)
        if actual == "jb2":
            info = prepare_pbm(src, pbm, opts.bw_threshold, opts.default_dpi)
            dpi = opts.dpi_override or info["dpi"]
            cmd = cjb2_command(tools["cjb2"], opts, pbm, page_path, dpi)
        else:
            info = prepare_ppm(src, ppm, opts.default_dpi)
            dpi = opts.dpi_override or info["dpi"]
            cmd = c44_command(tools["c44"], opts, ppm, page_path, dpi)
        try:
            proc = run_quiet(cmd, timeout=opts.timeout)
        except subprocess.TimeoutExpired as exc:
            tool = Path(cmd[0]).name
            raise BookError(
                f"{tool} не завершил кодирование страницы {src.name} за {opts.timeout:g} с. "
                "Процесс остановлен по тайм-ауту; страница могла быть слишком большой, "
                "а параметры кодека — неподходящими."
            ) from exc
        if proc.returncode != 0 or not page_path.exists():
            tool = Path(cmd[0]).name
            details = decode_error(proc) or "диагностического вывода нет"
            raise BookError(
                f"{tool} завершился с кодом {proc.returncode} при кодировании {src.name}. "
                f"Причины: неподходящие параметры кодека, повреждённый исходник или нехватка "
                f"ресурсов. Вывод утилиты: {details}"
            )
        return {
            "page": index,
            "source": src.name,
            "page_file": page_name,
            "codec": "jb2" if actual == "jb2" else "iw44",
            "width": info["width"],
            "height": info["height"],
            "dpi": int(dpi),
            "bytes": page_path.stat().st_size,
            "seconds": time.perf_counter() - started,
        }
    except Exception:
        try:
            page_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        for tmp in (ppm, pbm):
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
