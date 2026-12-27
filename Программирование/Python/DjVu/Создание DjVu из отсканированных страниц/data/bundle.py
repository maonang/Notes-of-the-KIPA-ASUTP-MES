"""Сборка многстраничного DjVu (djvm), проверка и CSV-отчёты."""

from __future__ import annotations

import csv
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any

from .errors import BookError
from .tools import decode_error, run_quiet


def bundle_pages(djvm: Path, pages_dir: Path, page_names: list[str], output: Path) -> None:
    """Упаковать отдельные страницы в единый bundled-документ DjVu."""
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.parent / f"._data_{uuid.uuid4().hex}.tmp.djvu"
    try:
        try:
            proc = run_quiet(
                [str(djvm), "-c", str(tmp), *page_names], cwd=str(pages_dir), timeout=600.0
            )
        except subprocess.TimeoutExpired as exc:
            raise BookError(
                f"djvm не завершил сборку {len(page_names)} страниц за 600 с. Процесс "
                "остановлен по тайм-ауту; причины: повреждённая постраничная страница, "
                "нехватка памяти или зависание утилиты."
            ) from exc
        if proc.returncode != 0 or not tmp.exists():
            details = decode_error(proc) or "диагностического вывода нет"
            raise BookError(
                f"djvm не смог собрать документ из {len(page_names)} страниц, код "
                f"{proc.returncode}. Причины: нехватка памяти, несовместимые постраничные "
                f"файлы или отсутствует страница. Вывод утилиты: {details}"
            )
        os.replace(tmp, output)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def count_djvu_pages(djvused: Path | None, output: Path) -> int | None:
    if djvused is None or not djvused.exists():
        return None
    try:
        proc = run_quiet([str(djvused), str(output), "-e", "n"], timeout=30.0)
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    match = re.search(rb"\d+", proc.stdout)
    return int(match.group(0)) if match else None


def write_report(
    path: Path,
    records: list[dict[str, Any]],
    opts: Any,
    output: Path,
    total_in: int,
    total_out: int,
) -> None:
    """CSV-отчёт по страницам (UTF-8 BOM, открывается в Excel)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "page",
        "source",
        "page_file",
        "codec",
        "width",
        "height",
        "dpi",
        "bytes",
        "seconds",
        "preset",
        "rate_options",
        "ocr",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for rec in sorted(records, key=lambda r: r["page"]):
            row = dict(rec)
            row["preset"] = opts.preset
            row["rate_options"] = opts.described_rate
            writer.writerow(row)
        writer.writerow(
            {
                "page": "TOTAL",
                "source": f"pages={len(records)}",
                "page_file": output.name,
                "bytes": total_out,
                "seconds": sum(r["seconds"] for r in records),
                "preset": opts.preset,
                "rate_options": f"input_bytes={total_in}",
            }
        )


def summarize_codecs(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Сколько страниц и байт пришлось на JB2 и IW44."""
    out: dict[str, dict[str, int]] = {}
    for rec in records:
        key = rec.get("codec", "iw44")
        item = out.setdefault(key, {"pages": 0, "bytes": 0})
        item["pages"] += 1
        item["bytes"] += int(rec.get("bytes", 0))
    return out
