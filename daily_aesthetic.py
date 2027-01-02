#!/usr/bin/env python3
"""每日审美灵感策展（少而精：2 组摄影 + 1 部顶级短片 + DP 视角拉片分析）。

输出：
1. 暗调美术馆级网页画廊：docs/aesthetic.html（高清大图 + 灯箱放大 + 完整光影/构图/调色拆解）
2. 飞书 2.0 紫罗兰精简卡片：直达审美画廊按钮 + 今日 3 件作品核心偷师点
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import feedparser
import requests
from dotenv import load_dotenv

from aesthetic_web_renderer import write_aesthetic_gallery
from llm_client import call_llm_json, load_llm_config

BASE_DIR = Path(__file__).resolve().parent
FEEDS_FILE = BASE_DIR / "config" / "aesthetic_feeds.txt"
HISTORY_FILE = BASE_DIR / "data" / "aesthetic_history.json"
DOCS_DIR = BASE_DIR / "docs"
AESTHETIC_ASSETS_DIR = DOCS_DIR / "assets" / "aesthetic"
BEIJING_TZ = timezone(timedelta(hours=8))

AESTHETIC_SYSTEM_PROMPT = """你是一位拥有深厚电影摄影指导（DP）、广告导演与达芬奇调色师背景的视觉审美策展人。
用户是一位商业与个人创作兼修的影视摄影师，每天只需要看「极少数但审美极高」的作品来养眼和提升拍片审美。

请从给定的候选作品列表中，严格优中选优，挑出最具视觉审美价值的指定数量作品（拒绝普通新闻、拒绝纯商业软文、拒绝平庸作品），并给出专业、有洞察、能直接指导拍片和调色的深度分析。

输出严格合法的 JSON 对象（不要输出额外文字或 Markdown 围栏）：
{
  "items": [
    {
      "url": "必须原样保留候选中的原链接，不可编造",
      "title": "富有画面感与审美张力的中文标题（12~24字）",
      "style_tags": ["审美风格词1", "审美风格词2", "审美风格词3"],
      "mood_palette": "一句话概括这件作品的视觉情绪与色调基因（20~35字）",
      "composition_and_light": "以摄影指导视角拆解其构图（留白/前景遮挡/几何/机位视角）与光影运用（光源方向/软硬光/明暗反差）（65~110字）",
      "color_and_rhythm": "照片分析色彩策略、饱和度控制与质感（如胶片颗粒/微反差）；短片则兼析调色风格、运镜调度与节奏氛围（65~110字）",
      "takeaway": "今日偷师点：提炼 1 个用户下次拍街拍、人像或商业短片时可以直接照搬实操的具体手法（25~45字）"
    }
  ]
}

要求：
1. 语言克制、专业、有审美质感，禁用空洞夸奖词（如「非常震撼」「绝美」「太厉害了」）。
2. 全部使用简体中文撰写，保留必要的专业术语（如 Low-key、冷暖对比、负空间、手持呼吸感等）。
"""


@dataclass
class AestheticCandidate:
    kind: str  # "photo" | "video"
    source: str
    title: str
    url: str
    summary: str
    image_url: str


def read_feeds(path: Path) -> list[tuple[str, str, str]]:
    if not path.exists():
        return []
    kind = "photo"
    rows: list[tuple[str, str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            kind = line[1:-1].strip().lower()
            continue
        if "|" in line:
            name, url = [p.strip() for p in line.split("|", 1)]
        else:
            name, url = line, line
        if url:
            rows.append((kind, name, url))
    return rows


def load_history(path: Path = HISTORY_FILE) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pushed_urls"), dict):
            return data["pushed_urls"]
    except Exception:
        pass
    return {}


def save_history(pushed_urls: dict[str, dict[str, Any]], path: Path = HISTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    items = sorted(
        pushed_urls.items(),
        key=lambda kv: str(kv[1].get("pushed_at") or ""),
        reverse=True,
    )[:300]
    path.write_text(json.dumps({"pushed_urls": dict(items)}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _clean_text(raw: str) -> str:
    text = html.unescape(raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:450]


def _extract_image_from_entry(entry: Any) -> str:
    # 1) media_content / media_thumbnail
    for key in ("media_content", "media_thumbnail"):
        arr = entry.get(key) or []
        if isinstance(arr, list):
            for item in arr:
                u = (item.get("url") or "").strip()
                if u.startswith("http"):
                    return u
    # 2) enclosures
    for enc in entry.get("enclosures") or []:
        u = (enc.get("href") or enc.get("url") or "").strip()
        if u.startswith("http") and any(ext in u.lower() for ext in (".jpg", ".jpeg", ".png", ".webp")):
            return u
    # 3) HTML <img src="...">
    blobs = [str(entry.get("summary") or "")]
    for c in entry.get("content") or []:
        blobs.append(str(c.get("value") or ""))
    joined = "\n".join(blobs)
    for m in re.finditer(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', joined, re.I):
        u = html.unescape(m.group(1))
        if not any(skip in u.lower() for skip in ("pixel", "gravatar", "avatar", "icon", "logo", "1x1")):
            return u
    return ""


def _fetch_og_image(url: str) -> str:
    try:
        r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
        if r.status_code != 200:
            return ""
        m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https?://[^"\']+)["\']', r.text, re.I)
        if not m:
            m = re.search(r'<meta[^>]+content=["\'](https?://[^"\']+)["\'][^>]+property=["\']og:image["\']', r.text, re.I)
        return html.unescape(m.group(1)) if m else ""
    except Exception:
        return ""


def fetch_candidates(
    feeds: list[tuple[str, str, str]],
    seen_urls: set[str],
) -> tuple[list[AestheticCandidate], list[AestheticCandidate]]:
    photos: list[AestheticCandidate] = []
    videos: list[AestheticCandidate] = []

    for kind, source, url in feeds:
        try:
            r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
            r.raise_for_status()
            parsed = feedparser.parse(r.text)
        except Exception as exc:
            print(f"⚠️ 拉取策展源失败（{source}）：{exc}", file=sys.stderr)
            continue

        added = 0
        for entry in parsed.entries:
            if added >= 6:
                break
            link = (entry.get("link") or "").strip()
            title = _clean_text(entry.get("title") or "")
            if not link or not title or link in seen_urls:
                continue

            img = _extract_image_from_entry(entry)
            if not img:
                img = _fetch_og_image(link)
            if not img:
                continue

            cand = AestheticCandidate(
                kind=kind,
                source=source,
                title=title,
                url=link,
                summary=_clean_text(entry.get("summary") or entry.get("description") or ""),
                image_url=img,
            )
            if kind == "video":
                videos.append(cand)
            else:
                photos.append(cand)
            seen_urls.add(link)
            added += 1

    return photos, videos


def curate_works(
    candidates: list[AestheticCandidate],
    kind: str,
    target_count: int,
) -> list[dict[str, Any]]:
    if not candidates or target_count <= 0:
        return []

    pool = candidates[:14]
    by_url = {c.url: c for c in pool}
    kind_label = "摄影与视觉艺术作品" if kind == "photo" else "高审美短片/商业影片"

    lines = [
        f"任务：从以下 {len(pool)} 个候选{kind_label}中，严格挑出最具视觉审美价值的 {target_count} 件作品并完成深度拉片分析。",
        "",
    ]
    for idx, c in enumerate(pool, start=1):
        lines.append(f"{idx}. [{c.source}] {c.title}")
        if c.summary:
            lines.append(f"   简介：{c.summary}")
        lines.append(f"   链接：{c.url}")

    res = call_llm_json(
        AESTHETIC_SYSTEM_PROMPT,
        "\n".join(lines),
        temperature=0.3,
        max_tokens=2048,
    )
    picked: list[dict[str, Any]] = []
    for item in res.get("items") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if url not in by_url:
            continue
        c = by_url[url]
        picked.append(
            {
                "kind": kind,
                "source": c.source,
                "orig_title": c.title,
                "url": c.url,
                "image_url": c.image_url,
                "title": str(item.get("title") or c.title).strip(),
                "style_tags": [str(t).strip() for t in (item.get("style_tags") or []) if str(t).strip()][:3],
                "mood_palette": str(item.get("mood_palette") or "").strip(),
                "composition_and_light": str(item.get("composition_and_light") or "").strip(),
                "color_and_rhythm": str(item.get("color_and_rhythm") or "").strip(),
                "takeaway": str(item.get("takeaway") or "").strip(),
            }
        )
        if len(picked) >= target_count:
            break
    return picked


def build_aesthetic_feishu_card(
    photos: list[dict[str, Any]],
    videos: list[dict[str, Any]],
    date_str: str,
    *,
    gallery_url: str = "",
) -> dict[str, Any]:
    """构造紫罗兰主题飞书 2.0 审美卡片，带高清画廊直达按钮。"""
    body_elements: list[dict[str, Any]] = []

    def add_panel(panel_id: str, icon: str, heading: str, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        els: list[dict[str, Any]] = []
        for idx, it in enumerate(items):
            tags = " · ".join(it.get("style_tags") or [])
            lines = [
                f"**[{it['title']}]({it['url']})**",
                f"<font color='grey'>{it['source']}{f'  |  {tags}' if tags else ''}</font>",
                f"✨ {it['mood_palette']}",
                f"• **构图与光影**：{it['composition_and_light']}",
                f"• **色彩与质感**：{it['color_and_rhythm']}",
                f"🎯 **今日偷师点**：{it['takeaway']}",
            ]
            els.append({"tag": "markdown", "content": "\n".join(lines)})
            if idx < len(items) - 1:
                els.append({"tag": "hr"})

        first_preview = items[0]["title"][:18] + ("…" if len(items[0]["title"]) > 18 else "")
        body_elements.append(
            {
                "tag": "collapsible_panel",
                "element_id": panel_id,
                "expanded": False,
                "background_color": "default",
                "direction": "vertical",
                "vertical_spacing": "10px",
                "padding": "10px 14px 10px 14px",
                "border": {"color": "grey", "corner_radius": "10px"},
                "header": {
                    "title": {
                        "tag": "markdown",
                        "content": f"**{icon} {heading}（{len(items)} 件）**\n<font color='grey'>精选：{first_preview}</font>",
                    },
                    "vertical_align": "center",
                    "padding": "4px 0px 4px 2px",
                },
                "elements": els,
            }
        )

    body_elements.append(
        {
            "tag": "markdown",
            "content": "<font color='grey'>少而精 · 每天 3 分钟养眼拉片，建议点下方按钮进暗调画廊看高清原图</font>",
        }
    )

    add_panel("aes_photos", "📷", "精选摄影作品", photos)
    add_panel("aes_videos", "🎬", "精选美学短片", videos)

    if gallery_url:
        body_elements.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🎨 打开暗调审美画廊（高清大图 + 完整拉片）"},
                "type": "primary_filled",
                "width": "fill",
                "behaviors": [{"type": "open_url", "default_url": gallery_url}],
            }
        )

    total = len(photos) + len(videos)
    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "purple",
                "title": {"tag": "plain_text", "content": f"🎨 每日审美灵感 | {date_str}"},
                "subtitle": {"tag": "plain_text", "content": "精选摄影 · 顶级短片 · DP 视角光影与调色拆解"},
                "text_tag_list": [
                    {
                        "tag": "text_tag",
                        "text": {"tag": "plain_text", "content": f"少而精 {total} 件"},
                        "color": "purple",
                    }
                ],
            },
            "body": {
                "direction": "vertical",
                "vertical_spacing": "10px",
                "elements": body_elements,
            },
        },
    }


def _build_feishu_signature(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    hmac_code = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def send_feishu_card(webhook_url: str, card_payload: dict[str, Any], secret: str = "") -> None:
    payload = dict(card_payload)
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = _build_feishu_signature(secret, ts)
    resp = requests.post(webhook_url, json=payload, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code", data.get("StatusCode", 0)) != 0:
        raise RuntimeError(f"飞书 Webhook 返回错误：{data}")


def _cache_image_locally(image_url: str, date_str: str, slug: str) -> str:
    """将精选作品图片下载到 docs/assets/aesthetic/，彻底解决国内手机访问海外图床/Vimeo/防盗链裂图问题。"""
    if not image_url.startswith("http"):
        return image_url
    AESTHETIC_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        resp = requests.get(
            image_url,
            timeout=20,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
        )
        resp.raise_for_status()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "png" in ctype:
            ext = ".png"
        elif "webp" in ctype:
            ext = ".webp"
        else:
            ext = ".jpg"
        # 控制体积（超过 8MB 的极端原图跳过，避免撑爆仓库）
        if len(resp.content) < 1024 or len(resp.content) > 8 * 1024 * 1024:
            return image_url
        fname = f"{date_str}_{slug}{ext}"
        out_file = AESTHETIC_ASSETS_DIR / fname
        out_file.write_bytes(resp.content)
        return f"./assets/aesthetic/{fname}"
    except Exception as exc:
        print(f"⚠️ 本地缓存图片失败（{image_url}）：{exc}", file=sys.stderr)
        return image_url


def _prune_old_cached_images(keep_days: int = 10) -> None:
    """清理超过 N 天的历史缓存图片，保持 GitHub 仓库轻量。"""
    if not AESTHETIC_ASSETS_DIR.exists():
        return
    cutoff = datetime.now(BEIJING_TZ).date() - timedelta(days=keep_days)
    for f in AESTHETIC_ASSETS_DIR.iterdir():
        if not f.is_file():
            continue
        m = re.match(r"^(\d{4}-\d{2}-\d{2})_", f.name)
        if not m:
            continue
        try:
            fdate = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            if fdate < cutoff:
                f.unlink()
        except ValueError:
            pass


def main() -> None:
    if sys.platform == "darwin" and not os.environ.get("SSL_CERT_FILE"):
        if Path("/etc/ssl/cert.pem").exists():
            os.environ["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"

    load_dotenv()
    parser = argparse.ArgumentParser(description="每日审美灵感策展（2 摄影 + 1 短片）")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--photos", type=int, default=2)
    parser.add_argument("--videos", type=int, default=1)
    args = parser.parse_args()

    llm_cfg = load_llm_config()
    print(f"🤖 大模型已就绪：{llm_cfg.provider} / {llm_cfg.model}")

    webhook_url = (
        os.getenv("FEISHU_AESTHETIC_WEBHOOK_URL", "").strip()
        or os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    )
    webhook_secret = os.getenv("FEISHU_WEBHOOK_SECRET", "").strip()
    if not args.dry_run and not webhook_url:
        raise ValueError("未配置 FEISHU_WEBHOOK_URL")

    history = load_history()
    seen_urls = set(history.keys())
    feeds = read_feeds(FEEDS_FILE)
    photo_cands, video_cands = fetch_candidates(feeds, seen_urls)
    print(f"🖼️ 候选池：{len(photo_cands)} 组摄影，{len(video_cands)} 部短片")

    photos = curate_works(photo_cands, "photo", args.photos)
    videos = curate_works(video_cands, "video", args.videos)
    print(f"✨ 今日精选：{len(photos)} 组摄影 + {len(videos)} 部短片")

    if not photos and not videos:
        print("📭 今日暂无新审美作品，跳过推送。")
        return

    now_bj = datetime.now(BEIJING_TZ)
    date_str = now_bj.strftime("%Y-%m-%d")

    # 把精选大图本地缓存到 docs/assets/aesthetic/，保证国内手机免梯子也能 100% 加载
    _prune_old_cached_images(keep_days=10)
    for idx, it in enumerate(photos, start=1):
        it["image_url"] = _cache_image_locally(it["image_url"], date_str, f"photo{idx}")
    for idx, it in enumerate(videos, start=1):
        it["image_url"] = _cache_image_locally(it["image_url"], date_str, f"video{idx}")

    out_path = write_aesthetic_gallery(photos, videos, date_str, DOCS_DIR)
    print(f"🎨 已生成暗调审美画廊：{out_path}")

    base_web = os.getenv("NEWS_WEB_URL", "").strip().rstrip("/")
    gallery_url = f"{base_web}/aesthetic.html" if base_web else ""

    card = build_aesthetic_feishu_card(photos, videos, date_str, gallery_url=gallery_url)
    if args.dry_run:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return

    send_feishu_card(webhook_url, card, secret=webhook_secret)
    print("✅ 每日审美灵感推送成功！")

    now_iso = now_bj.isoformat(timespec="seconds")
    for it in [*photos, *videos]:
        history[it["url"]] = {"kind": it["kind"], "title": it["title"], "pushed_at": now_iso}
    save_history(history)


if __name__ == "__main__":
    main()
