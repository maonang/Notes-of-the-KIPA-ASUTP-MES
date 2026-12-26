#!/usr/bin/env python3
"""Тёмное Windows-окно для создания DjVu — запуск из PyCharm через Python 3.14.

Модули интерфейса находятся в пакете ``data.gui``:
    gui/theme.py  — тёмная палитра и шрифты;
    gui/app.py    — главное окно, вкладки, настройки, журнал;
    gui/preview.py — динамический предпросмотр страницы и оценка размера.
"""

from __future__ import annotations

from data.gui.app import launch

if __name__ == "__main__":
    raise SystemExit(launch())
