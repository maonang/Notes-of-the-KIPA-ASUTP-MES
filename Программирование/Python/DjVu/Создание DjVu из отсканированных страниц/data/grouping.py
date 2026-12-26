"""Группы страниц, точечные параметры и автонастройка по признакам страниц."""

from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

from .codec import CodecOptions
from .images import page_features

ALLOWED_KEYS = {f.name for f in fields(CodecOptions)}

GROUP_TEMPLATES: dict[str, dict[str, Any]] = {
    "color": {
        "name": "Цветные страницы и обложка",
        "description": "Много цветных пикселей: IW44 повышенной точности.",
        "rule": "color > 0.03",
        "params": {
            "codec": "iw44",
            "preset": "high",
            "rate_args": ["-slice", "108"],
            "described_rate": "-slice 108",
            "chroma": "full",
        },
    },
    "photo": {
        "name": "Серые фото и полутоновые иллюстрации",
        "description": "Много гладких серых полутонов: IW44 чуть выше базового качества.",
        "rule": "shade > 0.06",
        "params": {
            "codec": "iw44",
            "preset": "archive",
            "rate_args": ["-slice", "104"],
            "described_rate": "-slice 104",
            "chroma": "normal",
        },
    },
    "mixed": {
        "name": "Текст с серыми вставками",
        "description": "Небольшие серые участки: IW44 компактнее базового.",
        "rule": "0.01 < shade ≤ 0.06",
        "params": {
            "codec": "iw44",
            "preset": "compact",
            "rate_args": ["-slice", "97"],
            "described_rate": "-slice 97",
            "chroma": "normal",
        },
    },
    "text_dense": {
        "name": "Плотный мелкий текст",
        "description": "Чистый ч/б с высокой плотностью краски: JB2 бережнее к мелким штрихам.",
        "rule": "shade ≤ 0.01, ink > 0.045",
        "params": {
            "codec": "jb2",
            "preset": "balanced",
            "bw_threshold": 198,
            "bw_losslevel": 85,
        },
    },
    "text": {
        "name": "Обычный чёрно-белый текст",
        "description": "Чистый ч/б без полутонов: JB2 с чуть большим сжатием.",
        "rule": "shade ≤ 0.01, ink ≤ 0.045",
        "params": {
            "codec": "jb2",
            "preset": "balanced",
            "bw_threshold": 202,
            "bw_losslevel": 110,
        },
    },
}


def apply_override(base: CodecOptions, params: dict[str, Any]) -> CodecOptions:
    """Вернуть копию CodecOptions с точечными переопределениями группы."""
    clean = {k: copy.deepcopy(v) for k, v in params.items() if k in ALLOWED_KEYS}
    if "rate_args" in clean and isinstance(clean["rate_args"], list):
        clean["rate_args"] = [str(x) for x in clean["rate_args"]]
    return replace(base, **clean)


def resolve_page_options(
    base: CodecOptions, plan: dict[str, Any] | None, source_name: str
) -> CodecOptions:
    """Применить к странице её группу из плана (или глобальные параметры)."""
    if not plan:
        return base
    groups = plan.get("groups", {})
    pages = plan.get("pages", plan.get("page_groups", {}))
    gid = pages.get(source_name)
    if not gid or gid == "__base__":
        return base
    group = groups.get(gid)
    if not group:
        return base
    params = group.get("params", group)
    return apply_override(base, params) if isinstance(params, dict) else base


def load_plan(path: Path) -> dict[str, Any] | None:
    if not path or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def analyze_files(files: list[Path], workers: int = 4) -> dict[str, dict[str, float]]:
    """Признаки страниц в параллельных потоках: имя → shade/color/ink/…."""
    out: dict[str, dict[str, float]] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(files) or 1))) as pool:
        futures = {pool.submit(page_features, f): f for f in files}
        for fut, f in futures.items():
            try:
                out[f.name] = fut.result()
            except Exception:  # noqa: BLE001
                out[f.name] = {"shade": 0.0, "color": 0.0, "ink": 0.0, "mean": 255.0}
    return out


def classify_group(feat: dict[str, float]) -> str:
    """Правило автонастройки: тип группы по цвету, полутонам и плотности краски."""
    if feat.get("color", 0.0) > 0.03:
        return "color"
    if feat.get("shade", 0.0) > 0.06:
        return "photo"
    if feat.get("shade", 0.0) > 0.01:
        return "mixed"
    if feat.get("ink", 0.0) > 0.045:
        return "text_dense"
    return "text"


def autotune(
    files: list[Path], features: dict[str, dict[str, float]] | None = None
) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, Any]]:
    """Сформировать группы параметров и назначения страниц по анализу."""
    feats = features if features is not None else analyze_files(files)
    keys = {f.name: classify_group(feats.get(f.name, {})) for f in files}
    groups: dict[str, dict[str, Any]] = {}
    assignments: dict[str, str] = {}
    ids: dict[str, str] = {}
    for key in ("color", "photo", "mixed", "text_dense", "text"):
        members = [name for name, k in keys.items() if k == key]
        if not members:
            continue
        gid = f"g{len(groups) + 1}"
        ids[key] = gid
        tpl = GROUP_TEMPLATES[key]
        groups[gid] = {
            "name": tpl["name"],
            "description": tpl["description"],
            "rule": tpl["rule"],
            "params": copy.deepcopy(tpl["params"]),
        }
        for name in members:
            assignments[name] = gid
    summary = {
        "pages": len(files),
        "groups": {ids[k]: len([1 for kk in keys.values() if kk == k]) for k in ids},
        "features": feats,
    }
    return groups, assignments, summary
