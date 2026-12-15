# 目标

聊天进行中按 **一次 Ctrl+C** = 立刻停下这一轮（不再继续流式输出、不再执行剩下的工具调用），**回到 `You>` 提示符，历史保留**。
不再按一次就整程序退出。

# 现状（已核对代码）

- `agent.py:81` `for chunk in stream:` —— Ctrl+C 抛 `KeyboardInterrupt`，无任何捕获
- `agent.py:184` `execute_tool(...)` → `run_command` → `subprocess.run(...)` —— 同上
- `agent.py:136` `finally: memory.save_session()` —— 只有这一句会跑
- `main.py:108` `agent.run(user_input)` 外层无 try → `main()` 无 try → **KeyboardInterrupt 冒到顶层，进程带 traceback 退出**
- `formatter.py:95 prompt_user()` 把 Ctrl+C 转成 `SystemExit(0)`（提示符处按就退出，这部分保持不动）

# 方案（最小改动，不引依赖）

## 1. `agent.py` —— 拦三处

**a) 流式中断（`_loop` 里包住 `_stream_response`）**

```python
try:
    content, tool_calls, _ = self._stream_response(tool_schemas)
except KeyboardInterrupt:
    content, tool_calls = self._interrupted_partial(...)   # 见下
```
`_stream_response` 需要把「已累积的 content / tool_calls」在异常时抛给调用方。做法：改成 `try/except KeyboardInterrupt: raise _PartialInput(content, tool_calls)`，或更省事——把累积容器挂在 `self` 上（`self._partial = (content_parts, tool_calls_map)`），`_loop` 直接读。

**两者取后者**（少一个异常类，改动 5 行）：
- `_stream_response` 开头 `self._partial = ([], {})`，循环里照旧 append
- `_loop` `except KeyboardInterrupt:` → `parts, tcmap = self._partial`

**中断时丢弃半截 tool_calls**：流被切断时 `arguments` 是截断的 JSON，塞进历史会让**下一轮**请求 400。所以只保留已生成的正文字段：
- 有正文 → `{"role":"assistant","content": 正文 + "\n\n[已中断]"}`（`[已中断]` 用 dim 打印，不进 content？→ **进 content**，否则模型下一轮不知道自己被打断过，会接着自说自话）
- 无正文 → 不追加 assistant 消息（只有 user 消息，合法）

**b) 工具执行中断（`_loop` 里包住 `execute_tool`）**

已经被模型发出的 `tool_calls` 必须**每个都补一条 tool 消息**，否则下一轮报 `tool_calls must be followed by tool responses`：
```python
except KeyboardInterrupt:
    result = "Error: interrupted by user (Ctrl+C)."
```
对当前这个和后面未执行的，全部写这条，然后 `raise`/`break` 出循环。

**c) `run_command` 的子进程**

`subprocess.run` 的 `KeyboardInterrupt` 在 CPython 里会 `process.kill()` 直接子进程；但 `shell=True` 下 **cmd.exe 的孙子进程不会死**（和 `taskkill` 杀不干净同一个坑）。
本轮**不处理**，留 `ponytail:` 注释写明「已知天花板：孙进程可能残留，需手动 taskkill /T」。

## 2. `main.py` —— 兜底不再 traceback

`agent.run()` 外层包 `except KeyboardInterrupt: print_system_message("已中断，回到提示符")`（正常情况 agent 内部已吃掉，这里是 summarize/compact 中途按下的漏网）。

## 3. `formatter.py` —— 加一条打印

`print_interrupted()`：dim 一行 `⏹ 已中断本轮（历史保留）`。不加也行，直接在 agent 里 `print_system_message`。→ **不加新函数，复用 `print_system_message`**。

## 4. 测试 `tests/test_interrupt.py`

不碰网络，假的 `LLMClient`：

1. **流式中断无 tool_calls**：假 stream 吐 2 个 chunk 后 raise `KeyboardInterrupt`；断言 `run()` 正常返回、`messages` 末尾是 `assistant`（content 含 `[已中断]`）、无 `tool_calls` 字段
2. **流式中断带半截 tool_calls**：断言 `tool_calls` 被丢弃（否则下一轮 400）
3. **工具执行中被中断**：假 stream 正常吐一个 `run_command` tool_call，`execute_tool` monkeypatch 成 raise `KeyboardInterrupt`；断言有一条 `role=tool` 且 content 含 `interrupted`
4. **中断后能继续聊**：紧接再 `run("继续")`，假 stream 正常吐字 → 断言不抛异常

（99 个现有测试必须全绿。）

# 验收

```
uv run pytest -q                    # 全绿
uv run python main.py               # 手测：
#  问一个会长时间输出/多次工具调用的问题 → 输出中途按一次 Ctrl+C
#  期望：当行停止输出 → 打印「已中断本轮」 → 回到 You> → 历史还在（再问「刚才说到哪」）
```

# 风险

- **半截 assistant 正文**：模型下一轮看到自己被打断的半句话，会用 `[已中断]` 判断但不一定完全自洽 —— 可接受，比丢历史好
- **孙进程残留**（`shell=True` + 长命令）：本次不处理，注释标注
- **提示符处 Ctrl+C 行为不变**（仍是退出），避免一次改两件事
- 不动 `prompt_user`、不动工具签名、不加依赖

---

# 变更（执行中，用户要求）：Ctrl+C → Esc

- 新增 `interrupt.py`：Windows `msvcrt.kbhit()` 非阻塞轮询，按 Esc 抛 `KeyboardInterrupt`
  —— 复用上面同一套收尾逻辑，只换触发键
- 不用常驻监听线程：常驻会吞掉提示符/确认框里敲的字符；只在「流式出字」「命令等待」两处主动轮询
- `agent._stream_response` 每 chunk 前 `interrupt.check()`，中断时 `stream.close()` 断开连接
- `tools/run_command` 的 `subprocess.run` 换成 `Popen` + 100ms 轮询：Esc 时 `taskkill /T /F /PID` 杀**整棵进程树**（顺带修掉原来孙进程杀不干净的坑）
- `run_command` 不吞 KeyboardInterrupt，让它冒到 `_loop` 统一收尾（吞掉的话模型只会收到 error 然后自己重试，违背「立刻停」）
- Ctrl+C 仍然反弹成同一套收尾（`except KeyboardInterrupt` 照旧），提示符处 Ctrl+C 仍是退出
- 测试 105 passed（新增 2 例：Esc→KeyboardInterrupt、跑命令时 Esc 抛中断且杀子进程）
