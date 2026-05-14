from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)


class BFLClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model_path: str,
        width: int,
        height: int,
        poll_interval: float = 0.5,
    ) -> None:
        self._api_key = api_key
        self._url = base_url.rstrip("/") + model_path
        self._width = width
        self._height = height
        self._poll_interval = poll_interval

    def _headers(self) -> dict[str, str]:
        return {
            "accept": "application/json",
            "x-key": self._api_key,
            "Content-Type": "application/json",
        }

    def generate_image_url(self, prompt: str) -> tuple[str, str]:
        """
        POST задачу, поллинг до Ready, вернуть (request_id, signed_sample_url).
        Signed URL живёт ~10 минут — сразу скачивайте файл.
        """
        with httpx.Client(timeout=120.0) as client:
            r = client.post(
                self._url,
                headers=self._headers(),
                json={"prompt": prompt, "width": self._width, "height": self._height},
            )
            r.raise_for_status()
            data: dict[str, Any] = r.json()
            request_id = str(data.get("id", ""))
            polling_url = data.get("polling_url")
            if not polling_url:
                raise RuntimeError(f"Нет polling_url в ответе: {data!r}")

            deadline = time.monotonic() + 600.0
            while time.monotonic() < deadline:
                time.sleep(self._poll_interval)
                pr = client.get(
                    polling_url,
                    headers={"accept": "application/json", "x-key": self._api_key},
                    params={"id": request_id},
                )
                pr.raise_for_status()
                st = pr.json()
                status = st.get("status")
                if status == "Ready":
                    sample = st.get("result", {}).get("sample")
                    if not sample:
                        raise RuntimeError(f"Ready но нет result.sample: {st!r}")
                    return request_id, str(sample)
                if status in ("Error", "Failed"):
                    raise RuntimeError(f"BFL ошибка: {st!r}")
            raise TimeoutError("Истёк таймаут ожидания генерации")

    def download_url_to_file(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with httpx.Client(timeout=120.0) as client:
            r = client.get(url)
            r.raise_for_status()
            dest.write_bytes(r.content)


def load_api_key(*, env_name: str = "BFL_API_KEY", file_path: str | None) -> str:
    v = os.environ.get(env_name, "").strip()
    if v:
        return v
    if file_path and Path(file_path).is_file():
        line = Path(file_path).read_text(encoding="utf-8").strip().splitlines()[0].strip()
        if line:
            return line
    raise RuntimeError(
        f"Задайте {env_name} или api_key_file с первой строкой ключа (см. config.example.yaml)"
    )
