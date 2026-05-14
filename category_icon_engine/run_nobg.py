"""
Локальное удаление фона (rembg) для уже сгенерированных картинок.
Не вызывает BFL.

  .venv\\Scripts\\python run_nobg.py --config config.yaml --mode random_one
  .venv\\Scripts\\python run_nobg.py --config config.yaml --mode random_batch --batch-size 20
  .venv\\Scripts\\python run_nobg.py --config config.yaml --mode sequential_full --limit 500 --workers 2
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.nobg_pipeline import run_nobg_pipeline  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="Удаление фона (rembg) для output/generate")
    p.add_argument("--config", default=str(_ROOT / "config.yaml"))
    p.add_argument(
        "--mode",
        choices=["random_one", "random_batch", "sequential_full"],
        required=True,
    )
    p.add_argument("--batch-size", type=int, default=12)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    run_nobg_pipeline(
        args.config,
        mode=args.mode,
        batch_size=args.batch_size,
        limit=args.limit,
        workers=args.workers,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
