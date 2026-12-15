"""Configuration loading for the agent."""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

PROVIDERS = {
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key_env": "SILICONFLOW_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
    },
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key_env": "ZHIPU_API_KEY",
    },
    # 本机本地模型（local-models skill 的 basalt.ps1 / llamacpp-serve.ps1），不需要真 key
    "local": {
        "base_url": "http://127.0.0.1:18080/v1",
        "api_key_env": "LOCAL_API_KEY",
    },
}

# 没有标准 /v1/models 端点的 provider，直接用写死的模型表（顺带免一次网络请求）。
# 免费政策会变，失效了就改这里或启动时手输模型 ID。
_STATIC_MODELS = {
    "zhipu": [
        "glm-4.7-flash",
        "glm-4.5-flash",
        "glm-4-flash",
    ],
    # basalt.ps1 / llamacpp-serve.ps1 都用 --alias 固定成这个名字，换模型也不变
    "local": ["local-vision"],
}

# Keywords to exclude when listing SiliconFlow chat models
_NON_CHAT_KEYWORDS = (
    "embedding", "reranker", "vl", "ocr", "tts", "asr", "image",
    "edit", "kolors", "lora", "i2v", "t2v", "speech", "voice",
    "captioner", "bge",
)


@dataclass
class AgentConfig:
    provider: str
    api_key: str
    base_url: str
    model: str
    model_label: str = ""  # 展示用的人类可读模型名（未设置则等于 model）
    max_iterations: int = 15
    code_timeout: int = 30
    context_budget: int = 24000  # 字符预算，超了就把早期消息压成摘要
    reasoning_level: str = ""  # 思考档位；空 = 不传，由模型 chat template 决定


def _detect_provider() -> tuple[str, str, str]:
    """Detect which provider has a valid API key. Returns (name, base_url, api_key)."""
    # 1. Honor explicit LLM_PROVIDER setting
    explicit = os.getenv("LLM_PROVIDER", "").lower()
    if explicit in PROVIDERS:
        key = os.getenv(PROVIDERS[explicit]["api_key_env"], "")
        if explicit == "local":
            # llama.cpp 不校验 key，缺省给个占位符，否则会退到别的 provider
            return explicit, PROVIDERS[explicit]["base_url"], key or "none"
        if key and not key.startswith("sk-your"):
            return explicit, PROVIDERS[explicit]["base_url"], key

    # 2. Auto-detect from available keys
    for name, cfg in PROVIDERS.items():
        key = os.getenv(cfg["api_key_env"], "")
        if key and not key.startswith("sk-your"):
            return name, cfg["base_url"], key

    raise ValueError(
        "No API key found. Set SILICONFLOW_API_KEY or OPENROUTER_API_KEY in .env or environment."
    )


def fetch_free_models(provider: str, base_url: str, api_key: str) -> list[str]:
    """Fetch free/available model IDs from provider's /v1/models endpoint."""
    if provider in _STATIC_MODELS:
        return list(_STATIC_MODELS[provider])

    client = OpenAI(base_url=base_url, api_key=api_key)
    models = client.models.list()

    if provider == "openrouter":
        # OpenRouter: free models have ":free" suffix
        return sorted(m.id for m in models.data if ":free" in m.id)

    # SiliconFlow: filter out Pro/ prefix and non-chat models
    result = []
    for m in models.data:
        mid = m.id
        if mid.startswith("Pro/"):
            continue
        if any(kw in mid.lower() for kw in _NON_CHAT_KEYWORDS):
            continue
        result.append(mid)
    return sorted(result)


def _probe_local(provider: str, base_url: str) -> dict:
    """本地服务的 /props：n_ctx 和 model_path。服务没起 / 非本地返回空。"""
    if provider != "local":
        return {}
    try:
        url = base_url.rstrip("/").removesuffix("/v1") + "/props"
        with urlopen(url, timeout=1.5) as resp:
            return json.load(resp)
    except Exception:
        return {}


def load_config(model: str) -> AgentConfig:
    """Load configuration with the selected model."""
    provider, base_url, api_key = _detect_provider()
    props = _probe_local(provider, base_url)
    n_ctx = props.get("default_generation_settings", {}).get("n_ctx")
    explicit = os.getenv("CONTEXT_BUDGET", "").strip()
    if explicit and n_ctx and int(explicit) > n_ctx:
        print(
            f"⚠ CONTEXT_BUDGET={explicit} 超过服务端窗口 {n_ctx} token"
            f"（中文约 1 字符 = 1 token），建议 {int(n_ctx * 0.6)}",
            file=sys.stderr,
        )
    return AgentConfig(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        model=model,
        # API 里的 model 只是别名（local-vision），说给人听用权重文件名；MODEL_LABEL 可覆盖
        model_label=os.getenv("MODEL_LABEL", "").strip()
        or Path(props.get("model_path") or "").stem
        or model,
        max_iterations=int(os.getenv("MAX_ITERATIONS", "15")),
        code_timeout=int(os.getenv("CODE_EXECUTION_TIMEOUT", "30")),
        # 预算按窗口 60%，中文约 1 字符 = 1 token
        context_budget=int(explicit) if explicit else (int(n_ctx * 0.6) if n_ctx else 24000),
        reasoning_level=os.getenv("REASONING_EFFORT", "").strip().lower(),
    )
