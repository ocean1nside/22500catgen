from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass

from .mysql_values import split_mysql_row_values

log = logging.getLogger(__name__)

INSERT_PREFIX = "INSERT INTO `cscart_category_descriptions`"


@dataclass(frozen=True)
class CategoryRow:
    category_id: int
    lang_code: str
    name: str


def iter_category_rows_from_sql_dump(path: str) -> Iterator[CategoryRow]:
    """
    Stream-parse mysqldump lines for cscart_category_descriptions.
    Expects one VALUES (...) row per line (как в вашем бэкапе).
    """
    with open(path, encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            s = line.strip()
            if not s.startswith(INSERT_PREFIX):
                continue
            m = re.search(r"VALUES\s*\((.*)\)\s*;\s*$", s, re.DOTALL)
            if not m:
                log.warning("Строка %s: не удалось найти VALUES", lineno)
                continue
            try:
                vals = split_mysql_row_values(m.group(1))
            except ValueError as e:
                log.warning("Строка %s: parse error: %s", lineno, e)
                continue
            if len(vals) < 3:
                continue
            cid_raw, lang, name = vals[0], vals[1], vals[2]
            if cid_raw is None or lang is None or name is None:
                continue
            try:
                cid = int(cid_raw)
            except ValueError:
                log.warning("Строка %s: неверный category_id %r", lineno, cid_raw)
                continue
            yield CategoryRow(category_id=cid, lang_code=str(lang), name=str(name))


def unique_categories_by_lang(rows: Iterator[CategoryRow], lang: str) -> dict[int, str]:
    """Оставляем по одному имени на category_id (последняя встреча в файле побеждает)."""
    out: dict[int, str] = {}
    for r in rows:
        if r.lang_code != lang:
            continue
        out[r.category_id] = r.name
    return out


def category_names_by_id_all_langs(sql_path: str) -> dict[int, dict[str, str]]:
    """
    category_id -> {lang_code: category name} по всем строкам дампа.
    Нужно для llm_jsonl: папки вида имя_из_sql_de / имя_из_sql_en.
    """
    out: dict[int, dict[str, str]] = {}
    for r in iter_category_rows_from_sql_dump(sql_path):
        out.setdefault(r.category_id, {})[r.lang_code] = r.name
    return out
