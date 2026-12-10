"""子进程输出的编码回归：text=True 用 GBK 解码会把 UTF-8 输出吃掉。"""

from pathlib import Path

from tools.run_command import _decode, run_command


def test_decode_utf8_with_chinese():
    assert _decode("中文内容".encode("utf-8")) == "中文内容"


def test_decode_falls_back_to_gbk():
    # GBK 里 0xa4 0x41 不是合法 UTF-8，必须走第二条路
    raw = "中文".encode("gbk")
    assert _decode(raw) == "中文"


def test_decode_never_raises():
    assert _decode(b"\xff\xfe\x00") != ""  # 兜底替换，不抛 UnicodeDecodeError


def test_run_command_reads_utf8_file(tmp_path: Path):
    f = tmp_path / "utf8.txt"
    f.write_text("中文内容 ABC\n", encoding="utf-8")
    out = run_command(f'type "{f}"')
    assert "中文内容 ABC" in out
