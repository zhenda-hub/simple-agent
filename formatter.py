"""Rich-based terminal output formatting."""

import sys
import io

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text

from config import AgentConfig

# Force UTF-8 on Windows to avoid GBK encoding errors with emoji/unicode
# 只在流还是原始 sys.__stdout__/__stderr__ 时才接管：被别人重定向过（pytest 的
# 捕获、重定向到 StringIO 等）就不要动，否则会把别人的流换掉、拆台。
if sys.platform == "win32":
    if sys.stdout is sys.__stdout__ and hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if sys.stderr is sys.__stderr__ and hasattr(sys.stderr, "buffer"):
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    # stdin 只在被重定向/管道时才接管：那时默认编码是 gbk + errors=surrogateescape，
    # UTF-8 中文字节会变成孤立代理字符（\udca8 之类），发请求时编码直接炸。
    # tty 下不动：cp936 控制台手打中文本来就该按 gbk 解，硬转 UTF-8 反而乱码。
    if (
        sys.stdin is sys.__stdin__
        and hasattr(sys.stdin, "buffer")
        and not sys.stdin.isatty()
    ):
        sys.stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")

console = Console(force_terminal=True)


def print_welcome(config: AgentConfig):
    """Display startup banner."""
    console.print()
    console.print(
        Panel(
            f"[bold]Provider:[/bold] {config.provider}\n"
            f"[bold]Model:[/bold]    {config.model_label or config.model}"
            + (
                f"\n[dim]          ({config.model})[/dim]"
                if config.model_label and config.model_label != config.model
                else ""
            ),
            title="[bold cyan]Simple Agent[/bold cyan]",
            border_style="cyan",
        )
    )


def print_tool_call(name: str, arguments: dict):
    """Display tool invocation."""
    args_str = str(arguments)
    console.print()
    console.print(
        Panel(
            Syntax(args_str, "python", theme="monokai", word_wrap=True),
            title=f"[bold yellow]Tool: {name}[/bold yellow]",
            border_style="yellow",
        )
    )


def print_tool_result(name: str, result: str, is_error: bool = False):
    """Display tool result."""
    style = "red" if is_error else "dim"
    display = result if len(result) <= 2000 else result[:2000] + "\n... (truncated)"
    console.print(
        Panel(
            Text(display),
            title=f"[{style}]Result: {name}[/{style}]",
            border_style=style,
        )
    )


def print_reasoning_header():
    """思考段落的标题，只在第一次有 reasoning 时打一次。"""
    console.print("[dim]💭 思考中…[/dim]")


def print_reasoning(text: str):
    """流式打印思考内容：暗色、不换行、不进 messages（不回传给模型）。"""
    console.print(text, style="dim", end="", highlight=False)


def print_system_message(content: str):
    """Dim system-level messages."""
    console.print(f"[dim]{content}[/dim]")


def print_error(content: str):
    """Bold red error messages."""
    console.print(f"[bold red]Error:[/bold red] {content}")


def stream_markdown():
    """Return a Live context for streaming markdown text."""
    return Live(console=console, refresh_per_second=8, vertical_overflow="visible")


def prompt_user() -> str:
    """Prompt for user input. Raises SystemExit on Ctrl+C/EOF."""
    try:
        text = console.input("[bold green]You>[/bold green] ").strip()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit(0)
    return text
