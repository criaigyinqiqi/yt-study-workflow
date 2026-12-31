#!/usr/bin/env python3
"""每日精选早报（非 YouTube）：抓 RSS 资讯 -> 大模型去重精选 -> 飞书 2.0 折叠分类卡片。

覆盖领域（可在 config/news_feeds.txt 随时增删）：
- 🤖 AI 与前沿科技
- 🎬 影视制作与器材新品
- 🔴 曼联与足球
- 🎸 吉他与音乐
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

from llm_client import call_llm_json, load_llm_config
from news_web_renderer import write_winter_news_site

BASE_DIR = Path(__file__).resolve().parent
NEWS_FEEDS_FILE = BASE_DIR / "config" / "news_feeds.txt"
NEWS_HISTORY_FILE = BASE_DIR / "data" / "news_history.json"
DOCS_DIR = BASE_DIR / "docs"
BEIJING_TZ = timezone(timedelta(hours=8))

GROUP_ICONS: dict[str, str] = {
    "AI 与前沿科技": "🤖",
    "影视制作与器材新品": "🎬",
    "曼联与足球": "🔴",
    "吉他与音乐": "🎸",
}

NEWS_SYSTEM_PROMPT = """你是一位资深的个人深度早报主编。
请从用户提供的某单一分类候选新闻列表中，去重、剔除低质水稿或重复报道，挑选出最有价值的 4~5 条精选资讯，并写出内容充实、信息密度高的深度中文早报。

输出严格合法的 JSON 对象（不要输出额外文字或 Markdown 围栏）：
{
  "items": [
    {
      "tag": "2~4字短标签（如：大模型、新品发布、软件更新、战报、转会、伤病、效果器、吉他评测、技巧）",
      "title": "精准有信息量的中文新闻标题（15~28字，客观克制，禁用标题党）",
      "summary": "详实的深度解读（80~130字）：讲清具体发生了什么、核心参数/数据/背景脉络，以及为什么值得关注，不要只是翻译标题。",
      "highlights": [
        "关键看点 1（具体细节、参数、时间节点或对创作者/球迷的影响，18~35字）",
        "关键看点 2（具体细节、参数、时间节点或实操启发，18~35字）"
      ],
      "source": "媒体来源名（沿用输入中的来源名）",
      "url": "原新闻链接（必须原样保留输入中的 URL，不可编造）"
    }
  ]
}

要求：
1. 同一事件如被多家媒体报道，合并提炼最全面权威的 1 条。
2. 全部使用简体中文撰写，保留必要的英文品牌/产品/球员/型号原名。
3. 内容必须充实具体，让读者在飞书里直接就能看懂前因后果与核心亮点。
"""


@dataclass
class NewsArticle:
    group: str
    source: str
    title: str
    url: str
    summary: str
    published_at: datetime | None = None


def read_grouped_feeds(path: Path) -> list[tuple[str, str, str]]:
    """读取带 [分类] 分组的 RSS 源，返回 [(group, source_name, feed_url), ...]。"""
    if not path.exists():
        return []
    current_group = "精选资讯"
    feeds: list[tuple[str, str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current_group = line[1:-1].strip() or current_group
            continue
        if "|" in line:
            name, url = [part.strip() for part in line.split("|", 1)]
        else:
            name, url = line, line
        if url:
            feeds.append((current_group, name, url))
    return feeds


def load_news_history(path: Path = NEWS_HISTORY_FILE) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pushed_urls"), dict):
            return data["pushed_urls"]
    except Exception as exc:
        print(f"⚠️ 读取 {path} 失败：{exc}", file=sys.stderr)
    return {}


def save_news_history(pushed_urls: dict[str, dict[str, Any]], path: Path = NEWS_HISTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 仅保留最近 500 条，防止文件无限膨胀
    items = sorted(
        pushed_urls.items(),
        key=lambda kv: str(kv[1].get("pushed_at") or ""),
        reverse=True,
    )[:500]
    payload = {"pushed_urls": dict(items)}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _clean_html(raw: str) -> str:
    text = html.unescape(raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:450]


def fetch_group_articles(
    feeds: list[tuple[str, str, str]],
    seen_urls: set[str],
    *,
    lookback_hours: int = 36,
    max_per_feed: int = 8,
) -> dict[str, list[NewsArticle]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    grouped: dict[str, list[NewsArticle]] = {}

    for group, source_name, url in feeds:
        grouped.setdefault(group, [])
        try:
            resp = requests.get(
                url,
                timeout=15,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            )
            resp.raise_for_status()
            parsed = feedparser.parse(resp.text)
        except Exception as exc:
            print(f"⚠️ 拉取 RSS 失败（{source_name}）：{exc}", file=sys.stderr)
            continue

        added = 0
        for entry in parsed.entries:
            if added >= max_per_feed:
                break
            link = (entry.get("link") or "").strip()
            title = _clean_html(entry.get("title") or "")
            if not link or not title or link in seen_urls:
                continue

            pub_struct = entry.get("published_parsed") or entry.get("updated_parsed")
            pub_dt = None
            if pub_struct:
                pub_dt = datetime(*pub_struct[:6], tzinfo=timezone.utc)
                if pub_dt < cutoff:
                    continue

            summary = _clean_html(entry.get("summary") or entry.get("description") or "")
            grouped[group].append(
                NewsArticle(
                    group=group,
                    source=source_name,
                    title=title,
                    url=link,
                    summary=summary,
                    published_at=pub_dt,
                )
            )
            seen_urls.add(link)
            added += 1

    return grouped


def curate_category_news(
    group: str,
    articles: list[NewsArticle],
    *,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    if not articles:
        return []

    # 限制喂给大模型的候选条数，保持低耗与高信噪比
    candidates = articles[:20]
    lines = [f"当前分类：{group}", f"目标精选数量：最多 {max_items} 条", "", "候选新闻列表："]
    for idx, a in enumerate(candidates, start=1):
        lines.append(f"{idx}. [{a.source}] {a.title}")
        if a.summary:
            lines.append(f"   摘要：{a.summary}")
        lines.append(f"   链接：{a.url}")

    result = call_llm_json(
        NEWS_SYSTEM_PROMPT,
        "\n".join(lines),
        temperature=0.2,
        max_tokens=3072,
    )
    raw_items = result.get("items") or []
    valid_urls = {a.url for a in candidates}
    curated: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not title or url not in valid_urls:
            continue
        highlights = [str(h).strip() for h in (item.get("highlights") or []) if str(h).strip()][:2]
        curated.append(
            {
                "tag": str(item.get("tag") or "资讯").strip(),
                "title": title,
                "summary": str(item.get("summary") or "").strip(),
                "highlights": highlights,
                "source": str(item.get("source") or "").strip(),
                "url": url,
            }
        )
        if len(curated) >= max_items:
            break
    return curated


def build_news_feishu_card(
    curated_by_group: dict[str, list[dict[str, Any]]],
    date_str: str,
    *,
    web_url: str = "",
) -> dict[str, Any]:
    """构造冰雪清透主题飞书 2.0 卡片：冰蓝渐变顶栏 + 分栏概览 + 白底清透圆角折叠板块 + 深度解读。"""
    total_count = sum(len(v) for v in curated_by_group.values())
    body_elements: list[dict[str, Any]] = []

    if total_count == 0:
        body_elements.append(
            {
                "tag": "markdown",
                "content": "❄️ 今日各订阅资讯源暂无新的精选新闻，好好享受安静的早晨。",
            }
        )
    else:
        non_empty_groups: list[tuple[str, str, list[dict[str, Any]]]] = []
        for grp, items in curated_by_group.items():
            if not items:
                continue
            icon = GROUP_ICONS.get(grp, "📌")
            non_empty_groups.append((grp, icon, items))

        # 顶部多栏概览卡片（column_set），清爽替代杂乱横排文字
        stat_columns = []
        for grp, icon, items in non_empty_groups[:4]:
            short_name = grp.split("与", 1)[0]
            stat_columns.append(
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "vertical_align": "center",
                    "elements": [
                        {
                            "tag": "markdown",
                            "content": f"{icon} **{short_name}**\n<font color='blue'>**{len(items)}**</font> <font color='grey'>条</font>",
                            "text_align": "center",
                        }
                    ],
                }
            )
        if stat_columns:
            body_elements.append(
                {
                    "tag": "column_set",
                    "flex_mode": "bisect",
                    "background_style": "default",
                    "horizontal_spacing": "small",
                    "columns": stat_columns,
                }
            )

        body_elements.append(
            {
                "tag": "markdown",
                "content": "<font color='grey'>⛷️ 点击下方任意板块大标题，展开今日深度文字解读与核心看点</font>",
            }
        )

        # 白底清透圆角折叠板块（不再灰蒙蒙一片）
        for idx, (grp, icon, items) in enumerate(non_empty_groups, start=1):
            panel_elements: list[dict[str, Any]] = []
            for item_idx, item in enumerate(items):
                tag = item["tag"]
                title = item["title"]
                summary = item["summary"]
                highlights = item.get("highlights") or []
                source = item["source"]
                url = item["url"]

                md_lines = [
                    f"**`{tag}` [{title}]({url})**",
                    summary,
                ]
                for hl in highlights:
                    md_lines.append(f"• {hl}")
                if source:
                    md_lines.append(f"<font color='grey'>来源：{source}</font>")

                panel_elements.append({"tag": "markdown", "content": "\n".join(md_lines)})
                if item_idx < len(items) - 1:
                    panel_elements.append({"tag": "hr"})

            # 副预览：在折叠标题旁显示第一条标题关键词，一目了然
            first_preview = items[0]["title"][:18] + ("…" if len(items[0]["title"]) > 18 else "")
            body_elements.append(
                {
                    "tag": "collapsible_panel",
                    "element_id": f"news_panel_{idx}",
                    "expanded": False,
                    "background_color": "default",
                    "direction": "vertical",
                    "vertical_spacing": "10px",
                    "padding": "10px 14px 10px 14px",
                    "border": {"color": "grey", "corner_radius": "10px"},
                    "header": {
                        "title": {
                            "tag": "markdown",
                            "content": f"**{icon} {grp}（{len(items)} 条）**\n<font color='grey'>头条：{first_preview}</font>",
                        },
                        "vertical_align": "center",
                        "padding": "4px 0px 4px 2px",
                    },
                    "elements": panel_elements,
                }
            )

        if web_url:
            body_elements.append(
                {
                    "tag": "button",
                    "text": {
                        "tag": "plain_text",
                        "content": "⛷️ 打开冰雪图文完整版（飘雪 + 插画排版）",
                    },
                    "type": "primary_filled",
                    "width": "fill",
                    "behaviors": [
                        {
                            "type": "open_url",
                            "default_url": web_url,
                        }
                    ],
                }
            )

        body_elements.append(
            {
                "tag": "markdown",
                "content": "<font color='grey'>❄️ 每日冰雪早报 · 07:50 自动送达 | 想增减关注领域随时告诉我</font>",
            }
        )

    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "wathet",
                "title": {
                    "tag": "plain_text",
                    "content": f"❄️ ⛷️ 每日深度早报 | {date_str}",
                },
                "subtitle": {
                    "tag": "plain_text",
                    "content": "AI 科技 · 影视器材 · 曼联动态 · 吉他音乐",
                },
                "text_tag_list": [
                    {
                        "tag": "text_tag",
                        "text": {"tag": "plain_text", "content": f"精选 {total_count} 条"},
                        "color": "blue",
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
    code = data.get("code", data.get("StatusCode", 0))
    if code != 0:
        raise RuntimeError(f"飞书 Webhook 返回错误：{data}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="每日精选早报（非 YouTube RSS -> 飞书 2.0 折叠卡片）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式：打印卡片 JSON，不发飞书不写记录")
    parser.add_argument("--max-per-group", type=int, default=5, help="每个分类最多精选条数（默认 5）")
    return parser.parse_args()


def main() -> None:
    if sys.platform == "darwin" and not os.environ.get("SSL_CERT_FILE"):
        if Path("/etc/ssl/cert.pem").exists():
            os.environ["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"

    load_dotenv()
    args = parse_args()

    llm_cfg = load_llm_config()
    print(f"🤖 大模型已就绪：{llm_cfg.provider} / {llm_cfg.model}")

    webhook_url = (
        os.getenv("FEISHU_NEWS_WEBHOOK_URL", "").strip()
        or os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    )
    webhook_secret = (
        os.getenv("FEISHU_NEWS_WEBHOOK_SECRET", "").strip()
        or os.getenv("FEISHU_WEBHOOK_SECRET", "").strip()
    )
    if not args.dry_run and not webhook_url:
        raise ValueError("未配置 FEISHU_WEBHOOK_URL（或 FEISHU_NEWS_WEBHOOK_URL）。")

    lookback_hours = int(os.getenv("NEWS_LOOKBACK_HOURS", "36"))
    feeds = read_grouped_feeds(NEWS_FEEDS_FILE)
    print(f"📋 加载 RSS 资讯源：{len(feeds)} 个")

    history = load_news_history()
    seen_urls = set(history.keys())

    grouped_articles = fetch_group_articles(feeds, seen_urls, lookback_hours=lookback_hours)

    curated_by_group: dict[str, list[dict[str, Any]]] = {}
    for group, articles in grouped_articles.items():
        print(f"🔎 [{group}] 抓到 {len(articles)} 条候选，正在 AI 去重精选...")
        if not articles:
            curated_by_group[group] = []
            continue
        try:
            picked = curate_category_news(group, articles, max_items=args.max_per_group)
            curated_by_group[group] = picked
            print(f"   ✅ 精选 {len(picked)} 条")
        except Exception as exc:
            print(f"   ⚠️ 精选失败：{exc}", file=sys.stderr)
            curated_by_group[group] = []

    total = sum(len(v) for v in curated_by_group.values())
    if total == 0:
        print("📭 今日暂无新资讯，跳过推送。")
        return

    now_bj = datetime.now(BEIJING_TZ)
    date_str = now_bj.strftime("%Y-%m-%d")

    # 生成冰雪主题精美网页版早报（docs/index.html）
    index_path = write_winter_news_site(curated_by_group, date_str, DOCS_DIR)
    print(f"❄️ 已生成冰雪网页版早报：{index_path}")

    web_url = os.getenv("NEWS_WEB_URL", "").strip()
    card_payload = build_news_feishu_card(curated_by_group, date_str, web_url=web_url)

    if args.dry_run:
        print(json.dumps(card_payload, ensure_ascii=False, indent=2))
        return

    print(f"\n📨 正在推送每日早报（共 {total} 条）...")
    send_feishu_card(webhook_url, card_payload, secret=webhook_secret)
    print("✅ 每日早报推送成功！")

    now_iso = now_bj.isoformat(timespec="seconds")
    for grp, items in curated_by_group.items():
        for item in items:
            history[item["url"]] = {
                "group": grp,
                "title": item["title"],
                "pushed_at": now_iso,
            }
    save_news_history(history)
    print(f"💾 已更新早报去重记录：{NEWS_HISTORY_FILE}")


if __name__ == "__main__":
    main()
