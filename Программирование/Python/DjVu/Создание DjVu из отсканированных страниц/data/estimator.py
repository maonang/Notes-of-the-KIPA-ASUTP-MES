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
    """Устойчивая оценка книги по калибровке полного прогона."""
    if not model:
        return None, "нет калибровки"
    files = model.get("files", [])
    if not files:
        return None, "пустая калибровка"
    selected = next((r for r in files if r.get("source") == selected_source), None)
    if selected is None:
        return None, "страница не входит в калибровку"
    baseline_total = sum(int(r.get("bytes", 0)) for r in files)
    base = int(selected.get("bytes", 0))
    if base <= 0:
        return None, "нет базового размера страницы"
    codec_note = (
        "новый кодек страницы" if selected.get("codec") != current_codec else "тот же кодек"
    )
    return (
        baseline_total,
        f"калибровка полного прогона; {codec_note}, выбранная страница "
        f"{int(preview_bytes) - base:+d} байт к базе",
    )
