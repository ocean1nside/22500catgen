"""
Полный проход: чтение jsonl из openai_describe.jsonl_path, OpenAI gpt-4o-mini -> запись в output (по умолчанию llm_v2).

  .venv\\Scripts\\python run_openai_descriptions.py --config config.yaml

Исходный файл не меняется. Выход: wb+flush в llm_v2 и дубль строк в runs/describe_openai_progress.jsonl (если редактор не обновляет вкладку). parallel в yaml. .bak_* у выхода. Лог: runs/describe_openai_*.log
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.openai_jsonl_descriptions import run_openai_jsonl_descriptions  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="OpenAI: semantic generated_description for jsonl")
    p.add_argument("--config", default=str(_ROOT / "config.yaml"))
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log_path = run_openai_jsonl_descriptions(args.config)
    print("Log:", log_path)


if __name__ == "__main__":
    main()
