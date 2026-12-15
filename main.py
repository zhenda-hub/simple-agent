"""CLI entry point for simple-agent."""

import os
import sys

from config import _detect_provider, fetch_free_models, load_config, load_profile
from formatter import (
    console,
    print_error,
    print_system_message,
    print_welcome,
    prompt_user,
)
from agent import Agent


def select_model() -> str:
    """本地：模型由 profile 决定，不交互。云端：列出来让用户选。"""
    provider, base_url, api_key = _detect_provider()

    if provider == "local":
        # 本地模型在 serve.ps1 启动时就定了，客户端只是连一个固定别名
        return os.getenv("LLM_MODEL", "").strip() or "local-vision"

    models: list[str] = []
    try:
        with console.status(f"Fetching available models from {provider}..."):
            models = fetch_free_models(provider, base_url, api_key)
    except Exception as e:
        # 403 / 网络 / key 失效都走这里：不让进程直接死掉
        print_error(f"Could not fetch model list from {provider}: {type(e).__name__}: {e}")

    if not models:
        print_system_message(
            f"No model list available. Enter a model ID manually "
            f"(e.g. for {provider}), or press Ctrl+C to quit."
        )
    else:
        console.print(f"\n[bold]Available models on {provider}:[/bold]\n")
        for i, m in enumerate(models, 1):
            console.print(f"  [cyan]{i:>3}[/cyan]. {m}")
        console.print()

    prompt = (
        "[bold]Select model (number or model ID): [/bold]"
        if models
        else "[bold]Model ID: [/bold]"
    )
    while True:
        try:
            choice = console.input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit(0)
        if not choice:
            continue
        if not models:
            return choice  # 没有列表时，任何非空字符串都当模型 ID
        # Number selection
        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(models):
                return models[idx]
            print_error(f"Invalid number. Choose 1-{len(models)}.")
            continue
        # Direct model ID
        if choice in models:
            return choice
        print_error(f"Unknown model: {choice}")


def _take_profile() -> str | None:
    """取走 --profile <name>，返回名字（找不到返回 None）。"""
    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg in ("--profile", "-p") and i + 1 < len(argv):
            name = argv[i + 1]
            del sys.argv[i + 1 : i + 3]
            return name
    return None


def main():
    # 必须早于任何 load_config：profile 用 override 覆盖 .env
    profile = _take_profile()
    if profile:
        try:
            load_profile(profile)
        except SystemExit as e:
            print_error(str(e))
            raise SystemExit(1) from None

    resume = any(a in ("--resume", "-r") for a in sys.argv[1:])

    try:
        model = select_model()
        config = load_config(model)
    except ValueError as e:
        print_error(str(e))
        raise SystemExit(1)

    agent = Agent(config, resume=resume)
    print_welcome(config)
    if resume and agent.messages:
        print_system_message(f"已恢复上次会话：{len(agent.messages)} 条消息")
    print_system_message(
        "Type your message and press Enter. /exit to quit, /clear to reset."
        + ("" if resume else "  （--resume 恢复上次会话）")
        + "\n"
    )

    while True:
        user_input = prompt_user()
        if not user_input:
            continue

        lower = user_input.lower()
        if lower in ("/exit", "/quit"):
            print_system_message("Goodbye!")
            break
        if lower == "/clear":
            agent.clear()
            print_system_message("Conversation cleared.")
            continue
        if lower == "/help":
            print_system_message("Commands: /exit, /clear, /help")
            continue

        agent.run(user_input)


if __name__ == "__main__":
    main()
