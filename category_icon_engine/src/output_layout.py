"""Корневая структура output: generate/ и nobg/."""

from __future__ import annotations

import re
from pathlib import Path

_RUN_ID_RE = re.compile(r"^[0-9]{8}_[0-9]{6}$")


def output_base(cfg: dict) -> Path:
    p = cfg.get("paths") or {}
    return Path(p.get("output_dir") or Path(__file__).resolve().parent.parent / "output").resolve()


def generate_root(base: Path) -> Path:
    return base / "generate"


def nobg_root(base: Path) -> Path:
    return base / "nobg"


def list_generation_tasks(base: Path) -> list[tuple[str, int, Path]]:
    """
    Все сгенерированные image.png: (gen_run_id, category_id, path).
    Учитывает output/generate/<run>/… и старый плоский output/<run>/… (без generate/).
    """
    out: list[tuple[str, int, Path]] = []

    gr = generate_root(base)
    if gr.is_dir():
        for rd in sorted(gr.iterdir()):
            if not rd.is_dir() or not _RUN_ID_RE.match(rd.name):
                continue
            for cid_dir in rd.iterdir():
                if not cid_dir.is_dir() or not cid_dir.name.isdigit():
                    continue
                img = cid_dir / "image.png"
                if img.is_file():
                    out.append((rd.name, int(cid_dir.name), img))

    for rd in sorted(base.iterdir()):
        if rd.name in ("generate", "nobg") or not rd.is_dir() or not _RUN_ID_RE.match(rd.name):
            continue
        for cid_dir in rd.iterdir():
            if not cid_dir.is_dir() or not cid_dir.name.isdigit():
                continue
            img = cid_dir / "image.png"
            if img.is_file():
                out.append((rd.name, int(cid_dir.name), img))
    return out


def has_nobg_result(base: Path, gen_run_id: str, category_id: int) -> bool:
    root = nobg_root(base)
    if not root.is_dir():
        return False
    for job in root.iterdir():
        if not job.is_dir():
            continue
        if (job / gen_run_id / str(category_id) / "image.png").is_file():
            return True
    return False


def nobg_target_path(base: Path, job_id: str, gen_run_id: str, category_id: int) -> Path:
    return nobg_root(base) / job_id / gen_run_id / str(category_id) / "image.png"
