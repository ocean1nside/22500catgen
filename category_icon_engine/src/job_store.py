from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class JobRecord:
    category_id: int
    category_name: str
    prompt: str
    prompt_fp: str
    status: str  # planned | submitted | ready | failed | skipped
    detail: str | None = None
    request_id: str | None = None
    image_url: str | None = None
    local_path: str | None = None

    def to_json_line(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False) + "\n"


def append_manifest(path: Path, record: JobRecord) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(record.to_json_line())


def load_done_category_ids(manifest_path: Path) -> set[int]:
    if not manifest_path.is_file():
        return set()
    done: set[int] = set()
    with open(manifest_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj: dict[str, Any] = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("status") in ("ready", "skipped"):
                done.add(int(obj["category_id"]))
    return done
