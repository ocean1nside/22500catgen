"""Локальное удаление фона (прозрачный PNG). Без платных API."""

from __future__ import annotations

import contextlib
import io
import threading
from typing import Any

_thread_local = threading.local()


def _rembg_session(model: str):
    """Один session на поток (onnx + пул воркеров)."""
    cur = getattr(_thread_local, "rembg_model", None), getattr(_thread_local, "rembg_session", None)
    if cur[0] == model and cur[1] is not None:
        return cur[1]
    try:
        from rembg.session_factory import new_session
    except ImportError as e:
        raise RuntimeError(
            "Для remove_background установите зависимости: pip install rembg onnxruntime"
        ) from e
    sess = new_session(model)
    _thread_local.rembg_model = model
    _thread_local.rembg_session = sess
    return sess


def strip_background_png(image_bytes: bytes, rembg_settings: dict[str, Any] | None = None) -> bytes:
    """
    Возвращает PNG с альфа-каналом.
    Требует пакет `rembg` (ONNX, первый запуск скачает модель ~176MB).

    rembg_settings (из config nobg.rembg): model, alpha_matting, пороги matting, post_process_mask.
    Это не chroma-key: модель сегментации; alpha matting и модель isnet-general-use часто мягче по краям.
    """
    try:
        from rembg import remove
    except ImportError as e:
        raise RuntimeError(
            "Для remove_background установите зависимости: pip install rembg onnxruntime"
        ) from e

    s = rembg_settings or {}
    model = str(s.get("model") or "u2net")
    session = _rembg_session(model)

    kwargs: dict[str, Any] = {
        "session": session,
        "alpha_matting": bool(s.get("alpha_matting", False)),
        "alpha_matting_foreground_threshold": int(s.get("alpha_matting_foreground_threshold", 240)),
        "alpha_matting_background_threshold": int(s.get("alpha_matting_background_threshold", 10)),
        "alpha_matting_erode_size": int(s.get("alpha_matting_erode_size", 10)),
        "post_process_mask": bool(s.get("post_process_mask", False)),
    }
    # pymatting при alpha_matting печатает тысячи строк "iteration ..." в stdout.
    _out_sink = io.StringIO()
    with contextlib.redirect_stdout(_out_sink):
        return remove(image_bytes, **kwargs)
