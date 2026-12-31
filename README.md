# YouTube 自动选片日报 & 本地 4K 精学归档系统

一套「云端自动筛选 + 本地按需精学」的 YouTube 学习自动化工作流：
- **模块一（Mac 本地端）**：`yt_archive.py` — 一键下载最高 4K MP4 + 中英双语 `.srt` 字幕 + 大模型结构化 `学习笔记.md` + `ffmpeg -codec copy` 无损写入中文章节到进度条（IINA 直接跳章）。
- **模块二（GitHub Actions 云端）**：`daily_digest.py` — 每天早上 8:00 自动抓取固定博主 RSS + 关键词雷达，过滤 `<60s` Shorts 并去重，仅拉字幕生成摘要后推送飞书交互卡片。

---

## 一、本地快速开始（Mac）

### 1. 安装依赖
```bash
# 1) 安装 ffmpeg（如已安装可跳过）与 yt-dlp（可选，pip 也会安装）
brew install ffmpeg yt-dlp

# 2) 创建虚拟环境并安装 Python 依赖
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 配置环境变量
```bash
cp .env.example .env
```
编辑 `.env`：
- **默认 DeepSeek**：保持 `LLM_PROVIDER=deepseek`，填入 `DEEPSEEK_API_KEY`。
- **切换通义千问**：改为 `LLM_PROVIDER=qwen`，填入 `DASHSCOPE_API_KEY`。
- **代理端口**：若代理为局部端口模式，填 `YT_PROXY=http://127.0.0.1:7890`；若使用 TUN 模式留空即可。
- **YouTube Cookie（防字幕 429，推荐）**：在 `.env` 中填 `YT_COOKIES_FROM_BROWSER=chrome`（也支持 `safari` / `edge` / `arc` / `firefox`），或填导出的 `YT_COOKIES_FILE=./cookies.txt`；命令行也支持 `--cookies-from-browser chrome` / `--cookies ./cookies.txt` 临时覆盖。

### 3. 运行模块一（一键 4K 精学归档）
```bash
# 方式 A：命令行传入一个或多个链接
python3 yt_archive.py "https://www.youtube.com/watch?v=xxxx" "https://www.youtube.com/watch?v=yyyy"

# 方式 B：交互式输入（空格分隔多个链接）
python3 yt_archive.py
```
产出目录：`~/Movies/YT_Study/<视频标题>/`
- `video.mp4`（最高 4K，已无损写入中文章节进度条，用 IINA 打开即可跳章）
- `video.zh-Hans.srt` / `video.en.srt`（中英双语字幕）
- `学习笔记.md`（AI 核心概述、干货要点与带时间戳章节导览）

---

## 二、云端部署（GitHub Actions + 飞书日报）

### 1. 配置选片数据源
- 编辑 `config/channels.txt`：每行填一个 YouTube 频道 ID（`UC...`）或频道链接。
- 编辑 `config/keywords.txt`：每行填一个关注的技术/行业关键词。

### 2. 本地演练测试（不推飞书、不改 history.json）
```bash
python3 daily_digest.py --dry-run
```

### 3. 配置 GitHub Secrets
将仓库推送到 GitHub 后，在 **Settings → Secrets and variables → Actions → Secrets** 中添加：

| Secret 名称 | 必填 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 二选一 | DeepSeek API Key（默认） |
| `DASHSCOPE_API_KEY` | 二选一 | 通义千问 API Key（切换 `LLM_PROVIDER=qwen` 时使用） |
| `LLM_PROVIDER` | 否 | 默认 `deepseek`，可设为 `qwen` |
| `FEISHU_WEBHOOK_URL` | 是 | 飞书自定义机器人 Webhook 地址 |
| `FEISHU_WEBHOOK_SECRET` | 否 | 飞书机器人开启「签名校验」时填写 |
| `YT_COOKIES_TXT` | 否 | 若云端 IP 触发 YouTube 频率限制，可粘贴导出的 Netscape cookies.txt 内容 |

### 4. 定时触发
工作流 `.github/workflows/daily_digest.yml` 默认在**北京时间每天 08:00（UTC 00:00）**运行，推送后自动 commit 更新 `data/history.json`。也可在 GitHub Actions 页面点击 **Run workflow** 手动触发。
