"""ReAct 主循环的回归测试。"""

from unittest.mock import patch

import pytest

from agent import Agent
from config import AgentConfig

CFG = AgentConfig(provider="zhipu", api_key="k", base_url="http://x", model="m", max_iterations=3)
TOOL_CALL = {"id": "c1", "name": "run_command", "arguments": '{"command":"echo hi"}'}


@pytest.fixture(autouse=True)
def _no_session_io():
    """ag.run() 会写 output/session.json，别让测试覆掉真实会话。"""
    with patch("memory.save_session") as save:
        yield save


def test_tool_call_not_dropped_when_finish_reason_is_stop():
    """有些 provider 在发出 tool_calls 后仍返回 finish_reason="stop"。

    旧代码 `if finish_reason == "stop": return` 会把工具调用静默丢掉，
    表现为「模型说要做事，然后什么都没发生」。
    """
    ag = Agent(CFG)
    replies = [
        ("", [TOOL_CALL], "stop"),  # 有工具调用，但 finish_reason 是 stop
        ("done", [], "stop"),
    ]
    with patch.object(ag, "_stream_response", side_effect=replies), patch(
        "agent.execute_tool", return_value="Exit code: 0"
    ) as execute:
        ag.run("跑个命令")
    execute.assert_called_once()


def test_stops_when_no_tool_calls():
    """没有工具调用时立刻结束，不空转。"""
    ag = Agent(CFG)
    with patch.object(ag, "_stream_response", return_value=("done", [], "stop")) as stream:
        ag.run("你好")
    stream.assert_called_once()
