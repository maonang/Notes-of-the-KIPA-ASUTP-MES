"""Сохранение и загрузка пресетов параметров групп страниц."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .grouping import ALLOWED_KEYS

PRESET_FORMAT = "djvubook.groups"
PRESET_VERSION = 1


def save_preset(groups: dict[str, dict[str, Any]], path: Path) -> None:
    """Записать определения групп в переносимый JSON-пресет."""
    payload = {
        "format": PRESET_FORMAT,
        "version": PRESET_VERSION,
        "groups": copy.deepcopy(groups),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_preset(path: Path) -> dict[str, dict[str, Any]]:
    """Прочитать пресет или секцию groups из пользовательской конфигурации."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Файл не читается как JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("groups"), dict):
        raise ValueError("В файле нет раздела groups с описанием групп.")
    format_name = data.get("format")
    if format_name is not None and format_name != PRESET_FORMAT:
        raise ValueError("Неизвестный формат пресета групп.")
    groups: dict[str, dict[str, Any]] = {}
    for gid, raw in data["groups"].items():
        if not isinstance(gid, str) or not isinstance(raw, dict):
            continue
        name = str(raw.get("name", "")).strip()
        if not name:
            continue
        params = raw.get("params")
        if not isinstance(params, dict):
            params = {}
        clean_params = {
            key: copy.deepcopy(value) for key, value in params.items() if key in ALLOWED_KEYS
        }
        groups[gid] = {
            "name": name,
            "description": str(raw.get("description", "")),
            "rule": str(raw.get("rule", "вручную")),
            "params": clean_params,
        }
    if not groups:
        raise ValueError("В файле нет пригодных описаний групп.")
    return groups


def merge_groups(
    current: dict[str, dict[str, Any]], preset: dict[str, dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], int, int]:
    """Дополнить группы проекта пресетом; назначения страниц проекта сохраняются."""
    result = copy.deepcopy(current)
    by_name = {
        str(group.get("name", "")).casefold(): gid
        for gid, group in result.items()
        if isinstance(group, dict)
    }
    added = 0
    updated = 0
    for source_gid, group in preset.items():
        name_key = str(group.get("name", "")).casefold()
        target_gid = by_name.get(name_key)
        if target_gid is not None and target_gid in result:
            result[target_gid] = copy.deepcopy(group)
            updated += 1
            continue
        if source_gid and source_gid not in result:
            target_gid = source_gid
        else:
            number = 1
            while f"g{number}" in result:
                number += 1
            target_gid = f"g{number}"
        result[target_gid] = copy.deepcopy(group)
        by_name[name_key] = target_gid
        added += 1
    return result, added, updated
