from __future__ import annotations

import html
from pathlib import Path


def write_html_gallery(*, run_dir: Path, items: list[dict]) -> Path:
    """
    Простая локальная галерея для просмотра результата прямо во время генерации.
    items: [{category_id, category_name, status, filename}]
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / "report.html"

    rows = []
    for it in items:
        cid = it["category_id"]
        name = html.escape(it.get("category_name") or "")
        status = html.escape(it.get("status") or "")
        filename = it.get("filename")
        if filename:
            src = html.escape(filename, quote=True)
            img = f'<a href="{src}"><img src="{src}" alt="" /></a>'
        else:
            img = "<div class='missing'>—</div>"
        rows.append(
            f"<div class='card'>"
            f"<div class='img'>{img}</div>"
            f"<div class='meta'><div class='cid'>#{cid}</div><div class='name'>{name}</div><div class='st'>{status}</div></div>"
            f"</div>"
        )

    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <!-- автообновление: пока идёт генерация, страница подхватывает новый report.html -->
  <meta http-equiv="refresh" content="1" />
  <title>Category icons report</title>
  <style>
    body {{ font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, Arial; margin: 16px; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 14px; }}
    .card {{ border: 1px solid #e6e6e6; border-radius: 12px; overflow: hidden; background: #fff; }}
    .img {{ background: #f5f5f5; display:flex; align-items:center; justify-content:center; height: 220px; }}
    img {{ width: 100%; height: 100%; object-fit: contain; }}
    .missing {{ color:#999; }}
    .meta {{ padding: 10px 12px; }}
    .cid {{ font-weight: 700; }}
    .name {{ margin-top: 4px; font-size: 14px; }}
    .st {{ margin-top: 6px; font-size: 12px; color:#666; }}
  </style>
</head>
<body>
  <h2 style="margin:0 0 10px 0;">Category icons — live report</h2>
  <div style="color:#666; margin-bottom:12px;">Folder: {html.escape(str(run_dir))}</div>
  <div class="grid">
    {''.join(rows)}
  </div>
</body>
</html>
"""
    out.write_text(doc, encoding="utf-8")
    return out

