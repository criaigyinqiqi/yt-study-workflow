"""美术馆暗调沉浸式「每日审美画廊」HTML 生成器（docs/aesthetic.html）。"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def render_aesthetic_gallery_html(
    photos: list[dict[str, Any]],
    videos: list[dict[str, Any]],
    date_str: str,
) -> str:
    """渲染暗调美术馆画册风审美画廊，支持点击大图全屏灯箱细看光影与色彩。"""

    def render_card(item: dict[str, Any], kind: str) -> str:
        title = _esc(item.get("title") or "")
        orig_title = _esc(item.get("orig_title") or "")
        source = _esc(item.get("source") or "")
        url = _esc(item.get("url") or "#")
        img_url = _esc(item.get("image_url") or "")
        mood = _esc(item.get("mood_palette") or "")
        comp = _esc(item.get("composition_and_light") or "")
        color = _esc(item.get("color_and_rhythm") or "")
        takeaway = _esc(item.get("takeaway") or "")
        tags = item.get("style_tags") or []

        tags_html = "".join(f'<span class="style-tag">{_esc(t)}</span>' for t in tags[:4])
        badge = "🎬 今日精选短片" if kind == "video" else "📷 今日精选摄影"
        media_action = (
            f'<a class="media-box video-box" href="{url}" target="_blank" rel="noopener noreferrer">'
            f'<img src="{img_url}" alt="{title}" loading="lazy" />'
            f'<span class="play-pill">▶ 观看原片</span>'
            f"</a>"
            if kind == "video"
            else f'<div class="media-box photo-box" data-lightbox="{img_url}" data-caption="{title}">'
            f'<img src="{img_url}" alt="{title}" loading="lazy" />'
            f'<span class="zoom-hint">点击放大细看光影</span>'
            f"</div>"
        )
        color_label = "调色、运镜与节奏" if kind == "video" else "色彩策略与质感"

        return f"""
        <article class="gallery-card {'video-card' if kind == 'video' else 'photo-card'}">
          {media_action}
          <div class="card-body">
            <div class="card-meta">
              <span class="kind-badge">{badge}</span>
              <span class="source-tag">{source}</span>
            </div>
            <h2 class="work-title"><a href="{url}" target="_blank" rel="noopener noreferrer">{title}</a></h2>
            <p class="orig-title">{orig_title}</p>
            <div class="tags-row">{tags_html}</div>
            {f'<p class="mood-line">✨ {mood}</p>' if mood else ''}

            <div class="analysis-grid">
              <div class="analysis-block">
                <h4>构图与光影拆解</h4>
                <p>{comp}</p>
              </div>
              <div class="analysis-block">
                <h4>{color_label}</h4>
                <p>{color}</p>
              </div>
            </div>

            <div class="takeaway-box">
              <span class="takeaway-label">🎯 今日偷师点</span>
              <p>{takeaway}</p>
            </div>

            <div class="card-foot">
              <a class="ext-link" href="{url}" target="_blank" rel="noopener noreferrer">前往原页欣赏完整作品 ↗</a>
            </div>
          </div>
        </article>
        """

    photo_cards = "".join(render_card(p, "photo") for p in photos)
    video_cards = "".join(render_card(v, "video") for v in videos)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <title>🎨 每日审美画廊 · {_esc(date_str)}</title>
  <style>
    :root {{
      --bg: #0b0e14;
      --surface: #131823;
      --surface-2: #192030;
      --ink: #f1f5f9;
      --muted: #94a3b8;
      --accent: #a78bfa;
      --accent-soft: rgba(167, 139, 250, 0.14);
      --border: rgba(148, 163, 184, 0.16);
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", sans-serif;
      background: radial-gradient(circle at top right, #1a1733 0%, var(--bg) 48%);
      color: var(--ink);
      min-height: 100vh;
      line-height: 1.7;
      -webkit-font-smoothing: antialiased;
    }}
    .wrap {{
      max-width: 960px;
      margin: 0 auto;
      padding: 22px 16px 72px;
    }}
    .top-nav {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 24px;
      flex-wrap: wrap;
    }}
    .nav-pills {{
      display: inline-flex;
      gap: 8px;
      background: rgba(255, 255, 255, 0.05);
      padding: 5px;
      border-radius: 999px;
      border: 1px solid var(--border);
    }}
    .nav-pill {{
      text-decoration: none;
      color: var(--muted);
      font-size: 13px;
      font-weight: 600;
      padding: 6px 14px;
      border-radius: 999px;
      transition: all 0.18s ease;
    }}
    .nav-pill.active {{
      background: var(--accent);
      color: #0b0e14;
    }}
    .nav-pill:hover:not(.active) {{ color: var(--ink); }}
    .date-label {{
      font-size: 13px;
      color: var(--muted);
      letter-spacing: 0.04em;
    }}
    .masthead {{
      margin-bottom: 28px;
      padding: 26px 24px;
      border-radius: 20px;
      background: linear-gradient(135deg, rgba(167, 139, 250, 0.14), rgba(56, 189, 248, 0.06));
      border: 1px solid var(--border);
    }}
    .masthead h1 {{
      font-size: clamp(24px, 4vw, 34px);
      font-weight: 800;
      letter-spacing: -0.02em;
      margin-bottom: 8px;
    }}
    .masthead p {{
      color: var(--muted);
      font-size: 14px;
    }}
    .section-label {{
      font-size: 13px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--accent);
      margin: 26px 0 14px;
    }}
    .gallery-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 20px;
      overflow: hidden;
      margin-bottom: 24px;
      box-shadow: 0 16px 40px rgba(0, 0, 0, 0.35);
    }}
    .media-box {{
      position: relative;
      display: block;
      width: 100%;
      background: #06080d;
      overflow: hidden;
      cursor: pointer;
    }}
    .media-box img {{
      width: 100%;
      max-height: 520px;
      object-fit: cover;
      display: block;
      transition: transform 0.35s ease;
    }}
    .media-box:hover img {{ transform: scale(1.02); }}
    .zoom-hint, .play-pill {{
      position: absolute;
      right: 14px;
      bottom: 14px;
      font-size: 12px;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 999px;
      background: rgba(11, 14, 20, 0.75);
      color: #fff;
      backdrop-filter: blur(8px);
      border: 1px solid rgba(255, 255, 255, 0.2);
    }}
    .play-pill {{
      background: rgba(167, 139, 250, 0.92);
      color: #0b0e14;
      border: none;
    }}
    .card-body {{ padding: 22px 24px 24px; }}
    .card-meta {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
      font-size: 12px;
    }}
    .kind-badge {{ color: var(--accent); font-weight: 700; }}
    .source-tag {{ color: var(--muted); }}
    .work-title {{
      font-size: 20px;
      font-weight: 700;
      line-height: 1.35;
      margin-bottom: 4px;
    }}
    .work-title a {{ color: var(--ink); text-decoration: none; }}
    .work-title a:hover {{ color: var(--accent); }}
    .orig-title {{ font-size: 12px; color: var(--muted); margin-bottom: 12px; }}
    .tags-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 12px;
    }}
    .style-tag {{
      font-size: 11px;
      font-weight: 600;
      color: #ddd6fe;
      background: var(--accent-soft);
      padding: 3px 10px;
      border-radius: 999px;
    }}
    .mood-line {{
      font-size: 14px;
      color: #e2e8f0;
      margin-bottom: 16px;
    }}
    .analysis-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 12px;
      margin-bottom: 14px;
    }}
    .analysis-block {{
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px 16px;
    }}
    .analysis-block h4 {{
      font-size: 12px;
      color: var(--accent);
      margin-bottom: 6px;
      letter-spacing: 0.04em;
    }}
    .analysis-block p {{
      font-size: 13.5px;
      color: #cbd5e1;
      line-height: 1.72;
    }}
    .takeaway-box {{
      background: linear-gradient(90deg, rgba(167, 139, 250, 0.14), rgba(56, 189, 248, 0.08));
      border-left: 3px solid var(--accent);
      border-radius: 10px;
      padding: 12px 15px;
      margin-bottom: 14px;
    }}
    .takeaway-label {{
      display: inline-block;
      font-size: 12px;
      font-weight: 700;
      color: #ddd6fe;
      margin-bottom: 4px;
    }}
    .takeaway-box p {{ font-size: 14px; color: #f8fafc; }}
    .card-foot {{ display: flex; justify-content: flex-end; }}
    .ext-link {{
      font-size: 13px;
      font-weight: 600;
      color: var(--accent);
      text-decoration: none;
    }}
    .ext-link:hover {{ text-decoration: underline; }}
    .lightbox {{
      position: fixed;
      inset: 0;
      background: rgba(5, 7, 12, 0.94);
      display: none;
      align-items: center;
      justify-content: center;
      flex-direction: column;
      z-index: 100;
      padding: 20px;
    }}
    .lightbox.open {{ display: flex; }}
    .lightbox img {{
      max-width: 94vw;
      max-height: 84vh;
      border-radius: 10px;
      object-fit: contain;
    }}
    .lightbox p {{
      margin-top: 12px;
      color: #cbd5e1;
      font-size: 14px;
    }}
    footer {{
      text-align: center;
      color: var(--muted);
      font-size: 12px;
      margin-top: 28px;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <nav class="top-nav">
      <div class="nav-pills">
        <a class="nav-pill" href="./index.html">❄️ 每日冰雪早报</a>
        <a class="nav-pill active" href="./aesthetic.html">🎨 每日审美画廊</a>
      </div>
      <span class="date-label">{_esc(date_str)}</span>
    </nav>

    <header class="masthead">
      <h1>🎨 今日审美灵感 · 少而精</h1>
      <p>暗调画廊还原真实光影与色彩反差 · 每日精选 {len(photos)} 组摄影 + {len(videos)} 部顶级短片，附摄影指导（DP）视角拉片拆解</p>
    </header>

    {f'<div class="section-label">Photography · 精选摄影（{len(photos)}）</div>{photo_cards}' if photos else ''}
    {f'<div class="section-label">Short Film · 精选美学短片（{len(videos)}）</div>{video_cards}' if videos else ''}

    <footer>🎨 每日 08:10 自动策展 · 暗调护眼画廊</footer>
  </div>

  <div class="lightbox" id="lightbox">
    <img id="lbImg" src="" alt="" />
    <p id="lbCap"></p>
  </div>

  <script>
    const lb = document.getElementById('lightbox');
    const lbImg = document.getElementById('lbImg');
    const lbCap = document.getElementById('lbCap');
    document.querySelectorAll('[data-lightbox]').forEach(el => {{
      el.addEventListener('click', () => {{
        lbImg.src = el.dataset.lightbox;
        lbCap.textContent = el.dataset.caption || '';
        lb.classList.add('open');
      }});
    }});
    lb.addEventListener('click', () => lb.classList.remove('open'));
  </script>
</body>
</html>
"""


def write_aesthetic_gallery(
    photos: list[dict[str, Any]],
    videos: list[dict[str, Any]],
    date_str: str,
    docs_dir: Path,
) -> Path:
    docs_dir.mkdir(parents=True, exist_ok=True)
    out = docs_dir / "aesthetic.html"
    out.write_text(render_aesthetic_gallery_html(photos, videos, date_str), encoding="utf-8")
    (docs_dir / "aesthetic_latest.json").write_text(
        json.dumps({"date": date_str, "photos": photos, "videos": videos}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out
