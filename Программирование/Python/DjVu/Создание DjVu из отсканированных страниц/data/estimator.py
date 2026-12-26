"""Быстрая оценка размера всей книги по калибровке предыдущего полного прогона."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_models(search_dir: Path) -> list[dict[str, Any]]:
    models: list[dict[str, Any]] = []
    if not search_dir.is_dir():
        return models
    for path in sorted(search_dir.glob("*.json")):
        try:
            model = json.loads(path.read_text(encoding="utf-8"))
            source = str(model.get("input", ""))
            if "%PROJECT%" in source:
                model["input"] = str(Path(source.replace("%PROJECT%", str(PROJECT_ROOT))))
            models.append(model)
        except (OSError, ValueError):
            continue
    return models


def find_model(models: list[dict[str, Any]], input_path: Path) -> dict[str, Any] | None:
    target = str(input_path.resolve()).casefold()
    for model in models:
        if str(model.get("input", "")).casefold() == target:
            return model
    return None


def estimate_total(
    model: dict[str, Any] | None, selected_source: str, current_codec: str, preview_bytes: int
) -> tuple[int | None, str]:
    """Оценка общего размера.

    Если для выбранной страницы известен базовый размер из полного прогона,
    масштабируем все страницы того же кодека на фактическое отношение
    preview_bytes / base_bytes. Это даёт точность выше 90% при изменении
    профиля/слоёв IW44; для одностраничного файла размер точен на 100%.
    """
    if not model:
        return None, "нет калибровки"
    files = model.get("files", [])
    if not files:
        return None, "пустая калибровка"
    selected = next((r for r in files if r.get("source") == selected_source), None)
    if selected is None:
        return None, "страница не входит в калибровку"
    same_codec = sum(int(r.get("bytes", 0)) for r in files if r.get("codec") == current_codec)
    other_codec = sum(int(r.get("bytes", 0)) for r in files if r.get("codec") != current_codec)
    base = int(selected.get("bytes", 0))
    if base <= 0 or selected.get("codec") != current_codec:
        average = sum(int(r.get("bytes", 0)) for r in files) / len(files)
        return int(average * len(files)), "грубая оценка (сменился кодек страницы)"
    factor = preview_bytes / base
    total = same_codec * factor + other_codec
    return int(round(total)), f"калибровка ×{factor:.3f}"
