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
    """启动面板：只说在哪跑、怎么操作。模型和思考档位在每轮的状态条里。"""
    console.print()
    console.print(
        Panel(
            f"[bold]Provider:[/bold] {config.provider}"
            + (
                f"  [dim]{config.base_url}[/dim]"
                if config.provider == "local"
                else ""
            )
            + "\n[dim]Esc 中断  ·  Ctrl+C 退出  ·  /clear 重置  ·  /exit 退出[/dim]"
            + "\n[dim]图片：复制图片文件 → Ctrl+V 粘贴路径（会自动当图片发出去）[/dim]",
            title="[bold cyan]Simple Agent[/bold cyan]",
            border_style="cyan",
        )
    )


def _status_text(config: AgentConfig) -> str:
    """一行状态：模型 + 思考档位。"""
    return (
        f"{config.model_label or config.model}"
        f"  ·  思考 {config.reasoning_level or 'template'}"
    )


def set_title(config: AgentConfig):
    """把终端窗口/标签页标题钉成「模型 · 思考档位」，切走再回来也看得见。

    OSC 0 转义序列（ESC ] 0 ; 文字 BEL），只改标题栏，不往正文打印任何东西。
    conhost / Windows Terminal / VS Code 终端都认；被 shell 自己的标题覆盖属正常。
    """
    try:
        if not sys.stdout.isatty():
            return  # 管道 / 重定向 / pytest 捕获：发出去只会变成乱字符
        sys.stdout.write(f"]0;{_status_text(config)}")
        sys.stdout.flush()
    except Exception:
        pass  # 老终端不支持 OSC，静默跳过


def print_status(config: AgentConfig):
    """每轮输入前的状态条：整条横线打头，和正文/思考在视觉上分开。"""
    console.print()
    console.rule(
        Text.assemble(
            ("⚙ ", "cyan"),
            (config.model_label or config.model, "bold cyan"),
            ("    思考 ", "cyan dim"),
            (config.reasoning_level or "template", "bold yellow"),
        ),
        style="cyan",
        align="left",
    )


TOOL_MARK = "❯"
RESULT_MARK = "⎿"
RESULT_HEAD, RESULT_TAIL = 40, 5  # 超长输出保留头尾，中间只报省略行数


def _flat(value: object, limit: int = 200) -> str:
    """压成单行：多行命令/JSON 折一行，过长截断。"""
    s = " ".join(str(value).split())
    return s if len(s) <= limit else s[:limit] + "…"


def _fmt_args(name: str, arguments: dict) -> str:
    """工具参数压成一行：run_command 直接给命令，其余压成 k=v。"""
    if name == "run_command" and "command" in arguments:
        return "$ " + _flat(arguments["command"])
    return "  ".join(f"{k}={_flat(v, 60)}" for k, v in arguments.items())


def _result_lines(result: str) -> list[str]:
    """结果切行；超长保留头 RESULT_HEAD 行 + 尾 RESULT_TAIL 行，中间写明省略多少。"""
    text = (result or "").replace("\r\n", "\n").rstrip("\n")
    if not text.strip():
        return ["(无输出)"]
    lines = text.split("\n")
    if len(lines) <= RESULT_HEAD + RESULT_TAIL:
        return lines
    skipped = len(lines) - RESULT_HEAD - RESULT_TAIL
    return lines[:RESULT_HEAD] + [f"… 省略 {skipped} 行 …"] + lines[-RESULT_TAIL:]


_last_was_tool = False


def print_tool_call(name: str, arguments: dict):
    """一行头：❯ run_command  $ ls -la。连续调用之间不留大空白。"""
    global _last_was_tool
    if not _last_was_tool:
        console.print()
    body = _fmt_args(name, arguments)
    line = Text()
    line.append(f"{TOOL_MARK} ", style="bold yellow")
    line.append(name, style="bold")
    if body:
        line.append("  " + body, style="white")
    console.print(line, highlight=False)
    _last_was_tool = True


def print_tool_result(name: str, result: str, is_error: bool = False):
    """缩进结果块：⎿ 首行 + 后续对齐，不画框（粘到聊天里是纯文本）。"""
    global _last_was_tool
    style = "bold red" if is_error else "dim"
    for i, line in enumerate(_result_lines(result)):
        row = Text("  " + (RESULT_MARK + " " if i == 0 else "    "))
        row.append(line, style=style)
        console.print(row, highlight=False)
    _last_was_tool = True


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
