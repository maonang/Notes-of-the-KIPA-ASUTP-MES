"""Настройки GUI: значения по умолчанию и пользовательский JSON."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULTS_PATH = CONFIG_DIR / "defaults.json"
USER_PATH = CONFIG_DIR / "user.json"
ACTIVE_PLAN_PATH = CONFIG_DIR / "active_plan.json"
PROJECT_PATH_KEYS = ("input", "output_mode", "output_name")


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("%PROJECT%", str(PROJECT_ROOT))
    if isinstance(value, list):
        return [_expand(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    return value


def load_defaults(path: Path = DEFAULTS_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_settings() -> dict[str, Any]:
    """Пользовательские параметры и свежие каталоги проекта из defaults.json."""
    settings = load_defaults()
    if USER_PATH.is_file():
        try:
            user = json.loads(USER_PATH.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                paths_from_defaults = {
                    key: value for key, value in settings.items() if key in PROJECT_PATH_KEYS
                }
                settings = _merge(
                    settings,
                    {key: value for key, value in user.items() if key not in PROJECT_PATH_KEYS},
                )
                settings.update(paths_from_defaults)
        except (OSError, ValueError):
            pass
    return _expand(settings)


def save_user_settings(settings: dict[str, Any], path: Path = USER_PATH) -> None:
    """Сохранить только пользовательский файл; defaults.json не изменяется."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serial = copy.deepcopy(settings)

    def contract(value: Any) -> Any:
        if isinstance(value, str) and str(PROJECT_ROOT) in value:
            return value.replace(str(PROJECT_ROOT), "%PROJECT%")
        if isinstance(value, list):
            return [contract(v) for v in value]
        if isinstance(value, dict):
            return {k: contract(v) for k, v in value.items()}
        return value

    serial = contract(serial)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(serial, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def reset_user_settings(path: Path = USER_PATH) -> None:
    """Сбросить пользовательские настройки, сохранив файл пустым JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
