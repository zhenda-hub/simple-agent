"""Command execution tool with user confirmation for dangerous commands."""

import os
import re
import subprocess
import time

import interrupt as esc

from . import tool

_timeout = int(os.getenv("CODE_EXECUTION_TIMEOUT", "30"))
MAX_OUTPUT = 10000

# 需要用户确认的命令。POSIX 和 Windows/PowerShell 两套写法都覆盖。
# 用整串正则搜索而不是 startswith：链式命令（a; b | c && d）里的危险段也要命中。
# 只区分「读」和「写」：reg query / sc query / net use 这类只读查询不拦，
# 否则到处弹确认框，用户会养成无脑按 y 的习惯，黑名单反而失效。
_DANGEROUS_RE = re.compile(
    "|".join(
        [
            # 删除 / 格式化 / 分区
            r"\b(rm|deltree|sdelete|dd|diskpart|format-volume|clear-disk|"
            r"initialize-disk|remove-partition|cipher)\b",
            r"\b(rmdir|rd|del|erase|remove-item)\b",
            r"\bformat\s+[a-z]:",
            # 注册表 / 引导 / 卷影 / 事件日志 / 计划任务持久化
            r"\breg(\.exe)?\s+(add|delete|import|load|restore)",
            r"\b(regedit|bcdedit|bootrec|reagentc|vssadmin|wbadmin|wevtutil)\b",
            r"\b(schtasks\s+/create|register-scheduled-task|new-itemproperty)\b",
            # 进程 / 服务 / 账户 / 防火墙 / 权限
            r"\b(taskkill|stop-process|stop-service|set-service|remove-service)\b",
            r"\bsc(\.exe)?\s+(delete|stop|config|failure)",
            r"\bnet(\.exe)?\s+(user|localgroup|share|stop)\b",
            r"\b(netsh|set-netfirewallprofile|new-netfirewallrule|takeown)\b",
            r"\bicacls\b[^|&;]*[-/](grant|deny|reset|setowner|remove)",
            r"\bset-executionpolicy\b",
            # 关机 / 重启 / 注销
            r"\b(shutdown|restart-computer|stop-computer|logoff)\b",
            # 下载即执行 / 绕过 / 静默安装
            r"\b(invoke-expression|iex|mshta|bitsadmin|wmic)\b",
            r"\bpowershell(\.exe)?\b[^|&;]*\s[-/]{1,2}e(nc|ncodedcommand)?\b",
            r"\bcertutil(\.exe)?\b[^|&;]*-urlcache",
            r"(\||;|&&)\s*(ba|z|pw|fi)?sh\b",
            r"\bstart-process\b",
            # git 破坏性操作
            r"\bgit\s+(reset\s+--hard|clean\s+[^|&;]*-\w*f|"
            r"push\b[^|&;]*--force|checkout\s+[-/]{1,2}\s*\.|"
            r"restore\s+\.|filter-branch|branch\s+-d)",
            # 镜像同步会删掉目标端多余文件
            r"\brobocopy\b[^|&;]*[/-](mir|purge)\b",
        ]
    ),
    re.IGNORECASE,
)


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + f"\n... (truncated, {len(text)} total chars)"


def _danger_reason(cmd: str) -> str | None:
    """Return the matched dangerous fragment, or None if the command looks safe."""
    m = _DANGEROUS_RE.search(cmd)
    return m.group(0).strip() if m else None


def _decode(data: bytes) -> str:
    """按字节解码子进程输出：先 UTF-8，不行再退 GBK，最后兜底替换。

    text=True 会用 locale 默认编码（中文 Windows 上是 GBK）解码，
    读 UTF-8 文件/输出时抛 UnicodeDecodeError，读取线程直接死掉，
    stdout 变成空字符串 —— 表现为「Exit code: 0 但什么都没读到」。
    """
    if not data:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _kill_tree(proc: subprocess.Popen) -> None:
    """杀整棵进程树。shell=True 下 cmd.exe 自己死了，孙子还活着——只用 kill() 收不干净。"""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
        )
    else:
        proc.kill()


def _run(command: str) -> tuple[bytes, bytes, int]:
    """跑命令并按 Esc 中断 / 超时。轮询而不是阻塞等，否则 Esc 无从生效。"""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=True)
    deadline = time.monotonic() + _timeout
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.1)
                return out, err, proc.returncode
            except subprocess.TimeoutExpired:
                if esc.esc_pressed():
                    raise esc.Interrupted
                if time.monotonic() > deadline:
                    raise
    except BaseException:
        # 不管是 Esc 还是 Ctrl+C，都不把子进程留在后台跑。
        _kill_tree(proc)
        raise


@tool(
    name="run_command",
    description="Execute a shell command and return stdout, stderr, and exit code. OS is Windows.",
    parameters={
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Shell command to execute",
            },
        },
        "required": ["command"],
    },
)
def run_command(command: str) -> str:
    reason = _danger_reason(command)
    if reason:
        from formatter import console
        console.print(f"\n[bold red]Dangerous command detected:[/bold red] {command}")
        console.print(f"[red]  matched: {reason}[/red]")
        try:
            confirm = console.input("[bold yellow]Allow? (y/N): [/bold yellow]").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "Error: Command rejected by user."
        if confirm != "y":
            return "Error: Command rejected by user."

    # Esc 中断不在这里包住：让它冒到 Agent._loop，统一收尾（补 tool 结果 + 回提示符）。
    # 包住的话模型只会收到一条 error，然后自己再试一次——违背“立刻停”。
    try:
        stdout, stderr, code = _run(command)
    except subprocess.TimeoutExpired:
        return f"Error: Command timed out after {_timeout} seconds."

    stdout, stderr = _decode(stdout), _decode(stderr)
    parts = [f"Exit code: {code}"]
    if stdout:
        parts.append(f"Stdout:\n{_truncate(stdout)}")
    if stderr:
        parts.append(f"Stderr:\n{_truncate(stderr)}")
    return "\n".join(parts) if len(parts) > 1 else parts[0]
