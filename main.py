"""CLI entry point for simple-agent."""

import os
import sys

import vision
from config import _detect_provider, fetch_free_models, load_config
from formatter import (
    console,
    print_error,
    print_system_message,
    print_status,
    print_welcome,
    set_title,
    prompt_user,
)
from agent import Agent


def select_model() -> str:
    """Fetch free models and let the user pick one. Falls back to manual input."""
    provider, base_url, api_key = _detect_provider()

    if provider == "local":
        # 本地模型在 basalt.ps1 / llamacpp-serve.ps1 启动时就定了，客户端只是连一个固定别名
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


def main():
    resume = any(a in ("--resume", "-r") for a in sys.argv[1:])

    try:
        model = select_model()
        config = load_config(model)
    except ValueError as e:
        print_error(str(e))
        raise SystemExit(1)

    set_title(config)
    agent = Agent(config, resume=resume)
    if resume and agent.messages:
        print_system_message(f"已恢复上次会话：{len(agent.messages)} 条消息")
    print_welcome(config)
    console.print()

    while True:
        print_status(config)
        # 提示符期间盯键盘：按 Ctrl+V 的瞬间就抓图并显示，不等回车。
        # 复制动作本身不算数 —— 只有真按了键才拿。
        watcher = vision.PasteWatcher()
        watcher.start()
        raw = prompt_user()
        watcher.stop()
        if watcher.image:  # 按键那一下已经抓过图，别再抓一次
            path = str(watcher.image.resolve())
            text = raw.replace(vision.CTRL_V, "").replace("^V", "").strip()
            # 终端自己也把路径粘进来了就只留一份
            user_input = text if path in text else f"{text} {path}".strip()
        else:
            user_input = vision.expand_ctrl_v(raw)  # 兜底：键没被监听到的情形
        if not user_input:
            # 空回车什么都不做太像「卡住了」：说明一下到底收到了什么
            print_system_message("没读到内容。粘贴图片用 /img，或确认终端把粘贴交给程序了")
            continue

        lower = user_input.lower()
        if lower in ("/exit", "/quit"):
            print_system_message("Goodbye!")
            break
        if lower == "/clear":
            agent.clear()
            print_system_message("Conversation cleared.")
            continue
        if lower == "/img":  # 后路：直接抓当前剪贴板图片，不依赖 ^V
            image = vision.grab_clipboard_image()
            if not image:
                print_system_message("剪贴板里没有图片")
                continue
            user_input = f"请看这张图 {image.resolve()}"
            lower = ""
        if lower == "/help":
            print_system_message("Commands: /exit, /clear, /help, /img")
            continue

        try:
            agent.run(user_input)
        except KeyboardInterrupt:
            # Ctrl+C 不是「中断这一轮」，是「走人」：Esc 才是中断。
            print_system_message("已退出（历史已保存，--resume 可恢复）")
            break


if __name__ == "__main__":
    main()
