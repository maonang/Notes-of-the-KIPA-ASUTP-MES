"""Главное тёмное окно CustomTkinter: настройки, живой предпросмотр, журнал."""

from __future__ import annotations

import copy
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover
    ctk = None  # type: ignore[assignment]
    _CTK_ERROR: Exception | None = exc
else:
    _CTK_ERROR = None

from ..codec import CodecOptions
from ..errors import format_exception_block
from ..estimator import estimate_total, find_model, load_models
from ..group_presets import load_preset, merge_groups, save_preset
from ..grouping import GROUP_TEMPLATES, autotune, resolve_page_options
from ..images import find_pages, page_features
from ..outputs import build_output_path
from ..profiles import CHROMA_DESCRIPTIONS, PRESET_DESCRIPTIONS, PRESET_SLICE, PRESETS
from ..settings import ACTIVE_PLAN_PATH, load_settings, reset_user_settings, save_user_settings
from ..tools import find_djvulibre
from . import theme as th
from .preview import CachedPreview, PreviewResult, pack_preview, render_preview, unpack_preview
from .widgets import StableCTkScrollbar, Tooltip, replace_scrollbar

SCRIPT_DIR = Path(__file__).resolve().parent.parent.parent
WORKER_MODULE = "data.worker"

PRESET_UI = {
    "draft": "draft — черновик (85 слоёв)",
    "compact": "compact — компактно (95)",
    "balanced": "balanced — рекомендуется (100)",
    "high": "high — высокое качество (105)",
    "archive": "archive — архивное (110)",
    "max": "max — максимум IW44 (120)",
    "custom": "custom — свои параметры",
}
PRESET_BY_UI = {v: k for k, v in PRESET_UI.items()}

CODEC_UI = [
    ("Автоматически: текст → чёрно-белый JB2, полутона и цвет → IW44", "auto"),
    ("Только цветной IW44 — сохраняет серые полутона и цвет", "iw44"),
    ("Только чёрно-белый JB2 — минимальный размер, без полутонов", "jb2"),
]
CODEC_BY_UI = {label: key for label, key in CODEC_UI}
CODEC_TITLE = {"auto": "автовыбор", "iw44": "цветной IW44", "jb2": "чёрно-белый JB2"}

RATE_UI = [
    ("Число слоёв детализации — профиль и ползунок на вкладке «Основное»", "slice"),
    ("Задать битрейт: бит на пиксель изображения", "bpp"),
    ("Задать точность: PSNR в дБ", "decibel"),
    ("Задать предельный размер страницы в байтах", "size"),
    ("Задать процент от исходного размера", "percent"),
]
RATE_BY_UI = {label: key for label, key in RATE_UI}
RATE_HINT = {
    "slice": "Используется профиль и ползунок числа слоёв на вкладке «Основное».",
    "bpp": "Например: 0.20 — примерно 0,2 бита на пиксель; больше — качественнее.",
    "decibel": "Точность 16…50 дБ, например 44; больше — качественнее и крупнее.",
    "size": "Размер в байтах, например 120000; можно список через запятую.",
    "percent": "Процент от исходного размера, например 25.",
}
CHROMA_UI = [CHROMA_DESCRIPTIONS[k] for k in ("normal", "full", "half", "none")]
CHROMA_BY_UI = {CHROMA_DESCRIPTIONS[k]: k for k in CHROMA_DESCRIPTIONS}
CHROMA_KEY_BY_UI = CHROMA_BY_UI
OCR_LANG_UI = [
    ("Русский + английский — язык определяется для каждого слова", "rus+eng"),
    ("Только русский", "rus"),
    ("Только английский", "eng"),
]
OCR_LANG_BY_UI = {label: lang for label, lang in OCR_LANG_UI}
OUTPUT_MODE_UI = [
    ("В папке output рядом с программой", "program"),
    ("В папке с изображениями", "images"),
]
OUTPUT_MODE_BY_UI = {label: key for label, key in OUTPUT_MODE_UI}
OUTPUT_MODE_LABEL = {key: label for label, key in OUTPUT_MODE_UI}
GROUP_FILTER_ALL = "Все страницы"
GROUP_FILTER_NONE = "Без группы (общие параметры)"
COLOR_FILTER_PRESENT = "Цветные фрагменты > 0%"
COLOR_FILTER_ABSENT = "Цветные фрагменты = 0%"
COLOR_FILTER_PERCENT = "↕ По проценту цвета"
STANDARD_FLAG_TITLE = {
    "color": "Цвет",
    "photo": "Фото",
    "mixed": "Вставки",
    "text_dense": "Плотный",
    "text": "Обычный",
}
STANDARD_GROUP_KEY_BY_NAME = {template["name"]: key for key, template in GROUP_TEMPLATES.items()}
GROUP_CODEC_UI = [
    ("auto (JB2/IW44)", "auto"),
    ("iw44 (цветной)", "iw44"),
    ("jb2 (ч/б)", "jb2"),
]
GROUP_CODEC_BY_UI = {label: key for label, key in GROUP_CODEC_UI}


class DjvuGui:
    """Окно настройки и запуска кодирования DjVu с живым предпросмотром."""

    BASE_GROUP_LABEL = "Общие параметры (все страницы)"

    def __init__(self, root: Any) -> None:
        self.root = root
        self.proc: subprocess.Popen[str] | None = None
        self.q: queue.Queue[tuple[str, Any]] | None = None
        self._cancelled = False
        self._updating = False
        self._ready = False
        self._last_output: Path | None = None
        self.silent = bool(os.environ.get("MAKE_DJVU_GUI_SILENT"))
        self.settings = load_settings()
        self.groups: dict[str, dict[str, Any]] = copy.deepcopy(self.settings.get("groups", {}))
        self.page_groups: dict[str, str] = copy.deepcopy(self.settings.get("page_groups", {}))
        try:
            self.window_width = max(th.WINDOW_MIN[0], int(self.settings.get("window_width", 1280)))
        except (TypeError, ValueError):
            self.window_width = th.WINDOW_SIZE[0]
        try:
            self.window_height = max(th.WINDOW_MIN[1], int(self.settings.get("window_height", 920)))
        except (TypeError, ValueError):
            self.window_height = th.WINDOW_SIZE[1]
        self.window_size_after: str | None = None
        self.preview_zoom = float(self.settings.get("preview_zoom", 1.0) or 1.0)
        self.preview_cx = 0.5
        self.preview_cy = 0.5
        self.preview_w = 210
        self.preview_h = 318
        self._preview_layout = (self.preview_w, self.preview_h)
        self._panel_target_w = 470
        self._preview_layout_ready = False
        self._preview_geometry_busy = False
        self._preview_hint_wrap = 395
        self._group_height_after: str | None = None
        self._group_list_height = 0
        self.full_original: Any = None
        self.full_decoded: Any = None
        self.color_features: dict[str, dict[str, float]] = {}
        self.color_futures: dict[str, Any] = {}
        self.color_generation = 0
        self._last_preview_source = ""
        self._zoom_drag: tuple[int, int, float, float] | None = None
        self.autotune_future: Any = None
        self.autotune_running = False
        self._group_page_labels: list[str] = []
        self.models: list[dict[str, Any]] = []
        self.pages: dict[str, Path] = {}
        self.tools: dict[str, Path] | None = None
        self.preview_executor = ThreadPoolExecutor(max_workers=1)
        self.prefetch_executor = ThreadPoolExecutor(max_workers=2)
        self.autotune_executor = ThreadPoolExecutor(max_workers=1)
        self.color_executor = ThreadPoolExecutor(max_workers=4)
        self.preview_future: Any = None
        self.preview_gen = 0
        self.preview_after: str | None = None
        self._preview_cache: dict[str, PreviewResult | CachedPreview] = {}
        self._preview_signature = ""
        self._prefetch_signature = ""
        self._prefetch_done_signature = ""
        self._prefetch_generation = 0
        self._prefetch_futures: dict[str, Any] = {}
        self._preview_is_prefetched = False
        self._preview_full_pending = False
        self._last_error_note = ""
        self.input_after: str | None = None
        self._img_original: Any = None
        self._img_decoded: Any = None
        self._init_fonts()
        self._init_vars()
        self._configure_root()
        self._build_ui()
        self._install_wheel_routing()
        self._install_page_navigation()
        self._bind_traces()
        self._load_tools()
        self._ready = True
        self._reload_pages(schedule=False)
        self._schedule_preview(120)
        self.root.after(140, self._apply_dark_titlebar)

    # ------------------------------------------------------------------ init
    def _init_fonts(self) -> None:
        fam = "Segoe UI"
        self.f_section = ctk.CTkFont(family=fam, size=14, weight="bold")
        self.f_body = ctk.CTkFont(family=fam, size=13)
        self.f_bold = ctk.CTkFont(family=fam, size=13, weight="bold")
        self.f_small = ctk.CTkFont(family=fam, size=11)
        self.f_tiny = ctk.CTkFont(family=fam, size=10)
        self.f_btn = ctk.CTkFont(family=fam, size=13, weight="bold")
        self.f_big = ctk.CTkFont(family=fam, size=18, weight="bold")
        self.f_mono = ctk.CTkFont(family="Consolas", size=12)

    def _init_vars(self) -> None:
        s = self.settings
        codec_label = next(
            (label for label, key in CODEC_UI if key == s.get("codec", "auto")), CODEC_UI[0][0]
        )
        preset_label = PRESET_UI.get(s.get("preset", "balanced"), PRESET_UI["balanced"])
        rate_label = next(
            (label for label, key in RATE_UI if key == s.get("rate_mode", "slice")), RATE_UI[0][0]
        )
        chroma_label = CHROMA_DESCRIPTIONS.get(
            s.get("chroma", "normal"), CHROMA_DESCRIPTIONS["normal"]
        )
        ocr_label = next(
            (label for label, lang in OCR_LANG_UI if lang == s.get("ocr_lang", "rus+eng")),
            OCR_LANG_UI[0][0],
        )
        self.input_var = tk.StringVar(value=str(s.get("input", SCRIPT_DIR / "input")))
        self.output_mode_var = tk.StringVar(
            value=OUTPUT_MODE_LABEL.get(
                s.get("output_mode", "program"), OUTPUT_MODE_LABEL["program"]
            )
        )
        self.output_name_var = tk.StringVar(value=str(s.get("output_name", "book.djvu")))
        self.output_var = tk.StringVar(value="")
        self.codec_var = tk.StringVar(value=codec_label)
        self.preset_var = tk.StringVar(value=preset_label)
        self.slice_var = tk.DoubleVar(value=float(s.get("slice", 100)))
        self.rate_mode_var = tk.StringVar(value=rate_label)
        self.alt_var = tk.StringVar(value=str(s.get("alt_value", "")))
        self.chroma_var = tk.StringVar(value=chroma_label)
        self.crcb_delay_var = tk.StringVar(value=str(s.get("crcb_delay", "10")))
        self.gamma_var = tk.StringVar(value=str(s.get("gamma", "2.2")))
        self.dpi_var = tk.StringVar(value=str(s.get("dpi", "0")))
        self.dbfrac_var = tk.StringVar(value=str(s.get("dbfrac", "")))
        self.bw_threshold_var = tk.StringVar(value=str(s.get("bw_threshold", "200")))
        self.bw_losslevel_var = tk.StringVar(value=str(s.get("bw_losslevel", "100")))
        self.shade_var = tk.StringVar(value=str(s.get("shade", "0.01")))
        self.color_var = tk.StringVar(value=str(s.get("color", "0.01")))
        self.workers_var = tk.StringVar(value=str(s.get("workers", "0")))
        self.limit_var = tk.StringVar(value=str(s.get("limit", "0")))
        self.overwrite_var = tk.BooleanVar(value=bool(s.get("overwrite", False)))
        self.cleanup_var = tk.BooleanVar(value=bool(s.get("cleanup", False)))
        self.ocr_var = tk.BooleanVar(value=bool(s.get("ocr", False)))
        self.ocr_lang_var = tk.StringVar(value=ocr_label)
        self.preview_page_var = tk.StringVar(value=str(s.get("preview_page", "")))
        self.zoom_var = tk.DoubleVar(value=max(1.0, min(16.0, self.preview_zoom)))

    def _configure_root(self) -> None:
        self.root.title(th.WINDOW_TITLE)
        w, h = self.window_width, self.window_height
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            try:
                from customtkinter.windows.widgets.scaling import ScalingTracker

                scale = float(ScalingTracker.get_widget_scaling(self.root))
            except Exception:  # noqa: BLE001
                scale = 1.0
            sw, sh = int(sw / max(scale, 0.1)), int(sh / max(scale, 0.1))
            w = min(w, max(th.WINDOW_MIN[0], sw))
            h = min(h, max(th.WINDOW_MIN[1], sh))
            self.window_width, self.window_height = w, h
            x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 20)
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:  # noqa: BLE001
            self.window_width, self.window_height = w, h
            self.root.geometry(f"{w}x{h}")
        self.root.minsize(*th.WINDOW_MIN)
        self.root.configure(fg_color=th.BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.report_callback_exception = self._report_callback_exception

    def _report_callback_exception(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Записать неожиданную ошибку интерфейса в журнал вместо тихого вывода Tk."""
        try:
            value = exc.with_traceback(tb) if isinstance(exc, BaseException) else exc
            block = format_exception_block(value, headline="ВНУТРЕННЯЯ ОШИБКА ИНТЕРФЕЙСА:")
            if hasattr(self, "log"):
                for line in block:
                    self._append_log(line)
            self._set_status("Внутренняя ошибка интерфейса; подробности в журнале", th.RED)
        except Exception:  # noqa: BLE001
            pass

    def _apply_dark_titlebar(self) -> None:
        if os.name != "nt":
            return
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            for attr in (20, 19):
                value = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
                )
        except Exception:  # noqa: BLE001
            pass

    # ----------------------------------------------------------- ui helpers
    def _label(self, parent: Any, text: str = "", **kw: Any) -> Any:
        opts: dict[str, Any] = dict(font=self.f_body, text_color=th.TEXT, height=24, anchor="w")
        opts.update(kw)
        return ctk.CTkLabel(parent, text=text, **opts)

    def _hint(self, parent: Any, text: str = "", **kw: Any) -> Any:
        opts: dict[str, Any] = dict(
            font=self.f_small,
            text_color=th.MUTED,
            height=18,
            anchor="w",
            justify="left",
            wraplength=610,
        )
        opts.update(kw)
        return ctk.CTkLabel(parent, text=text, **opts)

    def _tip(self, widgets: Any, text: str = "", delay: int = 380) -> Tooltip:
        return Tooltip(widgets, text, delay, font=self.f_body)

    def _entry(self, parent: Any, var: tk.Variable, width: int | None = None, **kw: Any) -> Any:
        opts: dict[str, Any] = dict(
            textvariable=var,
            height=32,
            corner_radius=8,
            fg_color=th.INPUT,
            border_color=th.BORDER,
            border_width=1,
            text_color=th.TEXT,
            placeholder_text_color=th.MUTED,
            font=self.f_body,
        )
        if width is not None:
            opts["width"] = width
        opts.update(kw)
        return ctk.CTkEntry(parent, **opts)

    def _button(
        self,
        parent: Any,
        text: str,
        command: Any,
        *,
        primary: bool = False,
        danger: bool = False,
        width: int = 110,
        **kw: Any,
    ) -> Any:
        if primary:
            fg, hover, tc = th.ACCENT, th.ACCENT_HOVER, "#ffffff"
        elif danger:
            fg, hover, tc = "#5c1f2b", "#7f2938", "#fecaca"
        else:
            fg, hover, tc = "#1a2c45", "#243b5c", th.TEXT
        opts: dict[str, Any] = dict(
            text=text,
            command=command,
            width=width,
            height=34,
            corner_radius=9,
            fg_color=fg,
            hover_color=hover,
            text_color=tc,
            text_color_disabled="#5b6b80",
            font=self.f_btn if primary else self.f_body,
        )
        opts.update(kw)
        return ctk.CTkButton(parent, **opts)

    def _combo(
        self, parent: Any, var: tk.Variable, values: list[str], command: Any = None, **kw: Any
    ) -> Any:
        opts: dict[str, Any] = dict(
            variable=var,
            values=values,
            state="readonly",
            height=32,
            corner_radius=8,
            fg_color=th.INPUT,
            border_color=th.BORDER,
            button_color="#1e3a5f",
            button_hover_color="#294d78",
            dropdown_fg_color=th.CARD,
            dropdown_hover_color="#1e3a5f",
            dropdown_text_color=th.TEXT,
            text_color=th.TEXT,
            font=self.f_body,
            dropdown_font=self.f_body,
        )
        if command is not None:
            opts["command"] = command
        opts.update(kw)
        return ctk.CTkComboBox(parent, **opts)

    def _check(self, parent: Any, text: str, var: tk.Variable) -> Any:
        return ctk.CTkCheckBox(
            parent,
            text=text,
            variable=var,
            font=self.f_body,
            text_color=th.TEXT,
            fg_color=th.ACCENT,
            hover_color=th.ACCENT_HOVER,
            border_color="#4b5e78",
            checkmark_color="#ffffff",
            checkbox_width=21,
            checkbox_height=21,
            corner_radius=5,
            height=26,
            width=20,
        )

    def _card(self, parent: Any, title: str) -> tuple[Any, Any]:
        card = ctk.CTkFrame(
            parent, fg_color=th.CARD, corner_radius=14, border_width=1, border_color=th.BORDER
        )
        card.pack(fill="x", pady=(0, 10))
        bar = ctk.CTkFrame(card, width=4, height=18, fg_color=th.ACCENT, corner_radius=2)
        bar.place(x=14, y=13)
        ctk.CTkLabel(
            card, text=title, font=self.f_section, text_color=th.TEXT, height=24, anchor="w"
        ).pack(fill="x", padx=(26, 14), pady=(10, 2))
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=14, pady=(0, 12))
        return card, body

    # ------------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(0, weight=1)
        body = ctk.CTkFrame(self.root, fg_color="transparent")
        body.grid(row=0, column=0, sticky="nsew", padx=16, pady=(12, 4))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0)
        self._build_left(body)
        self._build_preview(body)
        self._build_bottom()

    def _build_left(self, body: Any) -> None:
        self.tabview = ctk.CTkTabview(
            body,
            fg_color=th.TAB_BG,
            corner_radius=16,
            border_width=1,
            border_color=th.BORDER,
            segmented_button_fg_color="#0a1424",
            segmented_button_selected_color=th.ACCENT,
            segmented_button_selected_hover_color=th.ACCENT_HOVER,
            segmented_button_unselected_color="#16263b",
            segmented_button_unselected_hover_color="#223a55",
            text_color=th.TEXT,
            anchor="w",
            command=self._on_tab_changed,
        )
        self.tabview.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.tab_main = self.tabview.add("  Основное  ")
        self.tab_adv = self.tabview.add("  Тонкая настройка  ")
        self.tab_groups = self.tabview.add("  Группы страниц  ")
        self.tab_log = self.tabview.add("  Журнал  ")
        self.tabview.set("  Основное  ")
        self._build_main_tab()
        self._build_adv_tab()
        self._build_groups_tab()
        self._build_log_tab()

    def _build_main_tab(self) -> None:
        scroll = ctk.CTkScrollableFrame(
            self.tab_main,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_fg_color="transparent",
            scrollbar_button_color="#2b405c",
            scrollbar_button_hover_color="#3d5a80",
        )
        scroll.pack(fill="both", expand=True)
        self.main_scroll = scroll
        self.main_scrollbar = replace_scrollbar(scroll)
        # ---- файлы ----
        _card, f = self._card(scroll, "Файлы")
        f.grid_columnconfigure(1, weight=1)
        self.input_label = self._label(f, "Исходные данные:")
        self.input_label.grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.input_entry = self._entry(f, self.input_var)
        self.input_entry.grid(row=0, column=1, sticky="ew", pady=3)
        self._button(f, "Папка…", self._browse_input_dir, width=82).grid(
            row=0, column=2, padx=(6, 0), pady=3
        )
        self._button(f, "Файл…", self._browse_input_file, width=72).grid(
            row=0, column=3, padx=(5, 0), pady=3
        )
        self.output_mode_label = self._label(f, "Куда сохранить:")
        self.output_mode_label.grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        self.output_mode_selector = ctk.CTkSegmentedButton(
            f,
            values=[label for label, _key in OUTPUT_MODE_UI],
            variable=self.output_mode_var,
            command=self._on_output_mode_change,
            height=32,
            corner_radius=8,
            font=self.f_body,
            fg_color="#0a1424",
            selected_color=th.ACCENT,
            selected_hover_color=th.ACCENT_HOVER,
            unselected_color="#16263b",
            unselected_hover_color="#223a55",
            text_color=th.TEXT,
        )
        self.output_mode_selector.grid(row=1, column=1, columnspan=3, sticky="ew", pady=3)
        self.output_name_label = self._label(f, "Имя файла .djvu:")
        self.output_name_label.grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        self.output_name_entry = self._entry(f, self.output_name_var)
        self.output_name_entry.grid(row=2, column=1, columnspan=3, sticky="ew", pady=3)
        self.output_label = self._label(f, "Итоговый файл:")
        self.output_label.grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        self.output_entry = self._entry(f, self.output_var, state="disabled")
        self.output_entry.grid(row=3, column=1, columnspan=3, sticky="ew", pady=3)
        self.input_tip = self._tip(
            [self.input_label, self.input_entry],
            "Можно указать папку с 257 страницами или один файл-изображение. "
            "Порядок естественный: 0.jpg → 0001.tif → … → 0256.tif.",
        )
        self.output_mode_tip = self._tip(
            [self.output_mode_label, self.output_mode_selector],
            "Готовая книга сохраняется в папку output рядом с программой или в папку, "
            "где лежат исходные изображения.",
        )
        self.output_name_tip = self._tip(
            [self.output_name_label, self.output_name_entry, self.output_entry],
            "Имя итогового DjVu. Расширение .djvu добавляется автоматически; "
            "полный путь показан в поле «Итоговый файл».",
        )

        # ---- кодек ----
        _card, c = self._card(scroll, "Способ сжатия: что важнее — размер или полутона")
        c.grid_columnconfigure(0, weight=1)
        self.codec_combo = self._combo(
            c,
            self.codec_var,
            [label for label, _key in CODEC_UI],
            command=lambda _v: self._on_codec_change(),
        )
        self.codec_combo.grid(row=0, column=0, sticky="ew")
        self.codec_tip = self._tip(self.codec_combo, "")

        # ---- качество ----
        _card, q = self._card(scroll, "Качество цветных и серых страниц (IW44)")
        q.grid_columnconfigure(1, weight=1)
        self.preset_label = self._label(q, "Профиль точности:")
        self.preset_label.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.preset_combo = self._combo(
            q, self.preset_var, list(PRESET_UI.values()), command=self._on_preset_selected
        )
        self.preset_combo.grid(row=0, column=1, sticky="ew")
        self.slice_caption = self._label(
            q, "Число слоёв детализации: 100", font=self.f_bold, text_color=th.CYAN, height=22
        )
        self.slice_caption.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.slice_scale = ctk.CTkSlider(
            q,
            from_=40,
            to=140,
            number_of_steps=100,
            variable=self.slice_var,
            command=self._on_slide,
            height=18,
            corner_radius=9,
            fg_color="#233550",
            progress_color=th.ACCENT,
            button_color="#e2e8f0",
            button_hover_color="#ffffff",
            button_length=10,
        )
        self.slice_scale.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        ticks = ctk.CTkFrame(q, fg_color="transparent")
        ticks.grid(row=3, column=0, columnspan=2, sticky="ew")
        for i, text in enumerate(
            ("40 — черновик", "85", "95", "100 — баланс", "110", "120", "140 — максимум")
        ):
            ticks.grid_columnconfigure(i, weight=1)
            ctk.CTkLabel(ticks, text=text, font=self.f_tiny, text_color="#7f93aa", height=16).grid(
                row=0, column=i, sticky="w" if i == 0 else ("e" if i == 6 else "ew")
            )
        self.preset_tip = self._tip(
            [self.preset_label, self.preset_combo], PRESET_DESCRIPTIONS["balanced"]
        )
        self.slice_tip = self._tip(
            [self.slice_caption, self.slice_scale],
            "Больше слоёв — точнее мелкие штрихи и полутона, но крупнее файл. "
            "На чёрно-белые страницы JB2 этот ползунок не влияет.",
        )

        # ---- OCR ----
        _card, o = self._card(scroll, "Распознавание текста (OCR) — необязательно")
        self.ocr_checkbox = self._check(
            o, "Распознать текст и встроить скрытый текстовый слой в DjVu", self.ocr_var
        )
        self.ocr_checkbox.grid(row=0, column=0, columnspan=2, sticky="w")
        self.ocr_lang_label = self._label(o, "Языки распознавания:")
        self.ocr_lang_label.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.ocr_lang_combo = self._combo(
            o, self.ocr_lang_var, [label for label, _lang in OCR_LANG_UI]
        )
        self.ocr_lang_combo.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(6, 0))
        o.grid_columnconfigure(1, weight=1)
        self.ocr_tip = self._tip(
            [self.ocr_checkbox, self.ocr_lang_label, self.ocr_lang_combo],
            "Tesseract 5 с моделями rus+eng сам выбирает языковую модель для каждого слова; "
            "разметка слов: ru/en/mixed, формулы — formula/math (H2O, x^2), числа — neutral, "
            "ссылки — url. OCR замедляет кодирование, на размер изображения почти не влияет.",
        )

        # ---- запуск ----
        _card, r = self._card(scroll, "Запуск")
        self._check(r, "Разрешить заменить существующий итоговый файл", self.overwrite_var).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=1
        )
        self._check(
            r, "Удалить постраничные .djvu после сборки (экономит место)", self.cleanup_var
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=1)
        opts = ctk.CTkFrame(r, fg_color="transparent")
        opts.grid(row=2, column=0, columnspan=2, sticky="w", pady=(5, 0))
        self._label(opts, "Одновременно кодировать страниц (0 — авто):").pack(side="left")
        self._entry(opts, self.workers_var, width=60).pack(side="left", padx=(6, 18))
        self._label(opts, "Только первых страниц (0 — все):").pack(side="left")
        self._entry(opts, self.limit_var, width=60).pack(side="left", padx=(6, 0))

    def _build_adv_tab(self) -> None:
        scroll = ctk.CTkScrollableFrame(
            self.tab_adv,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_fg_color="transparent",
            scrollbar_button_color="#2b405c",
            scrollbar_button_hover_color="#3d5a80",
        )
        scroll.pack(fill="both", expand=True)
        self.adv_scroll = scroll
        self.adv_scrollbar = replace_scrollbar(scroll)
        # ---- способ управления качеством ----
        _card, m = self._card(scroll, "Как задавать качество цветных и серых страниц")
        m.grid_columnconfigure(0, weight=1)
        self.rate_combo = self._combo(
            m,
            self.rate_mode_var,
            [label for label, _k in RATE_UI],
            command=lambda _v: self._refresh_mode_state(),
        )
        self.rate_combo.grid(row=0, column=0, sticky="ew")
        self.alt_value_label = self._label(m, "Значение выбранного способа:")
        self.alt_value_label.grid(row=1, column=0, sticky="w", pady=(7, 0))
        self.alt_entry = self._entry(m, self.alt_var)
        self.alt_entry.grid(row=2, column=0, sticky="ew", pady=(2, 0))
        self.alt_tip = self._tip([self.rate_combo, self.alt_value_label, self.alt_entry], "")

        # ---- цвет, гамма ----
        _card, c = self._card(scroll, "Цвет, яркость и плотность сканирования")
        c.grid_columnconfigure(1, weight=1)
        chroma_label = self._label(c, "Точность передачи цвета:")
        chroma_label.grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.chroma_combo = self._combo(c, self.chroma_var, CHROMA_UI)
        self.chroma_combo.grid(row=0, column=1, sticky="ew", pady=3)
        self.chroma_tip = self._tip(
            [chroma_label, self.chroma_combo],
            "Обычная — баланс размера и цвета; повышенная — точнее цветные детали (файл больше); "
            "экономная — цветные детали грубее; без цвета — только яркость, для чёрно-белых страниц.",
        )
        fields = [
            (
                "Через сколько слайсов начинать передавать цвет (обычно 10):",
                self.crcb_delay_var,
                "Меньше — цвет появляется раньше при загрузке; больше — немного компактнее. Только для обычной/экономной цветопередачи.",
            ),
            (
                "Гамма-коррекция яркости (обычно 2.2):",
                self.gamma_var,
                "Компенсирует нелинейность яркости сканера. Не меняйте без необходимости.",
            ),
            (
                "Плотность сканирования, DPI (0 — взять из файла):",
                self.dpi_var,
                "Влияет на физический размер страницы при печати; 300 DPI — как у исходных сканов.",
            ),
            (
                "Доля самых искажённых участков для оценки PSNR (пусто — все):",
                self.dbfrac_var,
                "Например 0.5 — оценивать точность по половине самых сложных блоков.",
            ),
        ]
        for i, (title, var, hint) in enumerate(fields, start=1):
            label = self._label(c, title)
            label.grid(row=i, column=0, sticky="w", pady=(5, 0))
            entry = self._entry(c, var, width=100)
            entry.grid(row=i, column=1, sticky="w", pady=(5, 0))
            self._tip([label, entry], hint)

        # ---- JB2 и автовыбор ----
        _card, b = self._card(scroll, "Чёрно-белый JB2 и автоматический выбор кодека")
        fields2 = [
            (
                "Порог яркости для перевода в чёрно-белое (0–255):",
                self.bw_threshold_var,
                "Всё, что темнее порога, станет чёрным, всё светлее — белым. Больше порог — плотнее текст и крупнее файл; меньше — чище, но бледные штрихи могут пропасть.",
            ),
            (
                "Сила сжатия JB2 (0–200):",
                self.bw_losslevel_var,
                "0 — без потерь; 100 — рекомендуется; больше — сильнее удаляются мелкие точки, файл меньше, качество ниже.",
            ),
            (
                "Автовыбор: доля гладких серых полутонов, при которой страница кодируется IW44:",
                self.shade_var,
                "Чем меньше порог, тем больше страниц станет цветными IW44 (точнее полутона, крупнее книга). По умолчанию 0.01.",
            ),
            (
                "Автовыбор: доля цветных пикселей, при которой страница кодируется IW44:",
                self.color_var,
                "Цветные страницы и обложка всегда идут в IW44. По умолчанию 0.01.",
            ),
        ]
        for i, (title, var, hint) in enumerate(fields2):
            label = self._label(b, title, wraplength=600)
            label.grid(row=i, column=0, sticky="w", pady=(5, 0))
            entry = self._entry(b, var, width=110)
            entry.grid(row=i, column=1, sticky="w", padx=(8, 0), pady=(5, 0))
            self._tip([label, entry], hint)
        b.grid_columnconfigure(0, weight=1)

    def _build_groups_tab(self) -> None:
        """Вкладка групповых и точечных параметров страниц."""
        scroll_frame = ctk.CTkScrollableFrame(
            self.tab_groups,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_fg_color="transparent",
            scrollbar_button_color="#2b405c",
            scrollbar_button_hover_color="#3d5a80",
        )
        scroll_frame.pack(fill="both", expand=True)
        self.groups_scroll = scroll_frame
        self.groups_outer_scrollbar = replace_scrollbar(scroll_frame)
        _card, info = self._card(scroll_frame, "Автонастройка по анализу страниц выбранной папки")
        row = ctk.CTkFrame(info, fg_color="transparent")
        row.pack(fill="x")
        self.autotune_btn = self._button(
            row,
            "Автонастроить группы по страницам",
            self._run_autotune,
            primary=True,
            width=280,
        )
        self.autotune_btn.pack(side="left")
        self.save_groups_btn = self._button(
            row, "Сохранить пресет…", self._save_groups_preset_clicked, width=145
        )
        self.save_groups_btn.pack(side="left", padx=(6, 0))
        self.load_groups_btn = self._button(
            row, "Загрузить пресет…", self._load_groups_preset_clicked, width=145
        )
        self.load_groups_btn.pack(side="left", padx=(6, 0))
        self.autotune_tip = self._tip(
            self.autotune_btn,
            "Анализируются цветность, доля гладких серых полутонов и плотность краски. "
            "Страницы разбиваются на группы с разными параметрами; назначение можно менять вручную.",
        )
        self.autotune_status = self._hint(
            info,
            "Группы не заданы — используются общие параметры.",
            wraplength=600,
            text_color=th.CYAN,
            height=36,
        )
        self.autotune_status.pack(fill="x", pady=(2, 0))
        self._tip(
            self.save_groups_btn,
            "Сохранить параметры, описания и правила всех групп в JSON-файл. Назначения "
            "страниц в пресет не входят и в другом проекте выбираются заново.",
        )
        self._tip(
            self.load_groups_btn,
            "Дополнить группы текущего проекта группами из сохранённого пресета или из "
            "config/user.json другого проекта. Группы с теми же названиями получают "
            "параметры из файла; назначения страниц текущего проекта сохраняются.",
        )
        self.group_select_var = tk.StringVar(value=self.BASE_GROUP_LABEL)
        self.move_target_var = tk.StringVar(value="")
        self.group_filter_var = tk.StringVar(value=GROUP_FILTER_ALL)
        self.custom_target_var = tk.StringVar(value="")
        self.group_codec_var = tk.StringVar(value="auto")
        self.group_slice_var = tk.StringVar(value="100")
        self.group_bwthr_var = tk.StringVar(value="200")
        self.group_loss_var = tk.StringVar(value="100")

        _card, gg = self._card(scroll_frame, "Параметры выбранной группы")
        top = ctk.CTkFrame(gg, fg_color="transparent")
        top.pack(fill="x")
        self._label(top, "Группа:").pack(side="left")
        self.group_select_combo = self._combo(
            top,
            self.group_select_var,
            [self.BASE_GROUP_LABEL],
            width=420,
            command=lambda _v: self._on_group_selected(),
        )
        self.group_select_combo.pack(side="right")
        self.group_detail = ctk.CTkTextbox(
            gg,
            height=78,
            corner_radius=8,
            border_width=1,
            border_color=th.BORDER,
            fg_color=th.LOG_BG,
            text_color="#cfe0f5",
            font=self.f_small,
            wrap="word",
        )
        self.group_detail.pack(fill="x", pady=(5, 5))
        edit = ctk.CTkFrame(gg, fg_color="transparent")
        edit.pack(fill="x")
        self._label(edit, "Кодек группы:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.group_codec_combo = self._combo(
            edit,
            self.group_codec_var,
            ["auto (JB2/IW44)", "iw44 (цветной)", "jb2 (ч/б)"],
            width=155,
        )
        self.group_codec_combo.grid(row=0, column=1, padx=(0, 10))
        self._label(edit, "Слоёв IW44:").grid(row=0, column=2, sticky="w", padx=(0, 4))
        self.group_slice_entry = self._entry(edit, self.group_slice_var, width=62)
        self.group_slice_entry.grid(row=0, column=3, padx=(0, 10))
        self._label(edit, "Порог JB2:").grid(row=1, column=0, sticky="w", padx=(0, 4), pady=(6, 0))
        self.group_bw_entry = self._entry(edit, self.group_bwthr_var, width=62)
        self.group_bw_entry.grid(row=1, column=1, sticky="w", pady=(6, 0))
        self._label(edit, "Сила JB2:").grid(row=1, column=2, sticky="w", padx=(0, 4), pady=(6, 0))
        self.group_loss_entry = self._entry(edit, self.group_loss_var, width=62)
        self.group_loss_entry.grid(row=1, column=3, sticky="w", pady=(6, 0))
        self.group_save_btn = self._button(
            gg, "Сохранить параметры группы", self._save_group_params, width=250
        )
        self.group_save_btn.pack(anchor="w", pady=(6, 0))

        _card, pl = self._card(scroll_frame, "Страницы и их группы")
        filter_row = ctk.CTkFrame(pl, fg_color="transparent")
        filter_row.pack(fill="x", pady=(0, 6))
        self.group_filter_label = self._label(filter_row, "Показать:")
        self.group_filter_label.pack(side="left")
        self.group_filter_combo = self._combo(
            filter_row,
            self.group_filter_var,
            [GROUP_FILTER_ALL],
            width=360,
            command=lambda _v: self._on_group_filter_changed(),
        )
        self.group_filter_combo.pack(side="left", padx=(6, 8))
        self.group_filter_tip = self._tip(
            [self.group_filter_label, self.group_filter_combo],
            "Групповые варианты показывают все страницы или выбранную группу в порядке имён. "
            "Цветные варианты показывают страницы с ненулевым или нулевым процентом и сортируют "
            "список по доле цвета по убыванию.",
        )
        target_row = ctk.CTkFrame(pl, fg_color="transparent")
        target_row.pack(fill="x", pady=(0, 6))
        self._label(target_row, "Целевая группа:").pack(side="left")
        self.standard_target_bar = ctk.CTkFrame(target_row, fg_color="transparent")
        self.standard_target_bar.pack(side="left", padx=(6, 0))
        self.standard_target_buttons: dict[str, Any] = {}
        for key, template in GROUP_TEMPLATES.items():
            button = self._button(
                self.standard_target_bar,
                f"⚑ {STANDARD_FLAG_TITLE[key]}",
                lambda selected=key: self._select_standard_target(selected),
                width=88,
            )
            button.pack(side="left", padx=(0, 4))
            self.standard_target_buttons[key] = button
            self._tip(
                button,
                f"{template['name']}: {template['rule']}. Нажмите, чтобы выбрать целевую группу.",
            )
        self.custom_target_frame = ctk.CTkFrame(pl, fg_color="transparent")
        self._label(self.custom_target_frame, "Пользовательская группа:").pack(side="left")
        self.custom_target_combo = self._combo(
            self.custom_target_frame,
            self.custom_target_var,
            [],
            width=300,
            command=self._on_custom_target_changed,
        )
        self.custom_target_combo.pack(side="left", padx=(8, 0))
        actions = ctk.CTkFrame(pl, fg_color="transparent")
        actions.pack(fill="x", pady=(0, 6))
        self.move_action = actions
        self.move_selected_btn = self._button(
            actions, "Переместить →", self._move_selected_to_target, width=145
        )
        self.move_selected_btn.pack(side="left")
        new_group_btn = self._button(
            actions, "＋ Новая группа…", self._new_group_from_selected, width=210
        )
        new_group_btn.pack(side="left", padx=(8, 0))
        reset_btn = self._button(
            actions, "В общие параметры", self._reset_selected_to_base, width=180
        )
        reset_btn.pack(side="left", padx=(8, 0))
        self._tip(
            self.move_selected_btn,
            "Переместить выбранные страницы в целевую группу, отмеченную флагом или "
            "выбранную в списке пользовательских групп.",
        )
        self._tip(new_group_btn, "Создать новую пользовательскую группу из выбранных страниц.")
        self._tip(reset_btn, "Вернуть выбранные страницы к общим параметрам без группы.")
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Djvu.Treeview",
            background=th.INPUT,
            fieldbackground=th.INPUT,
            foreground=th.TEXT,
            borderwidth=0,
            relief="flat",
            rowheight=32,
            font=("Segoe UI", 13),
        )
        style.map(
            "Djvu.Treeview",
            background=[("selected", th.ACCENT)],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Djvu.Treeview.Heading",
            background="#16263b",
            foreground=th.CYAN,
            borderwidth=0,
            relief="flat",
            padding=(8, 7),
            font=("Segoe UI", 13, "bold"),
        )
        style.map("Djvu.Treeview.Heading", background=[("active", "#1e3550")])
        list_frame = ctk.CTkFrame(pl, fg_color=th.INPUT, corner_radius=8)
        self.group_list_frame = list_frame
        list_frame.pack_propagate(False)
        list_frame.configure(height=200)
        list_frame.pack(fill="x")
        self.group_table = ttk.Treeview(
            list_frame,
            columns=("page", "group", "color"),
            show="headings",
            height=7,
            selectmode="extended",
            style="Djvu.Treeview",
        )
        self.group_table.heading("page", text="Страница", anchor="w")
        self.group_table.heading("group", text="Группа", anchor="w")
        self.group_table.heading("color", text="Цветные фрагменты", anchor="w")
        self.group_table.column("page", width=145, minwidth=120, stretch=False, anchor="w")
        self.group_table.column("group", width=260, minwidth=180, stretch=True, anchor="w")
        self.group_table.column("color", width=220, minwidth=185, stretch=False, anchor="w")
        self.group_table.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=4)
        scroll = StableCTkScrollbar(
            list_frame,
            command=self.group_table.yview,
            button_color="#2b405c",
            button_hover_color="#3d5a80",
        )
        scroll.pack(side="right", fill="y", padx=2, pady=4)
        self.group_table.configure(yscrollcommand=scroll.set)
        self.group_table.bind("<ButtonRelease-1>", self._on_group_table_click, add="+")
        self.group_table.bind("<Control-a>", self._on_select_all_pages)
        self.groups_list_tip = self._tip(
            self.group_table,
            "Одиночный клик открывает страницу в живом предпросмотре. Ctrl+клик или "
            "Shift+клик выбирают несколько строк, Ctrl+A выделяет все. Фильтр ограничивает "
            "таблицу и переходы кнопками и клавишами направления. Целевая группа и кнопка "
            "«Переместить →» находятся над таблицей.",
        )

    def _build_log_tab(self) -> None:
        self.tab_log.grid_rowconfigure(1, weight=3)
        self.tab_log.grid_rowconfigure(3, weight=1)
        self.tab_log.grid_columnconfigure(0, weight=1)
        self.log_caption_label = ctk.CTkLabel(
            self.tab_log,
            text="Обработка страниц: ожидание запуска",
            font=self.f_body,
            text_color=th.CYAN,
            height=24,
            anchor="w",
        )
        self.log_caption_label.grid(row=0, column=0, sticky="w", padx=12, pady=(8, 4))
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Journal.Treeview",
            background=th.LOG_BG,
            fieldbackground=th.LOG_BG,
            foreground="#d7e3f2",
            borderwidth=0,
            relief="flat",
            rowheight=28,
            font=("Segoe UI", 11),
        )
        style.map(
            "Journal.Treeview",
            background=[("selected", "#1c3554")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Journal.Treeview.Heading",
            background="#16263b",
            foreground=th.CYAN,
            borderwidth=0,
            relief="flat",
            padding=(6, 6),
            font=("Segoe UI", 11, "bold"),
        )
        style.map("Journal.Treeview.Heading", background=[("active", "#1e3550")])
        table_frame = ctk.CTkFrame(
            self.tab_log,
            fg_color=th.LOG_BG,
            corner_radius=10,
            border_width=1,
            border_color=th.BORDER,
        )
        table_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 4))
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        self.page_table = ttk.Treeview(
            table_frame,
            columns=("number", "page", "status", "codec", "size", "time"),
            show="headings",
            height=10,
            selectmode="none",
            style="Journal.Treeview",
        )
        for column, title, width, anchor, stretch in (
            ("number", "№ стр.", 58, "center", False),
            ("page", "Страница", 210, "w", True),
            ("status", "Статус", 78, "w", False),
            ("codec", "Кодек", 74, "w", False),
            ("size", "Размер", 96, "e", False),
            ("time", "Время", 82, "e", False),
        ):
            self.page_table.heading(column, text=title, anchor=anchor)
            self.page_table.column(column, width=width, minwidth=44, anchor=anchor, stretch=stretch)
        self.page_table.tag_configure("error", foreground=th.RED)
        self.page_table.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=4)
        page_scroll = StableCTkScrollbar(
            table_frame,
            command=self.page_table.yview,
            button_color="#2b405c",
            button_hover_color="#3d5a80",
        )
        page_scroll.grid(row=0, column=1, sticky="ns", padx=2, pady=4)
        self.page_table.configure(yscrollcommand=page_scroll.set)
        ctk.CTkLabel(
            self.tab_log,
            text="Команда запуска, итоги и сообщения:",
            font=self.f_small,
            text_color=th.MUTED,
            height=20,
            anchor="w",
        ).grid(row=2, column=0, sticky="w", padx=12, pady=(4, 2))
        self.log = ctk.CTkTextbox(
            self.tab_log,
            height=110,
            corner_radius=10,
            border_width=1,
            border_color=th.BORDER,
            fg_color=th.LOG_BG,
            text_color="#d7e3f2",
            font=self.f_mono,
            wrap="word",
            scrollbar_button_color="#2b405c",
            scrollbar_button_hover_color="#3d5a80",
            border_spacing=8,
        )
        self.log.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 10))
        self._append_log("● Готово к работе. Выберите страницу справа и настройте параметры.")

    def _build_preview(self, body: Any) -> None:
        panel = ctk.CTkFrame(
            body,
            fg_color=th.CARD,
            corner_radius=16,
            border_width=1,
            border_color=th.BORDER,
            width=470,
        )
        panel.grid(row=0, column=1, sticky="nse")
        panel.grid_propagate(False)
        self.preview_panel = panel
        self.preview_title = ctk.CTkLabel(
            panel,
            text="Живой предпросмотр",
            font=self.f_big,
            text_color="#f3f7fd",
            height=32,
            anchor="w",
        )
        self.preview_title.pack(fill="x", padx=16, pady=(12, 4))
        self.preview_title_tip = self._tip(
            self.preview_title,
            "Страница реально кодируется текущими настройками и декодируется обратно. "
            "Показаны фактические размер и качество.",
        )
        rowp = ctk.CTkFrame(panel, fg_color="transparent")
        rowp.pack(fill="x", padx=16)
        rowp.grid_columnconfigure(2, weight=1)
        self._label(rowp, "Страница:").grid(row=0, column=0, sticky="w")
        self.prev_page_btn = self._button(rowp, "◀", lambda: self._step_page(-1), width=38)
        self.prev_page_btn.grid(row=0, column=1, padx=(8, 4))
        self.preview_page_combo = self._combo(
            rowp,
            self.preview_page_var,
            [],
            width=210,
            command=self._on_preview_page_combo_changed,
        )
        self.preview_page_combo.grid(row=0, column=2, sticky="ew")
        self.next_page_btn = self._button(rowp, "▶", lambda: self._step_page(1), width=38)
        self.next_page_btn.grid(row=0, column=3, padx=(4, 0))
        self.prev_page_tip = self._tip(self.prev_page_btn, "Предыдущая страница (клавиша ← или ↑)")
        self.next_page_tip = self._tip(self.next_page_btn, "Следующая страница (клавиша ↓ или →)")
        imgs = ctk.CTkFrame(panel, fg_color="transparent")
        imgs.pack(padx=10, pady=(5, 0))
        self.preview_imgs = imgs
        for idx, title in enumerate(("Оригинал (очищенный скан)", "Результат после DjVu")):
            col = ctk.CTkFrame(imgs, fg_color="transparent")
            col.grid(row=0, column=idx, padx=4)
            ctk.CTkLabel(col, text=title, font=self.f_small, text_color=th.MUTED, height=18).pack()
        self.orig_holder = ctk.CTkLabel(
            imgs,
            text="…",
            width=210,
            height=318,
            fg_color=th.INPUT,
            corner_radius=8,
            text_color=th.MUTED,
        )
        self.orig_holder.grid(row=1, column=0, padx=4, pady=(2, 0))
        self.dec_holder = ctk.CTkLabel(
            imgs,
            text="…",
            width=210,
            height=318,
            fg_color=th.INPUT,
            corner_radius=8,
            text_color=th.MUTED,
        )
        self.dec_holder.grid(row=1, column=1, padx=4, pady=(2, 0))
        self.v_scroll = StableCTkScrollbar(
            imgs,
            orientation="vertical",
            command=self._on_v_scroll,
            width=14,
            height=self.preview_h,
            fg_color="#101e32",
            button_color="#3b5b8c",
            button_hover_color="#5b7db3",
        )
        self.v_scroll.grid(row=1, column=2, sticky="ns", padx=(4, 0), pady=(2, 0))
        self.h_scroll = StableCTkScrollbar(
            imgs,
            orientation="horizontal",
            command=self._on_h_scroll,
            width=424,
            height=14,
            fg_color="#101e32",
            button_color="#3b5b8c",
            button_hover_color="#5b7db3",
        )
        self.h_scroll.grid(row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=(4, 0))
        # --- синхронное увеличение и панорамирование обеих картинок ---
        zoomrow = ctk.CTkFrame(panel, fg_color="transparent")
        zoomrow.pack(fill="x", padx=16, pady=(5, 0))
        self._label(zoomrow, "Увеличение:").pack(side="left")
        self.zoom_caption = ctk.CTkLabel(
            zoomrow,
            text="1.0× (вся страница)",
            font=self.f_small,
            text_color=th.CYAN,
            height=20,
            width=150,
            anchor="w",
        )
        self.zoom_caption.pack(side="left", padx=(4, 0))
        self._button(zoomrow, "Вся страница", self._reset_zoom, width=110).pack(side="right")
        self.zoom_scale = ctk.CTkSlider(
            panel,
            from_=1.0,
            to=16.0,
            number_of_steps=150,
            variable=self.zoom_var,
            command=self._on_zoom_slider,
            height=16,
            corner_radius=8,
            fg_color="#233550",
            progress_color=th.ACCENT,
            button_color="#e2e8f0",
            button_hover_color="#ffffff",
            button_length=8,
        )
        self.zoom_scale.pack(fill="x", padx=16, pady=(1, 0))
        self.zoom_tip = self._tip(
            [self.zoom_caption, self.zoom_scale],
            "Колесо мыши над картинкой — увеличить к курсору; перетаскивание мышью — "
            "сдвинуть фрагмент. Оригинал и результат двигаются вместе. Вертикальная и "
            "горизонтальная полосы прокрутки показывают видимую область страницы.",
        )
        self.preview_codec_label = ctk.CTkLabel(
            panel,
            text="Кодек страницы: —",
            font=self.f_bold,
            text_color=th.CYAN,
            height=22,
            anchor="w",
        )
        self.preview_codec_label.pack(fill="x", padx=16, pady=(6, 0))
        self.preview_color_label = ctk.CTkLabel(
            panel,
            text="Цветные фрагменты: —",
            font=self.f_bold,
            text_color=th.MUTED,
            height=22,
            anchor="w",
        )
        self.preview_color_label.pack(fill="x", padx=16)
        self.preview_size_label = ctk.CTkLabel(
            panel,
            text="Размер страницы: —",
            font=self.f_body,
            text_color=th.TEXT,
            height=22,
            anchor="w",
        )
        self.preview_size_label.pack(fill="x", padx=16)
        self.preview_psnr_label = ctk.CTkLabel(
            panel,
            text="Точность (PSNR): —",
            font=self.f_body,
            text_color=th.TEXT,
            height=22,
            anchor="w",
        )
        self.preview_psnr_label.pack(fill="x", padx=16)
        for _ in range(1):
            sep = ctk.CTkFrame(panel, height=1, fg_color=th.BORDER)
            sep.pack(fill="x", padx=16, pady=6)
        self.total_label = ctk.CTkLabel(
            panel,
            text="Потенциальный размер книги: —",
            font=self.f_big,
            text_color=th.GREEN,
            height=30,
            anchor="w",
        )
        self.total_label.pack(fill="x", padx=16)
        self.estimate_hint = ctk.CTkLabel(
            panel,
            text="",
            font=self.f_small,
            text_color=th.MUTED,
            height=56,
            anchor="nw",
            justify="left",
            wraplength=395,
        )
        self.estimate_hint.pack(fill="x", padx=16)
        self.preview_status = ctk.CTkLabel(
            panel, text="", font=self.f_small, text_color=th.MUTED, height=20, anchor="w"
        )
        self.preview_status.pack(fill="x", padx=16, pady=(3, 0))
        for holder in (self.orig_holder, self.dec_holder):
            holder.bind("<ButtonPress-1>", self._zoom_press)
            holder.bind("<B1-Motion>", self._zoom_motion)
            holder.bind("<ButtonRelease-1>", self._zoom_release)
            holder.bind("<MouseWheel>", self._zoom_wheel)
        panel.bind("<Configure>", self._on_preview_panel_configure, add="+")
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.root.after(150, self._activate_preview_resize)

    def _build_bottom(self) -> None:
        bottom = ctk.CTkFrame(self.root, fg_color="transparent")
        bottom.grid(row=1, column=0, sticky="ew", padx=20, pady=(2, 12))
        bottom.grid_columnconfigure(0, weight=1)
        self.status_label = ctk.CTkLabel(
            bottom,
            text="Готово к работе",
            font=self.f_bold,
            text_color="#dbeafe",
            height=24,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="w")
        self.progress = ctk.CTkProgressBar(
            bottom, height=11, corner_radius=6, fg_color="#172942", progress_color=th.ACCENT
        )
        self.progress.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 8))
        self.progress.set(0.0)
        leftbox = ctk.CTkFrame(bottom, fg_color="transparent")
        leftbox.grid(row=2, column=0, sticky="w")
        self.open_btn = self._button(
            leftbox, "Открыть папку результата", self._open_result_folder, width=200
        )
        self.open_btn.pack(side="left")
        self.save_cfg_btn = self._button(
            leftbox, "Сохранить настройки", self._save_settings_clicked, width=175
        )
        self.save_cfg_btn.pack(side="left", padx=(8, 0))
        self.reset_cfg_btn = self._button(
            leftbox, "Сбросить к умолчаниям", self._reset_settings_clicked, width=185
        )
        self.reset_cfg_btn.pack(side="left", padx=(8, 0))
        box = ctk.CTkFrame(bottom, fg_color="transparent")
        box.grid(row=2, column=1, sticky="e")
        self.stop_btn = self._button(
            box, "■  Остановить", self._stop, danger=True, width=140, state="disabled"
        )
        self.stop_btn.pack(side="left", padx=(0, 8))
        self.start_btn = self._button(
            box, "▶  Запустить кодирование", self._start, primary=True, width=255
        )
        self.start_btn.pack(side="left")

    # ------------------------------------------------------------- bindings
    def _install_wheel_routing(self) -> None:
        """Направить колесо мыши вложенным прокручиваемым областям."""
        self.root.unbind_all("<MouseWheel>")
        self.root.bind_all("<MouseWheel>", self._dispatch_mousewheel, add="+")

    def _dispatch_mousewheel(self, event: Any) -> str | None:
        """Колесо получает только самый вложенный прокручиваемый объект под курсором."""
        widget = getattr(event, "widget", None)
        if widget is None:
            return None
        cls = ""
        try:
            cls = widget.winfo_class()
        except tk.TclError:
            return None
        # Внутренние tk.Listbox/tk.Text обрабатывают колесо своим class-binding.
        # Возврат "break" не даёт событию всплыть в родительский ScrollableFrame.
        if cls in ("Listbox", "Text", "Treeview"):
            return "break"
        parent = getattr(widget, "master", None)
        if isinstance(parent, ctk.CTkScrollbar):
            # Полоса прокрутки уже прокрутила свой объект собственным binding.
            return "break"
        walk: Any = widget
        while walk is not None:
            for frame in (self.main_scroll, self.adv_scroll, self.groups_scroll):
                if walk is frame or walk is frame._parent_canvas:
                    frame._mouse_wheel_all(event)
                    return "break"
            walk = getattr(walk, "master", None)
        return None

    def _install_page_navigation(self) -> None:
        """Клавиши направления переключают страницу на вкладке групп."""
        for sequence, delta in (
            ("<Left>", -1),
            ("<Up>", -1),
            ("<Right>", 1),
            ("<Down>", 1),
        ):
            self.root.bind_all(
                sequence, lambda event, step=delta: self._on_page_nav_key(event, step), add="+"
            )
        self.root.bind_all("<Control-a>", self._on_select_all_key, add="+")
        self.root.bind_all("<Return>", self._on_move_enter_key, add="+")
        self.root.bind_all("<KP_Enter>", self._on_move_enter_key, add="+")

    def _focus_blocks_navigation(self) -> bool:
        try:
            focus = self.root.focus_get()
        except (KeyError, tk.TclError):
            focus = None
        if focus is None:
            return False
        try:
            if str(focus.winfo_toplevel()) != str(self.root):
                return True
            widget_class = focus.winfo_class()
        except tk.TclError:
            return False
        if widget_class in ("Entry", "TEntry", "TCombobox", "Text", "Spinbox", "TSpinbox"):
            return True
        return widget_class in ("Listbox", "Treeview") and focus is not self.group_table

    def _on_page_nav_key(self, _event: Any, delta: int) -> str | None:
        if self.tabview.get().strip() != "Группы страниц":
            return None
        if self._focus_blocks_navigation():
            return None
        self._step_page(delta)
        return "break"

    def _on_select_all_pages(self, _event: Any = None) -> str:
        items = self.group_table.get_children()
        if items:
            self.group_table.selection_set(*items)
            self.group_table.focus(items[0])
        self.group_table.focus_set()
        return "break"

    def _on_move_enter_key(self, _event: Any = None) -> str | None:
        if self.tabview.get().strip() != "Группы страниц":
            return None
        if self._focus_blocks_navigation():
            return None
        names = self._selected_group_page_names()
        if not names:
            current = self.preview_page_var.get()
            if current not in self.pages:
                return "break"
            names = [current]
            if current in self._group_page_labels:
                self.group_table.selection_set(current)
                self.group_table.focus(current)
                self.group_table.see(current)
        self._move_pages_to_target(names)
        return "break"

    def _on_select_all_key(self, _event: Any = None) -> str | None:
        if self.tabview.get().strip() != "Группы страниц":
            return None
        if self._focus_blocks_navigation():
            return None
        return self._on_select_all_pages()

    def _bind_traces(self) -> None:
        watch = [
            self.codec_var,
            self.preset_var,
            self.slice_var,
            self.rate_mode_var,
            self.alt_var,
            self.chroma_var,
            self.crcb_delay_var,
            self.gamma_var,
            self.dpi_var,
            self.dbfrac_var,
            self.bw_threshold_var,
            self.bw_losslevel_var,
            self.shade_var,
            self.color_var,
            self.limit_var,
        ]
        for var in watch:
            var.trace_add("write", lambda *_a: self._schedule_preview())
        self.input_var.trace_add("write", lambda *_a: self._schedule_input_reload())
        self.output_name_var.trace_add("write", lambda *_a: self._refresh_output_path())
        self.ocr_var.trace_add("write", lambda *_a: self._schedule_preview())
        self._on_codec_change()
        self._refresh_mode_state()

    def _on_output_mode_change(self, _value: Any = None) -> None:
        self._refresh_output_path()

    def _open_button_label(self) -> str:
        mode = OUTPUT_MODE_BY_UI.get(self.output_mode_var.get(), "program")
        return "Открыть папку output" if mode == "program" else "Открыть папку изображений"

    def _refresh_output_path(self) -> None:
        """Собрать путь итогового файла по выбранному месту и имени."""
        if not hasattr(self, "output_var"):
            return
        input_path = Path(self.input_var.get().strip() or (SCRIPT_DIR / "input"))
        mode = OUTPUT_MODE_BY_UI.get(self.output_mode_var.get(), "program")
        self.output_var.set(
            str(build_output_path(SCRIPT_DIR, input_path, mode, self.output_name_var.get()))
        )
        if hasattr(self, "open_btn"):
            self.open_btn.configure(text=self._open_button_label())

    def _schedule_input_reload(self) -> None:
        if not self._ready:
            return
        if self.input_after is not None:
            try:
                self.root.after_cancel(self.input_after)
            except Exception:  # noqa: BLE001
                pass
        self.input_after = self.root.after(450, lambda: self._reload_pages(schedule=True))

    def _reload_pages(self, schedule: bool = True) -> None:
        if not self._ready:
            return
        self.input_after = None
        self._invalidate_preview_cache()
        self._refresh_output_path()
        text = self.input_var.get().strip()
        try:
            files = find_pages(Path(text), 0)
        except OSError:
            files = []
        old = self.preview_page_var.get()
        self.pages = {f.name: f for f in files}
        names = list(self.pages.keys())
        self.preview_page_combo.configure(values=names)
        if names:
            if old in self.pages:
                chosen = old
            elif "0005.tif" in self.pages:
                chosen = "0005.tif"
            else:
                chosen = names[min(4, len(names) - 1)]
            self._updating = True
            self.preview_page_var.set(chosen)
            self._updating = False
        else:
            self.preview_page_var.set("")
        self._reload_models()
        self._start_color_analysis(files)
        self._refresh_groups_ui()
        if schedule:
            self._schedule_preview(30)

    def _reload_models(self) -> None:
        self.models = load_models(SCRIPT_DIR / "config" / "calibration")

    def _start_color_analysis(self, files: list[Path]) -> None:
        """Запустить оценку цветных фрагментов для строк таблицы в фоне."""
        self.color_generation += 1
        generation = self.color_generation
        self.color_features = {}
        self.color_futures = {
            path.name: (generation, self.color_executor.submit(page_features, path))
            for path in files
        }
        if self.color_futures:
            self.root.after(80, lambda: self._poll_color_analysis(generation))

    def _poll_color_analysis(self, generation: int) -> None:
        if generation != self.color_generation:
            return
        pending = False
        for name in list(self.color_futures):
            future = self.color_futures[name][1]
            if not future.done():
                pending = True
                continue
            del self.color_futures[name]
            try:
                features = future.result()
            except Exception:  # noqa: BLE001
                features = {"color_fill": 0.0, "color_present": 0.0}
            self.color_features[name] = features
            if self.group_table.exists(name):
                self.group_table.set(name, "color", self._color_cell(name))
        if pending:
            self.root.after(100, lambda: self._poll_color_analysis(generation))
            return
        had_focus = self.root.focus_get() is self.group_table
        self._refresh_groups_ui(keep_view=True, focus_list=had_focus)

    def _color_percent(self, name: str) -> float | None:
        features = self.color_features.get(name)
        if features is None:
            return None
        return float(features.get("color_fill", 0.0)) * 100.0

    def _color_cell(self, name: str) -> str:
        percent = self._color_percent(name)
        if percent is None:
            return "Анализ…"
        return self._format_color_percent(percent)

    def _format_color_percent(self, percent: float) -> str:
        if percent <= 0:
            return "0%"
        if percent < 0.001:
            digits = 5
        elif percent < 0.1:
            digits = 4
        else:
            digits = 2
        return f"{percent:.{digits}f}".replace(".", ",") + "%"

    # ------------------------------------------------------- settings JSON
    def _collect_settings(self) -> dict[str, Any]:
        return {
            "version": 1,
            "codec": CODEC_BY_UI.get(self.codec_var.get(), "auto"),
            "preset": PRESET_BY_UI.get(self.preset_var.get(), "balanced"),
            "slice": int(round(float(self.slice_var.get()))),
            "rate_mode": self._rate_key(),
            "alt_value": self.alt_var.get().strip(),
            "chroma": CHROMA_BY_UI.get(self.chroma_var.get(), "normal"),
            "crcb_delay": self.crcb_delay_var.get().strip(),
            "gamma": self.gamma_var.get().strip(),
            "dpi": self.dpi_var.get().strip(),
            "dbfrac": self.dbfrac_var.get().strip(),
            "bw_threshold": self.bw_threshold_var.get().strip(),
            "bw_losslevel": self.bw_losslevel_var.get().strip(),
            "shade": self.shade_var.get().strip(),
            "color": self.color_var.get().strip(),
            "workers": self.workers_var.get().strip(),
            "limit": self.limit_var.get().strip(),
            "overwrite": bool(self.overwrite_var.get()),
            "cleanup": bool(self.cleanup_var.get()),
            "ocr": bool(self.ocr_var.get()),
            "ocr_lang": OCR_LANG_BY_UI.get(self.ocr_lang_var.get(), "rus+eng"),
            "preview_page": self.preview_page_var.get(),
            "preview_zoom": round(float(self.zoom_var.get()), 2),
            "window_width": int(self.window_width),
            "window_height": int(self.window_height),
            "groups": copy.deepcopy(self.groups),
            "page_groups": copy.deepcopy(self.page_groups),
        }

    def _save_user_settings(self, show_message: bool = True) -> bool:
        try:
            save_user_settings(self._collect_settings())
            self.settings = load_settings()
        except OSError as exc:
            self._set_status(f"Не удалось сохранить настройки: {exc}", th.RED)
            return False
        if show_message:
            self._set_status("Пользовательские настройки сохранены в config/user.json", th.GREEN)
        return True

    def _save_settings_clicked(self) -> None:
        self._save_user_settings(True)

    def _reset_settings_clicked(self) -> None:
        if not self.silent and not messagebox.askyesno(
            "Сбросить настройки",
            "Вернуть значения по умолчанию из config/defaults.json?",
            parent=self.root,
        ):
            return
        reset_user_settings()
        self.settings = load_settings()
        s = self.settings
        self._updating = True
        try:
            codec = next(label for label, key in CODEC_UI if key == s.get("codec", "auto"))
            rate = next(label for label, key in RATE_UI if key == s.get("rate_mode", "slice"))
            ocr_lang = next(
                label for label, lang in OCR_LANG_UI if lang == s.get("ocr_lang", "rus+eng")
            )
            self.input_var.set(str(s.get("input", "")))
            self.output_mode_var.set(
                OUTPUT_MODE_LABEL.get(s.get("output_mode", "program"), OUTPUT_MODE_LABEL["program"])
            )
            self.output_name_var.set(str(s.get("output_name", "book.djvu")))
            self.codec_var.set(codec)
            self.preset_var.set(PRESET_UI.get(s.get("preset", "balanced"), PRESET_UI["balanced"]))
            self.slice_var.set(float(s.get("slice", 100)))
            self.slice_scale.set(float(s.get("slice", 100)))
            self.slice_caption.configure(
                text=f"Число слоёв детализации: {int(round(float(s.get('slice', 100))))}"
            )
            self.rate_mode_var.set(rate)
            self.alt_var.set(str(s.get("alt_value", "")))
            self.chroma_var.set(
                CHROMA_DESCRIPTIONS.get(s.get("chroma", "normal"), CHROMA_DESCRIPTIONS["normal"])
            )
            for var, key, default in (
                (self.crcb_delay_var, "crcb_delay", "10"),
                (self.gamma_var, "gamma", "2.2"),
                (self.dpi_var, "dpi", "0"),
                (self.dbfrac_var, "dbfrac", ""),
                (self.bw_threshold_var, "bw_threshold", "200"),
                (self.bw_losslevel_var, "bw_losslevel", "100"),
                (self.shade_var, "shade", "0.01"),
                (self.color_var, "color", "0.01"),
                (self.workers_var, "workers", "0"),
                (self.limit_var, "limit", "0"),
            ):
                var.set(str(s.get(key, default)))
            self.overwrite_var.set(bool(s.get("overwrite", False)))
            self.cleanup_var.set(bool(s.get("cleanup", False)))
            self.ocr_var.set(bool(s.get("ocr", False)))
            self.ocr_lang_var.set(ocr_lang)
            self.groups = {}
            self.page_groups = {}
            self.zoom_var.set(1.0)
            self.preview_zoom = 1.0
            self.preview_cx = self.preview_cy = 0.5
        finally:
            self._updating = False
        self._on_codec_change()
        self._on_preset_selected()
        self._refresh_mode_state()
        self._refresh_output_path()
        self._refresh_groups_ui()
        self._reload_pages(schedule=True)
        self._set_status("Настройки сброшены к значениям по умолчанию", th.GREEN)

    # -------------------------------------------------- groups of pages UI
    def _group_label_map(self) -> dict[str, str]:
        result = {self.BASE_GROUP_LABEL: "__base__"}
        for gid, group in self.groups.items():
            result[f"{gid}: {group.get('name', gid)}"] = gid
        return result

    def _group_display_name(self, gid: str | None) -> str:
        if not gid or gid not in self.groups:
            return "общие параметры"
        return str(self.groups[gid].get("name", gid))

    def _select_standard_target(self, key: str) -> None:
        gid = next(
            (
                gid
                for gid, group in self.groups.items()
                if STANDARD_GROUP_KEY_BY_NAME.get(str(group.get("name", ""))) == key
            ),
            "",
        )
        if not gid:
            template = GROUP_TEMPLATES.get(key)
            if not template:
                return
            number = 1
            while f"g{number}" in self.groups:
                number += 1
            gid = f"g{number}"
            self.groups[gid] = {
                "name": template["name"],
                "description": template["description"],
                "rule": template["rule"],
                "params": copy.deepcopy(template["params"]),
            }
            self._save_user_settings(False)
            self._refresh_groups_ui(schedule=False)
        label = next(
            (label for label, mapped in self._group_label_map().items() if mapped == gid),
            "",
        )
        if not label:
            return
        self.move_target_var.set(label)
        self.custom_target_var.set("")
        self._refresh_target_controls()

    def _on_custom_target_changed(self, value: str) -> None:
        if value:
            self.move_target_var.set(value)
            self._refresh_target_controls()

    def _refresh_target_controls(self) -> None:
        if not hasattr(self, "standard_target_buttons"):
            return
        mapping = self._group_label_map()
        standard_gid_by_key = {}
        for gid, group in self.groups.items():
            key = STANDARD_GROUP_KEY_BY_NAME.get(str(group.get("name", "")))
            if key:
                standard_gid_by_key[key] = gid
        standard_ids = set(standard_gid_by_key.values())
        current_gid = mapping.get(self.move_target_var.get())
        if current_gid in (None, "__base__"):
            self.move_target_var.set("")
            current_gid = None
        for key, button in self.standard_target_buttons.items():
            gid = standard_gid_by_key.get(key)
            active = gid is not None and gid == current_gid
            button.configure(
                state="normal",
                fg_color=th.ACCENT if active else "#1a2c45",
                hover_color=th.ACCENT_HOVER if active else "#243b5c",
                text_color="#ffffff" if active else th.TEXT,
            )
        custom_pairs = [
            (gid, label)
            for label, gid in mapping.items()
            if gid != "__base__" and gid not in standard_ids
        ]
        custom_labels = [label for _gid, label in custom_pairs]
        self.custom_target_combo.configure(values=custom_labels)
        if custom_labels:
            if not self.custom_target_frame.winfo_manager():
                self.custom_target_frame.pack(fill="x", pady=(0, 6), before=self.move_action)
            current_custom = next((label for gid, label in custom_pairs if gid == current_gid), "")
            self.custom_target_var.set(current_custom)
        else:
            self.custom_target_var.set("")
            if self.custom_target_frame.winfo_manager():
                self.custom_target_frame.pack_forget()
        self._schedule_group_table_height(180)

    def _filtered_group_pages(self) -> list[str]:
        value = self.group_filter_var.get()
        color_mode = value in (COLOR_FILTER_PRESENT, COLOR_FILTER_ABSENT, COLOR_FILTER_PERCENT)
        if value in (COLOR_FILTER_PRESENT, COLOR_FILTER_ABSENT):
            names = []
            for name in self.pages:
                features = self.color_features.get(name)
                if features is None:
                    names.append(name)
                    continue
                present = features.get("color_present", 0.0) >= 0.5
                if present == (value == COLOR_FILTER_PRESENT):
                    names.append(name)
        elif value == COLOR_FILTER_PERCENT:
            names = list(self.pages)
        else:
            gid = "__base__" if value == GROUP_FILTER_NONE else self._group_label_map().get(value)
            if value == GROUP_FILTER_ALL or gid not in self.groups and gid != "__base__":
                names = list(self.pages)
            elif gid == "__base__":
                names = [
                    name for name in self.pages if self.page_groups.get(name) not in self.groups
                ]
            else:
                names = [name for name in self.pages if self.page_groups.get(name) == gid]
        if color_mode:
            names.sort(
                key=lambda name: (
                    (1, 0.0)
                    if self._color_percent(name) is None
                    else (0, -float(self._color_percent(name) or 0.0))
                )
            )
        return names

    def _on_group_filter_changed(self) -> None:
        self._refresh_groups_ui(schedule=False, focus_list=True)

    def _on_tab_changed(self) -> None:
        self._schedule_group_table_height(150)

    def _schedule_group_table_height(self, delay: int = 120) -> None:
        if not self._ready:
            return
        if self._group_height_after is not None:
            try:
                self.root.after_cancel(self._group_height_after)
            except Exception:  # noqa: BLE001
                pass
        self._group_height_after = self.root.after(delay, self._update_group_table_height)

    def _update_group_table_height(self) -> None:
        self._group_height_after = None
        if not self._ready or not hasattr(self, "group_table"):
            return
        if self.tabview.get().strip() != "Группы страниц":
            return
        if not self.group_table.winfo_ismapped():
            self._schedule_group_table_height(150)
            return
        try:
            from customtkinter.windows.widgets.scaling import ScalingTracker

            scaling = float(ScalingTracker.get_widget_scaling(self.group_table))
        except Exception:  # noqa: BLE001
            scaling = 1.0
        top = self.group_table.winfo_rooty()
        bottom = self.tab_groups.winfo_rooty() + self.tab_groups.winfo_height()
        tree_height = max(120, bottom - top - 12)
        logical_height = max(86, int(round((tree_height + 8) / max(scaling, 0.1))))
        if logical_height == self._group_list_height:
            return
        self._group_list_height = logical_height
        self.group_list_frame.configure(height=logical_height)

    def _refresh_groups_ui(
        self, schedule: bool = False, keep_view: bool = False, focus_list: bool = False
    ) -> None:
        if not hasattr(self, "group_table"):
            return
        scroll_top = self.group_table.yview()[0] if keep_view else 0.0
        focused_item = self.group_table.focus() if keep_view else ""
        had_list_focus = self.root.focus_get() is self.group_table
        mapping = self._group_label_map()
        labels = list(mapping.keys())
        old_gid = mapping.get(self.group_select_var.get(), "__base__")
        self.group_select_combo.configure(values=labels)
        new_label = next(
            (label for label, gid in mapping.items() if gid == old_gid), self.BASE_GROUP_LABEL
        )
        self.group_select_var.set(new_label)
        self._refresh_target_controls()
        filter_labels = (
            [GROUP_FILTER_ALL, GROUP_FILTER_NONE]
            + [f"{gid}: {group.get('name', gid)}" for gid, group in self.groups.items()]
            + [COLOR_FILTER_PRESENT, COLOR_FILTER_ABSENT, COLOR_FILTER_PERCENT]
        )
        if self.group_filter_var.get() not in filter_labels:
            self.group_filter_var.set(GROUP_FILTER_ALL)
        self.group_filter_combo.configure(values=filter_labels)
        selected_names = set(self.group_table.selection())
        children = self.group_table.get_children()
        if children:
            self.group_table.delete(*children)
        visible_names = self._filtered_group_pages()
        self._group_page_labels = []
        for name in visible_names:
            gid = self.page_groups.get(name)
            self.group_table.insert(
                "",
                "end",
                iid=name,
                values=(name, self._group_display_name(gid), self._color_cell(name)),
            )
            self._group_page_labels.append(name)
        selected_visible = [name for name in visible_names if name in selected_names]
        if selected_visible:
            self.group_table.selection_set(*selected_visible)
        if keep_view:
            self.group_table.update_idletasks()
            self.group_table.yview_moveto(scroll_top)
            if focused_item in visible_names:
                self.group_table.focus(focused_item)
        if focus_list or had_list_focus:
            self.group_table.focus_set()
        self._on_group_selected()
        assigned = sum(1 for name in self.pages if self.page_groups.get(name) in self.groups)
        if self.groups:
            counts = []
            for gid, group in self.groups.items():
                n = sum(1 for name in self.pages if self.page_groups.get(name) == gid)
                counts.append(f"{gid}: {group.get('name', gid)} — {n} стр.")
            self.autotune_status.configure(
                text=f"Групп: {len(self.groups)}, назначено страниц: {assigned} из {len(self.pages)}.\n"
                + "; ".join(counts),
                text_color=th.CYAN,
            )
        elif not self.autotune_running:
            self.autotune_status.configure(
                text="Группы не заданы — используются общие параметры.", text_color=th.CYAN
            )
        if schedule:
            self._schedule_preview()
        self._schedule_group_table_height()

    def _set_group_edit_state(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.group_slice_entry.configure(state=state)
        self.group_bw_entry.configure(state=state)
        self.group_loss_entry.configure(state=state)
        self.group_codec_combo.configure(state="readonly" if enabled else "disabled")
        self.group_save_btn.configure(state=state)

    def _on_group_selected(self) -> None:
        mapping = self._group_label_map()
        gid = mapping.get(self.group_select_var.get(), "__base__")
        self.group_detail.configure(state="normal")
        self.group_detail.delete("1.0", tk.END)
        if gid == "__base__":
            codec_key = CODEC_BY_UI.get(self.codec_var.get(), "auto")
            self.group_detail.insert(
                tk.END,
                "Общие параметры всего файла задаются на вкладке «Основное» и «Тонкая настройка».\n"
                "Страницы без назначения и группы «общие» кодируются именно так. "
                "Выберите группу выше, чтобы изменить её точечные параметры.",
            )
            self.group_codec_var.set(
                GROUP_CODEC_UI[[k for _, k in GROUP_CODEC_UI].index(codec_key)][0]
            )
            self.group_slice_var.set(str(int(round(self.slice_var.get()))))
            self.group_bwthr_var.set(self.bw_threshold_var.get())
            self.group_loss_var.set(self.bw_losslevel_var.get())
            self._set_group_edit_state(False)
            self.group_detail.configure(state="disabled")
            return
        group = self.groups.get(gid)
        if not group:
            return
        params = group.get("params", {})
        n = sum(1 for name in self.pages if self.page_groups.get(name) == gid)
        self.group_detail.insert(
            tk.END,
            f"{group.get('name', gid)}\nПравило: {group.get('rule', '—')} · страниц: {n}\n"
            f"{group.get('description', '')}\nПереопределения: {', '.join(sorted(params))}",
        )
        codec_key = params.get("codec", CODEC_BY_UI.get(self.codec_var.get(), "auto"))
        codec_label = next(
            (label for label, key in GROUP_CODEC_UI if key == codec_key), GROUP_CODEC_UI[0][0]
        )
        self.group_codec_var.set(codec_label)
        val: Any = params.get("slice")
        if val is None:
            rate_args = params.get("rate_args") or []
            if len(rate_args) >= 2 and rate_args[0] == "-slice":
                val = rate_args[1]
            else:
                val = PRESET_SLICE.get(params.get("preset", "balanced"), 100)
        self.group_slice_var.set(str(val))
        self.group_bwthr_var.set(str(params.get("bw_threshold", self.bw_threshold_var.get())))
        self.group_loss_var.set(str(params.get("bw_losslevel", self.bw_losslevel_var.get())))
        self._set_group_edit_state(True)
        self.group_detail.configure(state="disabled")

    def _save_group_params(self) -> None:
        mapping = self._group_label_map()
        gid = mapping.get(self.group_select_var.get(), "__base__")
        if gid == "__base__" or gid not in self.groups:
            return
        try:
            slice_val = int(self.group_slice_var.get().strip())
            threshold = int(self.group_bwthr_var.get().strip())
            loss = int(self.group_loss_var.get().strip())
            if not 40 <= slice_val <= 140 or not 0 <= threshold <= 255 or not 0 <= loss <= 200:
                raise ValueError("допустимые диапазоны: слои 40–140, порог 0–255, сила 0–200")
        except ValueError as exc:
            messagebox.showwarning("Проверьте параметры группы", str(exc), parent=self.root)
            return
        group = self.groups[gid]
        params = copy.deepcopy(group.get("params", {}))
        codec = GROUP_CODEC_BY_UI.get(self.group_codec_var.get(), "auto")
        params["codec"] = codec
        params["bw_threshold"] = threshold
        params["bw_losslevel"] = loss
        if codec in ("iw44", "auto"):
            params["preset"] = "custom"
            params["rate_args"] = ["-slice", str(slice_val)]
            params["described_rate"] = f"-slice {slice_val}"
        elif codec == "jb2":
            params.pop("rate_args", None)
            params.pop("described_rate", None)
        group["params"] = params
        self._save_user_settings(False)
        self._refresh_groups_ui()
        self._set_status(f"Параметры группы «{group.get('name', gid)}» сохранены", th.GREEN)

    def _selected_group_page_names(self) -> list[str]:
        selected = set(self.group_table.selection())
        return [name for name in self._group_page_labels if name in selected]

    def _on_preview_page_combo_changed(self, value: str) -> None:
        if value in self.pages:
            self._navigate_to_page(value, focus_list=False)
        else:
            self._schedule_preview(40)

    def _step_page(self, delta: int) -> None:
        names = list(self._group_page_labels)
        if not names:
            return
        current = self.preview_page_var.get()
        if current in names:
            index = names.index(current) + delta
        else:
            index = 0 if delta > 0 else len(names) - 1
        if 0 <= index < len(names):
            self._navigate_to_page(names[index], focus_list=True)

    def _navigate_to_page(
        self, name: str, focus_list: bool = True, sync_selection: bool = True
    ) -> None:
        """Показать страницу в предпросмотре и синхронизировать её строку в списке."""
        names = list(self._group_page_labels)
        if name not in self.pages:
            return
        if hasattr(self, "group_table") and name in names:
            if sync_selection:
                self.group_table.selection_set(name)
            self.group_table.focus(name)
            self.group_table.see(name)
            if focus_list and self.tabview.get().strip() == "Группы страниц":
                self.group_table.focus_set()
        assigned_gid = self.page_groups.get(name)
        if assigned_gid not in self.groups:
            assigned_gid = "__base__"
        mapping = self._group_label_map()
        group_label = next(
            (label for label, gid in mapping.items() if gid == assigned_gid),
            self.BASE_GROUP_LABEL,
        )
        self.group_select_var.set(group_label)
        self._on_group_selected()
        self.zoom_var.set(1.0)
        self.preview_zoom = 1.0
        self.preview_cx = self.preview_cy = 0.5
        if self.full_original is not None:
            self._render_zoom()
        self.preview_page_var.set(name)
        self._schedule_preview(20)
        self._set_status(
            f"Предпросмотр: {name} · группа «{self._group_display_name(assigned_gid)}» · "
            "масштаб «Вся страница»",
            th.CYAN,
        )

    def _on_group_table_click(self, event: Any) -> None:
        """Одиночный клик показывает страницу, сохраняя выбор нескольких строк."""
        name = self.group_table.identify_row(event.y)
        if name in self.pages:
            self._navigate_to_page(name, focus_list=True, sync_selection=False)

    def _move_selected_to_target(self) -> None:
        names = self._selected_group_page_names()
        if not names:
            messagebox.showinfo(
                "Не выбраны страницы",
                "Выделите одну или несколько строк в списке.",
                parent=self.root,
            )
            return
        self._move_pages_to_target(names)

    def _move_pages_to_target(self, names: list[str]) -> None:
        mapping = self._group_label_map()
        gid = mapping.get(self.move_target_var.get())
        if not gid or gid not in self.groups:
            messagebox.showinfo(
                "Не выбрана целевая группа",
                "Нажмите кнопку с флагом стандартной группы или выберите пользовательскую "
                "группу в выпадающем списке.",
                parent=self.root,
            )
            return
        for name in names:
            self.page_groups[name] = gid
        self._save_user_settings(False)
        self._refresh_groups_ui(schedule=True, keep_view=True, focus_list=True)
        self._set_status(
            f"Перемещено страниц: {len(names)} → {self._group_display_name(gid)}", th.GREEN
        )

    def _reset_selected_to_base(self) -> None:
        names = self._selected_group_page_names()
        if not names:
            return
        for name in names:
            self.page_groups.pop(name, None)
        self._save_user_settings(False)
        self._refresh_groups_ui(schedule=True, keep_view=True, focus_list=True)
        self._set_status(f"Возвращено к общим параметрам: {len(names)} стр.", th.GREEN)

    def _global_group_params(self) -> dict[str, Any]:
        try:
            opts = self._preview_options()
        except (ValueError, TypeError):
            return {"codec": "auto", "preset": "balanced"}
        return {
            "codec": opts.codec,
            "preset": opts.preset,
            "rate_args": list(opts.rate_args or []),
            "described_rate": opts.described_rate,
            "chroma": opts.chroma,
            "bw_threshold": opts.bw_threshold,
            "bw_losslevel": opts.bw_losslevel,
            "shade_threshold": opts.shade_threshold,
            "color_threshold": opts.color_threshold,
            "gamma": opts.gamma,
        }

    def _new_group_from_selected(self) -> None:
        names = self._selected_group_page_names()
        if not names:
            messagebox.showinfo(
                "Не выбраны страницы",
                "Выделите страницы, которые войдут в новую группу.",
                parent=self.root,
            )
            return
        dialog = ctk.CTkInputDialog(
            title="Новая группа параметров",
            text="Название новой группы (например, «Токсодендроны» или «Мелкий шрифт»):",
        )
        raw_name = dialog.get_input()
        if not raw_name or not raw_name.strip():
            return
        name = raw_name.strip()
        used = {gid for gid in self.groups}
        num = 1
        while f"g{num}" in used:
            num += 1
        gid = f"g{num}"
        mapping = self._group_label_map()
        source_gid = mapping.get(self.group_select_var.get(), "__base__")
        if source_gid != "__base__" and source_gid in self.groups:
            params = copy.deepcopy(self.groups[source_gid].get("params", {}))
        else:
            params = self._global_group_params()
        self.groups[gid] = {
            "name": name,
            "description": "Создана вручную из выбранных страниц.",
            "rule": "вручную",
            "params": params,
        }
        for page_name in names:
            self.page_groups[page_name] = gid
        self._save_user_settings(False)
        self._refresh_groups_ui(schedule=True, keep_view=True, focus_list=True)
        self.group_select_var.set(
            next(
                (label for label, g in self._group_label_map().items() if g == gid),
                self.BASE_GROUP_LABEL,
            )
        )
        self._on_group_selected()
        self._set_status(f"Создана группа «{name}»: {len(names)} стр.", th.GREEN)

    def _save_groups_preset_clicked(self) -> None:
        if not self.groups:
            messagebox.showinfo(
                "Нет групп для сохранения",
                "Сначала создайте или автонастройте группы страниц.",
                parent=self.root,
            )
            return
        initial_dir = SCRIPT_DIR / "presets"
        chosen = filedialog.asksaveasfilename(
            title="Сохранить пресет групп DjVuBook",
            initialdir=str(initial_dir if initial_dir.is_dir() else SCRIPT_DIR),
            initialfile="groups_preset.json",
            defaultextension=".json",
            filetypes=[("Пресет групп DjVuBook", "*.json"), ("Все файлы", "*.*")],
        )
        if not chosen:
            return
        try:
            save_preset(self.groups, Path(chosen))
        except OSError as exc:
            messagebox.showwarning("Не удалось сохранить пресет", str(exc), parent=self.root)
            return
        self._set_status(f"Пресет групп сохранён: {Path(chosen).name}", th.GREEN)

    def _load_groups_preset_clicked(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Загрузить пресет групп DjVuBook",
            initialdir=str(SCRIPT_DIR),
            filetypes=[("Пресет групп DjVuBook", "*.json"), ("Все файлы", "*.*")],
        )
        if not chosen:
            return
        try:
            preset = load_preset(Path(chosen))
            merged, added, updated = merge_groups(self.groups, preset)
        except ValueError as exc:
            messagebox.showwarning("Не удалось загрузить пресет", str(exc), parent=self.root)
            return
        self.groups = merged
        self._save_user_settings(False)
        self._refresh_groups_ui(schedule=True)
        self._set_status(
            f"Пресет групп загружен: добавлено {added}, обновлено {updated}; "
            "назначения страниц проекта сохранены.",
            th.GREEN,
        )

    # --------------------------------------------------- auto-tuning UI
    def _run_autotune(self) -> None:
        if self.autotune_running:
            return
        files = find_pages(Path(self.input_var.get().strip()), 0)
        if not files:
            self.autotune_status.configure(
                text="В выбранном входе нет изображений.", text_color=th.RED
            )
            return
        self.autotune_running = True
        self.autotune_btn.configure(state="disabled")
        self.autotune_status.configure(
            text=f"Анализирую {len(files)} страниц: цвет, серые полутоны, плотность краски…",
            text_color=th.YELLOW,
        )
        self.autotune_future = self.autotune_executor.submit(autotune, files, None)
        self.root.after(150, self._poll_autotune)

    def _poll_autotune(self) -> None:
        fut = self.autotune_future
        if fut is None:
            self.autotune_running = False
            return
        if not fut.done():
            self.root.after(150, self._poll_autotune)
            return
        self.autotune_running = False
        self.autotune_future = None
        try:
            groups, assignments, summary = fut.result()
        except Exception as exc:  # noqa: BLE001
            self.autotune_btn.configure(state="normal")
            self.autotune_status.configure(text=f"Ошибка автонастройки: {exc}", text_color=th.RED)
            return
        self.autotune_btn.configure(state="normal")
        self.groups = groups
        self.page_groups = assignments
        self._save_user_settings(False)
        self._refresh_groups_ui(schedule=True)
        counts = ", ".join(f"{gid}={count}" for gid, count in summary.get("groups", {}).items())
        self.autotune_status.configure(
            text=f"Автонастройка: {summary.get('pages', len(assignments))} стр. → "
            f"{len(groups)} групп ({counts}). Сохранено в config/user.json.",
            text_color=th.GREEN,
        )
        self._set_status(f"Автонастройка завершена: {len(groups)} групп страницы", th.GREEN)

    # -------------------------------------------------------------- handlers
    def _on_codec_change(self) -> None:
        key = CODEC_BY_UI.get(self.codec_var.get(), "auto")
        texts = {
            "auto": "Рекомендуется: чёрно-белый текст сжимается JB2 (в разы меньше), серые иллюстрации, "
            "фото и цветные элементы — IW44. Итог для этой книги меньше 20 МБ.",
            "iw44": "Каждая страница кодируется цветным wavelet-кодеком IW44. Максимальная точность "
            "полутонов и цвета, но размер книги ~66 МБ на этом скане.",
            "jb2": "Каждая страница переводится в чёрно-белую и сжимается JB2. Книга очень маленькая, "
            "но серые фото и иллюстрации теряют полутона.",
        }
        self.codec_tip.set_text(texts[key])
        self._schedule_preview()

    def _on_preset_selected(self, value: Any = None) -> None:
        if self._updating:
            return
        key = PRESET_BY_UI.get(self.preset_var.get(), "balanced")
        if key != "custom":
            self._updating = True
            val = PRESET_SLICE[key]
            self.slice_var.set(float(val))
            self.slice_scale.set(float(val))
            self.slice_caption.configure(text=f"Число слоёв детализации: {val}")
            self._updating = False
        self.preset_tip.set_text(PRESET_DESCRIPTIONS[key])
        self._schedule_preview()

    def _on_slide(self, value: float) -> None:
        if self._updating:
            return
        ival = int(round(float(value)))
        self._updating = True
        self.slice_caption.configure(text=f"Число слоёв детализации: {ival}")
        if PRESET_BY_UI.get(self.preset_var.get()) != "custom":
            self.preset_var.set(PRESET_UI["custom"])
            self.preset_tip.set_text(PRESET_DESCRIPTIONS["custom"])
        self._updating = False

    def _rate_key(self) -> str:
        return RATE_BY_UI.get(self.rate_mode_var.get(), "slice")

    def _refresh_mode_state(self) -> None:
        key = self._rate_key()
        if key == "slice":
            self.preset_combo.configure(state="readonly")
            self.slice_scale.configure(state="normal")
            self.alt_entry.configure(state="disabled")
        else:
            self.preset_combo.configure(state="disabled")
            self.slice_scale.configure(state="disabled")
            self.alt_entry.configure(state="normal")
        self.alt_tip.set_text(
            RATE_HINT[key]
            + "\n\nМожно использовать только один способ. Если выбран не «Число слоёв», "
            "профиль и ползунок на вкладке «Основное» отключаются."
        )
        self._schedule_preview()

    def _browse_input_dir(self) -> None:
        initial = self.input_var.get().strip() or str(SCRIPT_DIR / "input")
        chosen = filedialog.askdirectory(
            title="Папка с исходными изображениями",
            initialdir=initial if Path(initial).is_dir() else str(SCRIPT_DIR),
        )
        if chosen:
            self.input_var.set(str(Path(chosen)))

    def _browse_input_file(self) -> None:
        initial = self.input_var.get().strip()
        folder = (
            Path(initial).parent
            if initial and Path(initial).is_file()
            else Path(initial or SCRIPT_DIR)
        )
        chosen = filedialog.askopenfilename(
            title="Одно изображение для кодирования",
            initialdir=str(folder if folder.is_dir() else SCRIPT_DIR / "input"),
            filetypes=[
                ("Изображения", "*.tif *.tiff *.png *.jpg *.jpeg *.bmp *.webp"),
                ("Все файлы", "*.*"),
            ],
        )
        if chosen:
            p = Path(chosen)
            self.input_var.set(str(p))
            self._refresh_output_path()

    # ---------------------------------------------------------- preview logic
    def _schedule_preview(self, delay: int = 450) -> None:
        if not self._ready or self._updating:
            return
        if self.preview_after is not None:
            try:
                self.root.after_cancel(self.preview_after)
            except Exception:  # noqa: BLE001
                pass
        self.preview_status.configure(text="Пересчёт предпросмотра…", text_color=th.YELLOW)
        self.preview_after = self.root.after(delay, self._launch_preview)

    def _quality_rate(self) -> tuple[str, list[str], str]:
        mode = self._rate_key()
        if mode == "slice":
            key = PRESET_BY_UI.get(self.preset_var.get(), "balanced")
            if key == "custom":
                val = str(int(round(self.slice_var.get())))
                return "custom", ["-slice", val], f"-slice {val}"
            return key, list(PRESETS[key]), " ".join(PRESETS[key])
        alt = self.alt_var.get().strip()
        if not alt:
            raise ValueError("Укажите значение выбранного способа управления качеством.")
        return "custom", [f"-{mode}", alt], f"-{mode} {alt}"

    def _number(
        self,
        var: tk.StringVar,
        name: str,
        default: float | None = None,
        *,
        integer: bool = False,
        lo: float | None = None,
        hi: float | None = None,
    ) -> float | int | None:
        raw = var.get().strip()
        if not raw:
            return default
        try:
            value: float | int = int(raw) if integer else float(raw)
        except ValueError as exc:
            raise ValueError(f"«{name}»: нужно число") from exc
        if lo is not None and value < lo:
            raise ValueError(f"«{name}»: допустимо от {lo}")
        if hi is not None and value > hi:
            raise ValueError(f"«{name}»: допустимо до {hi}")
        return value

    def _preview_options(self) -> CodecOptions:
        preset, rate_args, described = self._quality_rate()
        chroma = CHROMA_BY_UI.get(self.chroma_var.get(), "normal")
        delay_raw = self.crcb_delay_var.get().strip()
        delay = int(float(delay_raw)) if delay_raw and chroma in ("normal", "half") else None
        dbfrac_raw = self.dbfrac_var.get().strip()
        dbfrac = None
        if dbfrac_raw:
            dbfrac = float(dbfrac_raw)
            if not 0 < dbfrac <= 1:
                raise ValueError(
                    "Доля искажённых участков для PSNR должна быть в диапазоне (0, 1]."
                )
        gamma = float(self.gamma_var.get().strip() or "2.2")
        dpi = self._number(self.dpi_var, "Плотность сканирования DPI", 0, integer=True, lo=0) or 0
        bw_thr = (
            self._number(
                self.bw_threshold_var, "Порог чёрно-белого", 200, integer=True, lo=0, hi=255
            )
            or 200
        )
        losslevel = (
            self._number(self.bw_losslevel_var, "Сила сжатия JB2", 100, integer=True, lo=0, hi=200)
            or 0
        )
        shade = float(
            self._number(self.shade_var, "Порог серых полутонов", 0.01, lo=0, hi=1) or 0.01
        )
        color = float(
            self._number(self.color_var, "Порог цветных пикселей", 0.01, lo=0, hi=1) or 0.01
        )
        return CodecOptions(
            codec=CODEC_BY_UI.get(self.codec_var.get(), "auto"),
            preset=preset,
            rate_args=rate_args,
            described_rate=described,
            dpi_override=int(dpi),
            gamma=gamma,
            chroma=chroma,
            crcb_delay=delay,
            dbfrac=dbfrac,
            bw_threshold=int(bw_thr),
            bw_losslevel=int(losslevel),
            shade_threshold=shade,
            color_threshold=color,
        )

    def _preview_signature_for(self, base: CodecOptions) -> str:
        return repr((base, self.groups, self.page_groups))

    def _invalidate_preview_cache(self) -> None:
        self._preview_cache.clear()
        self._preview_signature = ""
        self._prefetch_generation += 1
        for future in self._prefetch_futures.values():
            future.cancel()
        self._prefetch_futures = {}
        self._prefetch_signature = ""
        self._prefetch_done_signature = ""
        self._preview_full_pending = False

    def _prefetch_one(
        self,
        generation: int,
        signature: str,
        src: Path,
        opts: CodecOptions,
        tools: dict[str, Path],
    ) -> tuple[int, str, str, CachedPreview | None]:
        try:
            result = render_preview(src, opts, tools)
            if result.error or result.original is None or result.decoded is None:
                return generation, signature, src.name, None
            return generation, signature, src.name, pack_preview(result)
        except Exception:  # noqa: BLE001
            return generation, signature, src.name, None

    def _start_prefetch(self, base_opts: CodecOptions, signature: str) -> None:
        self._prefetch_signature = signature
        self._prefetch_done_signature = ""
        self._prefetch_generation += 1
        generation = self._prefetch_generation
        for future in self._prefetch_futures.values():
            future.cancel()
        self._prefetch_futures = {}
        names = list(self.pages)
        if not names:
            self._prefetch_done_signature = signature
            return
        current = self.preview_page_var.get()
        try:
            center = names.index(current)
        except ValueError:
            center = 0
        order: list[str] = []
        for distance in range(1, len(names) + 1):
            forward = center + distance
            backward = center - distance
            if forward < len(names):
                order.append(names[forward])
            if backward >= 0:
                order.append(names[backward])
        plan = {"groups": self.groups, "pages": self.page_groups}
        for name in order:
            if name in self._preview_cache:
                continue
            src = self.pages.get(name)
            if src is None:
                continue
            try:
                opts = resolve_page_options(base_opts, plan, name)
            except (TypeError, ValueError):
                continue
            future = self.prefetch_executor.submit(
                self._prefetch_one, generation, signature, src, opts, self.tools
            )
            self._prefetch_futures[name] = future
        if self._prefetch_futures:
            self.root.after(180, lambda: self._poll_prefetch(generation))
        else:
            self._prefetch_done_signature = signature

    def _ensure_prefetch(self) -> None:
        if not self._ready or self.tools is None or len(self.pages) < 2:
            return
        try:
            base_opts = self._preview_options()
        except (TypeError, ValueError):
            return
        signature = self._preview_signature_for(base_opts)
        if signature != self._preview_signature:
            return
        if self._prefetch_done_signature == signature:
            return
        if self._prefetch_signature == signature and self._prefetch_futures:
            return
        self._start_prefetch(base_opts, signature)

    def _poll_prefetch(self, generation: int) -> None:
        if generation != self._prefetch_generation:
            return
        pending = False
        for name, future in list(self._prefetch_futures.items()):
            if not future.done():
                pending = True
                continue
            del self._prefetch_futures[name]
            try:
                result_generation, signature, source, cached = future.result()
            except Exception:  # noqa: BLE001
                continue
            if (
                result_generation == self._prefetch_generation
                and signature == self._preview_signature
                and cached is not None
            ):
                self._preview_cache[source] = cached
        if pending:
            self.root.after(150, lambda: self._poll_prefetch(generation))
            return
        self._prefetch_futures = {}
        if self._prefetch_signature == self._preview_signature:
            self._prefetch_done_signature = self._prefetch_signature

    def _request_full_preview(self, zoom: float) -> None:
        if zoom <= 1.01 or not self._preview_is_prefetched or self._preview_full_pending:
            return
        self._launch_preview(force_full=True)

    def _launch_preview(self, force_full: bool = False) -> None:
        self.preview_after = None
        if not self._ready or self.tools is None:
            return
        src = self.pages.get(self.preview_page_var.get())
        if src is None:
            self.preview_status.configure(
                text="Выберите страницу для предпросмотра", text_color=th.YELLOW
            )
            return
        try:
            base_opts = self._preview_options()
            signature = self._preview_signature_for(base_opts)
            opts = resolve_page_options(
                base_opts, {"groups": self.groups, "pages": self.page_groups}, src.name
            )
        except (ValueError, TypeError) as exc:
            self.preview_status.configure(text=f"Проверьте параметры: {exc}", text_color=th.RED)
            return
        if signature != self._preview_signature:
            self._invalidate_preview_cache()
            self._preview_signature = signature
        self.preview_gen += 1
        gen = self.preview_gen
        cached = None if force_full else self._preview_cache.get(src.name)
        if cached is not None:
            self.preview_future = None
            self._preview_full_pending = False
            result = cached if isinstance(cached, PreviewResult) else unpack_preview(cached)
            self._apply_preview(result)
            return
        self._preview_full_pending = force_full
        status_text = (
            "Уточняю детализацию выбранной страницы…"
            if force_full
            else "Кодирую выбранную страницу…"
        )
        self.preview_status.configure(text=status_text, text_color=th.YELLOW)
        self.preview_future = self.preview_executor.submit(render_preview, src, opts, self.tools)
        self.root.after(100, lambda: self._poll_preview(gen))

    def _poll_preview(self, gen: int) -> None:
        fut = self.preview_future
        if gen != self.preview_gen or fut is None:
            return
        if not fut.done():
            self.root.after(100, lambda: self._poll_preview(gen))
            return
        try:
            result: PreviewResult = fut.result()
        except Exception as exc:  # noqa: BLE001
            result = PreviewResult(source="", error=str(exc))
        if not result.error and result.source:
            self._preview_cache[result.source] = result
        self._preview_full_pending = False
        self._apply_preview(result)

    # ----------------------------------------------- zoom / pan preview
    PREVIEW_W = 210
    PREVIEW_H = 318

    def _activate_preview_resize(self) -> None:
        self._preview_layout_ready = True
        self._update_preview_width()

    def _on_root_configure(self, event: Any) -> None:
        if str(getattr(event, "widget", "")) != str(self.root):
            return
        if not self._ready or not hasattr(self, "preview_panel"):
            return
        try:
            from customtkinter.windows.widgets.scaling import ScalingTracker

            scaling = float(ScalingTracker.get_widget_scaling(self.preview_panel))
        except Exception:  # noqa: BLE001
            scaling = 1.0
        self.window_width = max(
            th.WINDOW_MIN[0], int(getattr(event, "width", 0) / max(scaling, 0.1))
        )
        self.window_height = max(
            th.WINDOW_MIN[1], int(getattr(event, "height", 0) / max(scaling, 0.1))
        )
        if self._preview_layout_ready:
            self._update_preview_width()
        self._schedule_group_table_height(180)
        self._schedule_window_size_save()

    def _schedule_window_size_save(self) -> None:
        if self.window_size_after is not None:
            try:
                self.root.after_cancel(self.window_size_after)
            except Exception:  # noqa: BLE001
                pass
        self.window_size_after = self.root.after(800, self._save_window_size)

    def _save_window_size(self) -> None:
        self.window_size_after = None
        if self._ready:
            self._save_user_settings(False)

    def _update_preview_width(self) -> None:
        try:
            from customtkinter.windows.widgets.scaling import ScalingTracker

            scaling = float(ScalingTracker.get_widget_scaling(self.preview_panel))
        except Exception:  # noqa: BLE001
            scaling = 1.0
        logical_width = int(self.root.winfo_width() / max(scaling, 0.1))
        logical_height = int(self.preview_panel.winfo_height() / max(scaling, 0.1))
        target = 470 + int(max(0, logical_width - 1200) * 0.75)
        if target == self._panel_target_w:
            return
        self._panel_target_w = target
        self._apply_preview_geometry(target, logical_height)
        self.preview_panel.configure(width=target)

    def _on_preview_panel_configure(self, event: Any) -> None:
        """Расширить миниатюры вместе с окном, сохраняя место для сведений под ними."""
        if not self._preview_layout_ready:
            return
        try:
            scaling = float(self.preview_panel._get_widget_scaling())
        except Exception:  # noqa: BLE001
            scaling = 1.0
        panel_w = int(getattr(event, "width", 0) / max(scaling, 0.1))
        panel_h = int(getattr(event, "height", 0) / max(scaling, 0.1))
        panel_w = min(panel_w, self._panel_target_w)
        self._apply_preview_geometry(panel_w, panel_h)

    def _apply_preview_geometry(self, panel_w: int, panel_h: int) -> None:
        if (
            self._preview_geometry_busy
            or panel_w < 360
            or panel_h < 360
            or not hasattr(self, "orig_holder")
        ):
            return
        available_w = (panel_w - 54) // 2
        desired_w = max(self.PREVIEW_W, available_w)
        desired_h = int(round(desired_w * self.PREVIEW_H / self.PREVIEW_W))
        max_h = max(self.PREVIEW_H, panel_h - 430)
        new_h = min(desired_h, max_h)
        new_w = max(self.PREVIEW_W, int(round(new_h * self.PREVIEW_W / self.PREVIEW_H)))
        layout_changed = (new_w, new_h) != self._preview_layout
        wrap = max(300, panel_w - 64)
        wrap_changed = wrap != self._preview_hint_wrap
        if not layout_changed and not wrap_changed:
            return
        self._preview_geometry_busy = True
        try:
            if wrap_changed:
                self._preview_hint_wrap = wrap
                self.estimate_hint.configure(wraplength=wrap)
            if layout_changed:
                self.preview_w, self.preview_h = new_w, new_h
                self._preview_layout = (new_w, new_h)
                for holder in (self.orig_holder, self.dec_holder):
                    holder.configure(width=new_w, height=new_h)
                self.v_scroll.configure(height=new_h)
                self.h_scroll.configure(width=2 * new_w + 4)
                if self.full_original is not None and self.full_decoded is not None:
                    self._render_zoom()
        finally:
            self._preview_geometry_busy = False

    def _zoom_factor(self) -> float:
        try:
            return max(1.0, min(16.0, float(self.zoom_var.get())))
        except (tk.TclError, ValueError):
            return 1.0

    def _clamped_center(self, zoom: float) -> tuple[float, float, float]:
        """Центр видимого окна в пикселях исходника и масштаб px исходника → px экрана."""
        if self.full_original is None:
            return 0.0, 0.0, 1.0
        w, h = self.full_original.size
        base = min(self.preview_w / w, self.preview_h / h)
        pixel_scale = base * zoom
        visible_w = self.preview_w / pixel_scale
        visible_h = self.preview_h / pixel_scale
        cx = self.preview_cx * w
        cy = self.preview_cy * h
        if visible_w < w:
            cx = max(visible_w / 2, min(w - visible_w / 2, cx))
        else:
            cx = w / 2
        if visible_h < h:
            cy = max(visible_h / 2, min(h - visible_h / 2, cy))
        else:
            cy = h / 2
        return cx, cy, pixel_scale

    def _render_zoom(self) -> None:
        if self.full_original is None or self.full_decoded is None:
            return
        from PIL import Image

        zoom = self._zoom_factor()
        w, h = self.full_original.size
        cx, cy, pixel_scale = self._clamped_center(zoom)
        self.preview_cx = cx / w
        self.preview_cy = cy / h
        visible_w = self.preview_w / pixel_scale
        visible_h = self.preview_h / pixel_scale
        left, top = cx - visible_w / 2, cy - visible_h / 2
        right, bottom = cx + visible_w / 2, cy + visible_h / 2
        ix0, iy0 = max(0, int(math.floor(left))), max(0, int(math.floor(top)))
        ix1, iy1 = min(w, int(math.ceil(right))), min(h, int(math.ceil(bottom)))
        dx0, dy0 = (ix0 - left) * pixel_scale, (iy0 - top) * pixel_scale
        dw = max(1, min(self.preview_w, int(round((ix1 - ix0) * pixel_scale))))
        dh = max(1, min(self.preview_h, int(round((iy1 - iy0) * pixel_scale))))
        for img, attr, holder in (
            (self.full_original, "_img_original", self.orig_holder),
            (self.full_decoded, "_img_decoded", self.dec_holder),
        ):
            canvas = Image.new("RGB", (self.preview_w, self.preview_h), "#081221")
            crop = img.crop((ix0, iy0, ix1, iy1)).resize((dw, dh), Image.Resampling.LANCZOS)
            canvas.paste(crop, (max(0, int(round(dx0))), max(0, int(round(dy0)))))
            image = ctk.CTkImage(
                light_image=canvas, dark_image=canvas, size=(self.preview_w, self.preview_h)
            )
            setattr(self, attr, image)
            holder.configure(image=image, text="")
        base = min(self.preview_w / w, self.preview_h / h)
        native = base * zoom * 100
        if zoom <= 1.01:
            self.zoom_caption.configure(text=f"1.0× · вся страница · {native:.0f}%")
        else:
            self.zoom_caption.configure(text=f"{zoom:.1f}× · {native:.0f}% оригинала")
        self._update_scrollbars(zoom)

    def _update_scrollbars(self, zoom: float) -> None:
        """Полосы прокрутки показывают долю страницы, видимую при данном масштабе."""
        if self.full_original is None:
            return
        w, h = self.full_original.size
        cx, cy, pixel_scale = self._clamped_center(zoom)
        visible_w = self.preview_w / pixel_scale
        visible_h = self.preview_h / pixel_scale
        if visible_w < w - 1e-6:
            left = max(0.0, min(w - visible_w, cx - visible_w / 2))
            self.h_scroll.configure(button_color="#3b5b8c")
            self.h_scroll.set(left / w, (left + visible_w) / w)
        else:
            self.h_scroll.set(0.0, 1.0)
            self.h_scroll.configure(button_color="#26364d")
        if visible_h < h - 1e-6:
            top = max(0.0, min(h - visible_h, cy - visible_h / 2))
            self.v_scroll.configure(button_color="#3b5b8c")
            self.v_scroll.set(top / h, (top + visible_h) / h)
        else:
            self.v_scroll.set(0.0, 1.0)
            self.v_scroll.configure(button_color="#26364d")

    def _on_h_scroll(self, *args: Any) -> None:
        self._handle_scroll("h", args)

    def _on_v_scroll(self, *args: Any) -> None:
        self._handle_scroll("v", args)

    def _handle_scroll(self, axis: str, args: tuple[Any, ...]) -> None:
        if self.full_original is None or not args:
            return
        zoom = self._zoom_factor()
        w, h = self.full_original.size
        cx, cy, pixel_scale = self._clamped_center(zoom)
        visible_w = self.preview_w / pixel_scale
        visible_h = self.preview_h / pixel_scale
        action = str(args[0])
        amount = float(args[1]) if len(args) > 1 else 0.0
        if axis == "h":
            if visible_w >= w - 1e-6:
                return
            current = max(0.0, min(w - visible_w, cx - visible_w / 2))
            if action == "moveto":
                left = amount * w
            elif action == "scroll":
                left = current + amount * visible_w * 0.12
            else:
                return
            left = max(0.0, min(w - visible_w, left))
            self.preview_cx = (left + visible_w / 2) / w
        else:
            if visible_h >= h - 1e-6:
                return
            current = max(0.0, min(h - visible_h, cy - visible_h / 2))
            if action == "moveto":
                top = amount * h
            elif action == "scroll":
                top = current + amount * visible_h * 0.12
            else:
                return
            top = max(0.0, min(h - visible_h, top))
            self.preview_cy = (top + visible_h / 2) / h
        self._render_zoom()

    def _on_zoom_slider(self, value: float) -> None:
        self.preview_zoom = max(1.0, min(16.0, float(value)))
        self._request_full_preview(self.preview_zoom)
        self._render_zoom()

    def _reset_zoom(self) -> None:
        self.zoom_var.set(1.0)
        self.preview_zoom = 1.0
        self.preview_cx = self.preview_cy = 0.5
        self._render_zoom()

    def _zoom_widget_xy(self, event: Any) -> tuple[int, int]:
        x = getattr(event, "x", self.preview_w // 2)
        y = getattr(event, "y", self.preview_h // 2)
        # CTkLabel может отдавать координаты внутреннего Canvas меньше картинки
        x = max(0, min(self.preview_w - 1, int(x)))
        y = max(0, min(self.preview_h - 1, int(y)))
        return x, y

    def _zoom_wheel(self, event: Any) -> str:
        if self.full_original is None:
            return "break"
        x, y = self._zoom_widget_xy(event)
        old_zoom = self._zoom_factor()
        delta = int(getattr(event, "delta", 0) or 0)
        new_zoom = max(1.0, min(16.0, old_zoom * (1.15 ** (delta / 120.0))))
        if abs(new_zoom - old_zoom) < 1e-4:
            return "break"
        w, h = self.full_original.size
        _, _, old_ps = self._clamped_center(old_zoom)
        cx, cy, _ = self._clamped_center(old_zoom)
        base = min(self.preview_w / w, self.preview_h / h)
        new_ps = base * new_zoom
        src_x = cx + (x - self.preview_w / 2) / old_ps
        src_y = cy + (y - self.preview_h / 2) / old_ps
        new_cx = src_x - (x - self.preview_w / 2) / new_ps
        new_cy = src_y - (y - self.preview_h / 2) / new_ps
        self.preview_cx = max(0.0, min(1.0, new_cx / w))
        self.preview_cy = max(0.0, min(1.0, new_cy / h))
        self.zoom_var.set(new_zoom)
        self.preview_zoom = new_zoom
        self._request_full_preview(new_zoom)
        self._render_zoom()
        return "break"

    def _zoom_press(self, event: Any) -> None:
        if self.full_original is None:
            return
        x, y = self._zoom_widget_xy(event)
        self._zoom_drag = (x, y, self.preview_cx, self.preview_cy)
        self._render_zoom()

    def _zoom_motion(self, event: Any) -> None:
        if self._zoom_drag is None or self.full_original is None:
            return
        start_x, start_y, start_cx, start_cy = self._zoom_drag
        x, y = self._zoom_widget_xy(event)
        w, h = self.full_original.size
        zoom = self._zoom_factor()
        base = min(self.preview_w / w, self.preview_h / h)
        pixel_scale = base * zoom
        new_cx = start_cx * w - (x - start_x) / pixel_scale
        new_cy = start_cy * h - (y - start_y) / pixel_scale
        self.preview_cx = max(0.0, min(1.0, new_cx / w))
        self.preview_cy = max(0.0, min(1.0, new_cy / h))
        self._render_zoom()

    def _zoom_release(self, _event: Any) -> None:
        self._zoom_drag = None

    def _apply_preview(self, res: PreviewResult) -> None:
        if res.error:
            self.preview_status.configure(
                text=f"Ошибка предпросмотра: {res.error}", text_color=th.RED
            )
            return
        self._preview_is_prefetched = res.prefetched
        self.full_original = res.original
        self.full_decoded = res.decoded
        if res.source != self._last_preview_source:
            self._last_preview_source = res.source
            self.preview_cx = self.preview_cy = 0.5
            self.zoom_var.set(1.0)
            self.preview_zoom = 1.0
        self._render_zoom()
        codec_name = "чёрно-белый JB2 (cjb2)" if res.codec == "jb2" else "цветной IW44 (c44)"
        self.preview_codec_label.configure(text=f"Кодек страницы: {codec_name}")
        features = {
            "color_fill": res.color_fill,
            "color_present": 1.0 if res.color_present else 0.0,
        }
        self.color_features[res.source] = features
        if hasattr(self, "group_table") and self.group_table.exists(res.source):
            self.group_table.set(res.source, "color", self._color_cell(res.source))
        percent_text = self._format_color_percent(res.color_fill * 100.0)
        if res.color_present:
            self.preview_color_label.configure(
                text=f"◆ Цветные фрагменты: {percent_text}",
                text_color="#f472b6",
            )
        else:
            self.preview_color_label.configure(
                text=f"◇ Цветные фрагменты: {percent_text}",
                text_color=th.MUTED,
            )
        self.preview_size_label.configure(
            text=f"Размер этой страницы: {res.page_bytes / 1024:.1f} КБ ({res.page_bytes:,} байт) — точно"
        )
        if res.codec == "jb2":
            self.preview_psnr_label.configure(
                text=f"Точность: PSNR {res.psnr:.2f} дБ (для ч/б важнее визуальное сравнение справа)"
            )
        else:
            self.preview_psnr_label.configure(
                text=f"Точность: PSNR {res.psnr:.2f} дБ (больше — точнее)"
            )
        src = self.pages.get(self.preview_page_var.get())
        input_path = Path(self.input_var.get().strip())
        if input_path.is_file():
            self.total_label.configure(
                text=f"Размер итогового файла: ≈ {res.page_bytes / 1024:.1f} КБ",
                text_color=th.GREEN,
            )
            self.estimate_hint.configure(
                text="Одна страница: размер взят из реального закодированного файла — точность 100%. "
                f"Время пробного кодирования {res.seconds:.2f} с."
            )
        else:
            model = find_model(self.models, input_path)
            est, method = estimate_total(
                model, res.source if src is None else src.name, res.codec, res.page_bytes
            )
            if est is not None:
                self.total_label.configure(
                    text=f"Потенциальный размер книги: ≈ {est / 1048576:.2f} МБ",
                    text_color=th.GREEN,
                )
                basis = (
                    f"калибровка по {len(model['files'])} страницам этого скана" if model else ""
                )
                self.estimate_hint.configure(
                    text=f"Оценка: {method}; {basis}. Для одной страницы размер точный (100%); "
                    f"калиброванная оценка всей книги — в пределах 10%. Время расчёта {res.seconds:.2f} с."
                )
            else:
                self.total_label.configure(
                    text="Потенциальный размер: выполните полный прогон", text_color=th.YELLOW
                )
                self.estimate_hint.configure(
                    text="Для этой папки ещё нет калибровки размеров. Размер выбранной страницы точен; "
                    f"после первого полного кодирования оценка всей книги станет доступна. Время {res.seconds:.2f} с."
                )
        if res.prefetched:
            self.preview_status.configure(
                text="Предпросмотр из предварительного кэша · готов", text_color=th.GREEN
            )
        else:
            self.preview_status.configure(
                text=f"Предпросмотр обновлён за {res.seconds:.2f} с", text_color=th.GREEN
            )
        self._ensure_prefetch()

    # --------------------------------------------------------------- launch
    def _validate_common(self) -> None:
        inp = Path(self.input_var.get().strip())
        if not inp.exists():
            raise ValueError(f"Не найден путь с исходниками: {inp}")
        if not self.output_var.get().strip():
            raise ValueError("Укажите путь итогового .djvu")
        self._number(self.workers_var, "Число потоков", 0, integer=True, lo=0)
        self._number(self.limit_var, "Число первых страниц", 0, integer=True, lo=0)

    def _build_worker_args(self) -> list[str]:
        self._validate_common()
        self._refresh_output_path()
        inp = Path(self.input_var.get().strip())
        out = Path(self.output_var.get().strip())
        if out.suffix.lower() != ".djvu":
            out = out.with_suffix(".djvu")
            self.output_var.set(str(out))
        args = [str(inp), "--output", str(out)]
        codec = CODEC_BY_UI.get(self.codec_var.get(), "auto")
        args += ["--codec", codec]
        mode = self._rate_key()
        preset = PRESET_BY_UI.get(self.preset_var.get(), "balanced")
        if mode == "slice":
            if preset == "custom":
                args += ["--preset", "custom", "--slice", str(int(round(self.slice_var.get())))]
            else:
                args += ["--preset", preset]
        else:
            alt = self.alt_var.get().strip()
            if not alt:
                raise ValueError(
                    "На вкладке «Тонкая настройка» заполните значение выбранного способа качества."
                )
            args += ["--preset", "custom", f"--{mode}", alt]
        opts = self._preview_options()
        args += ["--chroma", opts.chroma, "--gamma", str(opts.gamma)]
        if opts.crcb_delay is not None:
            args += ["--crcb-delay", str(opts.crcb_delay)]
        if opts.dpi_override:
            args += ["--dpi", str(opts.dpi_override)]
        if opts.dbfrac is not None:
            args += ["--dbfrac", str(opts.dbfrac)]
        args += [
            "--bw-threshold",
            str(opts.bw_threshold),
            "--bw-losslevel",
            str(opts.bw_losslevel),
            "--shade-threshold",
            str(opts.shade_threshold),
            "--color-threshold",
            str(opts.color_threshold),
        ]
        if self.ocr_var.get():
            args += ["--ocr", "--ocr-lang", OCR_LANG_BY_UI.get(self.ocr_lang_var.get(), "rus+eng")]
        workers = int(float(self.workers_var.get() or 0))
        limit = int(float(self.limit_var.get() or 0))
        if workers > 0:
            args += ["--workers", str(workers)]
        if limit > 0:
            args += ["--limit", str(limit)]
        if self.overwrite_var.get():
            args.append("--overwrite")
        if self.cleanup_var.get():
            args.append("--cleanup-pages")
        assigned = {name: gid for name, gid in self.page_groups.items() if gid in self.groups}
        if self.groups and assigned:
            plan = {
                "groups": copy.deepcopy(self.groups),
                "pages": {
                    name: gid
                    for name, gid in assigned.items()
                    if (self.pages and name in self.pages)
                },
            }
            try:
                ACTIVE_PLAN_PATH.parent.mkdir(parents=True, exist_ok=True)
                ACTIVE_PLAN_PATH.write_text(
                    json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except OSError as exc:
                raise ValueError(f"Не удалось сохранить план групп: {exc}") from exc
            args += ["--plan", str(ACTIVE_PLAN_PATH)]
        return args

    def _set_status(self, text: str, color: str = "#dbeafe") -> None:
        self.status_label.configure(text=text, text_color=color)

    def _start(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        self._save_user_settings(False)
        self._set_log_text("")
        self._last_error_note = ""
        try:
            args = self._build_worker_args()
        except (ValueError, TypeError) as exc:
            self._append_log("ОШИБКА ПРОВЕРКИ ПАРАМЕТРОВ ЗАПУСКА:")
            for line in format_exception_block(exc):
                self._append_log(line)
            self._set_status("Параметры запуска не приняты", th.RED)
            if not self.silent:
                messagebox.showwarning(
                    "Проверьте параметры", "Подробности — на вкладке «Журнал».", parent=self.root
                )
            return
        output = Path(args[args.index("--output") + 1])
        if output.exists() and not self.overwrite_var.get():
            if not messagebox.askyesno(
                "Файл уже существует", f"{output}\n\nПерезаписать этот файл?", parent=self.root
            ):
                return
            self.overwrite_var.set(True)
            args.append("--overwrite")
        self._last_output = output
        self._cancelled = False
        self.progress.set(0.0)
        self._set_status("Запуск…", "#93c5fd")
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
            exe = exe.with_name("python.exe")
        cmd = [str(exe), "-m", WORKER_MODULE, *args]
        self._append_log("▶ Команда:")
        self._append_log(subprocess.list2cmdline(cmd))
        self._append_log("")
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(SCRIPT_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=flags,
            )
        except Exception as exc:  # noqa: BLE001
            self.proc = None
            self._set_status("Не удалось запустить процесс", th.RED)
            self._append_log("ОШИБКА ЗАПУСКА ПРОЦЕССА ОБРАБОТКИ:")
            for line in format_exception_block(exc):
                self._append_log(line)
            return
        self.q = queue.Queue()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.tabview.set("  Журнал  ")
        proc = self.proc

        def reader() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    self.q.put(("line", line.rstrip("\r\n")))  # type: ignore[union-attr]
            finally:
                self.q.put(("done", proc.wait()))  # type: ignore[union-attr]

        threading.Thread(target=reader, daemon=True).start()
        self.root.after(120, self._poll)

    def _poll(self) -> None:
        if self.q is None:
            return
        finished = False
        while True:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                self._handle_line(str(payload))
            elif kind == "done":
                self._finish(int(payload))
                finished = True
                break
        if not finished and self.proc is not None:
            self.root.after(120, self._poll)

    def _handle_line(self, line: str) -> None:
        match = re.match(r"^\s*\[\s*(\d+)\s*/\s*(\d+)\s*\]", line)
        if match:
            self._append_page_progress(line)
            done_i, total_i = int(match.group(1)), int(match.group(2))
            self.progress.set(min(1.0, done_i / max(total_i, 1)))
            self._set_status(f"Кодирование: {done_i} из {total_i}…", "#93c5fd")
        else:
            self._append_log(line)
            if line.strip().startswith(("Проверка djvused", "Многстраничный DjVu")):
                self._set_status("Сборка и проверка…", "#93c5fd")

    def _finish(self, code: int) -> None:
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        out = self._last_output
        if self._cancelled:
            self._set_status("Остановлено пользователем", th.YELLOW)
            self._append_log(f"=== Остановлено (код {code}) ===")
            self.proc = None
            return
        if code == 0:
            self.progress.set(1.0)
            self._append_log("=== Готово: код 0 ===")
            if out and out.exists():
                size = out.stat().st_size
                self._set_status(f"Готово: {out.name} · {size / 1048576:.2f} МиБ", th.GREEN)
                self._reload_models()
                self._schedule_preview(50)
                if not self.silent:
                    messagebox.showinfo(
                        "DjVu готов", f"{out}\n\nРазмер: {size / 1048576:.2f} МиБ", parent=self.root
                    )
        else:
            self._set_status(
                f"Ошибка обработки: процесс завершился с кодом {code}; подробности в журнале",
                th.RED,
            )
            self._append_log(f"=== Процесс завершился с кодом {code}. Подробности выше. ===")
            if not self.silent:
                detail = self._last_error_note or "Причина не была записана обработчиком."
                messagebox.showerror(
                    "Ошибка кодирования",
                    f"{detail}\n\nПолное описание — на вкладке «Журнал».",
                    parent=self.root,
                )
        self.proc = None

    def _stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        self._cancelled = True
        self._set_status("Останавливаю…", th.YELLOW)
        self.stop_btn.configure(state="disabled")
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                self.proc.terminate()
        except Exception:  # noqa: BLE001
            pass

    def _load_tools(self) -> None:
        try:
            self.tools = find_djvulibre()
        except Exception as exc:  # noqa: BLE001
            self.tools = None
            self._set_status(f"Не найден движок кодирования DjVuLibre: {exc}", th.RED)
            if hasattr(self, "log"):
                for line in format_exception_block(
                    exc, headline="ОШИБКА ПОИСКА ВСТРОЕННОГО DJVULIBRE:"
                ):
                    self._append_log(line)

    def _clear_page_table(self) -> None:
        if not hasattr(self, "page_table"):
            return
        rows = self.page_table.get_children()
        if rows:
            self.page_table.delete(*rows)
        self.log_caption_label.configure(text="Обработка страниц: ожидание запуска")

    def _append_page_progress(self, line: str) -> None:
        match = re.match(r"^\s*\[\s*(\d+)\s*/\s*(\d+)\s*\]\s+(.+?)\s+(ОШИБКА:\s*.+|→\s+.+)$", line)
        if not match:
            self._append_log(line)
            return
        number, total = int(match.group(1)), int(match.group(2))
        page_name, detail = match.group(3).strip(), match.group(4).strip()
        page_number = number
        status, codec, size, duration = "Готово", "—", "—", "—"
        tags: tuple[str, ...] = ()
        if detail.startswith("ОШИБКА:"):
            status = detail
            tags = ("error",)
            self._append_log(line)
        else:
            parsed = re.search(r"\[([^\]]+)\]\s+([\d.,]+)\s+КБ\s+([\d.,]+)\s+с", detail)
            if parsed:
                codec = parsed.group(1).upper()
                size = f"{parsed.group(2)} КБ"
                duration = f"{parsed.group(3)} с"
            page_match = re.search(r"page_(\d+)\.djvu", detail)
            if page_match:
                page_number = int(page_match.group(1))
        if page_number == number and self.pages:
            for index, path in enumerate(self.pages.values(), 1):
                if path.name == page_name:
                    page_number = index
                    break
        self.page_table.insert(
            "",
            "end",
            values=(page_number, page_name, status, codec, size, duration),
            tags=tags,
        )
        last = self.page_table.get_children()[-1]
        self.page_table.see(last)
        self.log_caption_label.configure(text=f"Обработка страниц: {number} из {total}")

    def _set_log_text(self, text: str) -> None:
        if not text:
            self._clear_page_table()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        if text:
            self.log.insert("end", text)
        self.log.configure(state="disabled")

    def _append_log(self, text: str) -> None:
        if not self._last_error_note:
            for raw in text.splitlines():
                stripped = raw.strip()
                if stripped.startswith(("ОШИБКА", "ОШИБКИ", "КРИТИЧЕСКАЯ ОШИБКА")):
                    self._last_error_note = stripped[:500]
                    break
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _open_result_folder(self) -> None:
        self._refresh_output_path()
        folder = Path(self.output_var.get()).parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showwarning("Не удалось открыть папку", str(exc), parent=self.root)
            return
        planned = Path(self.output_var.get())
        reveal: Path | None = None
        if self._last_output and self._last_output.is_file():
            try:
                if self._last_output.resolve().parent == folder.resolve():
                    reveal = self._last_output.resolve()
            except OSError:
                reveal = None
        if reveal is None and planned.is_file():
            reveal = planned
        if reveal is None:
            try:
                books = [
                    item
                    for item in folder.iterdir()
                    if item.is_file() and item.suffix.lower() == ".djvu"
                ]
                if books:
                    reveal = max(books, key=lambda item: item.stat().st_mtime)
            except OSError:
                reveal = None
        try:
            if os.name == "nt":
                if reveal is not None:
                    command = f'explorer.exe /select,"{os.path.normpath(str(reveal))}"'
                    subprocess.Popen(
                        command,
                        close_fds=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                else:
                    subprocess.Popen(
                        ["explorer.exe", os.path.normpath(str(folder))],
                        close_fds=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
            else:
                subprocess.Popen(
                    ["xdg-open", str(folder)],
                    close_fds=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("Не удалось открыть папку", str(exc), parent=self.root)

    def _on_close(self) -> None:
        self._save_user_settings(False)
        if self.proc is not None and self.proc.poll() is None:
            if not messagebox.askyesno(
                "Идёт кодирование", "Остановить процесс и закрыть окно?", parent=self.root
            ):
                return
            self._stop()
            self.root.after(350, self.root.destroy)
            return
        try:
            self.preview_executor.shutdown(wait=False, cancel_futures=True)
            self.prefetch_executor.shutdown(wait=False, cancel_futures=True)
            self.autotune_executor.shutdown(wait=False, cancel_futures=True)
            self.color_executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
        self.root.destroy()


def launch() -> int:
    """Открыть тёмное окно (Python 3.14 + CustomTkinter)."""
    if ctk is None:
        sys.stderr.write(
            f"Не установлен CustomTkinter: python -m pip install customtkinter\n{_CTK_ERROR}\n"
        )
        return 2
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")
    root = ctk.CTk(fg_color=th.BG)
    DjvuGui(root)
    root.mainloop()
    return 0
