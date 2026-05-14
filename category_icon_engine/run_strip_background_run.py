"""
Пакетное удаление фона для уже сгенерированного прогона (raw-only).

Без --run-id: в консоли показывается нумерованный список папок в output/generate/
(новые сверху), вводится только номер строки — так стабильнее в PowerShell/Cursor.

С --run-id: сразу обработка. Группировка по SHA256(image_raw.png): один rembg на группу,
image.png копируется во все реплики.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _configure_console_friendly() -> None:
    """PowerShell: не красить INFO как ошибки; убрать tqdm-полосы при скачивании моделей."""
    import os

    os.environ.setdefault("TQDM_DISABLE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def _venv_python() -> Path | None:
    p = _ROOT / ".venv" / "Scripts" / "python.exe"
    return p if p.is_file() else None


def _maybe_reexec_with_project_venv() -> None:
    """
    Если rembg нет в текущем python, но есть .venv — запуск копии скрипта через venv.

    Раньше использовали os.execv: на Windows/встроенном терминале Cursor после overlay
    PowerShell иногда рисует лишнюю строку PS ...> между «псевдо-выходом» и реальным вводом.
    subprocess.run блокирует родительский python до конца дочернего — одна сессия ввода.
    """
    try:
        import rembg  # noqa: F401
    except ModuleNotFoundError:
        pass
    else:
        return
    vp = _venv_python()
    if not vp or Path(sys.executable).resolve() == vp.resolve():
        return
    script = Path(__file__).resolve()
    sys.stdout.flush()
    sys.stderr.flush()
    rc = subprocess.run(
        [str(vp), str(script), *sys.argv[1:]],
        stdin=sys.stdin,
        stdout=sys.stdout,
        stderr=sys.stderr,
        check=False,
    ).returncode
    raise SystemExit(rc)


def _die_if_no_rembg() -> None:
    try:
        import rembg  # noqa: F401
    except ModuleNotFoundError:
        vp = _venv_python()
        print(
            "Не найден пакет rembg для этого Python:\n"
            f"  интерпретатор: {sys.executable}\n",
            flush=True,
        )
        if vp:
            print(
                "Запусти через venv проекта:\n"
                f"  {vp} {Path(__file__).name}\n"
                f"  {vp} -m pip install -r requirements.txt\n",
                flush=True,
            )
        else:
            print(
                "Создай venv в папке category_icon_engine:\n"
                "  python -m venv .venv\n"
                "  .venv\\Scripts\\pip install -r requirements.txt\n",
                flush=True,
            )
        sys.exit(1)


from src.bg_remove import strip_background_png  # noqa: E402
from src.console_util import read_prompt_line  # noqa: E402
from src.output_layout import generate_root, output_base  # noqa: E402

_RUN_ID_RE = re.compile(r"^\d{8}_\d{6}$")


def _load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _nobg_rembg_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    nobg = cfg.get("nobg") or {}
    r = nobg.get("rembg")
    return dict(r) if isinstance(r, dict) else {}


def _normalize_run_id(s: str) -> str:
    t = (s or "").strip().strip('"').rstrip("/\\")
    if not t:
        return ""
    p = Path(t)
    if p.name and (len(p.parts) > 1 or "/" in t or "\\" in t):
        return p.name
    return t


def _menu_pick_run_id(cfg: dict[str, Any]) -> str | None:
    """Меню без длинного русского prompt — только номер (дружелюбно к PowerShell)."""
    gr = generate_root(output_base(cfg))
    if not gr.is_dir():
        print(f"Нет каталога: {gr}", flush=True)
        return None
    names = sorted(
        (p.name for p in gr.iterdir() if p.is_dir() and _RUN_ID_RE.match(p.name)),
        reverse=True,
    )
    if not names:
        print(f"В {gr} нет папок прогона (YYYYMMDD_HHMMSS).", flush=True)
        return None
    print("", flush=True)
    print("=== rembg: пакет по прогону (один вызов на одинаковый image_raw.png) ===", flush=True)
    print(f"Каталог: {gr}", flush=True)
    print("", flush=True)
    for i, n in enumerate(names, 1):
        print(f"  [{i}]  {n}", flush=True)
    print("  [0]  выход", flush=True)
    print("", flush=True)
    for attempt in range(6):
        legend = (
            "Номер строки из списка выше (0 = выход). Ввод — на строке после >>> ниже."
            if attempt == 0
            else "Повтори номер (0 = выход)."
        )
        raw = read_prompt_line(legend=legend)
        if raw in ("0", "", "q", "Q"):
            return None
        try:
            k = int(raw)
        except ValueError:
            print("Нужно целое число.", flush=True)
            continue
        if 1 <= k <= len(names):
            return names[k - 1]
        print("Вне диапазона.", flush=True)
    print("Слишком много неверных попыток.", flush=True)
    return None


def _collect_groups(run_dir: Path) -> dict[str, list[Path]]:
    groups: dict[str, list[Path]] = defaultdict(list)
    if not run_dir.is_dir():
        raise FileNotFoundError(f"Нет папки прогона: {run_dir}")
    for child in sorted(run_dir.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        raw = child / "image_raw.png"
        if not raw.is_file():
            continue
        h = hashlib.sha256(raw.read_bytes()).hexdigest()
        groups[h].append(child)
    return dict(groups)


def main() -> None:
    import os

    os.environ.setdefault("TQDM_DISABLE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

    _maybe_reexec_with_project_venv()

    p = argparse.ArgumentParser(description="rembg по прогону: дедуп по одинаковому image_raw.png")
    p.add_argument("--config", default=str(_ROOT / "config.yaml"))
    p.add_argument("--run-id", default=None, help="Папка в generate/ (без меню)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    cfg_path = Path(args.config).expanduser()
    cfg = _load_yaml(cfg_path)

    if args.run_id:
        rid = _normalize_run_id(args.run_id.strip())
        if not _RUN_ID_RE.match(rid):
            print("Неверный --run-id: нужен YYYYMMDD_HHMMSS", flush=True)
            sys.exit(2)
    else:
        rid = _menu_pick_run_id(cfg)
        if not rid:
            sys.exit(0)

    _configure_console_friendly()
    _die_if_no_rembg()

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
    log = logging.getLogger("strip_bg_run")

    rembg_opts = _nobg_rembg_settings(cfg)
    run_dir = generate_root(output_base(cfg)) / rid

    groups = _collect_groups(run_dir)
    n_dirs = sum(len(v) for v in groups.values())
    if not groups:
        log.error("Не найдено ни одной image_raw.png под %s", run_dir)
        sys.exit(1)

    log.info("Прогон %s: папок с raw %s, уникальных картинок (групп) %s", rid, n_dirs, len(groups))

    for gi, (h, dirs) in enumerate(sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])), 1):
        dirs_sorted = sorted(dirs, key=lambda d: d.name)
        canon = dirs_sorted[0]
        raw_bytes = (canon / "image_raw.png").read_bytes()
        log.info(
            "Группа %s/%s: sha256=%s… реплик=%s (эталон %s)",
            gi,
            len(groups),
            h[:16],
            len(dirs_sorted),
            canon.name,
        )
        nobg = strip_background_png(raw_bytes, rembg_opts)
        for d in dirs_sorted:
            (d / "image.png").write_bytes(nobg)
            log.debug("image.png → %s", d.name)

    log.info("Готово: записан image.png в %s папок", n_dirs)


if __name__ == "__main__":
    main()
