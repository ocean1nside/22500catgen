from __future__ import annotations

import json
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .bg_remove import strip_background_png
from .output_layout import has_nobg_result, list_generation_tasks, nobg_root, nobg_target_path, output_base
from .telemetry import Telemetry

log = logging.getLogger(__name__)


def _load_yaml(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _nobg_rembg_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    nobg = cfg.get("nobg") or {}
    r = nobg.get("rembg")
    return dict(r) if isinstance(r, dict) else {}


def run_nobg_pipeline(
    config_path: str,
    *,
    mode: str,
    batch_size: int = 12,
    limit: int = 0,
    workers: int = 1,
    seed: int = 42,
) -> Path:
    """
    Локальное удаление фона для уже сгенерированных image.png.
    Результат: output/nobg/<job_id>/<gen_run_id>/<category_id>/image.png
    Пропускает пары (gen_run, cid), для которых уже есть nobg в любом job-подкаталоге.
    """
    cfg = _load_yaml(config_path)
    rembg_opts = _nobg_rembg_settings(cfg)
    base = output_base(cfg)
    job_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    job_dir = nobg_root(base) / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    manifest_dir = Path((cfg.get("paths") or {}).get("manifest_dir") or (Path(config_path).resolve().parent / "runs"))
    manifest_path = manifest_dir / f"nobg_manifest_{job_id}.jsonl"

    all_tasks = list_generation_tasks(base)
    pending = [(g, c, p) for g, c, p in all_tasks if not has_nobg_result(base, g, c)]

    rnd = random.Random(seed)
    if mode == "random_one":
        work = [rnd.choice(pending)] if pending else []
    elif mode == "random_batch":
        k = min(batch_size, len(pending))
        work = rnd.sample(pending, k=k) if pending else []
    elif mode == "sequential_full":
        work = sorted(pending, key=lambda t: (t[0], t[1]))
    else:
        work = sorted(pending, key=lambda t: (t[0], t[1]))

    if limit and limit > 0:
        work = work[:limit]

    telemetry = Telemetry(run_dir=job_dir, total=len(work))
    telemetry.write_state(
        {
            "job_id": job_id,
            "kind": "nobg",
            "mode": mode,
            "workers": workers,
            "status": "running",
            "done": 0,
            "ready": 0,
            "failed": 0,
            "total": len(work),
        }
    )
    telemetry.emit({"type": "nobg_started", "job_id": job_id, "mode": mode, "pending_in_queue": len(work)})

    done = ok = failed = 0

    def _one(idx: int, gen_run: str, cid: int, src: Path) -> tuple[str, str, int, str | None]:
        try:
            telemetry.emit(
                {"type": "nobg_item_start", "job_id": job_id, "idx": idx, "gen_run": gen_run, "category_id": cid}
            )
            out_img = nobg_target_path(base, job_id, gen_run, cid)
            out_img.parent.mkdir(parents=True, exist_ok=True)
            cut = strip_background_png(src.read_bytes(), rembg_opts)
            out_img.write_bytes(cut)
            meta_src = src.parent / "meta.json"
            if meta_src.is_file():
                meta = json.loads(meta_src.read_text(encoding="utf-8"))
                meta["nobg"] = {"job_id": job_id, "source_gen_run": gen_run, "source_image": str(src)}
                (out_img.parent / "meta.json").write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            rec = {
                "gen_run": gen_run,
                "category_id": cid,
                "status": "ready",
                "source": str(src),
                "output": str(out_img),
            }
            with open(manifest_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            telemetry.emit(
                {"type": "nobg_item_ready", "job_id": job_id, "idx": idx, "gen_run": gen_run, "category_id": cid}
            )
            return ("ready", gen_run, cid, None)
        except Exception as e:
            log.exception("nobg failed %s/%s", gen_run, cid)
            rec = {"gen_run": gen_run, "category_id": cid, "status": "failed", "error": str(e)}
            with open(manifest_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            telemetry.emit(
                {
                    "type": "nobg_item_failed",
                    "job_id": job_id,
                    "idx": idx,
                    "gen_run": gen_run,
                    "category_id": cid,
                    "error": str(e),
                }
            )
            return ("failed", gen_run, cid, str(e))

    if workers <= 1:
        for idx, (gen_run, cid, src) in enumerate(work, 1):
            st, _, _, _ = _one(idx, gen_run, cid, src)
            if st == "ready":
                ok += 1
            else:
                failed += 1
            done += 1
            telemetry.write_state(
                {
                    "job_id": job_id,
                    "kind": "nobg",
                    "status": "running",
                    "done": done,
                    "ready": ok,
                    "failed": failed,
                    "total": len(work),
                }
            )
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {}
            for i, (g, c, s) in enumerate(work, 1):
                futs[ex.submit(_one, i, g, c, s)] = (i, g, c)
            for fut in as_completed(futs):
                st, _, _, _ = fut.result()
                if st == "ready":
                    ok += 1
                else:
                    failed += 1
                done += 1
                telemetry.write_state(
                    {
                        "job_id": job_id,
                        "kind": "nobg",
                        "status": "running",
                        "done": done,
                        "ready": ok,
                        "failed": failed,
                        "total": len(work),
                    }
                )

    telemetry.emit({"type": "nobg_finished", "job_id": job_id, "done": done, "ready": ok, "failed": failed})
    telemetry.write_state(
        {
            "job_id": job_id,
            "kind": "nobg",
            "status": "finished",
            "done": done,
            "ready": ok,
            "failed": failed,
            "total": len(work),
        }
    )
    log.info("nobg job %s: total=%s ready=%s failed=%s manifest=%s", job_id, done, ok, failed, manifest_path)
    return manifest_path
