"""共享字幕解析、清洗、时间轴格式化与上下文长度控制工具。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
HTML_TAG_RE = re.compile(r"<[^>]+>")

# 字幕语言优先级：简体中文 > 通用中文 > 繁体中文 > 英文
PREFERRED_LANG_ORDER = (
    "zh-hans",
    "zh-cn",
    "zh",
    "zh-hant",
    "zh-tw",
    "zh-hk",
    "en",
    "en-us",
    "en-gb",
    "en-orig",
)


@dataclass(frozen=True)
class SubtitleCue:
    start_sec: float
    end_sec: float
    text: str


def format_hhmmss(seconds: float) -> str:
    """将秒数格式化为 HH:MM:SS。"""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def parse_timestamp_to_seconds(ts: str) -> float | None:
    """将 HH:MM:SS 或 MM:SS 解析为秒数。"""
    ts = ts.strip()
    parts = ts.split(":")
    try:
        if len(parts) == 3:
            h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
            return h * 3600 + m * 60 + s
        if len(parts) == 2:
            m, s = int(parts[0]), float(parts[1])
            return m * 60 + s
    except ValueError:
        return None
    return None


def parse_srt(srt_path: Path) -> list[SubtitleCue]:
    """解析 .srt 字幕文件并去除重复滚动行与 HTML 标签。"""
    raw = srt_path.read_text(encoding="utf-8", errors="ignore")
    blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
    cues: list[SubtitleCue] = []
    last_text = ""

    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue

        time_line_idx = -1
        match = None
        for idx, line in enumerate(lines[:3]):
            m = SRT_TIME_RE.search(line)
            if m:
                time_line_idx = idx
                match = m
                break
        if match is None:
            continue

        h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(x) for x in match.groups())
        start_sec = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end_sec = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0

        text_lines = lines[time_line_idx + 1 :]
        text = " ".join(text_lines)
        text = HTML_TAG_RE.sub("", text)
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue

        # 自动字幕常有相邻行完全重复或前缀重叠，做轻量去重
        if text == last_text:
            continue
        if last_text and text.startswith(last_text) and len(text) > len(last_text):
            delta = text[len(last_text) :].strip()
            if delta:
                cues.append(SubtitleCue(start_sec=start_sec, end_sec=end_sec, text=delta))
            last_text = text
            continue

        cues.append(SubtitleCue(start_sec=start_sec, end_sec=end_sec, text=text))
        last_text = text

    return cues


def pick_best_subtitle(directory: Path) -> tuple[Path | None, str]:
    """按中文字幕优先、英文字幕兜底的顺序挑选最佳 .srt 文件。"""
    srt_files = sorted(directory.glob("*.srt"))
    if not srt_files:
        return None, ""

    def score(path: Path) -> tuple[int, int, str]:
        # yt-dlp 常见命名：video.zh-Hans.srt / video.en.srt
        parts = path.stem.lower().split(".")
        lang = parts[-1] if len(parts) > 1 else ""
        try:
            rank = PREFERRED_LANG_ORDER.index(lang)
        except ValueError:
            if lang.startswith("zh"):
                rank = 3
            elif lang.startswith("en"):
                rank = 8
            else:
                rank = 99
        # 优先选择非空且体积稍大的字幕
        is_empty = 1 if path.stat().st_size == 0 else 0
        return (is_empty, rank, path.name)

    best = min(srt_files, key=score)
    parts = best.stem.split(".")
    lang_code = parts[-1] if len(parts) > 1 else "unknown"
    return best, lang_code


def format_srt_timestamp(seconds: float) -> str:
    """将秒数格式化为 SRT 时间戳 HH:MM:SS,mmm。"""
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_sec = total_ms // 1000
    h, rem = divmod(total_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_cues_to_srt(cues: list[SubtitleCue], srt_path: Path) -> None:
    """将 SubtitleCue 列表保存为标准 .srt 文件。"""
    blocks: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n"
            f"{format_srt_timestamp(cue.start_sec)} --> {format_srt_timestamp(cue.end_sec)}\n"
            f"{cue.text}\n"
        )
    srt_path.write_text("\n".join(blocks), encoding="utf-8")


def fetch_transcript_via_api(
    video_id: str,
    *,
    proxy: str | None = None,
) -> tuple[list[SubtitleCue], str]:
    """使用 youtube-transcript-api 快速拉取原语种带时间戳字幕（抗 429，无需 Cookie）。"""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        from youtube_transcript_api.proxies import GenericProxyConfig
    except ImportError:
        return [], ""

    proxy_cfg = GenericProxyConfig(http_url=proxy, https_url=proxy) if proxy else None
    api = YouTubeTranscriptApi(proxy_config=proxy_cfg)
    preferred = ["zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "en", "en-US", "en-GB"]
    try:
        fetched = api.fetch(video_id, languages=preferred)
    except Exception:
        return [], ""

    cues: list[SubtitleCue] = []
    for snip in fetched:
        text = re.sub(r"\s+", " ", str(snip.text or "")).strip()
        if not text:
            continue
        start = float(snip.start or 0.0)
        dur = float(snip.duration or 2.0)
        cues.append(SubtitleCue(start_sec=start, end_sec=start + max(0.1, dur), text=text))

    lang_code = getattr(fetched, "language_code", "") or "api"
    return cues, lang_code


def format_transcript_for_llm(
    cues: list[SubtitleCue],
    *,
    with_timestamps: bool = True,
    max_chars: int = 40000,
) -> str:
    """将字幕转为适合 LLM 阅读的文本；超长时按时间均匀抽样以覆盖全片。"""
    if not cues:
        return ""

    if with_timestamps:
        # 每条带 [HH:MM:SS]，便于生成精准章节
        lines = [f"[{format_hhmmss(c.start_sec)}] {c.text}" for c in cues]
    else:
        lines = [c.text for c in cues]

    full_text = "\n".join(lines)
    if len(full_text) <= max_chars:
        return full_text

    # 若超长，按固定步长均匀采样，保证首尾与各时间段都保留
    avg_len = max(1, len(full_text) // len(lines))
    target_count = max(20, max_chars // (avg_len + 1))
    step = max(1.0, len(lines) / target_count)

    sampled: list[str] = []
    idx = 0.0
    total_chars = 0
    while int(idx) < len(lines):
        line = lines[int(idx)]
        if total_chars + len(line) + 1 > max_chars:
            break
        sampled.append(line)
        total_chars += len(line) + 1
        idx += step

    return "\n".join(sampled) + "\n\n[注：原字幕较长，已按时间轴均匀采样以确保覆盖全片]"
