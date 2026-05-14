"""Когда безопасно включать Rich (прогресс-бары): псевдо-TTY в Cursor ломает вывод."""

from __future__ import annotations

import os
import sys


def _truthy(s: str | None) -> bool:
    return (s or "").strip().lower() in ("1", "true", "yes", "on")


def use_rich_ui() -> bool:
    """
    Rich + ANSI курсором ломают встроенный терминал Cursor/VS Code и часть PowerShell,
    если stdout не настоящий TTY или пользователь явно просит «плоский» режим.

    CATGEN_PLAIN_CONSOLE=1 — без Rich, только обычные log.info.
    CATGEN_FORCE_RICH=1 — принудительно Rich (если очень надо).
    """
    if _truthy(os.environ.get("CATGEN_FORCE_RICH")):
        return True
    if _truthy(os.environ.get("CATGEN_PLAIN_CONSOLE")):
        return False
    if (os.environ.get("NO_COLOR") or "").strip():
        return False
    if os.environ.get("TERM", "").strip().lower() == "dumb":
        return False
    try:
        if not sys.stdout.isatty():
            return False
    except Exception:
        return False
    return True


def read_prompt_line(*, legend: str) -> str:
    """
    Ввод одной строки: явный блок и промпт >>> внизу, чтобы в PowerShell/Cursor
    цифра не «липла» к строке PS ...> вместо ответа Python.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    sys.stdout.write("\n" + "-" * 56 + "\n")
    if legend.strip():
        sys.stdout.write(legend.strip() + "\n")
    sys.stdout.write(">>> ")
    sys.stdout.flush()
    line = sys.stdin.readline() or ""
    return line.replace("\r", "").strip("\n").strip()
