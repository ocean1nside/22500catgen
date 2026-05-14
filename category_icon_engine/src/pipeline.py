from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timezone
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml

from .bfl_client import BFLClient, load_api_key
from .categories_from_sql import iter_category_rows_from_sql_dump, unique_categories_by_lang
from .console_util import use_rich_ui
from .job_store import JobRecord, append_manifest
from .output_layout import generate_root, output_base
from .prompts import build_icon_prompt, prompt_fingerprint
from .report import write_html_gallery
from .telemetry import Telemetry

log = logging.getLogger(__name__)


def _load_yaml(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_pipeline(config_path: str, *, overrides: dict[str, Any] | None = None) -> Path:
    cfg = _load_yaml(config_path)
    overrides = overrides or {}
    sql_path = cfg["sql_path"]
    primary_lang = cfg["generation"]["primary_lang"]
    gen = cfg["generation"]
    dry_run = bool(gen["dry_run"])
    mode = overrides.get("mode") or gen.get("mode") or "random_batch"
    batch_size = int(overrides.get("batch_size") or gen.get("batch_size") or 12)
    limit = overrides.get("limit")
    if limit is None:
        limit = int(gen.get("limit") or 0)
    workers = int(overrides.get("workers") or gen.get("workers") or 1)
    seed = int(gen.get("random_seed") or 0)
    delay = float(gen.get("delay_seconds") or 0)
    out_base = output_base(cfg)
    manifest_dir = Path(cfg["paths"]["manifest_dir"])
    prompt_cfg = cfg.get("prompt") or {}
    template = prompt_cfg["template"]
    bg_hex = str(prompt_cfg.get("background_hex") or "#dce8f5").strip()

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_out = generate_root(out_base) / run_id
    manifest_path = manifest_dir / f"manifest_{run_id}.jsonl"
    report_path = run_out / "report.html"
    telemetry = Telemetry(run_dir=run_out, total=0)  # total обновим чуть ниже

    log.info(
        "Run %s dry_run=%s mode=%s batch_size=%s limit=%s workers=%s lang=%s (generate → %s)",
        run_id,
        dry_run,
        mode,
        batch_size,
        limit,
        workers,
        primary_lang,
        run_out,
    )

    rows = iter_category_rows_from_sql_dump(sql_path)
    by_id = unique_categories_by_lang(rows, primary_lang)
    ids_sorted = sorted(by_id.keys())
    log.info("Уникальных category_id для lang=%s: %s", primary_lang, len(ids_sorted))

    sysrand = random.SystemRandom()
    if mode == "random_one":
        work_ids = [sysrand.choice(ids_sorted)] if ids_sorted else []
    elif mode == "random_batch":
        k = min(batch_size, len(ids_sorted))
        work_ids = sorted(sysrand.sample(ids_sorted, k=k))
    elif mode == "sequential":
        work_ids = ids_sorted
    else:
        work_ids = ids_sorted

    if limit and limit > 0:
        work_ids = work_ids[:limit]
    telemetry.total = len(work_ids)
    telemetry.write_state(
        {
            "run_id": run_id,
            "kind": "generate",
            "dry_run": dry_run,
            "lang": primary_lang,
            "mode": mode,
            "workers": workers,
            "status": "running",
            "done": 0,
            "ready": 0,
            "failed": 0,
            "planned": 0,
        }
    )
    telemetry.emit({"type": "run_started", "run_id": run_id, "dry_run": dry_run, "lang": primary_lang})

    key = None
    b = cfg.get("bfl") or {}
    if not dry_run:
        key = load_api_key(file_path=cfg.get("api_key_file"))

    progress = None
    task_id = None
    console = None
    if use_rich_ui():
        try:
            from rich.console import Console
            from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeElapsedColumn

            console = Console()
            progress = Progress(
                TextColumn("[bold]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                TimeElapsedColumn(),
                console=console,
                transient=False,
            )
        except Exception:
            console = None
            progress = None

    done = 0
    ok = 0
    failed = 0
    planned = 0
    gallery_items: list[dict] = []

    if console:
        console.print(f"[dim]Report будет тут:[/dim] {report_path}")
    else:
        log.info("Отчёт (HTML): %s", report_path)

    def _refresh_report() -> None:
        # Пишем даже если не все картинки готовы: удобно смотреть «прямо сейчас»
        try:
            write_html_gallery(run_dir=run_out, items=gallery_items)
        except Exception:
            pass

    def _upsert_gallery(*, cid: int, name: str, status: str, filename: str | None) -> None:
        """Одна карточка на category_id (только генерация, без rembg)."""
        fn = f"{filename}?t={time.time_ns()}" if filename else None
        for it in gallery_items:
            if it["category_id"] == cid:
                it["category_name"] = name
                it["status"] = status
                it["filename"] = fn
                _refresh_report()
                return
        gallery_items.append(
            {"category_id": cid, "category_name": name, "status": status, "filename": fn}
        )
        _refresh_report()

    if progress:
        task_id = progress.add_task("Categories", total=len(work_ids))
        progress.start()
    else:
        task_id = None

    def _write_item_files(*, item_dir: Path, prompt: str, meta: dict[str, Any]) -> None:
        item_dir.mkdir(parents=True, exist_ok=True)
        (item_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        (item_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def _process_one(idx: int, cid: int) -> None:
        name = by_id[cid]
        prompt = build_icon_prompt(template, category=name, background_hex=bg_hex)
        fp = prompt_fingerprint(prompt)
        prompt_preview = (prompt[:220] + "…") if len(prompt) > 220 else prompt

        item_dir = run_out / str(cid)
        dest = item_dir / "image.png"
        _write_item_files(
            item_dir=item_dir,
            prompt=prompt,
            meta={
                "run_id": run_id,
                "idx": idx,
                "category_id": cid,
                "category_name": name,
                "prompt_fp": fp,
                "mode": mode,
            },
        )

        telemetry.emit(
            {
                "type": "item_queued",
                "run_id": run_id,
                "idx": idx,
                "category_id": cid,
                "category_name": name,
                "prompt_fp": fp,
                "prompt_preview": prompt_preview,
            }
        )
        telemetry.write_state(
            {
                "run_id": run_id,
                "status": "running",
                "current": {
                    "idx": idx,
                    "category_id": cid,
                    "category_name": name,
                    "stage": "queued",
                    "prompt_fp": fp,
                },
                "done": done,
                "ready": ok,
                "failed": failed,
                "planned": planned,
            }
        )

        if dry_run:
            rec = JobRecord(
                category_id=cid,
                category_name=name,
                prompt=prompt,
                prompt_fp=fp,
                status="planned",
                detail="dry_run",
            )
            append_manifest(manifest_path, rec)
            log.info("[planned] id=%s name=%r", cid, name)
            telemetry.emit(
                {
                    "type": "item_planned",
                    "run_id": run_id,
                    "idx": idx,
                    "category_id": cid,
                    "category_name": name,
                    "prompt_fp": fp,
                }
            )
            _upsert_gallery(cid=cid, name=name, status="planned (dry_run)", filename=None)
            return ("planned", cid, name, fp, None, None)

        try:
            telemetry.emit(
                {
                    "type": "item_submitting",
                    "run_id": run_id,
                    "idx": idx,
                    "category_id": cid,
                    "category_name": name,
                    "prompt_fp": fp,
                }
            )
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
                    "type": "item_submitted",
                    "run_id": run_id,
                    "idx": idx,
                    "category_id": cid,
                    "request_id": req_id,
                    "image_url": url,
                }
            )
            telemetry.emit(
                {
                    "type": "item_downloading",
                    "run_id": run_id,
                    "idx": idx,
                    "category_id": cid,
                    "request_id": req_id,
                }
            )
            client.download_url_to_file(url, dest)
            _upsert_gallery(cid=cid, name=name, status="Готово (только генерация)", filename=f"{cid}/image.png")
            rec = JobRecord(
                category_id=cid,
                category_name=name,
                prompt=prompt,
                prompt_fp=fp,
                status="ready",
                request_id=req_id,
                image_url=url,
                local_path=str(dest.resolve()),
            )
            append_manifest(manifest_path, rec)
            log.info("[ready] id=%s -> %s", cid, dest)
            telemetry.emit(
                {
                    "type": "item_ready",
                    "run_id": run_id,
                    "idx": idx,
                    "category_id": cid,
                    "request_id": req_id,
                    "file": str(dest.name),
                }
            )
            return ("ready", cid, name, fp, dest, req_id)
        except Exception as e:
            log.exception("Ошибка для category_id=%s", cid)
            rec = JobRecord(
                category_id=cid,
                category_name=name,
                prompt=prompt,
                prompt_fp=fp,
                status="failed",
                detail=str(e),
            )
            append_manifest(manifest_path, rec)
            telemetry.emit(
                {
                    "type": "item_failed",
                    "run_id": run_id,
                    "idx": idx,
                    "category_id": cid,
                    "category_name": name,
                    "error": str(e),
                }
            )
            _upsert_gallery(cid=cid, name=name, status=("failed: " + str(e))[:200], filename=None)
            return ("failed", cid, name, fp, None, None)

    # Исполнение: либо 1 воркер, либо пул
    if workers <= 1:
        for idx, cid in enumerate(work_ids, 1):
            st, cid2, name2, fp2, dest2, req_id2 = _process_one(idx, cid)
            if st == "planned":
                planned += 1
            elif st == "ready":
                ok += 1
            else:
                failed += 1
            done += 1
            telemetry.write_state(
                {"run_id": run_id, "status": "running", "done": done, "ready": ok, "failed": failed, "planned": planned}
            )
            if progress and task_id is not None:
                progress.advance(task_id, 1)
            if delay > 0:
                time.sleep(delay)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_process_one, idx, cid): (idx, cid) for idx, cid in enumerate(work_ids, 1)}
            for fut in as_completed(futs):
                st, cid2, name2, fp2, dest2, req_id2 = fut.result()
                if st == "planned":
                    planned += 1
                elif st == "ready":
                    ok += 1
                else:
                    failed += 1
                done += 1
                telemetry.write_state(
                    {"run_id": run_id, "status": "running", "done": done, "ready": ok, "failed": failed, "planned": planned}
                )
                if progress and task_id is not None:
                    progress.advance(task_id, 1)

    if progress:
        progress.stop()

    log.info("Манифест: %s", manifest_path)
    log.info("Report: %s", report_path)
    log.info("Итоги: total=%s done=%s ready=%s failed=%s planned=%s", len(work_ids), done, ok, failed, planned)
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
            "kind": "generate",
            "status": "finished",
            "done": done,
            "ready": ok,
            "failed": failed,
            "planned": planned,
        }
    )
    return manifest_path
