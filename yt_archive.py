#!/usr/bin/env python3
"""模块一：Mac 本地一键 4K 精学归档工具。

功能：
1. 支持命令行参数或交互式输入一个或多个 YouTube URL（空格分隔）
2. 下载最高 4K MP4（video.mp4）+ 中英双语 .srt 字幕
3. 优先读取中文字幕（无中文则读英文），调用大模型生成结构化 JSON 并渲染为「学习笔记.md」
4. 根据 AI 章节生成 FFMETADATA1，通过 ffmpeg -codec copy 无损写入 MP4 进度条（供 IINA 跳章观看）
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from llm_client import call_llm_json, load_llm_config
from subtitle_utils import (
    fetch_transcript_via_api,
    format_hhmmss,
    format_transcript_for_llm,
    parse_srt,
    parse_timestamp_to_seconds,
    pick_best_subtitle,
    write_cues_to_srt,
)

BASE_DIR = Path(__file__).resolve().parent
HISTORY_FILE = BASE_DIR / "data" / "history.json"
CACHE_DIR = BASE_DIR / "data" / "cache"
DEFAULT_ARCHIVE_DIR = Path("~/Movies/YT_Study").expanduser()
SUBTITLE_LANGS = "zh-Hans,zh-Hant,zh,en"

ARCHIVE_SYSTEM_PROMPT = """你是一位严谨的技术与知识精学笔记整理专家。
请根据用户提供的 YouTube 视频元数据与带时间戳的字幕文本，输出严格合法的 JSON 对象（不要输出任何额外说明或 Markdown 围栏）。

JSON 结构必须包含以下字段：
{
  "cn_title": "直击核心的中文学习标题（15~30字，客观专业，严禁使用震惊、绝绝子、必看、彻底疯了等夸张营销词）",
  "summary": "3 句话以内的核心概述，清晰交代视频解决什么问题、核心观点与最终结论。",
  "key_points": [
    "关键干货、实操步骤、核心概念或提到的工具/资源清单（每条清晰具体，建议 5~10 条）"
  ],
  "chapters": [
    {
      "start": "HH:MM:SS",
      "title": "简短中文章节名（6~16字，适合显示在播放器进度条上）",
      "summary": "该章节的一两句核心要点"
    }
  ]
}

严格要求：
1. chapters 必须严格按时间先后顺序排列，第一个章节一般从 "00:00:00" 开始，时间点不得超过视频总时长。
2. 章节数量根据视频长度合理划分（短片 3~6 章，长片 6~15 章），每个时间戳必须严格使用 "HH:MM:SS" 格式。
3. 全部内容使用简洁、准确的简体中文撰写，保留必要的英文专有名词、命令行或工具原名。
"""


def resolve_yt_dlp_cmd() -> list[str]:
    """优先使用 PATH 中的 yt-dlp，否则回退到当前 Python 环境的 python -m yt_dlp。"""
    if shutil.which("yt-dlp"):
        base = ["yt-dlp"]
    elif importlib.util.find_spec("yt_dlp") is not None:
        base = [sys.executable, "-m", "yt_dlp"]
    else:
        return []

    # yt-dlp 2026+ 默认仅启用 deno；若系统安装了 node，自动启用以解锁完整 4K 格式
    if not shutil.which("deno") and shutil.which("node"):
        base.extend(["--js-runtimes", "node", "--remote-components", "ejs:github"])
    return base


def build_cookie_args(
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
) -> list[str]:
    """构造 yt-dlp Cookie 参数（优先使用 cookies.txt，其次使用浏览器 Cookie）。"""
    if cookies_file:
        expanded = str(Path(cookies_file).expanduser())
        if Path(expanded).exists():
            return ["--cookies", expanded]
        print(f"⚠️ 指定的 Cookie 文件不存在，已忽略：{expanded}", file=sys.stderr)
    if cookies_from_browser:
        return ["--cookies-from-browser", cookies_from_browser]
    return []


def check_environment(require_ai: bool = True) -> list[str]:
    """检测本地依赖环境，缺失时给出明确的 macOS 安装指引。"""
    missing: list[str] = []
    yt_dlp_cmd = resolve_yt_dlp_cmd()
    if not yt_dlp_cmd:
        missing.append("yt-dlp（安装：brew install yt-dlp 或 pip install -r requirements.txt）")
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg（安装：brew install ffmpeg）")
    if not shutil.which("ffprobe"):
        missing.append("ffprobe（随 ffmpeg 附带，安装：brew install ffmpeg）")

    if missing:
        print("❌ 检测到缺少以下必要工具：", file=sys.stderr)
        for item in missing:
            print(f"   - {item}", file=sys.stderr)
        sys.exit(1)

    if require_ai:
        try:
            cfg = load_llm_config()
            print(f"🤖 大模型已就绪：{cfg.provider} / {cfg.model}")
        except ValueError as exc:
            print(f"❌ 大模型配置错误：{exc}", file=sys.stderr)
            sys.exit(1)

    return yt_dlp_cmd


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """清理视频标题，生成适合 macOS 目录名的安全字符串。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "untitled_video"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned


def run_subprocess(cmd: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """统一执行子进程并处理错误输出。"""
    return subprocess.run(
        cmd,
        check=True,
        text=True,
        capture_output=capture,
    )


def fetch_video_metadata(
    yt_dlp_cmd: list[str],
    url: str,
    proxy: str | None,
    cookie_args: list[str],
) -> dict[str, Any]:
    """获取视频元数据（标题、频道、时长等）。"""
    cmd = [
        *yt_dlp_cmd,
        "--dump-single-json",
        "--no-download",
        "--no-playlist",
        *cookie_args,
    ]
    if proxy:
        cmd.extend(["--proxy", proxy])
    cmd.append(url)

    proc = run_subprocess(cmd, capture=True)
    return json.loads(proc.stdout)


def resolve_target_input(raw_input: str) -> tuple[str, str | None]:
    """支持直接传入飞书日报短编号（如 1231-1）、11 位 video_id 或完整 YouTube URL。"""
    token = raw_input.strip()

    # 1) 检查是否为飞书日报短编号（如 1231-1）
    if re.fullmatch(r"\d{4}-\d+", token) and HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            pushed = data.get("pushed_videos") or {}
            for vid, info in pushed.items():
                if isinstance(info, dict) and str(info.get("code") or "") == token:
                    return f"https://www.youtube.com/watch?v={vid}", vid
        except Exception:
            pass
        raise ValueError(f"未在 {HISTORY_FILE} 中找到编号 '{token}' 对应的视频（可先 git pull 同步云端缓存）")

    # 2) 检查是否为 11 位纯 video_id
    if re.fullmatch(r"[\w-]{11}", token):
        return f"https://www.youtube.com/watch?v={token}", token

    # 3) 从 URL 中提取 video_id（用于匹配缓存）
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{11})", token)
    return token, (m.group(1) if m else None)


def load_cached_digest(video_id: str | None) -> dict[str, Any] | None:
    """若云端日报已缓存该视频的完整笔记与章节，直接读取复用。"""
    if not video_id:
        return None
    cache_path = CACHE_DIR / f"{video_id}.json"
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("notes"), dict):
            return data
    except Exception:
        return None
    return None


def download_video_and_subs(
    yt_dlp_cmd: list[str],
    url: str,
    target_dir: Path,
    proxy: str | None,
    cookie_args: list[str],
    *,
    download_subs: bool = True,
) -> Path:
    """下载最高 4K MP4（video.mp4）；按需下载中英双语 .srt 字幕。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(target_dir / "video.%(ext)s")

    # 1) 下载最高 4K 视频并合并为 MP4
    video_cmd = [
        *yt_dlp_cmd,
        "--no-playlist",
        *cookie_args,
        "-f",
        "bv*[height<=2160][ext=mp4]+ba[ext=m4a]/bv*[height<=2160]+ba/b[height<=2160]/best",
        "--merge-output-format",
        "mp4",
        "-o",
        output_template,
    ]
    if proxy:
        video_cmd.extend(["--proxy", proxy])
    video_cmd.append(url)
    run_subprocess(video_cmd, capture=False)

    # 2) 按需下载字幕（命中云端缓存时可跳过，避免触发 429）
    if download_subs:
        sub_cmd = [
            *yt_dlp_cmd,
            "--no-playlist",
            "--skip-download",
            "--ignore-errors",
            *cookie_args,
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            "en,zh-Hans,zh-Hant,zh",
            "--sleep-subtitles",
            "2",
            "--convert-subs",
            "srt",
            "-o",
            output_template,
        ]
        if proxy:
            sub_cmd.extend(["--proxy", proxy])
        sub_cmd.append(url)
        subprocess.run(sub_cmd, check=False)

    video_path = target_dir / "video.mp4"
    if not video_path.exists():
        candidates = [
            p
            for p in target_dir.glob("video.*")
            if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}
        ]
        if not candidates:
            raise FileNotFoundError(f"未在 {target_dir} 中找到下载完成的视频文件")
        video_path = candidates[0]
    return video_path


def get_media_duration_ms(video_path: Path, fallback_sec: float = 0.0) -> int:
    """使用 ffprobe 获取视频精确时长（毫秒）。"""
    try:
        proc = run_subprocess(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture=True,
        )
        sec = float(proc.stdout.strip())
        if sec > 0:
            return int(sec * 1000)
    except Exception:
        pass
    return max(1000, int(fallback_sec * 1000))


def generate_study_notes(
    metadata: dict[str, Any],
    transcript_text: str,
    subtitle_lang: str,
) -> dict[str, Any]:
    """调用大模型生成结构化精学笔记与章节 JSON。"""
    title = metadata.get("title") or "Unknown Title"
    channel = metadata.get("channel") or metadata.get("uploader") or "Unknown Channel"
    duration_sec = float(metadata.get("duration") or 0)
    description = (metadata.get("description") or "").strip()[:1500]

    user_prompt = (
        f"视频原标题：{title}\n"
        f"频道名称：{channel}\n"
        f"视频总时长：{format_hhmmss(duration_sec)}（{int(duration_sec)} 秒）\n"
        f"字幕语言：{subtitle_lang or '无字幕（请基于简介整理）'}\n"
    )
    if description:
        user_prompt += f"\n视频简介（截断）：\n{description}\n"
    if transcript_text:
        user_prompt += f"\n带时间戳字幕：\n{transcript_text}\n"
    else:
        user_prompt += "\n（未获取到字幕，请根据标题与简介整理核心笔记，chapters 仅需给出 00:00:00 的开篇章节。）\n"

    return call_llm_json(
        ARCHIVE_SYSTEM_PROMPT,
        user_prompt,
        temperature=0.2,
        max_tokens=4096,
    )


def normalize_chapters(
    raw_chapters: list[dict[str, Any]],
    duration_ms: int,
) -> list[dict[str, Any]]:
    """校验、排序并去重章节列表，确保时间戳合法且不超过视频总时长。"""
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
        start_ms = int(sec * 1000)
        if start_ms < 0:
            start_ms = 0
        if duration_ms > 0 and start_ms >= duration_ms:
            continue
        parsed.append((start_ms, title, summary))

    parsed.sort(key=lambda x: x[0])

    # 按起始时间去重（同一秒内仅保留第一条）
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


def escape_ffmetadata(value: str) -> str:
    """按 FFMETADATA1 规范转义特殊字符（\\ = ; # 换行）。"""
    return (
        value.replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace(";", "\\;")
        .replace("#", "\\#")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def build_ffmetadata_content(chapters: list[dict[str, Any]], duration_ms: int) -> str:
    """根据标准化章节列表生成 FFMETADATA1 文本。"""
    lines = [";FFMETADATA1"]
    for idx, ch in enumerate(chapters):
        start_ms = ch["start_ms"]
        if idx + 1 < len(chapters):
            end_ms = max(start_ms + 1, chapters[idx + 1]["start_ms"])
        else:
            end_ms = max(start_ms + 1, duration_ms)

        lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={start_ms}",
                f"END={end_ms}",
                f"title={escape_ffmetadata(ch['title'])}",
            ]
        )
    return "\n".join(lines) + "\n"


def inject_chapters_lossless(
    video_path: Path,
    chapters: list[dict[str, Any]],
    duration_ms: int,
) -> bool:
    """使用 ffmpeg -codec copy 无损写入章节到 video.mp4，完成后清理临时文件。"""
    if not chapters:
        print("⚠️ 未生成有效章节，跳过进度条章节写入。")
        return False

    meta_path = video_path.parent / "ffmetadata.tmp.txt"
    tmp_video = video_path.parent / f"{video_path.stem}.chapters.tmp{video_path.suffix}"

    try:
        meta_path.write_text(
            build_ffmetadata_content(chapters, duration_ms),
            encoding="utf-8",
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-i",
            str(meta_path),
            "-map",
            "0",
            "-map_metadata",
            "1",
            "-map_chapters",
            "1",
            "-codec",
            "copy",
            "-movflags",
            "+faststart",
            str(tmp_video),
        ]
        run_subprocess(cmd, capture=True)
        tmp_video.replace(video_path)
        return True
    finally:
        if meta_path.exists():
            meta_path.unlink()
        if tmp_video.exists():
            tmp_video.unlink()


def render_markdown_notes(
    metadata: dict[str, Any],
    notes: dict[str, Any],
    chapters: list[dict[str, Any]],
    subtitle_lang: str,
) -> str:
    """将结构化 AI 笔记渲染为易读的 Markdown 文档。"""
    cn_title = str(notes.get("cn_title") or metadata.get("title") or "精学笔记").strip()
    summary = str(notes.get("summary") or "").strip()
    key_points = notes.get("key_points") or []

    orig_title = metadata.get("title") or ""
    channel = metadata.get("channel") or metadata.get("uploader") or "未知频道"
    url = metadata.get("webpage_url") or ""
    duration_str = format_hhmmss(float(metadata.get("duration") or 0))
    upload_date = str(metadata.get("upload_date") or "")
    if len(upload_date) == 8:
        upload_date = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}"

    lines = [
        f"# {cn_title}",
        "",
        f"- **原视频标题**：{orig_title}",
        f"- **频道**：{channel}",
        f"- **时长**：{duration_str}",
        f"- **发布日期**：{upload_date or '未知'}",
        f"- **原视频链接**：{url}",
        f"- **笔记字幕源**：{subtitle_lang or '无字幕（基于简介）'}",
        "",
        "## 核心概述",
        "",
        summary or "（无）",
        "",
        "## 关键干货与实操要点",
        "",
    ]

    if isinstance(key_points, list) and key_points:
        for point in key_points:
            text = str(point).strip()
            if text:
                lines.append(f"- {text}")
    else:
        lines.append("- （无）")

    lines.extend(["", "## 章节导览（已写入视频进度条）", ""])
    if chapters:
        for ch in chapters:
            line = f"- **`{ch['start']}` {ch['title']}**"
            if ch["summary"]:
                line += f"：{ch['summary']}"
            lines.append(line)
    else:
        lines.append("- （无章节信息）")

    lines.append("")
    return "\n".join(lines)


def archive_single_video(
    yt_dlp_cmd: list[str],
    raw_target: str,
    archive_root: Path,
    proxy: str | None,
    cookie_args: list[str],
    *,
    skip_ai: bool = False,
    skip_chapters: bool = False,
    force_ai: bool = False,
) -> Path:
    """执行单个 YouTube 视频的完整 4K 精学归档流程（自动优先复用云端日报缓存）。"""
    url, video_id = resolve_target_input(raw_target)
    cached = None if (skip_ai or force_ai) else load_cached_digest(video_id)

    print(f"\n{'=' * 60}")
    print(f"🎬 正在处理：{raw_target} -> {url}")

    if cached:
        metadata = cached.get("metadata") or {}
        notes = cached["notes"]
        lang_code = str(cached.get("subtitle_lang") or "云端缓存")
        folder_name = sanitize_filename(
            str(notes.get("cn_title") or metadata.get("title") or video_id or "video")
        )
        target_dir = archive_root / folder_name
        print(f"⚡ 命中云端精读缓存（{cached.get('code') or video_id}），免重复拉字幕与调 AI！")
        print(f"📁 归档目录：{target_dir}")
        print("⬇️  正在下载最高 4K MP4...")
        video_path = download_video_and_subs(
            yt_dlp_cmd, url, target_dir, proxy, cookie_args, download_subs=False
        )
        print(f"✅ 视频已保存：{video_path.name}")
    else:
        metadata = fetch_video_metadata(yt_dlp_cmd, url, proxy, cookie_args)
        orig_title = metadata.get("title") or metadata.get("id") or "video"
        folder_name = sanitize_filename(orig_title)
        target_dir = archive_root / folder_name
        print(f"📁 归档目录：{target_dir}")

        print("⬇️  正在下载最高 4K MP4 及中英双语字幕...")
        video_path = download_video_and_subs(
            yt_dlp_cmd, url, target_dir, proxy, cookie_args, download_subs=True
        )
        print(f"✅ 视频已保存：{video_path.name}")

        if skip_ai:
            print("⏭️  已指定 --skip-ai，跳过 AI 笔记与章节写入。")
            return target_dir

        best_srt, lang_code = pick_best_subtitle(target_dir)
        transcript_text = ""
        if best_srt:
            cues = parse_srt(best_srt)
            transcript_text = format_transcript_for_llm(cues, with_timestamps=True, max_chars=40000)
            print(f"📝 已选用字幕：{best_srt.name}（语言：{lang_code}，共 {len(cues)} 条）")
        else:
            vid = str(metadata.get("id") or video_id or "")
            api_cues, api_lang = fetch_transcript_via_api(vid, proxy=proxy) if vid else ([], "")
            if api_cues:
                srt_out = target_dir / f"video.{api_lang}.srt"
                write_cues_to_srt(api_cues, srt_out)
                lang_code = api_lang
                transcript_text = format_transcript_for_llm(api_cues, with_timestamps=True, max_chars=40000)
                print(f"📝 已通过字幕 API 补全：{srt_out.name}（共 {len(api_cues)} 条）")
            else:
                print("⚠️ 未获取到中英文字幕，将基于视频标题与简介生成笔记。")

        print("🧠 正在调用大模型生成精学笔记与章节...")
        notes = generate_study_notes(metadata, transcript_text, lang_code)

        # 若 AI 返回了中文标题，将目录重命名为直观的中文标题目录
        cn_folder = sanitize_filename(str(notes.get("cn_title") or ""))
        if cn_folder and cn_folder != folder_name:
            new_dir = archive_root / cn_folder
            if not new_dir.exists():
                target_dir.rename(new_dir)
                target_dir = new_dir
                video_path = target_dir / video_path.name
                print(f"📂 已重命名归档目录为中文标题：{target_dir}")

    duration_ms = get_media_duration_ms(video_path, fallback_sec=float(metadata.get("duration") or 0))
    chapters = normalize_chapters(notes.get("chapters") or [], duration_ms)

    md_content = render_markdown_notes(metadata, notes, chapters, lang_code)
    notes_path = target_dir / "学习笔记.md"
    notes_path.write_text(md_content, encoding="utf-8")
    print(f"✅ 学习笔记已保存：{notes_path}")

    if not skip_chapters and chapters:
        print(f"🔖 正在无损写入 {len(chapters)} 个中文章节到 {video_path.name}...")
        if inject_chapters_lossless(video_path, chapters, duration_ms):
            print("✅ 章节已无损写入 MP4 进度条（可在 IINA 中直接跳章）！")

    return target_dir


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mac 本地 YouTube 一键 4K 精学归档工具（视频 + 双语字幕 + AI 笔记 + 无损章节）"
    )
    parser.add_argument(
        "urls",
        nargs="*",
        help="一个或多个 YouTube 链接 / 飞书日报编号（如 1231-1）（留空则进入交互式输入）",
    )
    parser.add_argument(
        "--proxy",
        default="",
        help="覆盖 .env 中的代理地址（例如 http://127.0.0.1:7890）",
    )
    parser.add_argument(
        "--cookies",
        default="",
        help="Netscape 格式 cookies.txt 路径（覆盖 .env 中的 YT_COOKIES_FILE）",
    )
    parser.add_argument(
        "--cookies-from-browser",
        default="",
        help="直接读取本地浏览器 Cookie（如 chrome / safari / edge，覆盖 YT_COOKIES_FROM_BROWSER）",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="自定义归档根目录（默认读取 YT_ARCHIVE_DIR 或 ~/Movies/YT_Study）",
    )
    parser.add_argument(
        "--skip-ai",
        action="store_true",
        help="仅下载视频和字幕，跳过 AI 笔记与章节写入",
    )
    parser.add_argument(
        "--skip-chapters",
        action="store_true",
        help="生成 AI 笔记，但跳过 ffmpeg 章节写入",
    )
    parser.add_argument(
        "--force-ai",
        action="store_true",
        help="忽略云端日报缓存，强制重新下载字幕并调用 AI 生成笔记",
    )
    return parser.parse_args()


def main() -> None:
    if sys.platform == "darwin" and not os.environ.get("SSL_CERT_FILE"):
        if Path("/etc/ssl/cert.pem").exists():
            os.environ["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"

    load_dotenv()
    args = parse_args()

    yt_dlp_cmd = check_environment(require_ai=not args.skip_ai)

    proxy = args.proxy.strip() or os.getenv("YT_PROXY", "").strip() or None
    if proxy:
        print(f"🌐 使用代理：{proxy}")
    else:
        print("🌐 未设置代理地址，默认走系统网络 / TUN 模式")

    cookies_file = args.cookies.strip() or os.getenv("YT_COOKIES_FILE", "").strip() or None
    cookies_from_browser = (
        args.cookies_from_browser.strip()
        or os.getenv("YT_COOKIES_FROM_BROWSER", "").strip()
        or None
    )
    cookie_args = build_cookie_args(cookies_file, cookies_from_browser)
    if cookie_args:
        print(f"🍪 已启用 Cookie：{' '.join(cookie_args)}")

    archive_dir_str = args.output_dir.strip() or os.getenv("YT_ARCHIVE_DIR", "").strip()
    archive_root = Path(archive_dir_str).expanduser() if archive_dir_str else DEFAULT_ARCHIVE_DIR
    archive_root.mkdir(parents=True, exist_ok=True)

    urls = list(args.urls)
    if not urls:
        raw = input("\n请输入一个或多个 YouTube 链接（空格分隔）：").strip()
        urls = [u.strip() for u in raw.split() if u.strip()]

    if not urls:
        print("未输入任何链接，已退出。")
        return

    succeeded = 0
    failed: list[tuple[str, str]] = []
    for url in urls:
        try:
            archive_single_video(
                yt_dlp_cmd,
                url,
                archive_root,
                proxy,
                cookie_args,
                skip_ai=args.skip_ai,
                skip_chapters=args.skip_chapters,
                force_ai=args.force_ai,
            )
            succeeded += 1
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
            print(f"❌ 处理失败：{url}\n   原因：{detail}", file=sys.stderr)
            failed.append((url, detail))
        except Exception as exc:
            print(f"❌ 处理失败：{url}\n   原因：{exc}", file=sys.stderr)
            failed.append((url, str(exc)))

    print(f"\n{'=' * 60}")
    print(f"🎉 归档完成：成功 {succeeded} 个，失败 {len(failed)} 个。根目录：{archive_root}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
