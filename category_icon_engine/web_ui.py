"""
Локальный веб-интерфейс: статусы прогонов, манифесты, открытие report.html и картинок.

Запуск (из папки category_icon_engine):

  .venv\\Scripts\\python web_ui.py
  .venv\\Scripts\\python web_ui.py --port 8765 --config config.yaml

В браузере: http://127.0.0.1:8765/
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import yaml

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _python_for_cli_scripts() -> str:
    """Дочерние скрипты (describe и т.д.) — из .venv, если он есть, иначе текущий интерпретатор."""
    venv_py = _ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def _load_config_path(arg: str | None) -> Path:
    for name in (arg, str(_ROOT / "config.yaml"), str(_ROOT / "config.example.yaml")):
        if not name:
            continue
        p = Path(name)
        if p.is_file():
            return p
    return _ROOT / "config.example.yaml"


def _load_dirs(config_path: Path) -> tuple[Path, Path]:
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    p = cfg.get("paths") or {}
    out = Path(p.get("output_dir") or (_ROOT / "output"))
    man = Path(p.get("manifest_dir") or (_ROOT / "runs"))
    return out.resolve(), man.resolve()


_RUN_ID_RE = re.compile(r"^[0-9]{8}_[0-9]{6}$")
_SAFE_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CID_RE = re.compile(r"^[0-9]+$")


def _path_segment_ok(seg: str) -> bool:
    if not seg or seg in (".", "..") or "/" in seg or "\\" in seg:
        return False
    if seg in ("generate", "nobg"):
        return True
    if _RUN_ID_RE.match(seg):
        return True
    if _CID_RE.match(seg):
        return True
    if _SAFE_FILE_RE.match(seg):
        return True
    return False


def _serve_output_file(out_root: Path, rest: str) -> tuple[bytes, str] | None:
    parts = [p for p in rest.strip("/").split("/") if p]
    if not parts or not all(_path_segment_ok(p) for p in parts):
        return None
    full = out_root.joinpath(*parts).resolve()
    try:
        full.relative_to(out_root)
    except ValueError:
        return None
    if not full.is_file():
        return None
    ctype, _ = mimetypes.guess_type(str(full))
    return full.read_bytes(), ctype or "application/octet-stream"


def _find_state_dir(out_root: Path, run_id: str) -> Path | None:
    for cand in (out_root / "generate" / run_id, out_root / "nobg" / run_id, out_root / run_id):
        if (cand / "state.json").is_file():
            return cand
    return None


def _safe_join(base: Path, *parts: str) -> Path | None:
    p = base.joinpath(*parts).resolve()
    try:
        p.relative_to(base)
    except ValueError:
        return None
    return p


def _count_manifest(path: Path) -> tuple[int, dict[str, int]]:
    c: Counter[str] = Counter()
    n = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            st = str(o.get("status") or "?")
            c[st] += 1
            n += 1
    return n, dict(c)

def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None

def _paths_for_server(httpd: ThreadingHTTPServer) -> tuple[Path, Path, Path]:
    """Каждый раз заново: если появился config.yaml, подхватим без перезапуска UI."""
    cfg = _load_config_path(getattr(httpd, "config_cli_arg", None))
    out_dir, man_dir = _load_dirs(cfg)
    return cfg, out_dir, man_dir


def _serve_events(*, path: Path, from_offset: int) -> tuple[bytes, int]:
    if not path.is_file():
        return b"", 0
    size = path.stat().st_size
    if from_offset < 0 or from_offset > size:
        from_offset = 0
    with open(path, "rb") as f:
        f.seek(from_offset)
        chunk = f.read(256 * 1024)  # 256KB порциями
        next_offset = f.tell()
    return chunk, next_offset


class Handler(BaseHTTPRequestHandler):
    server_version = "CategoryIconUI/2.0"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: object) -> None:
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, b, "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        qs = parse_qs(parsed.query or "")

        if path == "/api/summary":
            return self._api_summary()

        if path == "/api/ui-info":
            return self._json(
                HTTPStatus.OK,
                {
                    "service": "category_icon_engine.web_ui",
                    "actions": ["generate_bfl", "remove_background_rembg"],
                    "hint": "В шапке страницы три кнопки: Обновить, Генерация (BFL), Удалить фон (rembg).",
                },
            )

        if path == "/api/live":
            return self._api_live()

        if path.startswith("/api/run/") and path.endswith("/state"):
            run_id = unquote(path.removeprefix("/api/run/").removesuffix("/state").strip("/"))
            return self._api_run_state(run_id)

        if path.startswith("/api/run/") and path.endswith("/events"):
            run_id = unquote(path.removeprefix("/api/run/").removesuffix("/events").strip("/"))
            from_offset = int((qs.get("from") or ["0"])[0] or "0")
            return self._api_run_events(run_id, from_offset=from_offset)

        if path.startswith("/api/manifest/"):
            name = unquote(path.removeprefix("/api/manifest/").lstrip("/"))
            return self._api_manifest_raw(name)

        if path.startswith("/output/"):
            _, out_dir, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
            rest = path.removeprefix("/output/").lstrip("/")
            parts = [p for p in rest.split("/") if p]
            if len(parts) == 2 and parts[0] == "generate" and _RUN_ID_RE.match(parts[1]):
                return self._redirect(f"/output/generate/{parts[1]}/report.html")
            if len(parts) == 1 and _RUN_ID_RE.match(parts[0]):
                return self._redirect(f"/output/{parts[0]}/report.html")
            got = _serve_output_file(out_dir, rest)
            if got:
                body, ctype = got
                return self._send(HTTPStatus.OK, body, ctype)
            return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")

        if path == "/" or path == "/index.html":
            return self._dashboard()

        return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/start":
            return self._api_start()
        if parsed.path == "/api/nobg-start":
            return self._api_nobg_start()
        if parsed.path == "/api/describe-start":
            return self._api_describe_start()
        return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")

    def _api_summary(self) -> None:
        cfg_path, out_dir, man_dir = _paths_for_server(self.server)  # type: ignore[arg-type]

        manifests: list[dict] = []
        if man_dir.is_dir():
            for p in sorted(man_dir.glob("manifest_*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
                total, by = _count_manifest(p)
                manifests.append(
                    {
                        "file": p.name,
                        "mtime": int(p.stat().st_mtime),
                        "total": total,
                        "by_status": by,
                        "url_raw": f"/api/manifest/{p.name}",
                    }
                )

        outputs: list[dict] = []
        gen_root = out_dir / "generate"
        if gen_root.is_dir():
            for d in sorted(gen_root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not d.is_dir() or not _RUN_ID_RE.match(d.name):
                    continue
                rep = d / "report.html"
                state = _read_json(d / "state.json") or {}
                n_png = len(list(d.rglob("*.png")))
                outputs.append(
                    {
                        "bucket": "generate",
                        "run_id": d.name,
                        "report_url": f"/output/generate/{d.name}/report.html",
                        "png_count": n_png,
                        "has_report": rep.is_file(),
                        "has_state": (d / "state.json").is_file(),
                        "state": state,
                        "mtime": int(d.stat().st_mtime),
                    }
                )

        nobg_root = out_dir / "nobg"
        nobg_runs: list[dict] = []
        if nobg_root.is_dir():
            for d in sorted(nobg_root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not d.is_dir() or not _RUN_ID_RE.match(d.name):
                    continue
                state = _read_json(d / "state.json") or {}
                n_png = len(list(d.rglob("*.png")))
                nobg_runs.append(
                    {
                        "bucket": "nobg",
                        "job_id": d.name,
                        "png_count": n_png,
                        "has_state": (d / "state.json").is_file(),
                        "state": state,
                        "mtime": int(d.stat().st_mtime),
                    }
                )

        legacy: list[dict] = []
        if out_dir.is_dir():
            for d in sorted(out_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not d.is_dir() or not _RUN_ID_RE.match(d.name):
                    continue
                if d.name in ("generate", "nobg"):
                    continue
                rep = d / "report.html"
                state = _read_json(d / "state.json") or {}
                n_png = len(list(d.rglob("*.png")))
                legacy.append(
                    {
                        "bucket": "legacy",
                        "run_id": d.name,
                        "report_url": f"/output/{d.name}/report.html",
                        "png_count": n_png,
                        "has_report": rep.is_file(),
                        "has_state": (d / "state.json").is_file(),
                        "state": state,
                        "mtime": int(d.stat().st_mtime),
                    }
                )

        nobg_manifests: list[dict] = []
        if man_dir.is_dir():
            for p in sorted(man_dir.glob("nobg_manifest_*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
                total, by = _count_manifest(p)
                nobg_manifests.append(
                    {
                        "file": p.name,
                        "mtime": int(p.stat().st_mtime),
                        "total": total,
                        "by_status": by,
                        "url_raw": f"/api/manifest/{p.name}",
                    }
                )

        self._json(
            HTTPStatus.OK,
            {
                "config_path": str(cfg_path),
                "output_dir": str(out_dir),
                "manifest_dir": str(man_dir),
                "manifests": manifests,
                "outputs": outputs,
                "nobg_runs": nobg_runs,
                "legacy_outputs": legacy,
                "nobg_manifests": nobg_manifests,
            },
        )

    def _api_live(self) -> None:
        _, out_dir, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
        candidates: list[tuple[float, str, str | None, Path]] = []
        gr = out_dir / "generate"
        if gr.is_dir():
            for d in gr.iterdir():
                stp = d / "state.json"
                if d.is_dir() and _RUN_ID_RE.match(d.name) and stp.is_file():
                    candidates.append(
                        (stp.stat().st_mtime, d.name, f"/output/generate/{d.name}/report.html", d)
                    )
        nr = out_dir / "nobg"
        if nr.is_dir():
            for d in nr.iterdir():
                stp = d / "state.json"
                if d.is_dir() and _RUN_ID_RE.match(d.name) and stp.is_file():
                    candidates.append((stp.stat().st_mtime, d.name, None, d))
        for d in out_dir.iterdir():
            if d.name in ("generate", "nobg") or not d.is_dir() or not _RUN_ID_RE.match(d.name):
                continue
            stp = d / "state.json"
            if stp.is_file():
                candidates.append((stp.stat().st_mtime, d.name, f"/output/{d.name}/report.html", d))
        if not candidates:
            return self._json(HTTPStatus.OK, {"ok": True, "run_id": None})
        candidates.sort(key=lambda x: x[0], reverse=True)
        _mtime, run_id, report_url, dpath = candidates[0]
        st = _read_json(dpath / "state.json") or {}
        return self._json(
            HTTPStatus.OK,
            {
                "ok": True,
                "run_id": run_id,
                "state": st,
                "report_url": report_url,
            },
        )

    def _api_run_state(self, run_id: str) -> None:
        if not _RUN_ID_RE.match(run_id):
            return self._send(HTTPStatus.BAD_REQUEST, b"Bad run_id", "text/plain; charset=utf-8")
        _, out_dir, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
        d = _find_state_dir(out_dir, run_id)
        if not d:
            return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")
        p = d / "state.json"
        self._send(HTTPStatus.OK, p.read_bytes(), "application/json; charset=utf-8")

    def _api_run_events(self, run_id: str, *, from_offset: int) -> None:
        if not _RUN_ID_RE.match(run_id):
            return self._send(HTTPStatus.BAD_REQUEST, b"Bad run_id", "text/plain; charset=utf-8")
        _, out_dir, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
        d = _find_state_dir(out_dir, run_id)
        if not d:
            return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")
        p = d / "events.jsonl"
        chunk, next_offset = _serve_events(path=p, from_offset=from_offset)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("X-Next-Offset", str(next_offset))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(chunk)

    def _api_manifest_raw(self, name: str) -> None:
        if not (name.startswith("manifest_") or name.startswith("nobg_manifest_")) or ".." in name or "/" in name or "\\" in name:
            return self._send(HTTPStatus.BAD_REQUEST, b"Bad manifest name", "text/plain; charset=utf-8")
        _, _, man_dir = _paths_for_server(self.server)  # type: ignore[arg-type]
        p = _safe_join(man_dir, name)
        if not p or not p.is_file():
            return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")
        body = p.read_bytes()
        self._send(HTTPStatus.OK, body, "application/x-ndjson; charset=utf-8")

    def _serve_file(self, base: Path, run_id: str, filename: str) -> None:
        if not _SAFE_FILE_RE.match(filename):
            return self._send(HTTPStatus.BAD_REQUEST, b"Bad filename", "text/plain; charset=utf-8")
        p = _safe_join(base, run_id, filename)
        if not p or not p.is_file():
            return self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")
        ctype, _ = mimetypes.guess_type(str(p))
        if not ctype:
            ctype = "application/octet-stream"
        self._send(HTTPStatus.OK, p.read_bytes(), ctype)

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.end_headers()

    def _api_start(self) -> None:
        cfg_path, _, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else "{}"
        try:
            body = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            body = {}
        if not body.get("confirm"):
            return self._json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Нужно confirm: true в теле POST (защита от случайного клика)."},
            )
        mode = body.get("mode")
        limit = body.get("limit")
        batch_size = body.get("batch_size")
        workers = body.get("workers")

        run_py = _ROOT / "run.py"
        if not run_py.is_file():
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "run.py не найден"})

        cmd = [sys.executable, str(run_py), "--config", str(cfg_path)]
        if mode in ("random_one", "random_batch", "sequential"):
            cmd += ["--mode", str(mode)]
        if isinstance(limit, int) or (isinstance(limit, str) and str(limit).isdigit()):
            cmd += ["--limit", str(int(limit))]
        if isinstance(batch_size, int) or (isinstance(batch_size, str) and str(batch_size).isdigit()):
            cmd += ["--batch-size", str(int(batch_size))]
        if isinstance(workers, int) or (isinstance(workers, str) and str(workers).isdigit()):
            cmd += ["--workers", str(int(workers))]
        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_CONSOLE  # type: ignore[attr-defined]

        try:
            subprocess.Popen(cmd, cwd=str(_ROOT), creationflags=creationflags)
        except OSError as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(e)})

        return self._json(HTTPStatus.OK, {"ok": True, "command": " ".join(cmd)})

    def _api_nobg_start(self) -> None:
        cfg_path, _, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else "{}"
        try:
            body = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            body = {}
        if not body.get("confirm"):
            return self._json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Нужно confirm: true в теле POST."},
            )
        mode = body.get("mode")
        limit = body.get("limit")
        batch_size = body.get("batch_size")
        workers = body.get("workers")

        nobg_py = _ROOT / "run_nobg.py"
        if not nobg_py.is_file():
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "run_nobg.py не найден"})

        cmd = [sys.executable, str(nobg_py), "--config", str(cfg_path)]
        if mode in ("random_one", "random_batch", "sequential_full"):
            cmd += ["--mode", str(mode)]
        if isinstance(limit, int) or (isinstance(limit, str) and str(limit).isdigit()):
            cmd += ["--limit", str(int(limit))]
        if isinstance(batch_size, int) or (isinstance(batch_size, str) and str(batch_size).isdigit()):
            cmd += ["--batch-size", str(int(batch_size))]
        if isinstance(workers, int) or (isinstance(workers, str) and str(workers).isdigit()):
            cmd += ["--workers", str(int(workers))]
        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_CONSOLE  # type: ignore[attr-defined]

        try:
            subprocess.Popen(cmd, cwd=str(_ROOT), creationflags=creationflags)
        except OSError as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(e)})

        return self._json(HTTPStatus.OK, {"ok": True, "command": " ".join(cmd)})

    def _api_describe_start(self) -> None:
        cfg_path, _, _ = _paths_for_server(self.server)  # type: ignore[arg-type]
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else "{}"
        try:
            body = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            body = {}
        if not body.get("confirm"):
            return self._json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Нужно confirm: true в теле POST."},
            )
        script = _ROOT / "run_openai_descriptions.py"
        if not script.is_file():
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "run_openai_descriptions.py не найден"})
        cmd = [_python_for_cli_scripts(), str(script), "--config", str(cfg_path)]
        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_CONSOLE  # type: ignore[attr-defined]
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        try:
            subprocess.Popen(cmd, cwd=str(_ROOT), creationflags=creationflags, env=env)
        except OSError as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(e)})
        return self._json(HTTPStatus.OK, {"ok": True, "command": " ".join(cmd)})

    def _dashboard(self) -> None:
        html = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Category icons — локальный монитор</title>
  <style>
    :root { --bg:#0f1115; --card:#171a21; --bd:#2a3040; --tx:#e8eaed; --muted:#9aa0a6; --ok:#34a853; --err:#ea4335; --link:#8ab4f8; }
    * { box-sizing: border-box; }
    body { margin:0; font-family: ui-sans-serif, system-ui, Segoe UI, Roboto, Arial; background:var(--bg); color:var(--tx); }
    header { padding:16px 20px; border-bottom:1px solid var(--bd); display:flex; flex-direction:column; align-items:stretch; gap:10px; }
    h1 { font-size:18px; margin:0; font-weight:600; }
    .header-sub { margin:0; font-size:13px; color:var(--muted); line-height:1.45; max-width:720px; }
    .header-actions { display:flex; flex-wrap:wrap; gap:10px; align-items:center; }
    main { padding:16px 20px 40px; max-width:1200px; margin:0 auto; }
    .grid { display:grid; grid-template-columns: repeat(auto-fill, minmax(320px,1fr)); gap:14px; }
    .card { background:var(--card); border:1px solid var(--bd); border-radius:12px; padding:14px 16px; }
    .card h2 { margin:0 0 10px 0; font-size:14px; color:var(--muted); font-weight:600; text-transform:uppercase; letter-spacing:.04em; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:12px; color:var(--muted); word-break:break-all; }
    a { color:var(--link); text-decoration:none; }
    a:hover { text-decoration:underline; }
    table { width:100%; border-collapse:collapse; font-size:13px; }
    th, td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--bd); vertical-align:top; }
    th { color:var(--muted); font-weight:600; font-size:12px; }
    .pill { display:inline-block; padding:2px 8px; border-radius:999px; background:#222733; font-size:12px; margin-right:6px; margin-top:4px; }
    .ok { color:var(--ok); }
    .bad { color:var(--err); }
    .row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
    button { background:#1a73e8; color:#fff; border:0; border-radius:8px; padding:8px 14px; font-size:13px; cursor:pointer; }
    button:hover { filter:brightness(1.08); }
    button.secondary { background:#30343f; color:var(--tx); }
    iframe { width:100%; height:min(70vh, 720px); border:1px solid var(--bd); border-radius:12px; background:#fff; }
    .hint { font-size:12px; color:var(--muted); margin-top:8px; line-height:1.5; }
    .kpi { display:flex; gap:10px; flex-wrap:wrap; margin-top:10px; }
    .kpi .pill { background:#222733; }
    pre { margin:0; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:12px; white-space:pre-wrap; color:#cbd5e1; }
    /* modal + toast */
    .backdrop { position:fixed; inset:0; background:rgba(0,0,0,.55); display:none; align-items:center; justify-content:center; padding:18px; z-index:50; }
    .modal { width:min(720px, 100%); background:#12151c; border:1px solid var(--bd); border-radius:14px; overflow:hidden; }
    .modal header { border-bottom:1px solid var(--bd); padding:14px 16px; display:flex; justify-content:space-between; align-items:center; }
    .modal header h3 { margin:0; font-size:14px; color:var(--tx); font-weight:700; }
    .modal .body { padding:14px 16px; }
    .modal .footer { padding:14px 16px; border-top:1px solid var(--bd); display:flex; gap:10px; justify-content:flex-end; flex-wrap:wrap; }
    .form { display:grid; grid-template-columns: 1fr 1fr; gap:12px; }
    .field { display:flex; flex-direction:column; gap:6px; }
    label { font-size:12px; color:var(--muted); }
    input { background:#0b0d12; border:1px solid var(--bd); color:var(--tx); border-radius:10px; padding:9px 10px; font-size:13px; outline:none; }
    input[type="checkbox"] { width:16px; height:16px; }
    .full { grid-column: 1 / -1; }
    .modes { display:flex; gap:8px; flex-wrap:wrap; }
    .chip { background:#0b0d12; border:1px solid var(--bd); color:var(--tx); border-radius:999px; padding:7px 10px; font-size:12px; cursor:pointer; user-select:none; }
    .chip.active { border-color:#1a73e8; box-shadow: 0 0 0 2px rgba(26,115,232,.2) inset; }
    .toast { position:fixed; right:18px; bottom:18px; background:#12151c; border:1px solid var(--bd); border-radius:12px; padding:10px 12px; color:var(--tx); display:none; z-index:60; width:min(420px, calc(100% - 36px)); }
    .toast .t { font-weight:700; font-size:13px; }
    .toast .m { margin-top:4px; font-size:12px; color:var(--muted); white-space:pre-wrap; }
  </style>
</head>
<body>
  <header>
    <h1>Category icons — монитор прогонов</h1>
    <p class="header-sub">Кнопки: <strong>Генерация (BFL)</strong>, <strong>rembg</strong>, <strong>OpenAI описания</strong> — отдельные процессы. Пути и jsonl берутся из <span class="mono">config.yaml</span>.</p>
    <div class="header-actions">
      <button type="button" class="secondary" id="btn-refresh">Обновить</button>
      <button type="button" id="btn-start">Генерация (BFL)</button>
      <button type="button" id="btn-nobg">Удалить фон (rembg)</button>
      <button type="button" id="btn-describe">Описания (OpenAI)</button>
    </div>
  </header>
  <main>
    <div class="card" style="margin-bottom:14px;">
      <h2>Пути</h2>
      <div class="mono" id="paths"></div>
      <p class="hint">Генерация: <span class="mono">run.py</span> → <span class="mono">output/generate/</span>. rembg: <span class="mono">run_nobg.py</span>. Семантика jsonl: <span class="mono">run_openai_descriptions.py</span> (gpt-4o-mini, пути в <span class="mono">openai_describe</span>).</p>
      <div class="kpi" id="kpi"></div>
    </div>
    <div class="grid">
      <div class="card" style="grid-column: 1 / -1;">
        <h2>Последний отчёт (live)</h2>
        <div class="row" style="margin-bottom:10px;">
          <span id="iframe-label" class="mono"></span>
          <a id="iframe-open" href="#" target="_blank">Открыть во вкладке</a>
        </div>
        <iframe id="preview" title="report"></iframe>
        <p class="hint">Ниже — realtime события по очереди/статусам. Отображается prompt_preview (первые ~220 символов), request_id и ошибки.</p>
        <div class="row" style="margin-top:10px; justify-content:space-between;">
          <div class="mono" id="ev-meta"></div>
          <button type="button" class="secondary" id="btn-clear">Очистить лог на странице</button>
        </div>
        <pre id="events" style="margin-top:10px; background:#0b0d12; border:1px solid var(--bd); border-radius:12px; padding:12px; max-height:320px; overflow:auto;"></pre>
      </div>
      <div class="card">
        <h2>output/generate</h2>
        <div id="gen-table"></div>
      </div>
      <div class="card">
        <h2>output/nobg</h2>
        <div id="nobg-table"></div>
      </div>
      <div class="card">
        <h2>legacy (плоский output)</h2>
        <div id="legacy-table"></div>
      </div>
      <div class="card">
        <h2>Манифесты (generate)</h2>
        <div id="man-table"></div>
      </div>
      <div class="card">
        <h2>Манифесты nobg</h2>
        <div id="nobg-man-table"></div>
      </div>
    </div>
  </main>
  <!-- modal -->
  <div class="backdrop" id="backdrop" role="dialog" aria-modal="true" aria-hidden="true">
    <div class="modal">
      <header>
        <h3>Новый запуск</h3>
        <button type="button" class="secondary" id="btn-close">Закрыть</button>
      </header>
      <div class="body">
        <div class="field full">
          <label>Режим</label>
          <div class="modes">
            <div class="chip active" data-mode="random_one">1 случайная</div>
            <div class="chip" data-mode="random_batch">Тест‑пачка (случайные)</div>
            <div class="chip" data-mode="sequential">Боевой (по порядку)</div>
          </div>
          <div class="hint">`random_one` — быстро; `random_batch` — тюнинг пачкой; `sequential` — по порядку (используй limit для батчей).</div>
        </div>

        <div class="form" style="margin-top:12px;">
          <div class="field">
            <label>batch_size (для random_batch)</label>
            <input id="f-batch" type="number" min="1" step="1" value="12" />
          </div>
          <div class="field">
            <label>workers (параллельность)</label>
            <input id="f-workers" type="number" min="1" step="1" value="1" />
          </div>
          <div class="field">
            <label>limit (0 = без лимита)</label>
            <input id="f-limit" type="number" min="0" step="1" value="0" />
          </div>
          <div class="field">
            <label style="display:flex; gap:8px; align-items:center; margin-top:22px;">
              <input id="f-confirm" type="checkbox" />
              Я понимаю, что начнётся генерация
            </label>
          </div>
          <div class="field full">
            <div class="hint mono" id="cmd-preview"></div>
          </div>
        </div>
      </div>
      <div class="footer">
        <button type="button" class="secondary" id="btn-cancel">Отмена</button>
        <button type="button" id="btn-run">Запустить</button>
      </div>
    </div>
  </div>

  <!-- modal nobg -->
  <div class="backdrop" id="backdrop-nobg" role="dialog" aria-modal="true" aria-hidden="true">
    <div class="modal">
      <header>
        <h3>Удаление фона (локально)</h3>
        <button type="button" class="secondary" id="btn-close-nobg">Закрыть</button>
      </header>
      <div class="body">
        <div class="field full">
          <label>Режим</label>
          <div class="modes" id="nobg-modes">
            <div class="chip active" data-nmode="random_one">1 случайная</div>
            <div class="chip" data-nmode="random_batch">Пачка случайных</div>
            <div class="chip" data-nmode="sequential_full">Все оставшиеся</div>
          </div>
          <div class="hint">Берёт <span class="mono">image.png</span> из <span class="mono">output/generate/</span> (и старого плоского output). Пропускает пары, для которых уже есть результат в <span class="mono">output/nobg/*/…</span>.</div>
        </div>
        <div class="form" style="margin-top:12px;">
          <div class="field">
            <label>batch_size (для random_batch)</label>
            <input id="nb-batch" type="number" min="1" step="1" value="12" />
          </div>
          <div class="field">
            <label>workers</label>
            <input id="nb-workers" type="number" min="1" step="1" value="1" />
          </div>
          <div class="field">
            <label>limit (0 = без лимита; для sequential_full — макс. за этот запуск)</label>
            <input id="nb-limit" type="number" min="0" step="1" value="0" />
          </div>
          <div class="field">
            <label style="display:flex; gap:8px; align-items:center; margin-top:22px;">
              <input id="nb-confirm" type="checkbox" />
              Запустить rembg (нагрузка на CPU/GPU)
            </label>
          </div>
          <div class="field full">
            <div class="hint mono" id="cmd-preview-nobg"></div>
          </div>
        </div>
      </div>
      <div class="footer">
        <button type="button" class="secondary" id="btn-cancel-nobg">Отмена</button>
        <button type="button" id="btn-run-nobg">Запустить</button>
      </div>
    </div>
  </div>

  <!-- modal OpenAI describe -->
  <div class="backdrop" id="backdrop-desc" role="dialog" aria-modal="true" aria-hidden="true">
    <div class="modal">
      <header>
        <h3>Семантика jsonl (OpenAI)</h3>
        <button type="button" class="secondary" id="btn-close-desc">Закрыть</button>
      </header>
      <div class="body">
        <p class="hint">Полный проход: чтение <span class="mono">openai_describe.jsonl_path</span>, запись в <span class="mono">output_jsonl_path</span> (часто <span class="mono">llm_v2/…</span>). Поток строк дублируется в <span class="mono">runs/describe_openai_progress.jsonl</span> — если вкладка <span class="mono">llm_v2</span> в Cursor «залипла», смотри дубль или Reload from Disk. <span class="mono">parallel</span> — параллельные запросы API. Лог: <span class="mono">runs/describe_openai_*.log</span>.</p>
        <div class="field full" style="margin-top:12px;">
          <label style="display:flex; gap:8px; align-items:center;">
            <input id="dc-confirm" type="checkbox" />
            Понимаю: тысячи вызовов API и запись нового файла в llm_v2 (или output_jsonl_path)
          </label>
        </div>
        <div class="field full">
          <div class="hint mono" id="cmd-preview-desc">Команда:\\npython run_openai_descriptions.py --config config.yaml</div>
        </div>
      </div>
      <div class="footer">
        <button type="button" class="secondary" id="btn-cancel-desc">Отмена</button>
        <button type="button" id="btn-run-desc">Запустить</button>
      </div>
    </div>
  </div>

  <!-- toast -->
  <div class="toast" id="toast">
    <div class="t" id="toast-t"></div>
    <div class="m" id="toast-m"></div>
  </div>
  <script>
    const $ = (id) => document.getElementById(id);
    let liveRunId = null;
    let evOffset = 0;
    let evLines = 0;
    let selectedMode = 'random_one';
    let selectedNobgMode = 'random_one';

    function fmtPct(done, total) {
      if (!total) return '0%';
      return Math.floor((done / total) * 100) + '%';
    }

    function renderKpi(state) {
      const total = state?.total ?? 0;
      const done = state?.done ?? 0;
      const ready = state?.ready ?? 0;
      const failed = state?.failed ?? 0;
      const planned = state?.planned ?? 0;
      const status = state?.status ?? '—';
      const cur = state?.current;
      const kind = state?.kind ?? '';
      $('kpi').innerHTML =
        (kind ? `<span class="pill">kind: ${kind}</span>` : '') +
        `<span class="pill">status: ${status}</span>` +
        `<span class="pill">done: ${done}/${total} (${fmtPct(done,total)})</span>` +
        `<span class="pill">ready: <span class="ok">${ready}</span></span>` +
        `<span class="pill">failed: <span class="bad">${failed}</span></span>` +
        `<span class="pill">planned: ${planned}</span>` +
        (cur ? `<span class="pill">now: #${cur.category_id} (${cur.idx}) — ${cur.stage}</span>` : '');
    }

    function appendEvents(text) {
      if (!text) return;
      const pre = $('events');
      pre.textContent += text;
      evLines += (text.match(/\\n/g) || []).length;
      pre.scrollTop = pre.scrollHeight;
    }

    async function pollLive() {
      const r = await fetch('/api/live', { cache: 'no-store' });
      const d = await r.json();
      if (!d.run_id) { $('ev-meta').textContent = 'Нет активного run/state.json'; return; }
      if (liveRunId !== d.run_id) {
        liveRunId = d.run_id;
        evOffset = 0;
        $('events').textContent = '';
      }
      renderKpi(d.state || {});
      if (d.report_url) {
        $('preview').src = d.report_url;
        $('iframe-label').textContent = (d.state?.kind || '') + ' ' + d.run_id + ' — report';
        $('iframe-open').href = d.report_url;
      } else {
        $('preview').src = 'about:blank';
        $('iframe-label').textContent = (d.state && d.state.kind === 'nobg')
          ? ('nobg ' + d.run_id + ' (только лог событий)')
          : ('run ' + d.run_id + ' — нет report.html');
        $('iframe-open').href = '#';
      }
      $('ev-meta').textContent = `run: ${liveRunId} | offset: ${evOffset} | lines: ${evLines}`;
      // подгружаем новые события порциями
      const er = await fetch(`/api/run/${liveRunId}/events?from=${evOffset}`, { cache: 'no-store' });
      const next = parseInt(er.headers.get('X-Next-Offset') || '0', 10);
      const txt = await er.text();
      evOffset = next;
      // немножко «человеческого» форматирования: одну JSON-строку -> одна строка
      const lines = txt.split('\\n').filter(Boolean).map(l => {
        try {
          const o = JSON.parse(l);
          const t = new Date((o.ts || 0) * 1000).toLocaleTimeString();
          const cid = o.category_id ? `#${o.category_id}` : '';
          const idx = o.idx ? `(${o.idx})` : '';
          const typ = o.type || 'event';
          const req = o.request_id ? ` req=${o.request_id}` : '';
          const err = o.error ? ` ERROR=${o.error}` : '';
          const pp = o.prompt_preview ? `\\n  prompt: ${o.prompt_preview}` : '';
          const file = o.file ? ` file=${o.file}` : '';
          const gr = o.gen_run ? ` gen=${o.gen_run}` : '';
          return `${t} ${typ} ${cid}${idx}${gr}${req}${file}${err}${pp}\\n`;
        } catch {
          return l + '\\n';
        }
      }).join('');
      appendEvents(lines);
    }

    async function load() {
      const r = await fetch('/api/summary', { cache: 'no-store' });
      const d = await r.json();
      $('paths').textContent =
        `config: ${d.config_path}\noutput: ${d.output_dir}\nruns:   ${d.manifest_dir}`;

      const outs = d.outputs || [];
      const nobgRuns = d.nobg_runs || [];
      const legacy = d.legacy_outputs || [];
      const mans = d.manifests || [];
      const nmans = d.nobg_manifests || [];

      if (outs.length && outs[0].has_report) {
        const u = outs[0].report_url;
        $('preview').src = u;
        $('iframe-label').textContent = 'generate ' + outs[0].run_id + ' — PNG: ' + outs[0].png_count;
        $('iframe-open').href = u;
      } else {
        $('preview').src = 'about:blank';
        $('iframe-label').textContent = 'Нет generate/report — запустите генерацию';
        $('iframe-open').href = '#';
      }

      const rowGen = (o) => '<tr><td class="mono">' + o.run_id + '</td><td>' + o.png_count + '</td><td>' +
        (o.has_report ? '<a href="' + o.report_url + '" target="_blank">report</a>' : '—') + '</td></tr>';
      $('gen-table').innerHTML = outs.length
        ? '<table><thead><tr><th>run</th><th>PNG</th><th></th></tr></thead><tbody>' + outs.map(rowGen).join('') + '</tbody></table>'
        : '<p class="mono">Пусто</p>';
      const rowNobg = (o) => '<tr><td class="mono">' + o.job_id + '</td><td>' + o.png_count + '</td><td>state</td></tr>';
      $('nobg-table').innerHTML = nobgRuns.length
        ? '<table><thead><tr><th>job</th><th>PNG</th><th></th></tr></thead><tbody>' + nobgRuns.map(rowNobg).join('') + '</tbody></table>'
        : '<p class="mono">Пусто</p>';
      const rowLeg = (o) => '<tr><td class="mono">' + o.run_id + '</td><td>' + o.png_count + '</td><td>' +
        (o.has_report ? '<a href="' + o.report_url + '" target="_blank">report</a>' : '—') + '</td></tr>';
      $('legacy-table').innerHTML = legacy.length
        ? '<table><thead><tr><th>run</th><th>PNG</th><th></th></tr></thead><tbody>' + legacy.map(rowLeg).join('') + '</tbody></table>'
        : '<p class="mono">Нет старых плоских прогонов</p>';

      $('man-table').innerHTML = mans.length ? (
        '<table><thead><tr><th>Файл</th><th>Всего</th><th>Статусы</th></tr></thead><tbody>' +
        mans.map(m => '<tr><td class="mono"><a href="' + m.url_raw + '" target="_blank">' + m.file + '</a></td><td>' + m.total + '</td><td>' +
          Object.entries(m.by_status || {}).map(([k,v]) => '<span class="pill">' + k + ': ' + v + '</span>').join(' ') +
          '</td></tr>').join('') + '</tbody></table>'
      ) : '<p class="mono">Нет manifest_*.jsonl</p>';

      $('nobg-man-table').innerHTML = nmans.length ? (
        '<table><thead><tr><th>Файл</th><th>Всего</th><th>Статусы</th></tr></thead><tbody>' +
        nmans.map(m => '<tr><td class="mono"><a href="' + m.url_raw + '" target="_blank">' + m.file + '</a></td><td>' + m.total + '</td><td>' +
          Object.entries(m.by_status || {}).map(([k,v]) => '<span class="pill">' + k + ': ' + v + '</span>').join(' ') +
          '</td></tr>').join('') + '</tbody></table>'
      ) : '<p class="mono">Нет nobg_manifest_*.jsonl</p>';
    }

    $('btn-refresh').onclick = () => load();

    function showToast(title, msg) {
      $('toast-t').textContent = title || '';
      $('toast-m').textContent = msg || '';
      $('toast').style.display = 'block';
      setTimeout(() => { $('toast').style.display = 'none'; }, 4500);
    }

    async function startRun(payload) {
      const r = await fetch('/api/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const j = await r.json();
      if (!j.ok) showToast('Ошибка', j.error || 'Неизвестная ошибка');
      else { showToast('Запущено', 'Открылось новое окно консоли (там прогресс).\\nUI будет обновляться автоматически.'); load(); }
    }

    function openModal() {
      $('backdrop').style.display = 'flex';
      $('backdrop').setAttribute('aria-hidden', 'false');
      $('f-confirm').checked = false;
      updateCmdPreview();
    }
    function closeModal() {
      $('backdrop').style.display = 'none';
      $('backdrop').setAttribute('aria-hidden', 'true');
    }
    function clampInt(v, def, min) {
      const n = parseInt(String(v || ''), 10);
      if (Number.isNaN(n)) return def;
      return Math.max(min, n);
    }
    function updateCmdPreview() {
      const batch = clampInt($('f-batch').value, 12, 1);
      const workers = clampInt($('f-workers').value, 1, 1);
      const limit = clampInt($('f-limit').value, 0, 0);
      const parts = ['python run.py --config config.yaml', '--mode ' + selectedMode, '--workers ' + workers];
      if (selectedMode === 'random_batch') parts.push('--batch-size ' + batch);
      parts.push('--limit ' + limit);
      $('cmd-preview').textContent = 'Команда:\\n' + parts.join(' ');
    }

    $('btn-start').onclick = () => openModal();
    $('btn-close').onclick = () => closeModal();
    $('btn-cancel').onclick = () => closeModal();
    $('backdrop').onclick = (e) => { if (e.target === $('backdrop')) closeModal(); };

    function openModalNobg() {
      $('backdrop-nobg').style.display = 'flex';
      $('backdrop-nobg').setAttribute('aria-hidden', 'false');
      $('nb-confirm').checked = false;
      updateCmdPreviewNobg();
    }
    function closeModalNobg() {
      $('backdrop-nobg').style.display = 'none';
      $('backdrop-nobg').setAttribute('aria-hidden', 'true');
    }
    function updateCmdPreviewNobg() {
      const batch = clampInt($('nb-batch').value, 12, 1);
      const workers = clampInt($('nb-workers').value, 1, 1);
      const limit = clampInt($('nb-limit').value, 0, 0);
      const parts = ['python run_nobg.py --config config.yaml', '--mode ' + selectedNobgMode, '--workers ' + workers];
      if (selectedNobgMode === 'random_batch') parts.push('--batch-size ' + batch);
      parts.push('--limit ' + limit);
      $('cmd-preview-nobg').textContent = 'Команда:\\n' + parts.join(' ');
    }

    $('btn-nobg').onclick = () => openModalNobg();
    $('btn-close-nobg').onclick = () => closeModalNobg();
    $('btn-cancel-nobg').onclick = () => closeModalNobg();
    $('backdrop-nobg').onclick = (e) => { if (e.target === $('backdrop-nobg')) closeModalNobg(); };

    function openModalDesc() {
      $('backdrop-desc').style.display = 'flex';
      $('backdrop-desc').setAttribute('aria-hidden', 'false');
      $('dc-confirm').checked = false;
    }
    function closeModalDesc() {
      $('backdrop-desc').style.display = 'none';
      $('backdrop-desc').setAttribute('aria-hidden', 'true');
    }
    $('btn-describe').onclick = () => openModalDesc();
    $('btn-close-desc').onclick = () => closeModalDesc();
    $('btn-cancel-desc').onclick = () => closeModalDesc();
    $('backdrop-desc').onclick = (e) => { if (e.target === $('backdrop-desc')) closeModalDesc(); };

    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if ($('backdrop-desc').style.display === 'flex') closeModalDesc();
      else if ($('backdrop-nobg').style.display === 'flex') closeModalNobg();
      else if ($('backdrop').style.display === 'flex') closeModal();
    });

    document.querySelectorAll('#backdrop .chip[data-mode]').forEach(ch => {
      ch.addEventListener('click', () => {
        document.querySelectorAll('#backdrop .chip[data-mode]').forEach(x => x.classList.remove('active'));
        ch.classList.add('active');
        selectedMode = ch.dataset.mode;
        updateCmdPreview();
      });
    });
    document.querySelectorAll('#nobg-modes .chip').forEach(ch => {
      ch.addEventListener('click', () => {
        document.querySelectorAll('#nobg-modes .chip').forEach(x => x.classList.remove('active'));
        ch.classList.add('active');
        selectedNobgMode = ch.dataset.nmode || 'random_one';
        updateCmdPreviewNobg();
      });
    });
    $('f-batch').addEventListener('input', updateCmdPreview);
    $('f-workers').addEventListener('input', updateCmdPreview);
    $('f-limit').addEventListener('input', updateCmdPreview);
    $('nb-batch').addEventListener('input', updateCmdPreviewNobg);
    $('nb-workers').addEventListener('input', updateCmdPreviewNobg);
    $('nb-limit').addEventListener('input', updateCmdPreviewNobg);

    async function startNobg(payload) {
      const r = await fetch('/api/nobg-start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const j = await r.json();
      if (!j.ok) showToast('Ошибка', j.error || 'Неизвестная ошибка');
      else { showToast('Запущено rembg', 'Открылось новое окно консоли.'); load(); }
    }

    $('btn-run-nobg').onclick = async () => {
      const batch = clampInt($('nb-batch').value, 12, 1);
      const workers = clampInt($('nb-workers').value, 1, 1);
      const limit = clampInt($('nb-limit').value, 0, 0);
      if (!$('nb-confirm').checked) { showToast('Подтверждение', 'Поставь галочку «Запустить rembg».'); return; }
      closeModalNobg();
      await startNobg({ confirm: true, mode: selectedNobgMode, batch_size: batch, workers, limit });
    };

    async function startDescribe() {
      const r = await fetch('/api/describe-start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true })
      });
      const j = await r.json();
      if (!j.ok) showToast('Ошибка', j.error || 'Неизвестная ошибка');
      else { showToast('Запущено OpenAI', 'Консоль: пути к jsonl + runs/describe_openai_progress.jsonl (живой дубль). Лог: runs/describe_openai_*.log'); load(); }
    }

    $('btn-run-desc').onclick = async () => {
      if (!$('dc-confirm').checked) { showToast('Подтверждение', 'Поставь галочку про API и запись результата.'); return; }
      closeModalDesc();
      await startDescribe();
    };

    $('btn-run').onclick = async () => {
      const batch = clampInt($('f-batch').value, 12, 1);
      const workers = clampInt($('f-workers').value, 1, 1);
      const limit = clampInt($('f-limit').value, 0, 0);
      const confirm = $('f-confirm').checked;
      if (!confirm) { showToast('Подтверждение', 'Поставь галочку «Я понимаю…»'); return; }
      closeModal();
      await startRun({ confirm: true, mode: selectedMode, batch_size: batch, workers, limit });
    };
    $('btn-clear').onclick = () => { $('events').textContent = ''; evLines = 0; };

    load();
    setInterval(load, 4000);
    pollLive();
    setInterval(pollLive, 1200);
  </script>
</body>
</html>"""
        self._send(HTTPStatus.OK, html.encode("utf-8"), "text/html; charset=utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Локальный веб-UI для мониторинга генерации иконок")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--config", default=None, help="config.yaml (иначе config.yaml / config.example.yaml)")
    args = ap.parse_args()

    cfg_path = _load_config_path(args.config)
    out_dir, man_dir = _load_dirs(cfg_path)

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.output_dir = out_dir
    httpd.manifest_dir = man_dir
    httpd.config_path = cfg_path
    httpd.config_cli_arg = args.config

    url = f"http://{args.host}:{args.port}/"
    print(f"Открой в браузере: {url}")
    print("В шапке должны быть три кнопки: «Обновить», «Генерация (BFL)», «Удалить фон (rembg)».")
    print("Проверка, что открылся именно этот UI: " + url + "api/ui-info (должен быть JSON с actions).")
    print(f"config (старт): {cfg_path} — при запуске из UI всегда берётся актуальный config.yaml, если есть")
    print("Ctrl+C — остановить сервер")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")


if __name__ == "__main__":
    main()
