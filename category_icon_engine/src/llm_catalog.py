"""Чтение llm_v/category_grouped_prompts.jsonl и разбор category_ids."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_IDS_RE = re.compile(r"\d+")
_BAD_SEG = re.compile(r'[/\\:*?"<>|#\n\r\t\x00-\x1f]')
_MULTI_USCORE = re.compile(r"_+")


def parse_category_ids(field: str) -> list[int]:
    """'(35980,35981)' -> [35980, 35981]."""
    if not field:
        return []
    return [int(x) for x in _IDS_RE.findall(field)]


def iter_llm_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    p = Path(path)
    with open(p, encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"{p}:{lineno}: invalid JSON: {e}") from e


def sanitize_folder_segment(s: str, *, max_len: int = 72) -> str:
    """Безопасный сегмент имени папки (Windows + URL)."""
    t = _BAD_SEG.sub("_", (s or "").strip())
    t = _MULTI_USCORE.sub("_", t).strip("_")
    if not t:
        t = "category"
    if len(t) > max_len:
        t = t[:max_len].rstrip("_")
    return t


def folder_name_for_row(*, sql_display_name: str, category_id: int, lang: str) -> str:
    """Имя папки: названиекатегории_айди_язык (без пробелов в названии — подчёркивания)."""
    base = sanitize_folder_segment(sql_display_name.replace(" ", "_"))
    return f"{base}_{category_id}_{lang}"


def folder_name_for_jsonl_group(
    *,
    jsonl_category_name: str,
    category_id: int,
    lang: str,
    row_index: int | None = None,
) -> str:
    """
    Реплика для llm jsonl: одна и та же картинка копируется в папки по каждому (id, lang).
    Имя: <category_name>_<category_id>_<lang>, напр. 1-Scheiben-Toaster_35980_en.
    Если row_index задан (1-based внутри прогона): 00001_<category_name>_...
    """
    base = sanitize_folder_segment((jsonl_category_name or "").replace(" ", "_"))
    if row_index is not None:
        return f"{row_index:05d}_{base}_{category_id}_{lang}"
    return f"{base}_{category_id}_{lang}"
