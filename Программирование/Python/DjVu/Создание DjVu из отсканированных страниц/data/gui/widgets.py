"""Виджеты прокрутки и всплывающих подсказок для окна CustomTkinter."""

from __future__ import annotations

import tkinter as tk
from typing import Any

import customtkinter as ctk

from . import theme as th


class StableCTkScrollbar(ctk.CTkScrollbar):
    """Полоса прокрутки, которая удерживает бегунок под курсором.

    Нажатие запоминает исходное положение, а движение бегунка отсчитывается от
    смещения мыши. Пиксельные координаты Canvas и увеличенная длина бегунка
    пересчитываются в долю прокручиваемого содержимого, поэтому позиция остаётся
    непрерывной при любом масштабе дисплея.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._dragging = False
        self._press_norm = 0.0
        self._press_display_start = 0.0
        self._display_length = 0.0
        self._actual_length = 0.0
        super().__init__(*args, **kwargs)

    def _create_bindings(self, sequence: str | None = None) -> None:
        """Привязать захват, перемещение и отпускание бегунка к методам класса."""
        if sequence is None:
            self._canvas.bind("<ButtonPress-1>", self._stable_press)
        if sequence is None or sequence == "<ButtonRelease-1>":
            self._canvas.bind("<ButtonRelease-1>", self._stable_release)
        if sequence is None or sequence == "<Enter>":
            self._canvas.bind("<Enter>", self._on_enter)
        if sequence is None or sequence == "<Leave>":
            self._canvas.bind("<Leave>", self._on_leave)
        if sequence is None or sequence == "<B1-Motion>":
            self._canvas.bind("<B1-Motion>", self._stable_mouse_move)
        if sequence is None or sequence == "<MouseWheel>":
            self._canvas.bind("<MouseWheel>", self._mouse_scroll_event)

    def _pixel_length(self) -> int:
        if self._orientation == "vertical":
            return max(1, int(self._canvas.winfo_height()))
        return max(1, int(self._canvas.winfo_width()))

    def _position(self, event: Any) -> float:
        raw = event.y if self._orientation == "vertical" else event.x
        return max(0.0, min(1.0, float(raw) / self._pixel_length()))

    def _stable_press(self, event: Any) -> str:
        display_start, display_end = self._get_scrollbar_values_for_minimum_pixel_size()
        self._press_norm = self._position(event)
        self._press_display_start = display_start
        self._display_length = max(0.0, display_end - display_start)
        self._actual_length = max(0.0, self._end_value - self._start_value)
        self._dragging = True
        return "break"

    def _stable_mouse_move(self, event: Any) -> str:
        if not self._dragging:
            return "break"
        delta = self._position(event) - self._press_norm
        max_display = max(0.0, 1.0 - self._display_length)
        new_display = max(0.0, min(max_display, self._press_display_start + delta))
        if max_display <= 1e-9:
            new_actual = 0.0
        else:
            new_actual = new_display / max_display * max(0.0, 1.0 - self._actual_length)
        self._start_value = new_actual
        self._end_value = min(1.0, new_actual + self._actual_length)
        self._draw()
        if self._command is not None:
            self._command("moveto", self._start_value)
        return "break"

    def _stable_release(self, _event: Any) -> str:
        self._dragging = False
        return "break"


def replace_scrollbar(frame: Any) -> StableCTkScrollbar:
    """Установить полосу с плавным захватом бегунка в CTkScrollableFrame."""
    old = frame._scrollbar
    parent = old.master
    command = old._command
    orientation = old._orientation
    grid_info = old.grid_info()
    colors = {
        "fg_color": old._fg_color,
        "button_color": old._button_color,
        "button_hover_color": old._button_hover_color,
    }
    # Отложенный yscrollcommand не должен обратиться к разрушенному виджету,
    # поэтому сначала снимаем связь canvas со старой полосой.
    if orientation == "vertical":
        frame._parent_canvas.configure(yscrollcommand="")
    else:
        frame._parent_canvas.configure(xscrollcommand="")
    old.destroy()
    new = StableCTkScrollbar(
        parent,
        orientation=orientation,
        command=command,
        width=old._desired_width,
        height=old._desired_height,
        **colors,
    )
    kwargs = {
        key: value
        for key, value in grid_info.items()
        if key in ("row", "column", "rowspan", "columnspan", "sticky", "padx", "pady")
    }
    new.grid(**kwargs)
    frame._scrollbar = new
    if orientation == "vertical":
        frame._parent_canvas.configure(yscrollcommand=new.set)
    else:
        frame._parent_canvas.configure(xscrollcommand=new.set)
    return new


class Tooltip:
    """Тёмная всплывающая подсказка для одного или нескольких виджетов."""

    TIP_BG = "#243b55"
    TIP_BORDER = "#547aa5"

    def __init__(self, widgets: Any, text: str = "", delay: int = 380, font: Any = None) -> None:
        self.widgets = list(widgets) if isinstance(widgets, (list, tuple)) else [widgets]
        self.text = text
        self.delay = delay
        self.font = font or ctk.CTkFont(family="Segoe UI", size=13)
        self._after_id: str | None = None
        self._hide_id: str | None = None
        self._window: tk.Toplevel | None = None
        self._label: tk.Label | None = None
        targets: list[Any] = []
        for widget in self.widgets:
            subtargets: list[Any] = []
            for attr in ("_canvas", "_entry", "_label", "_text_label"):
                sub = getattr(widget, attr, None)
                if sub is not None and callable(getattr(sub, "bind", None)):
                    if all(sub is not item for item in subtargets):
                        subtargets.append(sub)
            if not subtargets:
                subtargets = [widget]
            for target in subtargets:
                if all(target is not item for item in targets):
                    targets.append(target)
        for target in targets:
            target.bind("<Enter>", self._on_enter, add="+")
            target.bind("<Leave>", self._on_leave, add="+")
            target.bind("<ButtonPress>", self._on_click, add="+")
        self.targets = targets

    def set_text(self, text: str) -> None:
        self.text = text
        if self._label is not None and self._window is not None:
            try:
                self._label.configure(text=text)
            except tk.TclError:
                pass

    def configure(self, text: str | None = None, **_kwargs: Any) -> None:
        if text is not None:
            self.set_text(text)

    def _cancel_pending(self) -> None:
        if self._after_id is not None:
            try:
                self.widgets[0].after_cancel(self._after_id)
            except (tk.TclError, AttributeError):
                pass
            self._after_id = None
        if self._hide_id is not None:
            try:
                self.widgets[0].after_cancel(self._hide_id)
            except (tk.TclError, AttributeError):
                pass
            self._hide_id = None

    def _on_enter(self, _event: Any = None) -> None:
        if not self.text:
            return
        self._cancel_pending()
        self._after_id = self.widgets[0].after(self.delay, self._show)

    def _on_leave(self, _event: Any = None) -> None:
        if self._after_id is not None:
            self._cancel_pending()
        if self._window is not None:
            self._hide_id = self.widgets[0].after(110, self._hide)

    def _on_click(self, _event: Any = None) -> None:
        self._hide()

    def _scaled_value(self, value: float) -> int:
        for widget in self.widgets:
            scaler = getattr(widget, "_apply_widget_scaling", None)
            if callable(scaler):
                return int(round(scaler(value)))
        try:
            factor = ctk.ScalingTracker.get_widget_scaling(self.widgets[0])
            return int(round(value * factor))
        except Exception:  # noqa: BLE001
            return int(round(value))

    def _scaled_font(self) -> Any:
        for widget in self.widgets:
            scaler = getattr(widget, "_apply_font_scaling", None)
            if callable(scaler):
                try:
                    return scaler(self.font)
                except Exception:  # noqa: BLE001
                    break
        try:
            factor = ctk.ScalingTracker.get_widget_scaling(self.widgets[0])
            if isinstance(self.font, ctk.CTkFont):
                return self.font.create_scaled_tuple(factor)
        except Exception:  # noqa: BLE001
            pass
        return self.font

    def _show(self) -> None:
        self._after_id = None
        if not self.text or self._window is not None:
            return
        try:
            tip = tk.Toplevel(self.widgets[0])
            tip.wm_overrideredirect(True)
            tip.wm_attributes("-topmost", True)
            tip.configure(bg=self.TIP_BORDER)
            label = tk.Label(
                tip,
                text=self.text,
                justify="left",
                anchor="nw",
                bg=self.TIP_BG,
                fg=th.TEXT,
                font=self._scaled_font(),
                wraplength=self._scaled_value(460),
                padx=self._scaled_value(12),
                pady=self._scaled_value(9),
            )
            label.pack(padx=1, pady=1)
            tip.update_idletasks()
            x = self.widgets[0].winfo_pointerx() + 14
            y = self.widgets[0].winfo_pointery() + 18
            width, height = tip.winfo_reqwidth(), tip.winfo_reqheight()
            screen_w, screen_h = tip.winfo_screenwidth(), tip.winfo_screenheight()
            if x + width > screen_w - 8:
                x = max(8, screen_w - width - 8)
            if y + height > screen_h - 8:
                y = max(8, y - height - 34)
            tip.wm_geometry(f"+{x}+{y}")
            self._window = tip
            self._label = label
        except tk.TclError:
            self._window = None
            self._label = None

    def _hide(self) -> None:
        self._hide_id = None
        if self._window is not None:
            try:
                self._window.destroy()
            except tk.TclError:
                pass
            self._window = None
            self._label = None
