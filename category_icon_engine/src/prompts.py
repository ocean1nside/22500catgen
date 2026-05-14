from __future__ import annotations

import hashlib


def prompt_fingerprint(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]


def build_icon_prompt(
    template: str,
    *,
    category: str,
    background_hex: str = "#dce8f5",
) -> str:
    """Подстановки: {category}, {background_hex} (ровный фон в промпте — для контраста с rembg)."""
    return template.format(category=category.strip(), background_hex=background_hex.strip())
