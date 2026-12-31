"""精美冰雪主题网页版早报生成器（输出 docs/index.html 与按日归档页，适配 iPhone 与 Mac）。"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

GROUP_META: dict[str, dict[str, str]] = {
    "AI 与前沿科技": {"icon": "🤖", "accent": "#2563eb", "soft": "#eff6ff"},
    "影视制作与器材新品": {"icon": "🎬", "accent": "#0284c7", "soft": "#f0f9ff"},
    "曼联与足球": {"icon": "🔴", "accent": "#dc2626", "soft": "#fef2f2"},
    "吉他与音乐": {"icon": "🎸", "accent": "#7c3aed", "soft": "#f5f3ff"},
}


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def render_winter_news_html(
    curated_by_group: dict[str, list[dict[str, Any]]],
    date_str: str,
    *,
    banner_rel_path: str = "./assets/winter-ski-banner.jpg",
) -> str:
    """将当日精选早报渲染为带飘雪动效与冰雪滑雪插画横幅的自适应网页。"""
    non_empty = [(g, items) for g, items in curated_by_group.items() if items]
    total_count = sum(len(items) for _, items in non_empty)

    # 分类筛选胶囊
    filter_buttons = [
        f'<button class="tab-btn active" data-filter="all">❄️ 全部 <span class="cnt">{total_count}</span></button>'
    ]
    for idx, (grp, items) in enumerate(non_empty, start=1):
        meta = GROUP_META.get(grp, {"icon": "📌", "accent": "#0ea5e9", "soft": "#f0f9ff"})
        filter_buttons.append(
            f'<button class="tab-btn" data-filter="grp-{idx}">'
            f'{meta["icon"]} {_esc(grp)} <span class="cnt">{len(items)}</span></button>'
        )

    # 分类内容区（默认可折叠/展开）
    sections_html: list[str] = []
    for idx, (grp, items) in enumerate(non_empty, start=1):
        meta = GROUP_META.get(grp, {"icon": "📌", "accent": "#0ea5e9", "soft": "#f0f9ff"})
        cards_html: list[str] = []
        for item in items:
            tag = _esc(item.get("tag") or "资讯")
            title = _esc(item.get("title") or "")
            summary = _esc(item.get("summary") or "")
            source = _esc(item.get("source") or "")
            url = _esc(item.get("url") or "#")
            highlights = item.get("highlights") or []

            hl_html = ""
            if highlights:
                li_items = "".join(f"<li>{_esc(h)}</li>" for h in highlights if str(h).strip())
                if li_items:
                    hl_html = f'<ul class="highlights">{li_items}</ul>'

            cards_html.append(
                f"""
                <article class="news-card" style="--accent:{meta['accent']}; --soft:{meta['soft']};">
                  <div class="card-top">
                    <span class="tag-pill">{tag}</span>
                    <span class="source-name">{source}</span>
                  </div>
                  <h3 class="card-title"><a href="{url}" target="_blank" rel="noopener noreferrer">{title}</a></h3>
                  <p class="card-summary">{summary}</p>
                  {hl_html}
                  <div class="card-footer">
                    <a class="read-link" href="{url}" target="_blank" rel="noopener noreferrer">阅读原文 ↗</a>
                  </div>
                </article>
                """
            )

        sections_html.append(
            f"""
            <section class="category-section" data-group="grp-{idx}">
              <details open>
                <summary class="category-header" style="--accent:{meta['accent']};">
                  <div class="cat-left">
                    <span class="cat-icon">{meta['icon']}</span>
                    <span class="cat-name">{_esc(grp)}</span>
                    <span class="cat-badge">{len(items)} 条</span>
                  </div>
                  <span class="chevron">▾</span>
                </summary>
                <div class="cards-grid">
                  {''.join(cards_html)}
                </div>
              </details>
            </section>
            """
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <title>❄️ 每日冰雪早报 · {_esc(date_str)}</title>
  <style>
    :root {{
      --bg-top: #e8f4fc;
      --bg-bottom: #f6fbff;
      --ink: #0f172a;
      --muted: #52637a;
      --glass: rgba(255, 255, 255, 0.86);
      --border: rgba(148, 197, 240, 0.45);
      --shadow: 0 10px 30px rgba(15, 55, 105, 0.07);
      --ice-blue: #0284c7;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
      color: var(--ink);
      background: linear-gradient(180deg, var(--bg-top) 0%, var(--bg-bottom) 42%, #ffffff 100%);
      min-height: 100vh;
      line-height: 1.65;
      -webkit-font-smoothing: antialiased;
      overflow-x: hidden;
    }}
    #snow-canvas {{
      position: fixed;
      inset: 0;
      pointer-events: none;
      z-index: 1;
    }}
    .page-wrap {{
      position: relative;
      z-index: 2;
      max-width: 980px;
      margin: 0 auto;
      padding: 20px 16px 64px;
    }}
    .hero {{
      position: relative;
      border-radius: 22px;
      overflow: hidden;
      min-height: 250px;
      display: flex;
      align-items: flex-end;
      background: linear-gradient(125deg, #0c4a6e 0%, #38bdf8 100%);
      box-shadow: 0 18px 42px rgba(12, 74, 110, 0.16);
      margin-bottom: 18px;
    }}
    .hero-img {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: cover;
      object-position: center 45%;
    }}
    .hero-overlay {{
      position: absolute;
      inset: 0;
      background: linear-gradient(
        90deg,
        rgba(10, 35, 66, 0.78) 0%,
        rgba(14, 52, 92, 0.45) 52%,
        rgba(14, 52, 92, 0.12) 100%
      );
    }}
    .hero-content {{
      position: relative;
      z-index: 2;
      padding: 28px 26px;
      color: #ffffff;
      max-width: 620px;
    }}
    .hero-kicker {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.04em;
      padding: 4px 12px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.2);
      backdrop-filter: blur(8px);
      margin-bottom: 10px;
    }}
    .hero h1 {{
      font-size: clamp(26px, 4.5vw, 38px);
      font-weight: 800;
      letter-spacing: -0.02em;
      line-height: 1.2;
      margin-bottom: 8px;
      text-shadow: 0 2px 12px rgba(0, 0, 0, 0.2);
    }}
    .hero-sub {{
      font-size: 14px;
      color: rgba(240, 249, 255, 0.92);
      margin-bottom: 14px;
    }}
    .hero-meta {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }}
    .meta-chip {{
      font-size: 12px;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.18);
      backdrop-filter: blur(6px);
      border: 1px solid rgba(255, 255, 255, 0.26);
    }}
    .snow-toggle {{
      position: absolute;
      top: 14px;
      right: 14px;
      z-index: 3;
      border: 1px solid rgba(255, 255, 255, 0.35);
      background: rgba(15, 23, 42, 0.35);
      color: #fff;
      backdrop-filter: blur(8px);
      border-radius: 999px;
      padding: 6px 12px;
      font-size: 12px;
      cursor: pointer;
    }}
    .tabs-bar {{
      position: sticky;
      top: 10px;
      z-index: 10;
      display: flex;
      gap: 8px;
      overflow-x: auto;
      padding: 10px;
      margin-bottom: 20px;
      border-radius: 16px;
      background: rgba(255, 255, 255, 0.82);
      backdrop-filter: blur(14px);
      border: 1px solid var(--border);
      box-shadow: 0 8px 24px rgba(15, 55, 105, 0.06);
      scrollbar-width: none;
    }}
    .tabs-bar::-webkit-scrollbar {{ display: none; }}
    .tab-btn {{
      flex: 0 0 auto;
      border: 1px solid rgba(148, 197, 240, 0.5);
      background: rgba(255, 255, 255, 0.9);
      color: var(--ink);
      padding: 7px 14px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.18s ease;
    }}
    .tab-btn .cnt {{
      opacity: 0.7;
      font-weight: 500;
      margin-left: 3px;
    }}
    .tab-btn.active {{
      background: var(--ice-blue);
      color: #ffffff;
      border-color: var(--ice-blue);
      box-shadow: 0 4px 12px rgba(2, 132, 199, 0.28);
    }}
    .category-section {{
      margin-bottom: 22px;
    }}
    .category-section.hidden {{ display: none; }}
    details summary {{ list-style: none; }}
    details summary::-webkit-details-marker {{ display: none; }}
    .category-header {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 14px 18px;
      border-radius: 16px;
      background: var(--glass);
      backdrop-filter: blur(10px);
      border: 1px solid var(--border);
      border-left: 4px solid var(--accent);
      cursor: pointer;
      box-shadow: var(--shadow);
      margin-bottom: 12px;
      user-select: none;
    }}
    .cat-left {{
      display: flex;
      align-items: center;
      gap: 10px;
    }}
    .cat-icon {{ font-size: 20px; }}
    .cat-name {{ font-size: 17px; font-weight: 700; }}
    .cat-badge {{
      font-size: 12px;
      font-weight: 600;
      color: var(--accent);
      background: rgba(2, 132, 199, 0.08);
      padding: 2px 9px;
      border-radius: 999px;
    }}
    .chevron {{
      font-size: 16px;
      color: var(--muted);
      transition: transform 0.2s ease;
    }}
    details:not([open]) .chevron {{ transform: rotate(-90deg); }}
    .cards-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 14px;
    }}
    .news-card {{
      display: flex;
      flex-direction: column;
      background: var(--glass);
      backdrop-filter: blur(10px);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 18px;
      box-shadow: var(--shadow);
      transition: transform 0.18s ease, box-shadow 0.18s ease;
    }}
    .news-card:hover {{
      transform: translateY(-2px);
      box-shadow: 0 14px 34px rgba(15, 55, 105, 0.11);
    }}
    .card-top {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 10px;
    }}
    .tag-pill {{
      font-size: 11px;
      font-weight: 700;
      color: var(--accent);
      background: var(--soft);
      padding: 3px 9px;
      border-radius: 999px;
    }}
    .source-name {{
      font-size: 12px;
      color: var(--muted);
    }}
    .card-title {{
      font-size: 16px;
      font-weight: 700;
      line-height: 1.42;
      margin-bottom: 10px;
    }}
    .card-title a {{
      color: var(--ink);
      text-decoration: none;
    }}
    .card-title a:hover {{ color: var(--accent); }}
    .card-summary {{
      font-size: 14px;
      color: #334155;
      line-height: 1.72;
      margin-bottom: 12px;
    }}
    .highlights {{
      list-style: none;
      background: var(--soft);
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 12px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
    .highlights li {{
      font-size: 13px;
      color: #1e293b;
      padding-left: 14px;
      position: relative;
      line-height: 1.55;
    }}
    .highlights li::before {{
      content: "•";
      position: absolute;
      left: 0;
      color: var(--accent);
      font-weight: 800;
    }}
    .card-footer {{
      margin-top: auto;
      padding-top: 8px;
      border-top: 1px dashed rgba(148, 163, 184, 0.35);
      display: flex;
      justify-content: flex-end;
    }}
    .read-link {{
      font-size: 13px;
      font-weight: 600;
      color: var(--accent);
      text-decoration: none;
    }}
    .read-link:hover {{ text-decoration: underline; }}
    footer {{
      text-align: center;
      color: var(--muted);
      font-size: 12px;
      margin-top: 32px;
    }}
    @media (max-width: 640px) {{
      .hero {{ min-height: 220px; border-radius: 18px; }}
      .hero-content {{ padding: 20px 18px; }}
      .cards-grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <canvas id="snow-canvas"></canvas>
  <main class="page-wrap">
    <header class="hero">
      <img class="hero-img" src="{_esc(banner_rel_path)}" alt="冰雪滑雪插画横幅" />
      <div class="hero-overlay"></div>
      <button class="snow-toggle" id="snowToggle" type="button">❄️ 飘雪：开</button>
      <div class="hero-content">
        <div class="hero-kicker">⛷️ 每日冰雪深度早报 · {_esc(date_str)}</div>
        <h1>早安，今日精选已送达</h1>
        <p class="hero-sub">AI 科技 · 影视制作与器材 · 曼联动态 · 吉他音乐</p>
        <div class="hero-meta">
          <span class="meta-chip">📰 共 {total_count} 条深度解读</span>
          <span class="meta-chip">📂 {len(non_empty)} 大精选板块</span>
          <span class="meta-chip">⏱ 5 分钟高效通读</span>
        </div>
      </div>
    </header>

    <nav class="tabs-bar" aria-label="分类筛选">
      {''.join(filter_buttons)}
      <a class="tab-btn" href="./aesthetic.html" style="text-decoration:none;border-color:#a78bfa;color:#6d28d9;">🎨 审美画廊 ↗</a>
    </nav>

    {''.join(sections_html)}

    <footer>
      ❄️ 每日 07:50 自动更新 · 由你的个人 AI 早报引擎生成
    </footer>
  </main>

  <script>
    // 分类筛选交互
    const tabs = document.querySelectorAll('.tab-btn');
    const sections = document.querySelectorAll('.category-section');
    tabs.forEach(btn => {{
      btn.addEventListener('click', () => {{
        tabs.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const target = btn.dataset.filter;
        sections.forEach(sec => {{
          if (target === 'all' || sec.dataset.group === target) {{
            sec.classList.remove('hidden');
            sec.querySelector('details').open = true;
          }} else {{
            sec.classList.add('hidden');
          }}
        }});
      }});
    }});

    // 柔和飘雪动效
    const canvas = document.getElementById('snow-canvas');
    const ctx = canvas.getContext('2d');
    let snowOn = true;
    let flakes = [];
    function resize() {{
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
      const count = Math.min(75, Math.floor(window.innerWidth / 16));
      flakes = Array.from({{ length: count }}, () => ({{
        x: Math.random() * canvas.width,
        y: Math.random() * canvas.height,
        r: Math.random() * 2.6 + 1.1,
        vy: Math.random() * 0.7 + 0.35,
        vx: (Math.random() - 0.5) * 0.45,
        a: Math.random() * 0.55 + 0.25,
      }}));
    }}
    resize();
    window.addEventListener('resize', resize);

    function drawSnow() {{
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (snowOn) {{
        for (const f of flakes) {{
          ctx.beginPath();
          ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(255, 255, 255, ${{f.a}})`;
          ctx.fill();
          f.y += f.vy;
          f.x += f.vx + Math.sin(f.y * 0.012) * 0.25;
          if (f.y > canvas.height) {{ f.y = -6; f.x = Math.random() * canvas.width; }}
          if (f.x > canvas.width) f.x = 0;
          if (f.x < 0) f.x = canvas.width;
        }}
      }}
      requestAnimationFrame(drawSnow);
    }}
    drawSnow();

    const toggleBtn = document.getElementById('snowToggle');
    toggleBtn.addEventListener('click', () => {{
      snowOn = !snowOn;
      toggleBtn.textContent = snowOn ? '❄️ 飘雪：开' : '❄️ 飘雪：关';
    }});
  </script>
</body>
</html>
"""


def write_winter_news_site(
    curated_by_group: dict[str, list[dict[str, Any]]],
    date_str: str,
    docs_dir: Path,
) -> Path:
    """将当日早报输出到 docs/index.html 与 docs/latest.json。"""
    docs_dir.mkdir(parents=True, exist_ok=True)
    html_text = render_winter_news_html(curated_by_group, date_str)
    index_path = docs_dir / "index.html"
    index_path.write_text(html_text, encoding="utf-8")

    # 保存当日归档快照与结构化 JSON，方便随时复查
    (docs_dir / "latest.json").write_text(
        json.dumps({"date": date_str, "groups": curated_by_group}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return index_path
