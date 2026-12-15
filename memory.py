"""会话记忆：上下文预算压缩 + 落盘恢复。

- 压缩：早期消息摘要成一段 system 消息，替代原文（MemGPT 说的“换页出内存”）。
  摘要失败就退化成“丢弃 + 标记”，免费档 429 也不会把主循环搞死。
- 落盘：整个 messages 存 JSON，--resume 时恢复。
"""

import json
from pathlib import Path

DEFAULT_BUDGET = 24000  # 字符预算，粗算：1 token ≈ 2~4 字符
KEEP_RECENT = 6  # 保留最近 N 条原始消息
SESSION_PATH = Path("output/session.json")


IMAGE_CHARS = 1200  # 一张图在请求里再大，预算也只按这个数算


def _msg_size(msg: dict) -> int:
    content = msg.get("content")
    if isinstance(content, list):  # vision 消息：text 片段算字数，图片算固定值
        n = 0
        for part in content:
            if part.get("type") == "image_url":
                n += IMAGE_CHARS
            else:
                n += len(part.get("text") or "")
        return n + len(json.dumps(msg.get("tool_calls") or "", ensure_ascii=False))
    return len(json.dumps(msg, ensure_ascii=False))


def total_size(messages: list[dict]) -> int:
    return sum(_msg_size(m) for m in messages)


def needs_compaction(messages: list[dict], budget: int = DEFAULT_BUDGET) -> bool:
    return total_size(messages) > budget


def _transcript(messages: list[dict]) -> str:
    """把消息拍平成纯文本，喂给摘要模型。tool_calls 只留名字不展开 JSON。"""
    lines = []
    for m in messages:
        role = m.get("role", "?")
        content = m.get("content") or ""
        if isinstance(content, list):  # vision 消息：只取文字片段
            content = " ".join(p.get("text") or "" for p in content)
        content = content.strip()
        if role == "assistant" and m.get("tool_calls"):
            names = ", ".join(tc["function"]["name"] for tc in m["tool_calls"])
            content = f"{content}\n[调用工具: {names}]".strip()
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


def _safe_split(messages: list[dict], keep: int) -> int:
    """找一个合法切点：保留下来的第一段必须从 user 开始。

    否则会切出没有父 assistant 的 tool 消息，发请求直接被 API 拒绝。
    """
    start = max(1, len(messages) - keep)  # 至少留 1 条给摘要，否则短会话永不压缩
    for i in range(start, len(messages)):
        if messages[i].get("role") == "user":
            return i
    return len(messages)


def compact(messages: list[dict], summarize, budget: int = DEFAULT_BUDGET,
            keep: int = KEEP_RECENT) -> list[dict]:
    """超预算时压缩早期消息。summarize(text) -> str。"""
    if not needs_compaction(messages, budget):
        return messages

    split = _safe_split(messages, keep)
    if split <= 0 or split >= len(messages):
        return messages  # 没有可切的安全点，宁可不压

    head, tail = messages[:split], messages[split:]
    try:
        summary = summarize(_transcript(head)).strip()
    except Exception as e:
        summary = f"（{len(head)} 条早期消息已省略；摘要失败: {type(e).__name__}）"
    return [{"role": "system", "content": f"[早期对话摘要]\n{summary}"}] + tail


def _without_images(messages: list[dict]) -> list[dict]:
    """落盘前把 base64 换成占位符：session.json 不能被几十张图撑成几十 MB。"""
    out = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(
            p.get("type") == "image_url" for p in content
        ):
            msg = dict(msg)
            msg["content"] = [
                {"type": "text", "text": "[图片：当轮已发送，未随会话保存]"}
                if p.get("type") == "image_url"
                else p
                for p in content
            ]
        out.append(msg)
    return out


def save_session(messages: list[dict], path: Path = SESSION_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_without_images(messages), ensure_ascii=False, indent=1),
        encoding="utf-8",
    )


def load_session(path: Path = SESSION_PATH) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []
