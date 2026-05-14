"""
Генерация по category_grouped_prompts.jsonl:
один запрос BFL на строку (full_prompt из jsonl + жёсткое усиление «zero text» перед API);
опционально rembg; копии в папки <category_name>_<id>_<lang>.
"""

from __future__ import annotations

import json
import logging
import random
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .bg_remove import strip_background_png
from .bfl_client import BFLClient, load_api_key
from .categories_from_sql import category_names_by_id_all_langs
from .console_util import use_rich_ui
from .job_store import JobRecord, append_manifest
from .llm_catalog import folder_name_for_jsonl_group, iter_llm_jsonl, parse_category_ids
from .output_layout import generate_root, output_base
from .prompts import prompt_fingerprint
from .report import write_html_gallery
from .telemetry import Telemetry

log = logging.getLogger(__name__)

# Диффузоры часто рисуют текст на книгах/аптечках/упаковке — усиливаем промпт перед BFL
# (jsonl full_prompt уже содержит «no text», этого мало для сложных категорий вроде «1. Hilfe»).
_BFL_NO_TEXT_PREFIX = (
    "MANDATORY — ZERO TYPOGRAPHY IN THE WHOLE FRAME: no readable characters anywhere — "
    "no Latin or German letters, no digits, no punctuation-shaped glyphs, no logos, watermarks, "
    "UI, captions, signage, embroidered words, engraved text, barcodes that resemble text, "
    "license plates, screen pixels forming letters. "
)

_BFL_NO_TEXT_SUFFIX = (
    "CRITICAL — TEXT-PRONE PRODUCTS: if the subject is a book, booklet, manual, leaflet, "
    "first-aid kit, medicine box, bottle, DVD case, card, tag, clothing label, or any item "
    "that normally has print: render ONLY completely blank surfaces — plain solid-color cover "
    "and spine with zero lettering and zero pictograms that look like letters; blank device screens; "
    "no packaging graphics that could be read as words. Do not draw crosses combined with letter-like shapes. "
    "Prefer an unrealistically blank product over any visible writing. "
    "This requirement overrides catalog realism."
)


def augment_bfl_prompt(base: str) -> str:
    b = (base or "").strip()
    if not b:
        return b
    return f"{_BFL_NO_TEXT_PREFIX}{b}\n\n{_BFL_NO_TEXT_SUFFIX}"


def _load_yaml(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _nobg_rembg_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    nobg = cfg.get("nobg") or {}
    r = nobg.get("rembg")
    return dict(r) if isinstance(r, dict) else {}


def _display_name(names_by_id: dict[int, dict[str, str]], cid: int, lang: str, fallback: str) -> str:
    row = names_by_id.get(cid) or {}
    return row.get(lang) or row.get("de") or row.get("en") or fallback


def run_llm_jsonl_pipeline(config_path: str, *, overrides: dict[str, Any] | None = None) -> Path:
    cfg = _load_yaml(config_path)
    overrides = overrides or {}
    gen = cfg["generation"]
    sql_path = cfg["sql_path"]
    dry_run = bool(gen["dry_run"])
    mode = overrides.get("mode") or gen.get("mode") or "random_batch"
    batch_size = int(overrides.get("batch_size") or gen.get("batch_size") or 12)
    limit = overrides.get("limit")
    if limit is None:
        limit = int(gen.get("limit") or 0)
    else:
        limit = int(limit)
    workers = int(overrides.get("workers") or gen.get("workers") or 1)
    delay = float(gen.get("delay_seconds") or 0)
    skip_remove_background = bool(gen.get("skip_remove_background", False))
    if overrides.get("skip_remove_background") is not None:
        skip_remove_background = bool(overrides["skip_remove_background"])

    jsonl_override = overrides.get("llm_jsonl_path")
    if jsonl_override:
        jsonl_path = Path(str(jsonl_override)).expanduser()
    else:
        jsonl_path = Path(
            gen.get("llm_jsonl_path")
            or (cfg.get("llm_v") or {}).get("jsonl")
            or ""
        ).expanduser()
    if not jsonl_path.is_file():
        raise FileNotFoundError(f"llm_jsonl not found: {jsonl_path} (set generation.llm_jsonl_path)")

    langs: list[str] = list(gen.get("langs_expand") or ["de", "en"])
    langs = [str(x).strip() for x in langs if str(x).strip()]
    row_folder_prefix = bool(gen.get("llm_folder_row_prefix", False))

    out_base = output_base(cfg)
    manifest_dir = Path(cfg["paths"]["manifest_dir"])
    b = cfg.get("bfl") or {}
    rembg_opts = _nobg_rembg_settings(cfg)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_out = generate_root(out_base) / run_id
    run_out.mkdir(parents=True, exist_ok=True)
    staging = run_out / "_staging"
    staging.mkdir(exist_ok=True)

    manifest_path = manifest_dir / f"manifest_{run_id}.jsonl"
    report_path = run_out / "report.html"
    gallery_items: list[dict[str, Any]] = []

    log.info("LLM jsonl run %s from %s mode=%s langs=%s → %s", run_id, jsonl_path, mode, langs, run_out)
    if skip_remove_background:
        log.info("skip_remove_background: rembg отключён, в папках только image_raw.png (ответ BFL)")

    names_by_id = category_names_by_id_all_langs(sql_path)
    log.info("SQL: category_id keys for name lookup: %s", len(names_by_id))

    rows_all = list(iter_llm_jsonl(jsonl_path))
    if not rows_all:
        raise ValueError(f"Empty jsonl: {jsonl_path}")

    sysrand = random.SystemRandom()
    if mode == "random_one":
        work_rows = [sysrand.choice(rows_all)]
    elif mode == "random_batch":
        k = min(batch_size, len(rows_all))
        work_rows = sysrand.sample(rows_all, k=k)
    else:
        work_rows = list(rows_all)

    if limit and limit > 0:
        work_rows = work_rows[:limit]

    telemetry = Telemetry(run_dir=run_out, total=len(work_rows))
    telemetry.write_state(
        {
            "run_id": run_id,
            "kind": "generate_llm_jsonl",
            "dry_run": dry_run,
            "mode": mode,
            "workers": workers,
            "status": "running",
            "done": 0,
            "ready": 0,
            "failed": 0,
            "planned": 0,
            "total": len(work_rows),
        }
    )
    telemetry.emit({"type": "run_started", "run_id": run_id, "source": "llm_jsonl", "rows": len(work_rows)})

    key = None
    if not dry_run:
        key = load_api_key(file_path=cfg.get("api_key_file"))

    progress = None
    task_id = None
    if use_rich_ui():
        try:
            from rich.console import Console
            from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeElapsedColumn

            progress = Progress(
                TextColumn("[bold]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                TimeElapsedColumn(),
                console=Console(),
                transient=True,
            )
        except Exception:
            progress = None

    if progress:
        task_id = progress.add_task("LLM rows", total=len(work_rows))
        progress.start()
    else:
        task_id = None

    done = ok = failed = planned = 0

    def _refresh_report() -> None:
        try:
            write_html_gallery(run_dir=run_out, items=gallery_items)
        except Exception:
            pass

    def _upsert_gallery(*, dedupe_key: str, cid: int, status: str, filename: str | None) -> None:
        fn = f"{filename}?t={time.time_ns()}" if filename else None
        for it in gallery_items:
            if it.get("dedupe_key") == dedupe_key:
                it["status"] = status
                it["filename"] = fn
                _refresh_report()
                return
        gallery_items.append(
            {
                "dedupe_key": dedupe_key,
                "category_id": cid,
                "category_name": dedupe_key,
                "status": status,
                "filename": fn,
            }
        )
        _refresh_report()

    def _write_targets(
        *,
        row: dict[str, Any],
        idx: int,
        cids: list[int],
        prompt: str,
        fp: str,
        raw_png: bytes | None,
        nobg_png: bytes | None,
    ) -> None:
        group_name = str(row.get("category_name") or "group")
        fri = idx if row_folder_prefix else None
        for cid in cids:
            for lang in langs:
                disp = _display_name(names_by_id, cid, lang, group_name)
                folder = folder_name_for_jsonl_group(
                    jsonl_category_name=group_name, category_id=cid, lang=lang, row_index=fri
                )
                dest_dir = run_out / folder
                dest_dir.mkdir(parents=True, exist_ok=True)
                meta = {
                    "run_id": run_id,
                    "idx": idx,
                    "source": "llm_jsonl",
                    "jsonl_category_name": group_name,
                    "category_id": cid,
                    "lang": lang,
                    "sql_category_name": disp,
                    "folder": folder,
                    "category_ids_in_row": cids,
                    "prompt_fp": fp,
                    "semantic_source": row.get("semantic_source"),
                    "confidence": row.get("confidence"),
                }
                (dest_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
                (dest_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                if raw_png is not None:
                    (dest_dir / "image_raw.png").write_bytes(raw_png)
                if nobg_png is not None:
                    (dest_dir / "image.png").write_bytes(nobg_png)
                if nobg_png is not None:
                    rel = f"{folder}/image.png"
                    st = "Готово (png+rembg)"
                elif raw_png is not None:
                    rel = f"{folder}/image_raw.png"
                    st = "Готово (raw BFL)" if not dry_run else "planned (dry_run)"
                else:
                    rel = None
                    st = "planned (dry_run)" if dry_run else "—"
                _upsert_gallery(dedupe_key=folder, cid=cid, status=st, filename=rel)

    def _process_row(idx: int, row: dict[str, Any]) -> tuple[str, str | None]:
        group_name = str(row.get("category_name") or "")
        cids = parse_category_ids(str(row.get("category_ids") or ""))
        if not cids:
            log.warning("row idx=%s: no category_ids, skip", idx)
            return ("failed", "no category_ids")

        prompt_base = str(row.get("full_prompt") or "").strip()
        if not prompt_base:
            return ("failed", "empty full_prompt")
        prompt = augment_bfl_prompt(prompt_base)
        fp = prompt_fingerprint(prompt)
        prompt_preview = (prompt[:220] + "…") if len(prompt) > 220 else prompt

        telemetry.emit(
            {
                "type": "llm_row_queued",
                "run_id": run_id,
                "idx": idx,
                "category_name": group_name,
                "category_ids": cids,
                "prompt_fp": fp,
                "prompt_preview": prompt_preview,
            }
        )
        telemetry.write_state(
            {
                "run_id": run_id,
                "kind": "generate_llm_jsonl",
                "status": "running",
                "current": {"idx": idx, "category_name": group_name, "category_ids": cids, "prompt_fp": fp},
                "done": done,
                "ready": ok,
                "failed": failed,
                "planned": planned,
                "total": len(work_rows),
            }
        )

        if dry_run:
            _write_targets(row=row, idx=idx, cids=cids, prompt=prompt, fp=fp, raw_png=None, nobg_png=None)
            fri = idx if row_folder_prefix else None
            for cid in cids:
                for lang in langs:
                    folder = folder_name_for_jsonl_group(
                        jsonl_category_name=group_name, category_id=cid, lang=lang, row_index=fri
                    )
                    append_manifest(
                        manifest_path,
                        JobRecord(
                            category_id=cid,
                            category_name=f"{folder} (dry_run)",
                            prompt=prompt,
                            prompt_fp=fp,
                            status="planned",
                            detail="dry_run",
                        ),
                    )
            telemetry.emit({"type": "llm_row_planned", "run_id": run_id, "idx": idx, "category_ids": cids})
            return ("planned", None)

        row_stage = staging / f"{idx:05d}"
        row_stage.mkdir(parents=True, exist_ok=True)
        raw_path = row_stage / "image_raw.png"
        try:
            assert key is not None
            client = BFLClient(
                api_key=key,
                base_url=b["base_url"],
                model_path=b["model_path"],
                width=int(b["width"]),
                height=int(b["height"]),
            )
            req_id, url = client.generate_image_url(prompt)
            telemetry.emit(
                {
                    "type": "llm_row_submitted",
                    "run_id": run_id,
                    "idx": idx,
                    "request_id": req_id,
                    "category_ids": cids,
                }
            )
            client.download_url_to_file(url, raw_path)
            raw_bytes = raw_path.read_bytes()
            if skip_remove_background:
                nobg_bytes = None
            else:
                nobg_bytes = strip_background_png(raw_bytes, rembg_opts)
            _write_targets(row=row, idx=idx, cids=cids, prompt=prompt, fp=fp, raw_png=raw_bytes, nobg_png=nobg_bytes)
            log.info(
                "Строка %s/%s готова: %s (%s реплик) → %s",
                idx,
                len(work_rows),
                group_name,
                len(cids) * len(langs),
                run_out,
            )

            img_leaf = "image_raw.png" if skip_remove_background else "image.png"
            fri = idx if row_folder_prefix else None
            for cid in cids:
                for lang in langs:
                    folder = folder_name_for_jsonl_group(
                        jsonl_category_name=group_name, category_id=cid, lang=lang, row_index=fri
                    )
                    dest = (run_out / folder / img_leaf).resolve()
                    append_manifest(
                        manifest_path,
                        JobRecord(
                            category_id=cid,
                            category_name=folder,
                            prompt=prompt,
                            prompt_fp=fp,
                            status="ready",
                            request_id=req_id,
                            image_url=url,
                            local_path=str(dest),
                        ),
                    )
            telemetry.emit(
                {
                    "type": "llm_row_ready",
                    "run_id": run_id,
                    "idx": idx,
                    "category_ids": cids,
                    "request_id": req_id,
                    "replicas": len(cids) * len(langs),
                    "raw_only": skip_remove_background,
                }
            )
            shutil.rmtree(row_stage, ignore_errors=True)
            return ("ready", None)
        except Exception as e:
            log.exception("llm row idx=%s failed", idx)
            shutil.rmtree(row_stage, ignore_errors=True)
            append_manifest(
                manifest_path,
                JobRecord(
                    category_id=cids[0],
                    category_name=group_name,
                    prompt=prompt,
                    prompt_fp=fp,
                    status="failed",
                    detail=str(e),
                ),
            )
            telemetry.emit({"type": "llm_row_failed", "run_id": run_id, "idx": idx, "error": str(e)})
            return ("failed", str(e))

    def _tick(st: str, *, planned_delta: int = 0) -> None:
        nonlocal done, ok, failed, planned
        if st == "ready":
            ok += 1
        elif st == "planned":
            planned += planned_delta if planned_delta else 1
        else:
            failed += 1
        done += 1
        telemetry.write_state(
            {
                "run_id": run_id,
                "kind": "generate_llm_jsonl",
                "status": "running",
                "done": done,
                "ready": ok,
                "failed": failed,
                "planned": planned,
                "total": len(work_rows),
            }
        )
        if progress and task_id is not None:
            progress.advance(task_id, 1)

    if workers <= 1:
        for idx, row in enumerate(work_rows, 1):
            st, _ = _process_row(idx, row)
            if st == "planned":
                cids = parse_category_ids(str(row.get("category_ids") or ""))
                _tick(st, planned_delta=len(cids) * len(langs))
            else:
                _tick(st)
            if delay > 0:
                time.sleep(delay)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_process_row, idx, row): (idx, row) for idx, row in enumerate(work_rows, 1)}
            for fut in as_completed(futs):
                _idx, row0 = futs[fut]
                st, _ = fut.result()
                if st == "planned":
                    cids = parse_category_ids(str(row0.get("category_ids") or ""))
                    _tick(st, planned_delta=len(cids) * len(langs))
                else:
                    _tick(st)

    if progress:
        progress.stop()

    shutil.rmtree(staging, ignore_errors=True)

    telemetry.emit(
        {
            "type": "run_finished",
            "run_id": run_id,
            "done": done,
            "ready": ok,
            "failed": failed,
            "planned": planned,
        }
    )
    telemetry.write_state(
        {
            "run_id": run_id,
            "kind": "generate_llm_jsonl",
            "status": "finished",
            "done": done,
            "ready": ok,
            "failed": failed,
            "planned": planned,
            "total": len(work_rows),
        }
    )
    _refresh_report()
    log.info("Манифест: %s", manifest_path)
    log.info("Report: %s", report_path)
    return manifest_path
