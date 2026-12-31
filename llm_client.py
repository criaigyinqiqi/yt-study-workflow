"""共享大模型客户端：默认 DeepSeek，支持通过配置无缝切换至通义千问（Qwen）。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from openai import OpenAI

PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "api_key_env": "DEEPSEEK_API_KEY",
        "model_env": "DEEPSEEK_MODEL",
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "api_key_env": "DASHSCOPE_API_KEY",
        "model_env": "QWEN_MODEL",
    },
}


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    api_key: str
    base_url: str
    model: str


def load_llm_config() -> LLMConfig:
    """从环境变量加载 LLM 配置，支持 deepseek / qwen 无缝切换。"""
    provider = os.getenv("LLM_PROVIDER", "deepseek").strip().lower()
    if provider not in PROVIDER_DEFAULTS:
        supported = ", ".join(PROVIDER_DEFAULTS.keys())
        raise ValueError(f"不支持的 LLM_PROVIDER='{provider}'，可选值：{supported}")

    preset = PROVIDER_DEFAULTS[provider]
    api_key = (
        os.getenv(preset["api_key_env"], "").strip()
        or os.getenv("LLM_API_KEY", "").strip()
    )
    if not api_key:
        raise ValueError(
            f"未检测到 {preset['api_key_env']}（或 LLM_API_KEY），"
            f"请在 .env 或 GitHub Secrets 中配置。"
        )

    base_url = os.getenv("LLM_BASE_URL", "").strip() or preset["base_url"]
    model = (
        os.getenv("LLM_MODEL", "").strip()
        or os.getenv(preset["model_env"], "").strip()
        or preset["model"]
    )
    return LLMConfig(provider=provider, api_key=api_key, base_url=base_url, model=model)


def _extract_json_text(raw: str) -> str:
    """从模型输出中提取纯 JSON 字符串（兼容 ```json 代码块包裹）。"""
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fenced:
        return fenced.group(1).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def call_llm_json(
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    config: LLMConfig | None = None,
) -> dict[str, Any]:
    """调用大模型并强制解析为 JSON dict。"""
    cfg = config or load_llm_config()
    client = OpenAI(api_key=cfg.api_key, base_url=cfg.base_url)

    kwargs: dict[str, Any] = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }

    try:
        response = client.chat.completions.create(**kwargs)
    except Exception:
        # 少数兼容端点不支持 response_format，降级为纯文本 JSON 约束
        kwargs.pop("response_format", None)
        response = client.chat.completions.create(**kwargs)

    content = (response.choices[0].message.content or "").strip()
    if not content:
        raise RuntimeError("大模型返回空内容")

    cleaned = _extract_json_text(content)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"大模型未返回合法 JSON：{exc}\n原始输出片段：{content[:400]}") from exc

    if not isinstance(data, dict):
        raise ValueError("大模型返回的 JSON 根节点不是对象")
    return data
