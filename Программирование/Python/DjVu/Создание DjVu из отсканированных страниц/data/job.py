"""Внутренний запуск кодирования: параметры задания окна и конвейер страниц."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from .codec import CodecOptions
from .errors import format_exception_block
from .grouping import load_plan
from .ocr import OcrOptions, find_tesseract, resolve_tessdata
from .pipeline import run_pipeline
from .profiles import PRESETS, RATE_OPTIONS
from .tools import find_djvulibre


def _normalise_plus(value: str, name: str) -> str:
    parts = [p for p in re.split(r"[+,\s]+", value.strip()) if p]
    try:
        nums = [int(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"--{name}: ожидается целое число или список через +") from exc
    if not nums or any(n < 1 for n in nums) or any(b <= a for a, b in zip(nums, nums[1:])):
        raise ValueError(f"--{name}: нужна возрастающая последовательность положительных целых")
    return "+".join(str(n) for n in nums)


def _normalise_comma(value: str, name: str, *, integer: bool = False) -> str:
    parts = [p for p in re.split(r"[+,;\s]+", value.strip()) if p]
    try:
        nums = [int(p) if integer else float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"--{name}: ожидается число или список через запятую") from exc
    if not nums or any(n <= 0 for n in nums) or any(b <= a for a, b in zip(nums, nums[1:])):
        raise ValueError(f"--{name}: нужна возрастающая последовательность положительных чисел")
    return ",".join(str(n) for n in nums)


def build_codec_options(args: argparse.Namespace) -> CodecOptions:
    explicit = {k: getattr(args, k) for k in RATE_OPTIONS if getattr(args, k) is not None}
    if len(explicit) > 1:
        raise ValueError("Можно указать только один из: " + ", ".join(f"--{k}" for k in explicit))
    if args.preset == "custom" and not explicit:
        raise ValueError("Для --preset custom укажите --slice/--bpp/--size/--percent/--decibel")
    rate_args: list[str] = []
    described = ""
    if explicit:
        key, raw = next(iter(explicit.items()))
        if key == "slice":
            val = _normalise_plus(raw, "slice")
            if max(int(x) for x in val.split("+")) > 140:
                raise ValueError("--slice: допустимы значения 1..140")
            rate_args = ["-slice", val]
        elif key == "bpp":
            val = _normalise_comma(raw, "bpp")
            rate_args = ["-bpp", val]
        elif key == "size":
            val = _normalise_comma(raw, "size", integer=True)
            rate_args = ["-size", val]
        elif key == "percent":
            val = _normalise_comma(raw, "percent")
            if any(float(x) > 100 for x in val.split(",")):
                raise ValueError("--percent: значения в диапазоне (0, 100]")
            rate_args = ["-percent", val]
        elif key == "decibel":
            val = _normalise_comma(raw, "decibel")
            if any(not 16 <= float(x) <= 50 for x in val.split(",")):
                raise ValueError("--decibel: значения в диапазоне 16..50")
            rate_args = ["-decibel", val]
        described = f"-{key} {val}"
    else:
        rate_args = list(PRESETS[args.preset])
        described = " ".join(rate_args)
    if args.dbfrac is not None and not (0.0 < args.dbfrac <= 1.0):
        raise ValueError("--dbfrac: значение в диапазоне (0, 1]")
    if args.crcb_delay is not None and args.chroma not in ("normal", "half"):
        raise ValueError("--crcb-delay имеет смысл только для --chroma normal или half")
    return CodecOptions(
        codec=args.codec,
        preset=args.preset,
        rate_args=rate_args,
        described_rate=described,
        dpi_override=int(args.dpi or 0),
        default_dpi=int(args.default_dpi),
        gamma=float(args.gamma),
        chroma=args.chroma,
        crcb_delay=args.crcb_delay,
        dbfrac=args.dbfrac,
        timeout=float(args.timeout),
        shade_threshold=float(args.shade_threshold),
        color_threshold=float(args.color_threshold),
        bw_threshold=int(args.bw_threshold),
        bw_losslevel=int(args.bw_losslevel),
    )


def build_parser() -> argparse.ArgumentParser:
    script_dir = Path(__file__).resolve().parent.parent
    default_input = script_dir / "input"
    default_output = script_dir / "output" / "book.djvu"
    p = argparse.ArgumentParser(
        description="Создаёт DjVu: JB2 для чёрно-белого текста, IW44 для серых/цветных страниц.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "input_dir",
        nargs="?",
        default=None,
        help=f"Папка или один файл-изображение (по умолчанию: {default_input})",
    )
    p.add_argument("output_pos", nargs="?", default=None, help=argparse.SUPPRESS)
    p.add_argument(
        "-o",
        "--output",
        dest="output_opt",
        default=None,
        help=f"Итоговый .djvu (по умолчанию: {default_output})",
    )
    p.add_argument("--pages-dir", default=None, help="Папка постраничных .djvu")
    p.add_argument(
        "--preset",
        choices=list(PRESETS),
        default="balanced",
        help="Профиль IW44 для серых/цветных страниц",
    )
    p.add_argument(
        "--codec",
        choices=["auto", "iw44", "jb2"],
        default="auto",
        help="auto — JB2 для текста и IW44 для полутонов/цвета",
    )
    p.add_argument(
        "--shade-threshold",
        type=float,
        default=0.01,
        help="Порог доли гладких полутонов для автовыбора IW44",
    )
    p.add_argument(
        "--color-threshold",
        type=float,
        default=0.01,
        help="Порог доли цветных пикселей для автовыбора IW44",
    )
    p.add_argument(
        "--bw-threshold",
        type=int,
        default=200,
        help="Порог чёрно-белого: пиксели ярче порога становятся белыми",
    )
    p.add_argument(
        "--bw-losslevel",
        type=int,
        default=100,
        help="Агрессивность JB2 0..200 (0 — без потерь, больше — меньше файл)",
    )
    g = p.add_argument_group("Точная настройка IW44/c44")
    g.add_argument("--slice", default=None, help="Число слоёв 1..140 или лестница через +")
    g.add_argument("--bpp", default=None, help="Битрейт, бит/пиксель (список через запятую)")
    g.add_argument("--size", default=None, help="Целевой размер в байтах (список)")
    g.add_argument("--percent", default=None, help="Целевой процент размера (список)")
    g.add_argument("--decibel", default=None, help="Целевой PSNR 16..50 дБ (список)")
    g.add_argument("--dbfrac", type=float, default=None, help="Доля худших блоков для PSNR")
    g.add_argument("--chroma", choices=["full", "normal", "half", "none"], default="normal")
    g.add_argument("--crcb-delay", type=int, default=None)
    g.add_argument("--gamma", type=float, default=2.2)
    g.add_argument("--dpi", type=int, default=0, help="Принудительный DPI (0 — из файлов)")
    g.add_argument("--default-dpi", type=int, default=300)
    g = p.add_argument_group("OCR (скрытый текстовый слой)")
    g.add_argument("--ocr", action="store_true", help="Распознать текст и встроить в DjVu")
    g.add_argument(
        "--ocr-lang", default="rus+eng", help="Модели Tesseract; rus+eng даёт пословный выбор языка"
    )
    g.add_argument("--ocr-psm", type=int, default=3, help="Режим сегментации Tesseract")
    g.add_argument("--ocr-min-conf", type=float, default=0.0, help="Минимальная уверенность слова")
    g.add_argument(
        "--ocr-sidecars",
        action="store_true",
        help="Сохранить рядом .ocr.txt и .ocr_words.csv (по умолчанию только внутри DjVu)",
    )
    g.add_argument(
        "--tessdata-dir",
        default="",
        help="Необязательный override моделей; по умолчанию data/module/Tesseract/tessdata",
    )
    g.add_argument(
        "--tesseract",
        default="",
        help="Необязательный override tesseract.exe; по умолчанию data/module/Tesseract/tesseract.exe",
    )
    g = p.add_argument_group("Производительность и вывод")
    g.add_argument("--workers", type=int, default=0, help="Потоков (0 — авто)")
    g.add_argument("--limit", type=int, default=0, help="Только первые N страниц")
    g.add_argument("--timeout", type=float, default=600.0)
    g.add_argument("--overwrite", action="store_true")
    g.add_argument("--cleanup-pages", action="store_true")
    g.add_argument(
        "--plan",
        default=None,
        help="JSON с группами страниц и точечными параметрами (из GUI/автонастройки)",
    )
    g.add_argument(
        "--report", default=None, help="Необязательный CSV-отчёт; по умолчанию отчёт не создаётся"
    )
    g.add_argument("--dry-run", action="store_true")
    g.add_argument(
        "--djvulibre-dir",
        default=None,
        help="Необязательный override движка; по умолчанию встроенный data/module/DjVuLibre",
    )
    return p


def _run_main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    script_dir = Path(__file__).resolve().parent.parent
    input_path = (
        Path(args.input_dir).expanduser().resolve()
        if args.input_dir
        else (script_dir / "input").resolve()
    )
    chosen = args.output_opt or args.output_pos
    if chosen:
        output = Path(chosen).expanduser().resolve()
    elif input_path.is_file():
        output = (script_dir / "output" / f"{input_path.stem}.djvu").resolve()
    else:
        output = (script_dir / "output" / "book.djvu").resolve()
    if output.suffix.lower() != ".djvu":
        output = output.with_suffix(".djvu")
    pages_dir = (
        Path(args.pages_dir).expanduser().resolve()
        if args.pages_dir
        else output.with_name(output.stem + "_pages")
    )
    report_path = Path(args.report).expanduser().resolve() if args.report else None
    try:
        opts = build_codec_options(args)
    except ValueError as exc:
        for line in format_exception_block(exc, headline="ОШИБКА ПАРАМЕТРОВ ЗАПУСКА:"):
            print(line, file=sys.stderr)
        return 2
    ocr_opts = OcrOptions(
        enabled=bool(args.ocr),
        languages=args.ocr_lang,
        psm=int(args.ocr_psm),
        tessdata_dir=args.tessdata_dir,
        tesseract_exe=args.tesseract,
        min_confidence=float(args.ocr_min_conf),
    )
    try:
        if ocr_opts.enabled and not args.dry_run:
            find_tesseract(ocr_opts.tesseract_exe)
            resolve_tessdata(ocr_opts)
        tools = find_djvulibre(args.djvulibre_dir)
        if opts.codec in ("auto", "jb2", "iw44") and "cjb2" not in tools and opts.codec != "iw44":
            # cjb2 нужен только если реально могут встретиться JB2-страницы.
            print("ВНИМАНИЕ: cjb2 не найден; доступен только IW44.", file=sys.stderr)
            opts.codec = "iw44"
    except (FileNotFoundError, OSError) as exc:
        for line in format_exception_block(
            exc, headline="ОШИБКА ПОДГОТОВКИ ВСТРОЕННЫХ ИНСТРУМЕНТОВ:"
        ):
            print(line, file=sys.stderr)
        return 2
    workers = args.workers if args.workers > 0 else min(6, os.cpu_count() or 1)
    plan = load_plan(Path(args.plan).expanduser().resolve()) if args.plan else None
    if args.plan and plan is None:
        print(
            f"ВНИМАНИЕ: план групп {args.plan} не прочитан как корректный JSON; "
            "используются общие параметры кодирования.",
            file=sys.stderr,
        )
    return run_pipeline(
        input_path,
        output,
        pages_dir,
        report_path,
        tools,
        opts,
        ocr_opts,
        workers=workers,
        limit=args.limit,
        overwrite=args.overwrite,
        cleanup_pages=args.cleanup_pages,
        ocr_sidecars=bool(args.ocr_sidecars),
        plan=plan,
        dry_run=args.dry_run,
    )


def main(argv: list[str] | None = None) -> int:
    """Запустить обработчик и записать подробное описание неожиданной ошибки."""
    try:
        return _run_main(argv)
    except Exception as exc:  # noqa: BLE001
        for line in format_exception_block(exc, headline="КРИТИЧЕСКАЯ ОШИБКА ОБРАБОТЧИКА КНИГИ:"):
            print(line, file=sys.stderr)
        return 3
