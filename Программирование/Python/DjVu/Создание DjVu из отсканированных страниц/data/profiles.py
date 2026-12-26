"""Профили качества IW44 и человекочитаемые описания параметров c44."""

from __future__ import annotations

PRESETS: dict[str, tuple[str, ...]] = {
    "draft": ("-slice", "85"),
    "compact": ("-slice", "95"),
    "balanced": ("-slice", "100"),
    "high": ("-slice", "105"),
    "archive": ("-slice", "110"),
    "max": ("-slice", "120"),
    "custom": (),
}
PRESET_SLICE = {
    "draft": 85,
    "compact": 95,
    "balanced": 100,
    "high": 105,
    "archive": 110,
    "max": 120,
}
PRESET_DESCRIPTIONS = {
    "draft": "Черновик: быстро и мало, заметны потери на мелких штрихах.",
    "compact": "Компактно: размер примерно как у старого Document Express.",
    "balanced": "Рекомендуется: точнее примера, хороший баланс для цветных страниц.",
    "high": "Высокое качество: ещё точнее и крупнее.",
    "archive": "Архивное качество: примерно вдвое больше примера.",
    "max": "Максимум IW44 (120 слоёв): самые крупные файлы.",
    "custom": "Свои параметры: значение ползунка или выбранный способ управления качеством.",
}
RATE_OPTIONS = ("slice", "bpp", "size", "percent", "decibel")
CHROMA_DESCRIPTIONS = {
    "normal": "Обычная — баланс",
    "full": "Повышенная точность цвета",
    "half": "Экономная — цвет грубее",
    "none": "Без цвета — только яркость",
}
CHROMA_FLAGS = {
    "full": "-crcbfull",
    "normal": "-crcbnormal",
    "half": "-crcbhalf",
    "none": "-crcbnone",
}
CODEC_DESCRIPTIONS = {
    "auto": "Автоматически: текст → чёрно-белый JB2, серые и цветные страницы → цветной IW44",
    "iw44": "Только цветной IW44 (максимальная точность полутонов, файл больше)",
    "jb2": "Только чёрно-белый JB2 (минимальный размер, полутона теряются)",
}
