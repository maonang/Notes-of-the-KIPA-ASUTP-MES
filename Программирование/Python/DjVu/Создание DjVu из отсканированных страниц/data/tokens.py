"""Классификация слов OCR: язык, химические и математические формулы.

Формулы не являются словами языка, поэтому для них вводятся отдельные категории
``formula`` и ``math``. Дополнительно выполняется безопасная нормализация:
подстрочные/надстрочные цифры → обычные, похожие кириллические буквы в формуле →
латинские (H₂О → H2O). Обычный текст не изменяется.
"""

from __future__ import annotations

import re
import unicodedata

CHEMICAL_ELEMENTS = set(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At "
    "Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn "
    "Nh Fl Mc Lv Ts Og".split()
)

CYRILLIC_TO_LATIN = str.maketrans(
    {
        "А": "A",
        "В": "B",
        "С": "C",
        "Е": "E",
        "Н": "H",
        "К": "K",
        "М": "M",
        "О": "O",
        "Р": "P",
        "Т": "T",
        "У": "Y",
        "Х": "X",
        "а": "a",
        "с": "c",
        "е": "e",
        "о": "o",
        "р": "p",
        "х": "x",
        "у": "y",
    }
)

_SUB_SUP = str.maketrans(
    {
        "₀": "0",
        "₁": "1",
        "₂": "2",
        "₃": "3",
        "₄": "4",
        "₅": "5",
        "₆": "6",
        "₇": "7",
        "₈": "8",
        "₉": "9",
        "⁰": "0",
        "¹": "1",
        "²": "2",
        "³": "3",
        "⁴": "4",
        "⁵": "5",
        "⁶": "6",
        "⁷": "7",
        "⁸": "8",
        "⁹": "9",
        "⁺": "+",
        "⁻": "-",
        "−": "-",
        "–": "-",
    }
)

MATH_SYMBOLS = set("=≈≠≤≥<>±×÷∑∏∫√∞∂∆∇∈∉⊂⊃∪∩→←↔^_")
COMMON_NO_DIGIT_FORMULAS = {
    "KOH",
    "HCl",
    "HF",
    "HBr",
    "HI",
    "HCN",
    "NaH",
    "LiH",
    "KH",
}
GREEK_RE = re.compile(r"[\u0370-\u03FF]")
CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
LATIN_RE = re.compile(r"[A-Za-z]")

_PARTS_RE = re.compile(r"(?:\d+)?(?:\([A-Za-z0-9]+\)|[A-Z][a-z]?)\d*")


def _strip_token(token: str) -> str:
    return token.strip(" \t\r\n.,;:!?\"'«»„“”‚‘’()[]{}<>|/\\").strip()


def _is_chemical_core(core: str) -> bool:
    """Проверить, что строка целиком разбирается на химические элементы."""
    if not core:
        return False
    pos = 0
    while pos < len(core):
        match = _PARTS_RE.match(core, pos)
        if not match:
            return False
        part = match.group(0)
        # проверяем символы элементов внутри фрагмента (включая скобки)
        if part.startswith("(") or "(" in part:
            inner = re.findall(r"[A-Z][a-z]?", part)
        else:
            inner = [re.match(r"[A-Z][a-z]?", part).group(0)]
        if any(sym not in CHEMICAL_ELEMENTS for sym in inner):
            return False
        pos = match.end()
    return True


def _looks_like_formula(word: str) -> bool:
    core = _strip_token(word)
    if not core:
        return False
    # заряд иона: Fe3+, SO4^2-, Ca2+
    has_digit = False
    charge = re.search(r"\^?(\d*)[+-]$", core)
    if charge:
        has_digit = bool(charge.group(1))
        core = core[: charge.start()]
    # гидраты: CuSO4·5H2O
    pieces = re.split(r"[·•∙.]", core)
    element_count = 0
    for piece in pieces:
        piece = piece.lstrip("0123456789")
        if not piece or not _is_chemical_core(piece):
            return False
        has_digit = has_digit or bool(re.search(r"\d", piece))
        element_count += len(re.findall(r"[A-Z][a-z]?", piece))
    if has_digit:
        return True
    # NaCl, NaOH, CO — без цифр, но ≥3 символов и ≥2 элементов;
    # «In», «No», «He» — одиночные элементы-слова не считаем формулами
    if core in COMMON_NO_DIGIT_FORMULAS:
        return True
    if len(core) >= 3 and element_count >= 2 and re.search(r"[A-Z][a-z]", core):
        return True
    return False


def _looks_like_math(word: str) -> bool:
    if any(ch in MATH_SYMBOLS for ch in word):
        return True
    # операторы между операндами: x+1, 2*3, a/b, f=...
    if re.search(r"[0-9A-Za-zα-ωΑ-Ω]\s*[=+*/]\s*[0-9A-Za-zα-ωΑ-Ω(]", word):
        return True
    # минус — только с пробелами (5 - 3) или между буквенными переменными (a-b);
    # дефис в диапазонах 15-20 и ISBN-кодах математикой не считается
    if re.search(r"[0-9A-Za-zα-ωΑ-Ω]\s+-\s+[0-9A-Za-zα-ωΑ-Ω(]", word):
        return True
    if re.search(r"[A-Za-zα-ωΑ-Ω]\s*-\s*[A-Za-zα-ωΑ-Ω]", word):
        return True
    # десятичная запятая/точка с цифрами не math, а число; это neutral
    return False


def _looks_like_url(word: str) -> bool:
    lower = word.casefold()
    if lower.startswith(("http://", "https://", "www.")):
        return True
    return bool(re.search(r"[a-zа-я0-9-]+\.[a-zа-я]{2,}/", lower))


def analyze_token(word: str) -> tuple[str, str]:
    """Вернуть (категория, нормализованный_текст).

    Категории: ru, en, mixed, neutral, formula, math.
    """
    raw = word.strip()
    if not raw:
        return "neutral", raw
    normalized = unicodedata.normalize("NFC", raw).translate(_SUB_SUP)
    stripped = _strip_token(normalized)
    if not stripped:
        return "neutral", normalized

    has_cyr = bool(CYRILLIC_RE.search(stripped))
    has_lat = bool(LATIN_RE.search(stripped))
    has_digit = bool(re.search(r"\d", stripped))

    if _looks_like_url(stripped):
        return "url", normalized

    # Формулы могут быть набраны кириллическими двойниками латинских букв.
    latin_candidate = stripped.translate(CYRILLIC_TO_LATIN)
    # кириллические двойники заменяем только если в токене есть латиница
    # или цифры: иначе «ООО» превращалось бы в химическую формулу OOO
    if has_lat or has_digit:
        if _looks_like_formula(latin_candidate):
            return "formula", latin_candidate
    if _looks_like_formula(stripped):
        return "formula", stripped

    # Математика: знаки операторов/отношений, степени, греческие переменные.
    if _looks_like_math(stripped):
        # если есть кириллические слова рядом с оператором — это обычный текст
        if has_cyr and len(CYRILLIC_RE.findall(stripped)) >= 3:
            return "ru", normalized
        return "math", normalized
    if GREEK_RE.search(stripped) and not has_cyr:
        return "formula", normalized

    if has_cyr and has_lat:
        return "mixed", normalized
    if has_cyr:
        return "ru", normalized
    if has_lat:
        return "en", normalized
    if has_digit:
        return "neutral", normalized
    return "neutral", normalized


def detect_word_language(word: str) -> str:
    """Совместимый псевдоним: категория слова (ru/en/formula/math/…)."""
    return analyze_token(word)[0]
