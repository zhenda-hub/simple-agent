"""LLM client abstraction over OpenAI SDK."""

from openai import OpenAI

from config import AgentConfig


class LLMClient:
    """Thin wrapper around openai.OpenAI for chat completions with tool support."""

    def __init__(self, config: AgentConfig):
        kwargs: dict = {
            "base_url": config.base_url,
            "api_key": config.api_key,
        }
        if config.provider == "openrouter":
            kwargs["default_headers"] = {
                "HTTP-Referer": "https://github.com/simple-agent",
                "X-Title": "simple-agent",
            }
        self.client = OpenAI(**kwargs)
        self.config = config
        self.model = config.model

    def chat_stream(self, messages: list[dict], tools: list[dict] | None = None):
        """Stream a chat completion request. Yields chunks."""
        kwargs: dict = {
            "model": self.model,
            "messages": messages,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
        level = getattr(self.config, "reasoning_level", "")
        if level:
            # 服务端不认时会被忽略；不传则用模型模板默认（Qwen4 = high）
            kwargs["extra_body"] = {"reasoning_effort": level}
        return self.client.chat.completions.create(**kwargs)

    def summarize(self, text: str) -> str:
        """把一段对话压成要点，用于上下文压缩。失败直接抛给调用方处理。"""
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "把下面的对话压缩成要点，只保留：用户的目标、做过什么、"
                        "改过哪些文件、得出的结论。不要寒暄，不要重复原文。中文，200 字以内。"
                    ),
                },
                {"role": "user", "content": text},
            ],
            stream=False,
        )
        return resp.choices[0].message.content or ""
