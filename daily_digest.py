#!/usr/bin/env python3
"""模块二：云端自动选片 + 完整文字精读版缓存 + 飞书日报推送。

升级版闭环：
1. 固定博主池（RSS 带 5xx 自动重试）+ 关键词雷达（过滤 <60s Shorts）
2. 仅抓 1 条原语种字幕（降低 429 限流），一次调用大模型生成完整精读版（中文标题 + 概述 + 干货 + 带时间戳章节）
3. 自动过滤「可跳过」低质水视频，并为每条入选视频分配短编号（如 1231-1）
4. 将完整笔记与章节 JSON 缓存在 data/cache/<video_id>.json，本地 yt_archive.py 点单下载 4K 时直接复用，零重复拉字幕/调 API
5. 打包为带章节目录和短编号的飞书交互卡片，推送至 Mac 和 iPhone
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import feedparser
import requests
from dotenv import load_dotenv

from llm_client import call_llm_json, load_llm_config
from subtitle_utils import (
    fetch_transcript_via_api,
    format_hhmmss,
    format_transcript_for_llm,
    parse_srt,
    parse_timestamp_to_seconds,
    pick_best_subtitle,
)

BASE_DIR = Path(__file__).resolve().parent
CHANNELS_FILE = BASE_DIR / "config" / "channels.txt"
KEYWORDS_FILE = BASE_DIR / "config" / "keywords.txt"
HISTORY_FILE = BASE_DIR / "data" / "history.json"
CACHE_DIR = BASE_DIR / "data" / "cache"
BEIJING_TZ = timezone(timedelta(hours=8))

# 6 大主分类展示顺序与图标
CATEGORY_GROUPS: list[tuple[str, str]] = [
    ("AI 影视与自动化", "🤖"),
    ("拍摄、布光与导演思维", "🎬"),
    ("剪辑、调色与声音设计", "🎨"),
    ("视觉叙事与自媒体创作", "📈"),
    ("影视器材与科技", "📱"),
    ("实用小技巧", "⚡"),
]

AI_CATEGORY_TO_GROUP: dict[str, str] = {
    "AI影视": "AI 影视与自动化",
    "AI工具": "AI 影视与自动化",
    "AI图视": "AI 影视与自动化",
    "拍摄灯光": "拍摄、布光与导演思维",
    "剪辑调色": "剪辑、调色与声音设计",
    "叙事创作": "视觉叙事与自媒体创作",
    "器材科技": "影视器材与科技",
    "数码科技": "影视器材与科技",
    "实用技巧": "实用小技巧",
}

DIGEST_SYSTEM_PROMPT = """你是一位严谨的视频精学选片与文字精读整理专家。
用户关注以下 6 个垂直领域：
1. AI 影视与自动化（反塑料感 AI 视频/图片、角色与场景一致性、AI 商业片/短剧、AI 编程与 Agent 工作流）
2. 拍摄、布光与导演思维（不限于商业片，涵盖电影感街拍、人像、纪录片、短片、商业广告、布光、运镜与导演调度）
3. 剪辑、调色与声音设计（DaVinci Resolve/PR 电影级调色、剪辑节奏、SFX 音效铺底与声音设计）
4. 视觉叙事与自媒体创作（短片前 3 秒钩子、BTS/POV 幕后叙事、个人创作者表达与涨粉结构）
5. 影视器材与科技（相机、镜头、灯光、收音与前沿生产力数码科技）
6. 实用小技巧（AI 提效小技巧、剪辑提速技巧、拍摄与布光小窍门、达芬奇调色小技巧、相机实用设置与隐藏功能）

凡是与上述 6 个领域无关的内容（例如评笔、日常生活无干货 Vlog、纯娱乐杂谈、无信息量水直播），必须将 is_relevant 设为 false 且 worth_level 设为 "可跳过"。

请根据视频元数据与带时间戳的完整字幕，一次输出严格合法的 JSON 对象（不要输出额外文字或 Markdown 围栏）：
{
  "is_relevant": true,
  "cn_title": "直击核心的中文学习标题（15~28字，客观专业，严禁夸张营销词）",
  "category": "AI影视 | 拍摄灯光 | 剪辑调色 | 叙事创作 | 器材科技 | 实用技巧（六选一）",
  "worth_level": "强烈推荐 | 值得一看 | 按需浏览 | 可跳过（四选一）",
  "verdict": "一句话判断是否值得精学，点明核心价值（35字以内）",
  "summary": "3~4 句话的核心内容精读概述，让读者不看视频也能掌握全片核心脉络与结论。",
  "key_points": [
    "关键干货、实操步骤、参数数值、工作流或提到的具体工具/模型（5~8条，必须具体可落地）"
  ],
  "chapters": [
    {
      "start": "HH:MM:SS",
      "title": "简短中文章节名（6~14字，适合显示在播放器进度条上）",
      "summary": "该章节的具体讲解内容与结论（20~45字，信息密度高）"
    }
  ]
}

严格要求：
1. chapters 必须严格按字幕时间先后顺序排列，第一个章节从 "00:00:00" 开始，时间点不得超过视频总时长。
2. 短片给 4~6 章，中长片给 6~12 章，每章 summary 都要写出具体讲了什么，不要写空泛套话。
3. 全部使用简体中文撰写，保留必要的英文专有名词、软件/模型/参数原名。
"""


@dataclass
class CandidateVideo:
    video_id: str
    title: str
    url: str
    channel: str
    source_label: str
    target_group: str = ""
    published_at: datetime | None = None
    duration: int | None = None
    view_count: int = 0
    like_count: int = 0


def resolve_yt_dlp_cmd() -> list[str]:
    if shutil.which("yt-dlp"):
        base = ["yt-dlp"]
    elif importlib.util.find_spec("yt_dlp") is not None:
        base = [sys.executable, "-m", "yt_dlp"]
    else:
        raise RuntimeError("未找到 yt-dlp，请先执行 pip install -r requirements.txt")

    if not shutil.which("deno") and shutil.which("node"):
        base.extend(["--js-runtimes", "node", "--remote-components", "ejs:github"])
    return base


def read_config_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    items: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            items.append(line)
    return items


def extract_channel_id(raw: str) -> str:
    m = re.search(r"(UC[\w-]{20,})", raw)
    return m.group(1) if m else raw.strip()


def load_history(path: Path = HISTORY_FILE) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pushed_videos"), dict):
            return data["pushed_videos"]
        if isinstance(data, list):
            return {str(vid): {"pushed_at": ""} for vid in data}
    except Exception as exc:
        print(f"⚠️ 读取 {path} 失败，将视为空记录：{exc}", file=sys.stderr)
    return {}


def save_history(pushed_videos: dict[str, dict[str, Any]], path: Path = HISTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"pushed_videos": pushed_videos}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _fetch_rss_with_retry(rss_url: str, retries: int = 3) -> str:
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(
                rss_url,
                timeout=15,
                headers={"User-Agent": "Mozilla/5.0 (compatible; YTStudyDigest/1.0)"},
            )
            if resp.status_code >= 500 and attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            resp.raise_for_status()
            return resp.text
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def fetch_rss_candidates(
    channels: list[str],
    seen_ids: set[str],
    lookback_hours: int = 24,
) -> list[CandidateVideo]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    results: list[CandidateVideo] = []

    for raw in channels:
        channel_id = extract_channel_id(raw)
        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        try:
            xml_text = _fetch_rss_with_retry(rss_url)
            feed = feedparser.parse(xml_text)
        except Exception as exc:
            print(f"⚠️ 拉取频道 RSS 失败（{channel_id}）：{exc}", file=sys.stderr)
            continue

        channel_name = feed.feed.get("title") or channel_id
        for entry in feed.entries:
            vid = entry.get("yt_videoid") or ""
            link = entry.get("link") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
            if not vid or vid in seen_ids or "/shorts/" in link:
                continue

            pub_struct = entry.get("published_parsed")
            if pub_struct:
                pub_dt = datetime(*pub_struct[:6], tzinfo=timezone.utc)
                if pub_dt < cutoff:
                    continue
            else:
                pub_dt = None

            results.append(
                CandidateVideo(
                    video_id=vid,
                    title=entry.get("title") or vid,
                    url=f"https://www.youtube.com/watch?v={vid}",
                    channel=channel_name,
                    source_label="订阅频道",
                    published_at=pub_dt,
                )
            )
            seen_ids.add(vid)

    return results


def _base_yt_dlp_args(
    yt_dlp_cmd: list[str],
    proxy: str | None,
    cookies_file: str | None,
    cookies_from_browser: str | None = None,
) -> list[str]:
    cmd = [*yt_dlp_cmd, "--no-warnings", "--ignore-errors"]
    if proxy:
        cmd.extend(["--proxy", proxy])
    if cookies_file and Path(cookies_file).expanduser().exists():
        cmd.extend(["--cookies", str(Path(cookies_file).expanduser())])
    elif cookies_from_browser:
        cmd.extend(["--cookies-from-browser", cookies_from_browser])
    return cmd


def read_grouped_keywords(path: Path) -> list[tuple[str, str]]:
    """读取带 [分类] 分组的关键词，返回 [(group_name, keyword), ...]。"""
    if not path.exists():
        return []
    current_group = CATEGORY_GROUPS[0][0]
    items: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current_group = line[1:-1].strip() or current_group
            continue
        items.append((current_group, line))
    return items


def interleave_candidates_by_group(candidates: list[CandidateVideo]) -> list[CandidateVideo]:
    """按分类轮询交错排列候选视频，确保每个大类都能均衡进入 AI 精读。"""
    buckets: dict[str, list[CandidateVideo]] = {}
    for c in candidates:
        key = c.target_group or "订阅频道"
        buckets.setdefault(key, []).append(c)

    order = [g for g, _ in CATEGORY_GROUPS if g in buckets]
    for k in buckets:
        if k not in order:
            order.append(k)

    interleaved: list[CandidateVideo] = []
    while any(buckets[k] for k in order):
        for k in order:
            if buckets[k]:
                interleaved.append(buckets[k].pop(0))
    return interleaved


def resolve_display_group(digest: dict[str, Any], candidate: CandidateVideo) -> str:
    """将 AI 分类映射到 4 大展示分类之一。"""
    ai_cat = str(digest.get("category") or "").strip()
    if ai_cat in AI_CATEGORY_TO_GROUP:
        return AI_CATEGORY_TO_GROUP[ai_cat]
    if candidate.target_group:
        return candidate.target_group
    return CATEGORY_GROUPS[0][0]


def fetch_keyword_candidates(
    yt_dlp_cmd: list[str],
    grouped_keywords: list[tuple[str, str]],
    seen_ids: set[str],
    *,
    max_per_keyword: int = 2,
    proxy: str | None = None,
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
) -> list[CandidateVideo]:
    results: list[CandidateVideo] = []

    for group_name, kw in grouped_keywords:
        # 使用 YouTube 原生筛选参数 sp=EgQIAxAB（仅限视频 + 本周发布），避免搜到几年前的老教程
        search_url = f"https://www.youtube.com/results?search_query={quote_plus(kw)}&sp=EgQIAxAB"
        cmd = [
            *_base_yt_dlp_args(yt_dlp_cmd, proxy, cookies_file, cookies_from_browser),
            "--flat-playlist",
            "--playlist-end",
            "12",
            "--dump-json",
            search_url,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except Exception as exc:
            print(f"⚠️ 关键词搜索失败（{kw}）：{exc}", file=sys.stderr)
            continue

        kw_items: list[CandidateVideo] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                info = json.loads(line)
            except json.JSONDecodeError:
                continue

            vid = info.get("id") or ""
            if not vid or vid in seen_ids:
                continue

            duration = info.get("duration")
            if not isinstance(duration, (int, float)) or duration < 60:
                continue

            view_count = int(info.get("view_count") or 0)
            like_count = int(info.get("like_count") or 0)
            kw_items.append(
                CandidateVideo(
                    video_id=vid,
                    title=info.get("title") or vid,
                    url=f"https://www.youtube.com/watch?v={vid}",
                    channel=info.get("channel") or info.get("uploader") or "未知频道",
                    source_label=f"关键词：{kw}",
                    target_group=group_name,
                    duration=int(duration),
                    view_count=view_count,
                    like_count=like_count,
                )
            )

        kw_items.sort(key=lambda x: (x.like_count * 20 + x.view_count), reverse=True)
        for item in kw_items[:max_per_keyword]:
            seen_ids.add(item.video_id)
            results.append(item)

    return results


def _choose_single_sub_lang(meta: dict[str, Any]) -> tuple[str | None, bool]:
    """从元数据中只挑选 1 条最合适的原语种字幕（人工字幕优先，其次自动字幕），大幅降低 429。"""
    preferred = ("zh-Hans", "zh-CN", "zh", "zh-Hant", "en", "en-US", "en-GB", "en-orig")
    manual = meta.get("subtitles") or {}
    auto = meta.get("automatic_captions") or {}

    for lang in preferred:
        if lang in manual:
            return lang, False
    for lang in preferred:
        if lang in auto:
            return lang, True
    # 若原视频是其它语言，回退取视频原始语言
    orig_lang = meta.get("language")
    if orig_lang and orig_lang in manual:
        return str(orig_lang), False
    if orig_lang and orig_lang in auto:
        return str(orig_lang), True
    return None, False


def fetch_subtitles_and_metadata(
    yt_dlp_cmd: list[str],
    candidate: CandidateVideo,
    *,
    proxy: str | None = None,
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
) -> tuple[dict[str, Any], str, str]:
    """仅下载元数据与 1 条原语种字幕（--skip-download），不下载视频本体。"""
    base_args = _base_yt_dlp_args(yt_dlp_cmd, proxy, cookies_file, cookies_from_browser)

    # 先拉取元数据，精确挑选 1 条可用原语种字幕
    meta_proc = subprocess.run(
        [*base_args, "--dump-single-json", "--no-download", "--no-playlist", candidate.url],
        capture_output=True,
        text=True,
        timeout=60,
    )
    meta: dict[str, Any] = {}
    if meta_proc.stdout.strip():
        try:
            meta = json.loads(meta_proc.stdout)
        except json.JSONDecodeError:
            meta = {}

    # 1) 优先用 youtube-transcript-api 拉取完整带时间戳字幕（速度快、抗 429）
    api_cues, api_lang = fetch_transcript_via_api(candidate.video_id, proxy=proxy)
    if api_cues:
        transcript = format_transcript_for_llm(api_cues, with_timestamps=True, max_chars=36000)
        return meta, transcript, api_lang

    # 2) 兜底使用 yt-dlp 仅拉取 1 条原语种字幕
    chosen_lang, is_auto = _choose_single_sub_lang(meta)
    if not chosen_lang:
        return meta, "", ""

    with tempfile.TemporaryDirectory(prefix="yt_digest_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        sub_flag = "--write-auto-subs" if is_auto else "--write-subs"
        cmd = [
            *base_args,
            "--skip-download",
            "--no-playlist",
            sub_flag,
            "--sub-langs",
            chosen_lang,
            "--convert-subs",
            "srt",
            "-o",
            str(tmp_path / "video.%(ext)s"),
            candidate.url,
        ]
        subprocess.run(cmd, capture_output=True, text=True, timeout=60)

        best_srt, lang_code = pick_best_subtitle(tmp_path)
        transcript = ""
        if best_srt:
            cues = parse_srt(best_srt)
            transcript = format_transcript_for_llm(cues, with_timestamps=True, max_chars=36000)

        return meta, transcript, lang_code


def normalize_chapters(
    raw_chapters: list[dict[str, Any]],
    duration_sec: int,
) -> list[dict[str, Any]]:
    duration_ms = max(0, duration_sec * 1000)
    parsed: list[tuple[int, str, str]] = []
    for item in raw_chapters:
        if not isinstance(item, dict):
            continue
        start_raw = str(item.get("start") or "").strip()
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        sec = parse_timestamp_to_seconds(start_raw)
        if sec is None or not title:
            continue
        start_ms = max(0, int(sec * 1000))
        if duration_ms > 0 and start_ms >= duration_ms:
            continue
        parsed.append((start_ms, title, summary))

    parsed.sort(key=lambda x: x[0])
    deduped: list[dict[str, Any]] = []
    last_ms = -1
    for start_ms, title, summary in parsed:
        if start_ms <= last_ms:
            continue
        deduped.append(
            {
                "start_ms": start_ms,
                "start": format_hhmmss(start_ms / 1000.0),
                "title": title,
                "summary": summary,
            }
        )
        last_ms = start_ms
    return deduped


def summarize_video_for_digest(
    candidate: CandidateVideo,
    meta: dict[str, Any],
    transcript: str,
    lang_code: str,
) -> dict[str, Any]:
    duration = int(meta.get("duration") or candidate.duration or 0)
    description = (meta.get("description") or "").strip()[:1500]

    user_prompt = (
        f"视频原标题：{meta.get('title') or candidate.title}\n"
        f"频道：{meta.get('channel') or candidate.channel}\n"
        f"视频总时长：{format_hhmmss(duration)}（{duration} 秒）\n"
        f"播放量：{meta.get('view_count') or candidate.view_count}\n"
        f"字幕语言：{lang_code or '无字幕'}\n"
    )
    if description:
        user_prompt += f"\n视频简介：\n{description}\n"
    if transcript:
        user_prompt += f"\n带时间戳字幕：\n{transcript}\n"
    else:
        user_prompt += "\n（未获取到字幕，请仅根据标题与简介客观评估，chapters 仅给 00:00:00 开篇章节。）\n"

    return call_llm_json(
        DIGEST_SYSTEM_PROMPT,
        user_prompt,
        temperature=0.2,
        max_tokens=3072,
    )


def save_video_cache(
    code: str,
    candidate: CandidateVideo,
    meta: dict[str, Any],
    digest: dict[str, Any],
    chapters: list[dict[str, Any]],
    lang_code: str,
) -> Path:
    """保存完整精读笔记与章节 JSON，供本地 yt_archive.py 直接复用（零重复拉字幕/调 API）。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"{candidate.video_id}.json"
    payload = {
        "code": code,
        "video_id": candidate.video_id,
        "url": candidate.url,
        "source_label": candidate.source_label,
        "subtitle_lang": lang_code,
        "metadata": {
            "id": candidate.video_id,
            "title": meta.get("title") or candidate.title,
            "channel": meta.get("channel") or meta.get("uploader") or candidate.channel,
            "duration": int(meta.get("duration") or candidate.duration or 0),
            "upload_date": str(meta.get("upload_date") or ""),
            "webpage_url": candidate.url,
            "view_count": int(meta.get("view_count") or candidate.view_count or 0),
        },
        "notes": {
            "cn_title": digest.get("cn_title") or candidate.title,
            "category": digest.get("category") or "综合干货",
            "worth_level": digest.get("worth_level") or "值得一看",
            "verdict": digest.get("verdict") or "",
            "summary": digest.get("summary") or "",
            "key_points": digest.get("key_points") or [],
            "chapters": chapters,
        },
        "cached_at": datetime.now(BEIJING_TZ).isoformat(timespec="seconds"),
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cache_path


def format_count(n: int) -> str:
    if n >= 10000:
        return f"{n / 10000:.1f}万"
    return str(n)


def _render_video_markdown(item: dict[str, Any]) -> str:
    c: CandidateVideo = item["candidate"]
    d: dict[str, Any] = item["digest"]
    code: str = item.get("code") or ""
    chapters: list[dict[str, Any]] = item.get("chapters") or []

    cn_title = str(d.get("cn_title") or c.title).strip()
    worth = d.get("worth_level") or "值得一看"
    verdict = d.get("verdict") or ""
    summary = str(d.get("summary") or "").strip()
    points = d.get("key_points") or d.get("takeaways") or []

    meta_parts = [f"📺 {c.channel}"]
    if c.duration:
        meta_parts.append(f"⏱ {format_hhmmss(c.duration)}")
    if c.view_count:
        meta_parts.append(f"👀 {format_count(c.view_count)}")
    meta_parts.append(f"🏷 {c.source_label}")

    lines = [
        f"**`{code}` [{cn_title}]({c.url})**",
        f"<font color='grey'>{'  |  '.join(meta_parts)}</font>",
        f"**【{worth}】** {verdict}",
    ]

    if summary:
        lines.append(f"📝 **内容精读**：{summary}")

    if points:
        lines.append("💡 **关键干货**：")
        for tip in points[:5]:
            tip_text = str(tip).strip()
            if tip_text:
                lines.append(f"• {tip_text}")

    if chapters:
        lines.append("📑 **章节与内容**：")
        for ch in chapters[:10]:
            ch_summary = str(ch.get("summary") or "").strip()
            if ch_summary:
                lines.append(f"- `{ch['start']}` **{ch['title']}**：{ch_summary}")
            else:
                lines.append(f"- `{ch['start']}` **{ch['title']}**")
        if len(chapters) > 10:
            lines.append(f"…（完整共 {len(chapters)} 章）")

    return "\n".join(lines)


def build_feishu_card(items: list[dict[str, Any]], date_str: str) -> dict[str, Any]:
    """构造飞书 Card JSON 2.0 卡片：按分类大标题折叠展示，点击大标题展开完整文字精读与章节。"""
    body_elements: list[dict[str, Any]] = []

    if not items:
        body_elements.append(
            {
                "tag": "markdown",
                "content": "今日订阅频道与关键词雷达暂无达到推荐门槛的新视频。",
            }
        )
    else:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            grp = item.get("group") or resolve_display_group(item["digest"], item["candidate"])
            grouped.setdefault(grp, []).append(item)

        # 顶部总览提示
        summary_badges = []
        ordered_groups: list[tuple[str, str]] = []
        for grp_name, icon in CATEGORY_GROUPS:
            if grp_name in grouped:
                ordered_groups.append((grp_name, icon))
                summary_badges.append(f"{icon} {grp_name}（{len(grouped[grp_name])}）")
        for grp_name in grouped:
            if not any(g == grp_name for g, _ in ordered_groups):
                ordered_groups.append((grp_name, "📌"))
                summary_badges.append(f"📌 {grp_name}（{len(grouped[grp_name])}）")

        body_elements.append(
            {
                "tag": "markdown",
                "content": (
                    f"<font color='grey'>点击下方分类大标题即可展开完整文字精读与章节目录</font>\n"
                    f"**今日收录**：{'  |  '.join(summary_badges)}"
                ),
            }
        )

        # 每个分类生成一个默认折叠的 collapsible_panel
        for panel_idx, (grp_name, icon) in enumerate(ordered_groups, start=1):
            grp_items = grouped[grp_name]
            panel_elements: list[dict[str, Any]] = []
            for item_idx, item in enumerate(grp_items):
                panel_elements.append(
                    {
                        "tag": "markdown",
                        "content": _render_video_markdown(item),
                    }
                )
                if item_idx < len(grp_items) - 1:
                    panel_elements.append({"tag": "hr"})

            # 白底清透圆角折叠板块 + 头条预览
            first_cn = str(grp_items[0]["digest"].get("cn_title") or grp_items[0]["candidate"].title)
            first_preview = first_cn[:18] + ("…" if len(first_cn) > 18 else "")
            body_elements.append(
                {
                    "tag": "collapsible_panel",
                    "element_id": f"cat_panel_{panel_idx}",
                    "expanded": False,
                    "background_color": "default",
                    "direction": "vertical",
                    "vertical_spacing": "10px",
                    "padding": "10px 14px 10px 14px",
                    "border": {"color": "grey", "corner_radius": "10px"},
                    "header": {
                        "title": {
                            "tag": "markdown",
                            "content": f"**{icon} {grp_name}（{len(grp_items)} 条）**\n<font color='grey'>精选：{first_preview}</font>",
                        },
                        "vertical_align": "center",
                        "padding": "4px 0px 4px 2px",
                    },
                    "elements": panel_elements,
                }
            )

        body_elements.append(
            {
                "tag": "markdown",
                "content": (
                    "<font color='grey'>⛷️ 想精学哪条？直接告诉我编号（如 `1231-1`），"
                    "我帮你下载 4K 并直接复用章节无损写入进度条！</font>"
                ),
            }
        )

    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "blue",
                "title": {
                    "tag": "plain_text",
                    "content": f"🎬 ⛷️ YouTube 每日精学选片 | {date_str}",
                },
                "subtitle": {
                    "tag": "plain_text",
                    "content": "AI 影视 · 拍摄布光 · 剪辑调色 · 叙事创作 · 器材科技 · 实用技巧",
                },
                "text_tag_list": [
                    {
                        "tag": "text_tag",
                        "text": {"tag": "plain_text", "content": f"共 {len(items)} 条"},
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
    parser = argparse.ArgumentParser(description="YouTube 每日自动选片 + 完整文字精读版缓存 + 飞书日报")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="演练模式：抓取并生成笔记与卡片 JSON，但不推送飞书、不写入 history.json/cache",
    )
    parser.add_argument(
        "--max-videos",
        type=int,
        default=0,
        help="覆盖每日最大推送视频数（默认读取 DAILY_MAX_VIDEOS 或 8）",
    )
    return parser.parse_args()


def main() -> None:
    if sys.platform == "darwin" and not os.environ.get("SSL_CERT_FILE"):
        if Path("/etc/ssl/cert.pem").exists():
            os.environ["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"

    load_dotenv()
    args = parse_args()

    yt_dlp_cmd = resolve_yt_dlp_cmd()
    llm_cfg = load_llm_config()
    print(f"🤖 大模型已就绪：{llm_cfg.provider} / {llm_cfg.model}")

    webhook_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    webhook_secret = os.getenv("FEISHU_WEBHOOK_SECRET", "").strip()
    if not args.dry_run and not webhook_url:
        raise ValueError("未配置 FEISHU_WEBHOOK_URL，请在 .env 或 GitHub Secrets 中设置。")

    proxy = os.getenv("YT_PROXY", "").strip() or None
    cookies_file = os.getenv("YT_COOKIES_FILE", "").strip() or None
    cookies_from_browser = os.getenv("YT_COOKIES_FROM_BROWSER", "").strip() or None
    lookback_hours = int(os.getenv("LOOKBACK_HOURS", "24"))
    keyword_lookback_days = int(os.getenv("KEYWORD_LOOKBACK_DAYS", "7"))
    keyword_max_results = int(os.getenv("KEYWORD_MAX_RESULTS", "2"))
    daily_max_videos = args.max_videos or int(os.getenv("DAILY_MAX_VIDEOS", "12"))
    max_duration_sec = int(os.getenv("MAX_DURATION_SECONDS", "5400"))
    require_transcript = os.getenv("REQUIRE_TRANSCRIPT", "true").strip().lower() == "true"
    notify_on_empty = os.getenv("NOTIFY_ON_EMPTY", "false").strip().lower() == "true"
    skip_low_worth = os.getenv("SKIP_LOW_WORTH", "true").strip().lower() == "true"

    history = load_history()
    seen_ids = set(history.keys())

    channels = read_config_lines(CHANNELS_FILE)
    grouped_keywords = read_grouped_keywords(KEYWORDS_FILE)
    print(f"📋 加载配置：{len(channels)} 个订阅频道，{len(grouped_keywords)} 个分组关键词")

    candidates: list[CandidateVideo] = []
    if channels:
        rss_items = fetch_rss_candidates(channels, seen_ids, lookback_hours=lookback_hours)
        print(f"📡 RSS 频道发现 {len(rss_items)} 条新视频")
        candidates.extend(rss_items)

    if grouped_keywords:
        kw_items = fetch_keyword_candidates(
            yt_dlp_cmd,
            grouped_keywords,
            seen_ids,
            max_per_keyword=keyword_max_results,
            proxy=proxy,
            cookies_file=cookies_file,
            cookies_from_browser=cookies_from_browser,
        )
        print(f"🔍 关键词雷达发现 {len(kw_items)} 条候选视频")
        candidates.extend(kw_items)

    # 按 4 大分类轮询交错排列，防止某一类占满配额
    candidates = interleave_candidates_by_group(candidates)

    now_bj = datetime.now(BEIJING_TZ)
    date_str = now_bj.strftime("%Y-%m-%d")
    mmdd = now_bj.strftime("%m%d")

    # 若当天已推送过，短编号顺延，避免冲突
    existing_today_seq = 0
    for info in history.values():
        c_str = str(info.get("code") or "")
        if c_str.startswith(f"{mmdd}-"):
            try:
                existing_today_seq = max(existing_today_seq, int(c_str.split("-", 1)[1]))
            except ValueError:
                pass

    max_per_group = int(
        os.getenv("MAX_PER_CATEGORY", str(max(1, (daily_max_videos + len(CATEGORY_GROUPS) - 1) // len(CATEGORY_GROUPS))))
    )
    group_counts: dict[str, int] = {}

    selected_items: list[dict[str, Any]] = []
    keyword_cutoff = datetime.now(timezone.utc) - timedelta(days=keyword_lookback_days)

    for cand in candidates:
        if len(selected_items) >= daily_max_videos:
            break
        if cand.target_group and group_counts.get(cand.target_group, 0) >= max_per_group:
            continue

        print(f"\n⏳ 正在提取字幕并生成文字精读版：{cand.title} ({cand.video_id})")
        try:
            meta, transcript, lang_code = fetch_subtitles_and_metadata(
                yt_dlp_cmd,
                cand,
                proxy=proxy,
                cookies_file=cookies_file,
                cookies_from_browser=cookies_from_browser,
            )
            duration = int(meta.get("duration") or cand.duration or 0)
            if duration and duration < 60:
                print(f"   ⏭️ 跳过 Shorts（时长 {duration}s）")
                continue
            if duration and duration > max_duration_sec:
                print(f"   ⏭️ 跳过超长直播/回放（时长 {format_hhmmss(duration)}）")
                continue
            if require_transcript and not transcript:
                print("   ⏭️ 未获取到字幕，跳过（避免无内容空洞推送）")
                continue

            upload_date = str(meta.get("upload_date") or "")
            if cand.source_label.startswith("关键词") and len(upload_date) == 8:
                pub_dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
                if pub_dt < keyword_cutoff:
                    print(f"   ⏭️ 跳过较旧视频（发布于 {upload_date}）")
                    continue

            cand.duration = duration or cand.duration
            cand.view_count = int(meta.get("view_count") or cand.view_count or 0)
            cand.like_count = int(meta.get("like_count") or cand.like_count or 0)
            if meta.get("title"):
                cand.title = str(meta["title"])
            if meta.get("channel") or meta.get("uploader"):
                cand.channel = str(meta.get("channel") or meta.get("uploader"))

            digest = summarize_video_for_digest(cand, meta, transcript, lang_code)
            is_relevant = digest.get("is_relevant", True)
            worth = str(digest.get("worth_level") or "值得一看").strip()
            if not is_relevant:
                print(f"   ⏭️ 领域过滤：与目标方向无关（{digest.get('cn_title')}），不推送")
                continue
            if skip_low_worth and worth not in {"强烈推荐", "值得一看"}:
                print(f"   ⏭️ 质量门过滤：AI 评级为「{worth}」，不推送")
                continue

            display_group = resolve_display_group(digest, cand)
            if group_counts.get(display_group, 0) >= max_per_group:
                print(f"   ⏭️ 分类配额已满（{display_group} 已达 {max_per_group} 条），留给其它分类")
                continue

            chapters = normalize_chapters(digest.get("chapters") or [], duration)
            existing_today_seq += 1
            code = f"{mmdd}-{existing_today_seq}"
            group_counts[display_group] = group_counts.get(display_group, 0) + 1
            selected_items.append(
                {
                    "code": code,
                    "group": display_group,
                    "candidate": cand,
                    "meta": meta,
                    "digest": digest,
                    "chapters": chapters,
                    "lang_code": lang_code,
                }
            )
            print(
                f"   ✅ 精读完成 [{code}]：【{display_group} · {worth}】"
                f"（{len(chapters)} 个章节）"
            )
        except Exception as exc:
            print(f"   ⚠️ 处理失败，已跳过：{exc}", file=sys.stderr)

    if not selected_items and not notify_on_empty:
        print("\n📭 今日无符合条件的新视频，跳过飞书推送（可设 NOTIFY_ON_EMPTY=true 强制通知）。")
        return

    card_payload = build_feishu_card(selected_items, date_str)

    if args.dry_run:
        print("\n🧪 [Dry-Run] 飞书卡片预览：")
        print(json.dumps(card_payload, ensure_ascii=False, indent=2))
        return

    print(f"\n📨 正在推送飞书日报（共 {len(selected_items)} 条视频）...")
    send_feishu_card(webhook_url, card_payload, secret=webhook_secret)
    print("✅ 飞书日报推送成功！")

    now_iso = now_bj.isoformat(timespec="seconds")
    for item in selected_items:
        c: CandidateVideo = item["candidate"]
        cache_path = save_video_cache(
            item["code"],
            c,
            item["meta"],
            item["digest"],
            item["chapters"],
            item["lang_code"],
        )
        history[c.video_id] = {
            "code": item["code"],
            "title": c.title,
            "cn_title": item["digest"].get("cn_title") or c.title,
            "channel": c.channel,
            "source": c.source_label,
            "cache_file": str(cache_path.relative_to(BASE_DIR)),
            "pushed_at": now_iso,
        }
    save_history(history)
    print(f"💾 已更新去重记录与精读缓存（累计 {len(history)} 条）")


if __name__ == "__main__":
    main()
