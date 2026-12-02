"""DeepSeek API 客户端（OpenAI 兼容格式）。

红线：
- 密钥仅来自环境变量 DEEPSEEK_API_KEY（见 config.py），绝不硬编码/入库/打日志；
- 只发送分类/查询所需的脱敏字段文本，不上传整库；
- 无密钥时 llm_enabled=False，上层全部自动降级为离线规则模式。
"""
from __future__ import annotations

import requests

from .config import SETTINGS


class LLMError(RuntimeError):
    pass


def available() -> bool:
    return SETTINGS.llm_enabled


def chat(prompt: str, system: str | None = None, temperature: float = 0.0,
         max_tokens: int = 2048, client=None) -> str:
    """单轮对话。temperature 默认 0 → 尽可能可复现。失败抛 LLMError，由调用方降级。"""
    if not SETTINGS.llm_enabled:
        raise LLMError("DEEPSEEK_API_KEY 未设置（离线模式）")
    messages = ([{"role": "system", "content": system}] if system else []) + \
               [{"role": "user", "content": prompt}]
    payload = {
        "model": SETTINGS.deepseek_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    url = SETTINGS.deepseek_base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {SETTINGS.deepseek_api_key}",
               "Content-Type": "application/json"}
    try:
        resp = requests.post(url, json=payload, headers=headers,
                             timeout=SETTINGS.llm_timeout_sec)
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]
    except Exception as exc:  # 网络/超时/格式错误统一包装，绝不泄露密钥
        raise LLMError(f"DeepSeek 调用失败: {type(exc).__name__}: {exc}") from exc
