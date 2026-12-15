"""Esc 中断：控制台原始按键轮询（Windows）。

为什么不用 thread 常驻监听：常驻的 `kbhit()` 循环会把你在提示符/确认框里
敲的字符一起吞掉（`getwch` 取走就没了）。所以只在「模型出字」「命令等待」
这两个应该在跑的阶段主动轮询，其它时候 stdin 归别人。

非 Windows 下没有 msvcrt，Esc 不生效（Ctrl+C 仍是退出）。
"""

import sys

try:
    import msvcrt
except ImportError:  # 非 Windows
    msvcrt = None

ESC = "\x1b"


class Interrupted(Exception):
    """Esc 触发的中断。故意不用 KeyboardInterrupt：那是 Ctrl+C 的信号，
    这个项目里两者含义不同 —— Esc = 停这一轮，Ctrl+C = 退出进程。"""


def esc_pressed() -> bool:
    """非阻塞检查。会顺手丢弃期间按下的其它键（这些时候没人该读 stdin）。"""
    if msvcrt is None:
        return False
    hit = False
    try:
        while msvcrt.kbhit():
            if msvcrt.getwch() == ESC:
                hit = True
    except OSError:  # stdin 被重定向/不是控制台（pytest、管道）
        return False
    return hit


def check() -> None:
    """按了 Esc 就抛 Interrupted —— 复用既有的中断收尾逻辑。"""
    if esc_pressed():
        raise Interrupted


def enabled() -> bool:
    return msvcrt is not None
