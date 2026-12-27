"""Понятные описания ошибок обработчика и вложенных причин."""

from __future__ import annotations

import subprocess
from types import TracebackType
from typing import Any


class BookError(RuntimeError):
    """Ошибка обработки книги, предназначенная для журнала программы."""


class StageError(BookError):
    """Ошибка отдельного этапа обработки страницы с исходным исключением."""

    def __init__(self, stage: str, detail: str = "") -> None:
        self.stage = stage
        self.detail = detail
        message = f"Этап «{stage}»"
        if detail:
            message += f" ({detail})"
        super().__init__(message)


def _command_text(command: Any) -> str:
    if isinstance(command, (list, tuple)):
        return " ".join(str(part) for part in command)
    return str(command)


def describe_exception(exc: BaseException) -> str:
    """Собрать тип, сообщение и цепочку причин в одну строку журнала."""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(parts) < 8:
        seen.add(id(current))
        if isinstance(current, subprocess.TimeoutExpired):
            text = f"TimeoutExpired: ожидание превысило {current.timeout} с"
            if current.cmd:
                text += f"; команда: {_command_text(current.cmd)}"
        elif isinstance(current, OSError):
            text = f"{type(current).__name__}: {current.strerror or current}"
            if current.filename:
                text += f"; путь: {current.filename}"
            if getattr(current, "winerror", None):
                text += f"; код Windows: {current.winerror}"
        else:
            message = str(current).strip() or "текст исключения отсутствует"
            text = f"{type(current).__name__}: {message}"
        parts.append(text)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    if len(parts) == 1:
        return parts[0]
    return parts[0] + " ← " + " ← ".join(parts[1:])


def _frame_summary(tb: TracebackType | None, limit: int = 5) -> str:
    frames: list[str] = []
    while tb is not None:
        code = tb.tb_frame.f_code
        frames.append(f"{code.co_filename.split(chr(92))[-1]}:{tb.tb_lineno} {code.co_name}")
        tb = tb.tb_next
    return " → ".join(frames[-limit:])


def format_exception_block(exc: BaseException, headline: str = "") -> list[str]:
    """Подробный блок для журнала: где произошло, что случилось и почему."""
    lines: list[str] = []
    if headline:
        lines.append(headline)
    qualname = f"{type(exc).__module__}.{type(exc).__qualname__}"
    lines.append(f"  Тип ошибки: {qualname}")
    lines.append(f"  Причина: {describe_exception(exc)}")
    if isinstance(exc, subprocess.TimeoutExpired):
        timeout_text = f"  Ожидание: {exc.timeout} с; процесс остановлен по тайм-ауту"
        lines.append(timeout_text)
        if exc.cmd:
            lines.append(f"  Команда: {_command_text(exc.cmd)}")
        for label, value in (("Вывод", exc.output), ("Ошибки", exc.stderr)):
            if value:
                text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
                if text.strip():
                    lines.append(f"  {label}: {text.strip()[:1200]}")
    elif isinstance(exc, OSError):
        if getattr(exc, "winerror", None):
            lines.append(f"  Код Windows: {exc.winerror}")
        if getattr(exc, "filename", None):
            lines.append(f"  Путь: {exc.filename}")
    frames = _frame_summary(exc.__traceback__)
    if frames:
        lines.append(f"  Где: {frames}")
    return lines
