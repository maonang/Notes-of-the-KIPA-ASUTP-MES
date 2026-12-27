"""Оркестрация: кодирование страниц (включая OCR), сборка книги и отчёты."""

from __future__ import annotations

import csv
import hashlib
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from .bundle import bundle_pages, count_djvu_pages, summarize_codecs, write_report
from .codec import CodecOptions, encode_page
from .errors import StageError, describe_exception, format_exception_block
from .grouping import resolve_page_options
from .images import find_pages, probe_image
from .ocr import OcrOptions, embed_hidden_text, ocr_page
from .tools import PROJECT_ROOT

Printer = Callable[[str], None]


def _noop(_text: str) -> None:
    pass


def process_one(
    index: int,
    src: Path,
    pages_dir: Path,
    temp_dir: Path,
    tools: dict[str, Path],
    opts: CodecOptions,
    ocr_opts: OcrOptions,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Закодировать страницу и, если включено, добавить OCR-слой."""
    try:
        opts = resolve_page_options(opts, plan, src.name)
    except Exception as exc:
        raise StageError("Подготовка параметров страницы", src.name) from exc
    try:
        rec = encode_page(index, src, pages_dir, temp_dir, tools, opts)
    except Exception as exc:
        raise StageError("Кодирование изображения", f"страница {index}, {src.name}") from exc
    rec["ocr"] = "no"
    if ocr_opts.enabled:
        try:
            result = ocr_page(src, ocr_opts, temp_dir, index)
        except Exception as exc:
            raise StageError("Распознавание текста Tesseract", f"{src.name}") from exc
        try:
            embed_hidden_text(
                tools["djvused"], pages_dir / rec["page_file"], result["hidden"], temp_dir, index
            )
        except Exception as exc:
            raise StageError("Запись скрытого текста OCR", f"{rec['page_file']}") from exc
        rec["ocr"] = "yes"
        rec["_ocr_text"] = result["text"]
        rec["_ocr_words"] = result["words"]
        try:
            rec["bytes"] = (pages_dir / rec["page_file"]).stat().st_size
        except OSError as exc:
            raise StageError("Чтение размера страницы после OCR", rec["page_file"]) from exc
    return rec


def write_ocr_sidecars(output: Path, records: list[dict[str, Any]]) -> None:
    """Сохранить распознанный текст и языковую разметку слов рядом с книгой."""
    text_path = output.with_suffix(".ocr.txt")
    words_path = output.with_suffix(".ocr_words.csv")
    with text_path.open("w", encoding="utf-8-sig", newline="\n") as fh:
        for rec in sorted(records, key=lambda r: r["page"]):
            fh.write(f"\n===== Страница {rec['page']} — {rec['source']} =====\n")
            fh.write(rec.get("_ocr_text", "") + "\n")
    with words_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["page", "source", "word", "raw_word", "language", "confidence"])
        for rec in sorted(records, key=lambda r: r["page"]):
            for w in rec.get("_ocr_words", []):
                writer.writerow(
                    [
                        rec["page"],
                        rec["source"],
                        w["text"],
                        w.get("raw_text", w["text"]),
                        w["lang"],
                        f"{w['conf']:.1f}",
                    ]
                )


def run_pipeline(
    input_path: Path,
    output: Path,
    pages_dir: Path,
    report_path: Path | None,
    tools: dict[str, Path],
    opts: CodecOptions,
    ocr_opts: OcrOptions,
    *,
    workers: int = 4,
    limit: int = 0,
    overwrite: bool = False,
    cleanup_pages: bool = False,
    ocr_sidecars: bool = False,
    plan: dict[str, Any] | None = None,
    printer: Printer = print,
    dry_run: bool = False,
) -> int:
    """Полный цикл: страницы → постраничные DjVu → единый файл → проверка."""
    if not input_path.exists():
        printer(
            f"ОШИБКА ВХОДНЫХ ДАННЫХ: путь {input_path} не существует. Проверьте папку "
            "или файл-изображение; возможно, съёмный диск отключён или папка перемещена."
        )
        return 2
    try:
        files = find_pages(input_path, limit)
    except OSError as exc:
        printer("ОШИБКА ЧТЕНИЯ ПАПКИ ИСХОДНИКОВ:")
        for line in format_exception_block(exc):
            printer(line)
        return 2
    if not files:
        printer(
            f"ОШИБКА ВХОДНЫХ ДАННЫХ: в {input_path} нет поддерживаемых изображений. "
            "Ожидаются TIFF, PNG, JPEG, BMP, WebP, PPM, PGM или PBM."
        )
        return 1
    if output.exists() and not overwrite and not dry_run:
        printer(
            f"ОШИБКА ФАЙЛА РЕЗУЛЬТАТА: {output} уже существует. Укажите другое имя "
            "книги или разрешите перезапись в окне программы."
        )
        return 2
    infos: list[tuple[Path, dict[str, Any]]] = []
    for source_file in files:
        try:
            infos.append((source_file, probe_image(source_file, opts.default_dpi)))
        except Exception as exc:
            printer(f"ОШИБКА ЧТЕНИЯ ИСХОДНОГО ИЗОБРАЖЕНИЯ {source_file.name}:")
            for line in format_exception_block(exc):
                printer(line)
            return 2
    total_in = sum(f.stat().st_size for f in files)
    printer(f"Входные данные      : {input_path}")
    printer(f"Итоговый файл       : {output}")
    printer(f"Постраничные DjVu   : {pages_dir}")
    printer(f"Отчёт CSV           : {report_path if report_path else 'не создаётся'}")
    printer(f"Страниц             : {len(files)}  ({files[0].name} … {files[-1].name})")
    printer(f"Кодек               : {opts.codec}")
    printer(f"Профиль IW44        : {opts.preset} ({opts.described_rate or 'c44 default'})")
    printer(
        f"Порог JB2           : серый < {opts.bw_threshold} → чёрный; losslevel={opts.bw_losslevel}"
    )
    printer(
        f"Автовыбор кодека    : полутона ≤ {opts.shade_threshold}; цвет ≤ {opts.color_threshold}"
    )
    printer(f"OCR                 : {'да, ' + ocr_opts.languages if ocr_opts.enabled else 'нет'}")
    if plan:
        n_groups = len(plan.get("groups", {}))
        n_assigned = len(plan.get("pages", plan.get("page_groups", {})))
        printer(f"Группы страниц      : {n_groups} групп, точечно назначено страниц: {n_assigned}")
    if dry_run:
        for i, (f, info) in enumerate(infos, 1):
            from .images import choose_codec, page_features

            page_opts = resolve_page_options(opts, plan, f.name)
            actual = page_opts.codec
            if actual == "auto":
                actual = choose_codec(
                    page_features(f), page_opts.shade_threshold, page_opts.color_threshold
                )
            printer(
                f"  [{i}/{len(files)}] {f.name}: {info['width']}x{info['height']} "
                f"{info['mode']} dpi={info['dpi']} → {actual}"
            )
        return 0
    runtime_root = PROJECT_ROOT / ".runtime_tmp"
    try:
        pages_dir.mkdir(parents=True, exist_ok=True)
        runtime_root.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix="book_", dir=runtime_root))
    except OSError as exc:
        for line in format_exception_block(exc, headline="ОШИБКА ПОДГОТОВКИ РАБОЧИХ ПАПОК:"):
            printer(line)
        return 2
    workers = max(1, min(workers if workers > 0 else (os.cpu_count() or 1), len(files)))
    printer(f"Потоков              : {workers}")
    printer("Кодирование...")
    records: list[dict[str, Any]] = []
    errors: list[tuple[str, BaseException]] = []
    started = time.perf_counter()
    try:
        if workers == 1:
            for i, (f, _info) in enumerate(infos, 1):
                try:
                    rec = process_one(i, f, pages_dir, temp_dir, tools, opts, ocr_opts, plan)
                except Exception as exc:  # noqa: BLE001
                    errors.append((f.name, exc))
                    printer(f"  [{i}/{len(files)}] {f.name} ОШИБКА: {describe_exception(exc)}")
                    continue
                records.append(rec)
                printer(
                    f"  [{i}/{len(files)}] {f.name} → {rec['page_file']} "
                    f"[{rec['codec']}] {rec['bytes'] / 1024:.1f} КБ {rec['seconds']:.2f} с"
                )
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(
                        process_one, i, f, pages_dir, temp_dir, tools, opts, ocr_opts, plan
                    ): f
                    for i, (f, _info) in enumerate(infos, 1)
                }
                done = 0
                for fut in as_completed(futures):
                    f = futures[fut]
                    done += 1
                    try:
                        rec = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        errors.append((f.name, exc))
                        printer(
                            f"  [{done}/{len(files)}] {f.name} ОШИБКА: {describe_exception(exc)}"
                        )
                        continue
                    records.append(rec)
                    printer(
                        f"  [{done}/{len(files)}] {f.name} → {rec['page_file']} "
                        f"[{rec['codec']}] {rec['bytes'] / 1024:.1f} КБ {rec['seconds']:.2f} с"
                    )
    finally:
        try:
            temp_dir.rmdir()
            runtime_root.rmdir()
        except OSError:
            if temp_dir.exists():
                printer(f"ВНИМАНИЕ: временная папка не пуста: {temp_dir}")
    if errors:
        printer(f"ОШИБКИ кодирования: {len(errors)}")
        for name, exc in errors:
            for line in format_exception_block(exc, headline=f"Страница {name}:"):
                printer(line)
        return 1
    records.sort(key=lambda r: r["page"])
    try:
        bundle_pages(tools["djvm"], pages_dir, [r["page_file"] for r in records], output)
    except Exception as exc:  # noqa: BLE001
        for line in format_exception_block(exc, headline="ОШИБКА СБОРКИ КНИГИ:"):
            printer(line)
        return 1
    n_pages = count_djvu_pages(tools.get("djvused"), output)
    if n_pages is not None and n_pages != len(records):
        printer(
            f"ОШИБКА ПРОВЕРКИ КНИГИ: в документе {n_pages} страниц, ожидалось "
            f"{len(records)}. Возможно, повреждена одна из постраничных страниц; исходные "
            "файлы и постраничные DjVu сохранены для повторной сборки."
        )
        return 1
    try:
        out_size = output.stat().st_size
        if report_path is not None:
            write_report(report_path, records, opts, output, total_in, out_size)
        write_size_model(output, input_path, records, opts)
        if ocr_opts.enabled and ocr_sidecars:
            write_ocr_sidecars(output, records)
    except Exception as exc:  # noqa: BLE001
        for line in format_exception_block(exc, headline="ОШИБКА СОХРАНЕНИЯ ОТЧЁТОВ:"):
            printer(line)
        return 1
    elapsed = time.perf_counter() - started
    codecs = summarize_codecs(records)
    printer("")
    printer("Готово.")
    printer(f"  Время                 : {elapsed:.1f} с ({len(records)} стр.)")
    printer(f"  Многстраничный DjVu  : {output}")
    printer(f"  Размер                : {out_size:,} байт = {out_size / 1048576:.2f} МиБ")
    printer(f"  Исходники             : {total_in:,} байт = {total_in / 1048576:.2f} МиБ")
    for key, val in sorted(codecs.items()):
        printer(
            f"  Кодек {key:4s}          : {val['pages']} стр., {val['bytes'] / 1048576:.2f} МиБ"
        )
    if n_pages is not None:
        printer(f"  Проверка djvused      : страниц {n_pages} — OK")
    if not cleanup_pages:
        printer(f"  Постраничные DjVu     : {pages_dir} ({len(records)} файлов)")
    if ocr_opts.enabled and ocr_sidecars:
        printer(f"  OCR-текст             : {output.with_suffix('.ocr.txt')}")
        printer(f"  Языки слов            : {output.with_suffix('.ocr_words.csv')}")
    if cleanup_pages:
        removed = 0
        for rec in records:
            try:
                (pages_dir / rec["page_file"]).unlink()
                removed += 1
            except FileNotFoundError:
                pass
        try:
            pages_dir.rmdir()
        except OSError:
            pass
        printer(f"  Удалено постраничных  : {removed}")
    return 0


def write_size_model(
    output: Path, input_path: Path, records: list[dict[str, Any]], opts: CodecOptions
) -> None:
    """Сохранить калибровку размеров страниц для быстрой оценки всей книги в GUI."""
    import json

    model = {
        "input": str(input_path.resolve()),
        "codec": opts.codec,
        "preset": opts.preset,
        "rate": opts.described_rate,
        "files": [
            {"source": r["source"], "codec": r["codec"], "bytes": int(r["bytes"])}
            for r in sorted(records, key=lambda x: x["page"])
        ],
    }
    cache_dir = Path(__file__).resolve().parent.parent / "config" / "calibration"
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(model["input"].casefold().encode("utf-8")).hexdigest()[:12]
    try:
        (cache_dir / f"model_{digest}.json").write_text(
            json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError:
        pass
