"""
CLI: генерация иконок категорий через BFL FLUX (скелет).

Пример:
  cd category_icon_engine
  python -m venv .venv
  .venv\\Scripts\\activate
  pip install -r requirements.txt
  copy config.example.yaml config.yaml
  python run.py --config config.yaml

  Локальный монитор в браузере:
  python web_ui.py
  → http://127.0.0.1:8765/
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.pipeline import run_pipeline  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="Category icon engine (BFL FLUX)")
    p.add_argument(
        "--config",
        default=str(_ROOT / "config.example.yaml"),
        help="Путь к config.yaml",
    )
    p.add_argument(
        "--mode",
        choices=["random_one", "random_batch", "sequential"],
        default=None,
        help="Переопределить generation.mode",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Переопределить generation.limit (0=без лимита)",
    )
    p.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Переопределить generation.batch_size",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Переопределить generation.workers",
    )
    p.add_argument(
        "--llm-jsonl",
        default=None,
        help="Переопределить generation.llm_jsonl_path (только при source=llm_jsonl)",
    )
    p.add_argument(
        "--raw-only",
        action="store_true",
        help="Только сырой PNG от BFL (без rembg); см. generation.skip_remove_background",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="DEBUG логи",
    )
    args = p.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass
    _log_kw: dict = dict(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    try:
        _log_kw["force"] = True
        logging.basicConfig(**_log_kw)
    except TypeError:
        _log_kw.pop("force", None)
        logging.basicConfig(**_log_kw)

    cfg_path = str(Path(args.config).expanduser())
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    gen = cfg.get("generation") or {}
    source = str(gen.get("source") or "sql").strip().lower()

    if source == "llm_jsonl":
        from src.llm_pipeline import run_llm_jsonl_pipeline

        ov = {
                "mode": args.mode,
                "limit": args.limit,
                "batch_size": args.batch_size,
                "workers": args.workers,
                "llm_jsonl_path": args.llm_jsonl,
            }
        if args.raw_only:
            ov["skip_remove_background"] = True
        run_llm_jsonl_pipeline(cfg_path, overrides=ov)
    else:
        run_pipeline(
            cfg_path,
            overrides={
                "mode": args.mode,
                "limit": args.limit,
                "batch_size": args.batch_size,
                "workers": args.workers,
            },
        )


if __name__ == "__main__":
    main()
