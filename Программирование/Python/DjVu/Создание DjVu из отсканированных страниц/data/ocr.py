"""OCR через Tesseract 5 (rus+eng) и встраивание скрытого текста в DjVu."""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import BookError
from .tokens import analyze_token
from .tools import MODULE_DIR, decode_error, run_quiet

BUNDLED_TESSERACT_DIR = MODULE_DIR / "Tesseract"
BUNDLED_TESSERACT = BUNDLED_TESSERACT_DIR / "tesseract.exe"
BUNDLED_TESSDATA = BUNDLED_TESSERACT_DIR / "tessdata"


@dataclass
class OcrOptions:
    """Параметры OCR и скрытого текстового слоя."""

    enabled: bool = False
    languages: str = "rus+eng"
    psm: int = 3
    tessdata_dir: str = ""
    tesseract_exe: str = ""
    min_confidence: float = 0.0
    tesseract_timeout: float = 120.0


def find_tesseract(explicit: str = "") -> Path:
    """Вернуть встроенный tesseract.exe; явный путь — только необязательный override."""
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
        raise FileNotFoundError(f"Tesseract не найден: {p}")
    if BUNDLED_TESSERACT.is_file():
        return BUNDLED_TESSERACT
    raise FileNotFoundError(
        f"Не найден встроенный Tesseract: {BUNDLED_TESSERACT}. "
        "Скопируйте проект целиком вместе с data/module/Tesseract."
    )


def _ascii_tessdata(source: Path) -> Path:
    """Tesseract на Windows не понимает Unicode в --tessdata-dir.

    Если папка проекта содержит кириллицу, копируем traineddata в ASCII-кэш
    (по одному файлу, без рекурсии).
    """
    if str(source).isascii():
        return source
    local_app_data = os.environ.get("LOCALAPPDATA")
    cache_base = Path(local_app_data) if local_app_data else Path(tempfile.gettempdir())
    cache = cache_base / "DjVuBook" / source.name
    cache.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.is_file() and item.suffix.lower() == ".traineddata":
            target = cache / item.name
            if not target.exists() or target.stat().st_size != item.stat().st_size:
                shutil.copy2(item, target)
    return cache


def resolve_tessdata(opts: OcrOptions) -> Path:
    """Найти tessdata с rus+eng; вернуть ASCII-путь для Tesseract."""
    if opts.tessdata_dir:
        source = Path(opts.tessdata_dir)
    else:
        # Практика на этой книге: tessdata_fast (rus+eng) стабильнее держит
        # кириллицу и не подменяет её латинскими двойниками. Более тяжёлые
        # модели лежат рядом: data/module/Tesseract/tessdata_best; подключить явно:
        # --tessdata-dir "data/module/Tesseract/tessdata_best".
        source = BUNDLED_TESSDATA
    if not source.is_dir():
        raise FileNotFoundError(
            f"Не найдена папка tessdata: {source}. Нужны rus.traineddata и eng.traineddata."
        )
    langs = [x for x in opts.languages.split("+") if x]
    for lang in langs:
        if not (source / f"{lang}.traineddata").is_file():
            raise FileNotFoundError(f"Нет языковой модели {lang}.traineddata в {source}")
    return _ascii_tessdata(source)


def _djvu_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _parse_tsv(path: Path, min_conf: float = 0.0) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
        for row in reader:
            if row.get("level") != "5":
                continue
            text = (row.get("text") or "").strip()
            if not text:
                continue
            try:
                conf = float(row.get("conf") or -1)
            except ValueError:
                conf = -1.0
            if conf < 0 or conf < min_conf:
                continue
            category, normalized = analyze_token(text)
            words.append(
                {
                    "block": int(row.get("block_num") or 0),
                    "par": int(row.get("par_num") or 0),
                    "line": int(row.get("line_num") or 0),
                    "left": int(row.get("left") or 0),
                    "top": int(row.get("top") or 0),
                    "width": int(row.get("width") or 0),
                    "height": int(row.get("height") or 0),
                    "conf": conf,
                    "text": normalized,
                    "raw_text": text,
                    "lang": category,
                }
            )
    return words


def _build_djvu_hidden_text(words: list[dict[str, Any]], width: int, height: int) -> str:
    """Собрать скрытый текст DjVu; координаты DjVu — от нижнего левого угла."""
    lines: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for w in words:
        lines.setdefault((w["block"], w["par"], w["line"]), []).append(w)
    out = [f"(page 0 0 {width} {height}"]
    for key in sorted(lines):
        ws = sorted(lines[key], key=lambda w: w["left"])
        xs0 = min(w["left"] for w in ws)
        ys0 = min(w["top"] for w in ws)
        xs1 = max(w["left"] + w["width"] for w in ws)
        ys1 = max(w["top"] + w["height"] for w in ws)
        ymin, ymax = height - ys1, height - ys0
        out.append(f"  (line {xs0} {ymin} {xs1} {ymax}")
        for w in ws:
            x0 = w["left"]
            x1 = w["left"] + w["width"]
            y0 = height - (w["top"] + w["height"])
            y1 = height - w["top"]
            out.append(f'    (word {x0} {y0} {x1} {y1} "{_djvu_escape(w["text"])}")')
        out.append("  )")
    out.append(")")
    return "\n".join(out) + "\n"


def ocr_page(image: Path, opts: OcrOptions, temp_dir: Path, index: int) -> dict[str, Any]:
    """Распознать страницу, вернуть слова, plain text и содержимое для set-txt."""
    tesseract = find_tesseract(opts.tesseract_exe)
    tessdata = resolve_tessdata(opts)
    base = temp_dir / f"ocr_{index:04d}"
    tsv = base.with_suffix(".tsv")
    cmd = [
        str(tesseract),
        str(image),
        str(base),
        "-l",
        opts.languages,
        "--tessdata-dir",
        str(tessdata),
        "--oem",
        "1",
        "--psm",
        str(opts.psm),
        "-c",
        "tessedit_create_tsv=1",
    ]
    try:
        proc = run_quiet(cmd, timeout=opts.tesseract_timeout)
    except subprocess.TimeoutExpired as exc:
        raise BookError(
            f"Tesseract не завершил распознавание страницы {image.name} за "
            f"{opts.tesseract_timeout:g} с. Процесс остановлен по тайм-ауту; причины: "
            "зависание LSTM-модели, слишком большой или повреждённый скан, нехватка памяти."
        ) from exc
    if proc.returncode != 0 or not tsv.exists():
        details = decode_error(proc) or "диагностического вывода нет"
        missing = "" if tsv.exists() else " Файл результатов TSV не создан."
        raise BookError(
            f"Tesseract завершился с кодом {proc.returncode} при распознавании "
            f"{image.name}.{missing} Причины: отсутствует языковая модель, не подходят "
            f"параметры распознавания или повреждён исходник. Вывод: {details}"
        )
    words = _parse_tsv(tsv, opts.min_confidence)
    from PIL import Image

    with Image.open(image) as im:
        width, height = im.size
    text = build_plain_text(words)
    hidden = _build_djvu_hidden_text(words, width, height)
    for path in (tsv,):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return {"words": words, "text": text, "hidden": hidden}


def build_plain_text(words: list[dict[str, Any]]) -> str:
    lines: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for w in words:
        lines.setdefault((w["block"], w["par"], w["line"]), []).append(w)
    return "\n".join(
        " ".join(w["text"] for w in sorted(lines[k], key=lambda w: w["left"]))
        for k in sorted(lines)
    )


def embed_hidden_text(
    djvused: Path, page_djvu: Path, hidden: str, temp_dir: Path, index: int
) -> None:
    """Записать скрытый текст в постраничный DjVu через djvused set-txt."""
    txt_path = temp_dir / f"hidden_{index:04d}.txt"
    try:
        txt_path.write_text(hidden, encoding="utf-8")
        # Текстовая команда djvused чувствительна к Юникоду в пути (кириллица
        # в папке проекта). Передаём только ASCII-имя, а рабочей папкой процесса
        # делаем уже созданный temp_dir: Windows корректно открывает файл из неё.
        relative_name = txt_path.name
        command = [
            str(djvused),
            str(page_djvu),
            "-e",
            f'select 1; set-txt "{relative_name}"',
            "-s",
        ]
        last_error = ""
        last_exc: BaseException | None = None
        for attempt in range(1, 3):
            try:
                proc = run_quiet(command, cwd=str(temp_dir), timeout=20.0)
            except subprocess.TimeoutExpired as exc:
                last_exc = exc
                last_error = f"попытка {attempt} не ответила за 20 с, процесс остановлен"
                continue
            if proc.returncode == 0:
                return
            last_exc = None
            last_error = (
                f"попытка {attempt}: код {proc.returncode}, "
                f"{decode_error(proc) or 'вывод утилиты пуст'}"
            )
        raise BookError(
            f"djvused не смог записать скрытый текст OCR в {page_djvu.name} после двух "
            "попыток. Возможные причины: зависание утилиты при записи текста, блокировка "
            f"файла другой программой или повреждённая страница. Последняя ошибка: {last_error}"
        ) from last_exc
    finally:
        try:
            txt_path.unlink(missing_ok=True)
        except OSError:
            pass
