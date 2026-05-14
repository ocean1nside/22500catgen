"""
Чтение category_grouped_prompts.jsonl (источник), вызов OpenAI, запись результата в отдельный файл
(по умолчанию sibling-папка llm_v2). Исходный jsonl не изменяется.

Каждая строка сразу пишется в output_jsonl_path (wb + flush) и дублируется в runs/describe_openai_progress.jsonl —
если вкладка llm_v2 в редакторе «залипла», смотри дубль или Reload from Disk. Параллельно: parallel.

Обновляются только поля, связанные с семантикой: generated_description, вставка той же фразы в full_prompt,
semantic_source — остальные ключи и порядок полей сохраняются как после json.loads (типичный diff к исходнику).
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

import httpx
import yaml

log = logging.getLogger(__name__)

# Как в исходном jsonl: пробел после «,» и «:» — ближе к byte-идентичности при сравнении с дампом из Python.
_JSON_SEPARATORS = (", ", ": ")

_SLOT_START = "Show exactly one product: "
_SLOT_END = ". The product must be"

# Один httpx.Client на поток — без нового TCP+TLS на каждый вызов API.
_httpx_thread_local = threading.local()


def _thread_openai_client(timeout: float) -> httpx.Client:
    c = getattr(_httpx_thread_local, "client", None)
    if c is None:
        _httpx_thread_local.client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=30.0),
            limits=httpx.Limits(max_keepalive_connections=16, max_connections=16),
            http2=False,
        )
    return _httpx_thread_local.client


def _load_yaml(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_api_key_line(file_path: str | Path) -> str:
    p = Path(file_path)
    raw = p.read_text(encoding="utf-8").strip().splitlines()
    if not raw:
        raise RuntimeError(f"Пустой ключевой файл: {p}")
    key = raw[0].strip()
    if not key:
        raise RuntimeError(f"Нет ключа в {p}")
    return key


def inject_into_full_prompt(full_prompt: str, new_description: str) -> str:
    """
    Меняет текст между «Show exactly one product: » и «. The product must be» — там может быть много точек
    (например «1. Hilfe»), поэтому не используем [^.]+.
    """
    i = full_prompt.find(_SLOT_START)
    if i < 0:
        raise ValueError("full_prompt: не найден фрагмент Show exactly one product:")
    body_start = i + len(_SLOT_START)
    j = full_prompt.find(_SLOT_END, body_start)
    if j < 0:
        raise ValueError("full_prompt: не найден фрагмент . The product must be")
    new_desc = new_description.strip().replace("\n", " ")
    if not new_desc:
        raise ValueError("пустое описание после модели")
    return full_prompt[:body_start] + new_desc + full_prompt[j:]


def _call_openai_description(
    *,
    api_key: str,
    model: str,
    category_name: str,
    timeout: float,
    temperature: float,
) -> str:
    system = (
        "You invent ONE short English noun phrase (2–8 words): the single most representative physical product "
        "for a German e-commerce category NAVIGATION LABEL used in a hardware / home / garden webshop. "
        "The answer must be specific to that label only — not a generic template, not a copy-paste boilerplate, "
        "not a sentence. No quotes in the phrase. No brand names. No packaging focus. "
        "Vary wording across different categories. "
        "Reply with JSON only: {\"generated_description\": \"...\"}."
    )
    user = (
        f"The ONLY input you get is this exact German category label from the shop catalog:\n{category_name!r}\n\n"
        "Produce generated_description: a fresh, personalized product phrase for image generation for THIS label only. "
        "Do not echo placeholder text and do not reuse generic lines like \"representative physical product\".\n"
        "Return only JSON with key generated_description."
    )
    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
    }
    client = _thread_openai_client(timeout)
    last_err: str | None = None
    for attempt in range(1, 4):
        try:
            r = client.post(url, headers=headers, json=body)
            if r.status_code == 429:
                time.sleep(min(30.0, 2.0**attempt))
                continue
            try:
                r.raise_for_status()
            except httpx.HTTPStatusError as e:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:800]}") from e
            data = r.json()
            txt = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            obj = json.loads(txt)
            desc = str(obj.get("generated_description") or obj.get("description") or "").strip()
            if not desc:
                raise ValueError("model returned empty generated_description")
            if len(desc) > 220:
                desc = desc[:220].rstrip()
            return desc
        except Exception as e:
            last_err = str(e)
            log.warning("OpenAI attempt %s failed: %s", attempt, e)
            time.sleep(min(8.0, 0.8 * (2**attempt)))
    raise RuntimeError(last_err or "OpenAI failed")


def _worker_describe_row(
    pack: tuple[int, dict[str, Any], str, str, float, float],
) -> tuple[int, dict[str, Any], str, str | None]:
    """Поток: один idx, одна строка каталога. Возвращает (idx0, row_out, 'ok'|'skip', new_desc|None)."""
    idx0, row, api_key, model, temperature, timeout = pack
    name = str(row.get("category_name") or "").strip()
    fp = str(row.get("full_prompt") or "")
    if not name:
        return idx0, row, "skip", None
    new_desc = _call_openai_description(
        api_key=api_key,
        model=model,
        category_name=name,
        timeout=timeout,
        temperature=temperature,
    )
    out = dict(row)
    out["generated_description"] = new_desc
    out["full_prompt"] = inject_into_full_prompt(fp, new_desc)
    out["semantic_source"] = "openai_gpt4o_mini"
    return idx0, out, "ok", new_desc


def _acquire_single_instance_lock(out_path: Path) -> tuple[int, Path]:
    """Один активный прогон на выходной файл (защита от дублей IDE/второго окна)."""
    lock_path = out_path.with_suffix(out_path.suffix + ".run.lock")
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as e:
        raise RuntimeError(
            f"Уже запущен describe (lock: {lock_path}). Закрой второй процесс или удали lock после сбоя."
        ) from e
    os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
    return fd, lock_path


def _release_single_instance_lock(fd: int, lock_path: Path) -> None:
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def _resolve_output_jsonl_path(jsonl_path: Path, od: dict[str, Any]) -> Path:
    raw = str(od.get("output_jsonl_path") or "").strip()
    if raw:
        return Path(raw).expanduser()
    parent = jsonl_path.expanduser().resolve().parent
    if parent.name.lower() == "llm_v":
        return parent.parent / "llm_v2" / jsonl_path.name
    return parent / "llm_v2" / jsonl_path.name


def run_openai_jsonl_descriptions(config_path: str) -> Path:
    cfg = _load_yaml(config_path)
    od = cfg.get("openai_describe") or {}
    jsonl_path = Path(str(od.get("jsonl_path") or "")).expanduser()
    if not jsonl_path.is_file():
        raise FileNotFoundError(f"openai_describe.jsonl_path не найден: {jsonl_path}")

    out_path = _resolve_output_jsonl_path(jsonl_path, od)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    lock_fd, lock_path = _acquire_single_instance_lock(out_path)
    atexit.register(_release_single_instance_lock, lock_fd, lock_path)

    key_path = Path(str(od.get("api_key_file") or "")).expanduser()
    if not key_path.is_file():
        raise FileNotFoundError(f"openai_describe.api_key_file не найден: {key_path}")
    api_key = load_api_key_line(key_path)
    model = str(od.get("model") or "gpt-4o-mini")
    temperature = float(od["temperature"]) if od.get("temperature") is not None else 0.55
    sleep_s = float(od.get("sleep_seconds") or 0.12)
    timeout = float(od.get("timeout_seconds") or 120.0)
    parallel = int(od.get("parallel") or 4)
    parallel = max(1, min(parallel, 48))

    log_path = Path(cfg["paths"]["manifest_dir"]).expanduser() / f"describe_openai_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    with open(jsonl_path, encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{jsonl_path}:{lineno}: bad JSON: {e}") from e

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_out: Path | None = None
    if out_path.is_file():
        backup_out = out_path.with_name(out_path.name + f".bak_{ts}")
        shutil.copy2(out_path, backup_out)

    def _row_line(r: dict[str, Any]) -> str:
        return json.dumps(r, ensure_ascii=False, separators=_JSON_SEPARATORS) + "\n"

    def _write_row_both(raw_main: BinaryIO, raw_prog: BinaryIO, r: dict[str, Any]) -> None:
        b = _row_line(r).encode("utf-8")
        for raw in (raw_main, raw_prog):
            raw.write(b)
            raw.flush()

    n = len(rows)
    progress_path = log_path.parent / "describe_openai_progress.jsonl"
    with (
        log_path.open("a", encoding="utf-8") as logf,
        open(out_path, "wb", buffering=0) as raw_out,
        open(progress_path, "wb", buffering=0) as raw_prog,
    ):

        def logline(msg: str) -> None:
            line = f"{datetime.now(timezone.utc).isoformat()} {msg}\n"
            logf.write(line)
            logf.flush()
            print(msg, flush=True)

        logline(f"read {jsonl_path} -> stream write {out_path} (parallel={parallel})")
        logline(f"live mirror (same lines): {progress_path.resolve()}")
        print(
            f"\nФайл результата: {out_path.resolve()}\n"
            f"Если вкладка llm_v2 в редакторе не обновляется — открой: {progress_path.resolve()}\n",
            flush=True,
        )
        if backup_out is not None:
            logline(f"backup previous output -> {backup_out}")

        i = 0
        while i < n:
            chunk_end = min(i + parallel, n)
            tasks: list[tuple[int, dict[str, Any], str, str, float, float]] = [
                (j, rows[j], api_key, model, temperature, timeout) for j in range(i, chunk_end)
            ]
            # Пишем в файл в порядке индексов, но не ждём конца всей четвёрки: как только готов
            # следующий подряд idx — сразу flush (раньше list(ex.map) блокировал все строки
            # пачки до самого медленного запроса).
            pending: dict[int, tuple[int, dict[str, Any], str, str | None]] = {}
            next_write = i
            with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
                future_to_idx = {ex.submit(_worker_describe_row, t): t[0] for t in tasks}
                for fut in as_completed(future_to_idx):
                    idx0 = future_to_idx[fut]
                    pending[idx0] = fut.result()
                    while next_write in pending:
                        idx0w, new_row, status, new_desc = pending.pop(next_write)
                        rows[idx0w] = new_row
                        idx = idx0w + 1
                        name = str(new_row.get("category_name") or "").strip()
                        if status == "skip":
                            logline(f"[{idx}/{n}] SKIP empty category_name")
                        else:
                            logline(f"[{idx}/{n}] OK {name!r} -> {new_desc!r}")
                        _write_row_both(raw_out, raw_prog, new_row)
                        next_write += 1

            i = chunk_end
            if sleep_s > 0 and i < n:
                time.sleep(sleep_s)

        logline(f"finished {n} lines -> {out_path}")
    print(f"written {out_path}", flush=True)
    return log_path
