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

PROFILE_DIR = Path(__file__).parent / "profiles"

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
    # 本机 llama.cpp（llamacpp-moe-tuning skill 的 serve.ps1），不需要真 key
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
    # serve.ps1 用 --alias 固定的名字，换模型也不变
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


def load_profile(name: str) -> None:
    """加载 profiles/<name>.env，覆盖 .env 里的同名项（key 等公共项继续生效）。"""
    path = PROFILE_DIR / f"{name}.env"
    if not path.exists():
        available = sorted(p.stem for p in PROFILE_DIR.glob("*.env")) if PROFILE_DIR.is_dir() else []
        raise SystemExit(
            f"没有这个配置：{path}" + (f"\n可用：{', '.join(available)}" if available else "")
        )
    load_dotenv(path, override=True)


def _warn_if_budget_exceeds_window(cfg: AgentConfig) -> None:
    """本地服务：预算字符数超过服务端 n_ctx 时提醒（中文约 1 字符 = 1 token）。"""
    if cfg.provider != "local":
        return
    try:
        url = cfg.base_url.rstrip("/").removesuffix("/v1") + "/props"
        with urlopen(url, timeout=1.5) as resp:
            n_ctx = json.load(resp)["default_generation_settings"]["n_ctx"]
    except Exception:
        return  # 服务没起 / 没这个端点，静默跳过
    if cfg.context_budget > n_ctx:
        print(
            f"⚠ CONTEXT_BUDGET={cfg.context_budget} 字符可能超过服务端窗口 "
            f"{n_ctx} token（中文约 1 字符 = 1 token，建议 {int(n_ctx * 0.6)}）",
            file=sys.stderr,
        )


def load_config(model: str) -> AgentConfig:
    """Load configuration with the selected model."""
    provider, base_url, api_key = _detect_provider()
    cfg = AgentConfig(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        model=model,
        # API 用的 model 往往是别名（如 local-vision），说给人听要用真名
        model_label=os.getenv("MODEL_LABEL", "") or model,
        max_iterations=int(os.getenv("MAX_ITERATIONS", "15")),
        code_timeout=int(os.getenv("CODE_EXECUTION_TIMEOUT", "30")),
        context_budget=int(os.getenv("CONTEXT_BUDGET", "24000")),
    )
    _warn_if_budget_exceeds_window(cfg)
    return cfg
