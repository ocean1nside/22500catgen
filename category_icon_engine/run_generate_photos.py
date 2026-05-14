"""
Только генерация BFL по jsonl: спросить сколько фото → sequential с начала файла.
Rembg не вызывается (удаление фона — отдельный процесс позже).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.console_util import read_prompt_line  # noqa: E402
from src.llm_pipeline import run_llm_jsonl_pipeline  # noqa: E402


def _parse_count(s: str) -> int:
    t = (s or "").strip().lower()
    if t in ("", "all", "*"):
        return 0
    try:
        n = int(t)
    except ValueError as e:
        raise ValueError("Нужно положительное число или all") from e
    if n < 1:
        raise ValueError("Нужно число ≥ 1 или all")
    return n


def main() -> None:
    p = argparse.ArgumentParser(description="BFL: N фото по jsonl, без rembg")
    p.add_argument("--config", default=str(_ROOT / "config.yaml"))
    p.add_argument(
        "--jsonl",
        default=None,
        help="Путь к jsonl (иначе generation.llm_jsonl_path из config)",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    import os

    os.environ.setdefault("TQDM_DISABLE", "1")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass

    _bc: dict = dict(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    try:
        _bc["force"] = True
        logging.basicConfig(**_bc)
    except TypeError:
        _bc.pop("force", None)
        logging.basicConfig(**_bc)

    raw = read_prompt_line(
        legend="Сколько фото сгенерировать с начала jsonl? Число или all. Ввод на строке после >>>."
    ).strip()
    try:
        limit = _parse_count(raw)
    except ValueError as e:
        print(e, flush=True)
        sys.exit(2)

    overrides: dict[str, object] = {
        "mode": "sequential",
        "limit": limit,
        "skip_remove_background": True,
    }
    if args.jsonl:
        overrides["llm_jsonl_path"] = args.jsonl

    run_llm_jsonl_pipeline(str(Path(args.config).expanduser()), overrides=overrides)


if __name__ == "__main__":
    main()
