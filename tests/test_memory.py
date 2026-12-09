"""memory 模块的回归测试：压缩切点合法性 + 摘要失败降级 + 落盘恢复。"""

import json

import memory


def _turn(i, size=4000):
    return [
        {"role": "user", "content": f"问题{i} " + "x" * size},
        {"role": "assistant", "content": "答复" + "y" * size},
    ]


def _long_session(turns=5):
    msgs = []
    for i in range(turns):
        msgs += _turn(i)
    return msgs


def test_no_compaction_under_budget():
    msgs = [{"role": "user", "content": "hi"}]
    assert memory.compact(msgs, lambda t: "S", budget=10**6) is msgs


def test_compaction_keeps_valid_tail():
    msgs = _long_session()
    out = memory.compact(msgs, lambda t: "摘要内容", budget=8000)

    assert len(out) < len(msgs)
    assert out[0]["role"] == "system"
    assert "早期对话摘要" in out[0]["content"]
    # 切点必须落在 user 上，否则会出现没有父 assistant 的 tool 消息
    assert out[1]["role"] == "user"
    assert memory.total_size(out) < memory.total_size(msgs) or len(out) < 6


def test_no_orphan_tool_message_after_split():
    """assistant(tool_calls) + tool 紧跟在 user 后面，切点不能把它们拆开。"""
    msgs = [
        {"role": "user", "content": "a" * 5000},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "run_command", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "out" * 3000},
        {"role": "user", "content": "b" * 5000},
        {"role": "assistant", "content": "done"},
    ]
    out = memory.compact(msgs, lambda t: "S", budget=6000, keep=2)
    assert out[1]["role"] != "tool"


def test_summary_failure_degrades_gracefully():
    msgs = _long_session()

    def boom(_):
        raise RuntimeError("429 too many requests")

    out = memory.compact(msgs, boom, budget=8000)
    assert out[0]["role"] == "system"
    assert "摘要失败" in out[0]["content"]
    assert out[1]["role"] == "user"


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "session.json"
    msgs = _long_session(1)
    memory.save_session(msgs, path)
    assert memory.load_session(path) == json.loads(json.dumps(msgs))


def test_load_missing_or_broken_file(tmp_path):
    assert memory.load_session(tmp_path / "nope.json") == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert memory.load_session(bad) == []


def test_compacts_even_when_messages_fewer_than_keep():
    """会话条数小于 KEEP_RECENT 时也要能压（单个巨型工具结果撑爆预算的场景）。"""
    msgs = [
        {"role": "user", "content": "a" * 5000},
        {"role": "assistant", "content": "b" * 5000},
        {"role": "user", "content": "c" * 5000},
    ]
    out = memory.compact(msgs, lambda t: "S", budget=1000, keep=6)
    assert out[0]["role"] == "system"
    assert len(out) < len(msgs)
