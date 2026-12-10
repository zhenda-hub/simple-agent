"""工具层测试：每个工具都要验成功路径、失败路径，且失败必须给出具体原因。

约定：工具永远返回字符串，不抛异常。失败时返回 "Error: ..." 且带上异常类型和消息，
否则模型拿到 "Error" 两个字没法自纠。
"""

import json
import re

import pytest

import formatter
import tools.run_command as rc
from tools import execute_tool, get_tool_schemas
from tools.run_command import run_command
from tools.write_file import write_file


# ---------------------------------------------------------------- 注册表

def test_schemas_expose_both_tools():
    schemas = get_tool_schemas()
    names = {s["function"]["name"] for s in schemas}
    assert names == {"run_command", "write_file"}


def test_schemas_are_openai_shaped():
    for s in get_tool_schemas():
        assert s["type"] == "function"
        fn = s["function"]
        assert fn["description"]
        assert fn["parameters"]["type"] == "object"
        assert fn["parameters"]["required"]
        # 每个 required 字段都必须在 properties 里有定义
        for field in fn["parameters"]["required"]:
            assert field in fn["parameters"]["properties"]
        json.dumps(s)  # 必须可序列化，否则发不出去


def test_unknown_tool_reports_name():
    assert execute_tool("no_such_tool", {}) == "Error: Unknown tool 'no_such_tool'"


def test_bad_arguments_report_exception_type():
    out = execute_tool("run_command", {"wrong_param": "x"})
    assert out.startswith("Error executing run_command:")
    assert "TypeError" in out  # 具体类型，不是笼统的 "Error"


# ---------------------------------------------------------------- run_command 成功

def test_success_returns_stdout():
    out = run_command("echo hello-tool-test")
    assert out.startswith("Exit code: 0")
    assert "hello-tool-test" in out


def test_success_without_output_is_not_an_error():
    # 合法场景：命令成功但什么都不打印，不能当成失败
    out = run_command("cmd /c exit 0")
    assert out == "Exit code: 0"


def test_stderr_is_captured_separately():
    out = run_command("cmd /c echo boom 1>&2")
    assert "Stderr:" in out
    assert "boom" in out


def test_utf8_output_is_not_swallowed():
    out = run_command("cmd /c chcp 65001 >nul && echo 中文内容")
    assert "中文内容" in out


# ---------------------------------------------------------------- run_command 失败

def test_nonzero_exit_code_is_reported():
    out = run_command("cmd /c exit 3")
    assert out == "Exit code: 3"


def test_timeout_reports_seconds(monkeypatch):
    monkeypatch.setattr(rc, "_timeout", 0.3)
    out = run_command("ping 127.0.0.1 -n 10")
    assert out.startswith("Error: Command timed out after")
    assert "0.3" in out


def test_truncation_says_so(monkeypatch):
    monkeypatch.setattr(rc, "MAX_OUTPUT", 20)
    out = run_command("echo 0123456789012345678901234567890")
    assert "truncated" in out
    assert "total chars" in out


def test_dangerous_command_rejected_by_user(monkeypatch):
    monkeypatch.setattr(formatter.console, "input", lambda *a, **k: "n")
    out = run_command("del somefile.txt")
    assert out == "Error: Command rejected by user."


def test_dangerous_command_runs_when_confirmed(monkeypatch, tmp_path):
    target = tmp_path / "keep.txt"
    target.write_text("x", encoding="utf-8")
    monkeypatch.setattr(formatter.console, "input", lambda *a, **k: "y")
    out = run_command(f'del "{target}"')
    assert out.startswith("Exit code: 0")
    assert not target.exists()


# ---------------------------------------------------------------- write_file 成功

def test_write_creates_file_and_parents(tmp_path):
    path = tmp_path / "a" / "b" / "note.txt"
    out = write_file(str(path), "hello")
    assert out == f"Successfully wrote 5 chars to {path}"
    assert path.read_text(encoding="utf-8") == "hello"


def test_write_unicode_roundtrip(tmp_path):
    path = tmp_path / "cn.txt"
    content = "中文内容，带标点。\n第二行"
    out = write_file(str(path), content)
    assert str(len(content)) in out  # 报的是字符数，不是字节数
    assert path.read_text(encoding="utf-8") == content


def test_write_overwrites_existing(tmp_path):
    path = tmp_path / "x.txt"
    path.write_text("old", encoding="utf-8")
    write_file(str(path), "new")
    assert path.read_text(encoding="utf-8") == "new"


# ---------------------------------------------------------------- write_file 失败

def test_write_to_directory_reports_reason(tmp_path):
    out = write_file(str(tmp_path), "x")
    # 必须形如 "Error writing file: <异常类型>: <系统消息>"
    assert re.match(r"^Error writing file: \w+Error: .+", out), out


def test_write_to_illegal_path_reports_reason():
    out = write_file("Z:\\nonexistent-drive\\x.txt", "x")
    assert re.match(r"^Error writing file: \w+Error: .+", out), out


def test_tool_never_raises_on_bad_input(tmp_path):
    # 通过注册表调用时，异常必须被兜成字符串
    out = execute_tool("write_file", {"path": str(tmp_path / "ok.txt")})  # 缺 content
    assert out.startswith("Error executing write_file:")
    assert "TypeError" in out
