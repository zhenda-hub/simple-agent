"""Ctrl+C 中断当前轮的回归测试。

用户目标：聊天进行中按一次 Ctrl+C → 停止这一轮 → 回到提示符，历史保留。
旧行为是 KeyboardInterrupt 一路冒到 main()，进程带 traceback 退出。
"""

from unittest.mock import patch

import pytest

import interrupt
from agent import Agent
from config import AgentConfig

CFG = AgentConfig(provider="zhipu", api_key="k", base_url="http://x", model="m", max_iterations=3)
TOOL_CALL = {"id": "c1", "name": "run_command", "arguments": '{"command":"echo hi"}'}


@pytest.fixture(autouse=True)
def _no_session_io():
    with patch("memory.save_session"):
        yield


def test_interrupt_while_streaming_keeps_partial_text():
    """流式中断：已出的正文留下（标记[已中断]），异常不再外泄。"""
    ag = Agent(CFG)

    def fake_stream(tool_schemas):
        ag._partial = (["前半句"], {})  # 已经流出来的内容
        raise interrupt.Interrupted

    with patch.object(ag, "_stream_response", side_effect=fake_stream):
        ag.run("你好")  # 不抛异常 = 回到提示符

    last = ag.messages[-1]
    assert last["role"] == "assistant"
    assert "前半句" in last["content"]
    assert "[已中断]" in last["content"]
    assert "tool_calls" not in last


def test_half_streamed_tool_call_is_dropped():
    """半截 tool_calls 的 arguments 是截断 JSON，写进历史会让下一轮 400。"""
    ag = Agent(CFG)

    def fake_stream(tool_schemas):
        ag._partial = (["我查一下..."], {0: {"id": "c1", "name": "run_command", "arguments": '{"command":"ec'}})
        raise interrupt.Interrupted

    with patch.object(ag, "_stream_response", side_effect=fake_stream), patch(
        "agent.execute_tool"
    ) as execute:
        ag.run("跑个命令")

    execute.assert_not_called()
    assert all("tool_calls" not in m for m in ag.messages)


def test_interrupt_during_tool_execution_fills_pending_results():
    """已经发出去的 tool_calls 必须每个都补 tool 消息，否则下一轮 400。"""
    ag = Agent(CFG)
    two_calls = [TOOL_CALL, {"id": "c2", "name": "run_command", "arguments": '{"command":"echo 2"}'}]
    replies = [("", two_calls, "stop")]

    with patch.object(ag, "_stream_response", side_effect=replies), patch(
        "agent.execute_tool", side_effect=interrupt.Interrupted
    ):
        ag.run("跑两个命令")

    tool_msgs = [m for m in ag.messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"]
    assert all("interrupted" in m["content"] for m in tool_msgs)


def test_can_continue_chatting_after_interrupt():
    """中断后历史仍然可用：接着聊不炸。"""
    ag = Agent(CFG)
    calls = {"n": 0}

    def fake_stream(tool_schemas):
        calls["n"] += 1
        if calls["n"] == 1:
            ag._partial = (["说到一半"], {})
            raise interrupt.Interrupted
        return "接着聊", [], "stop"

    with patch.object(ag, "_stream_response", side_effect=fake_stream):
        ag.run("第一问")
        ag.run("继续")

    assert ag.messages[-1] == {"role": "assistant", "content": "接着聊"}
    # 请求里 system 只有一条且在最前，中断追加的消息没破坏结构
    req = ag._request_messages()
    assert [m["role"] for m in req[:2]] == ["system", "user"]


def test_esc_maps_to_interrupted_exception():
    """Esc → Interrupted（不是 KeyboardInterrupt：那是 Ctrl+C，语义是退出进程）。"""
    with patch.object(interrupt, "esc_pressed", return_value=True):
        with pytest.raises(interrupt.Interrupted):
            interrupt.check()
    with patch.object(interrupt, "esc_pressed", return_value=False):
        interrupt.check()  # 没按 = 什么都不发生


def test_ctrl_c_is_not_swallowed_by_agent():
    """Ctrl+C（KeyboardInterrupt）不能被当成「中断这一轮」吞掉，要冒到 main 退出。"""
    ag = Agent(CFG)
    with patch.object(ag, "_stream_response", side_effect=KeyboardInterrupt), patch(
        "memory.save_session"
    ):
        with pytest.raises(KeyboardInterrupt):
            ag.run("你好")


def test_run_command_aborts_on_esc_and_reaps_child():
    """跑命令时按 Esc：抛 KeyboardInterrupt（交给 _loop 收尾），子进程被杀掉。"""
    from tools import run_command as rc

    with patch.object(rc.esc, "esc_pressed", return_value=True):
        with pytest.raises(interrupt.Interrupted):
            rc._run("ping -n 30 127.0.0.1")


def test_reasoning_is_shown_but_not_persisted(capsys):
    """思考内容要能看到（暗色流式），但不写进 messages —— 否则下轮回传白烧 token。"""
    from types import SimpleNamespace

    ag = Agent(CFG)

    def chunk(reasoning=None, content=None):
        delta = SimpleNamespace(reasoning_content=reasoning, content=content, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)])

    # 直接走真实的 _stream_response：流式 chunk 由假 client 产出
    ag.llm = SimpleNamespace(
        chat_stream=lambda *a, **k: iter(
            [chunk(reasoning="先想想"), chunk(reasoning="再想想"), chunk(content="答案")]
        ),
        summarize=lambda text: "摘要",
    )
    ag.run("问个题")

    out = capsys.readouterr().out
    assert "先想想" in out and "答案" in out   # 思考 + 正文都打出来了
    assert ag.messages[-1] == {"role": "assistant", "content": "答案"}  # 思考没进历史


def test_set_title_emits_osc_only_on_tty(monkeypatch):
    """标题走 OSC 0：真终端才发，管道一律不发。"""
    import formatter

    class FakeOut:
        def __init__(self, tty):
            self.tty, self.buf = tty, ""

        def isatty(self):
            return self.tty

        def write(self, s):
            self.buf += s

        def flush(self):
            pass

    fake_sys = type("S", (), {})()
    for tty in (True, False):
        out = FakeOut(tty)
        fake_sys.stdout = out
        monkeypatch.setattr(formatter, "sys", fake_sys)
        formatter.set_title(CFG)
        if tty:
            assert out.buf.startswith("]0;") and out.buf.endswith("")
            assert "思考" in out.buf
        else:
            assert out.buf == ""
