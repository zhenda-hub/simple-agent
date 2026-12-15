"""Core ReAct loop agent."""

import json
from datetime import datetime

import interrupt
import memory
import vision
from config import AgentConfig
from formatter import (
    print_error,
    print_reasoning,
    print_reasoning_header,
    print_system_message,
    print_tool_call,
    print_tool_result,
    console,
)
from llm import LLMClient
from tools import execute_tool, get_tool_schemas

class Agent:
    def __init__(self, config: AgentConfig, resume: bool = False):
        self.config = config
        self.llm = LLMClient(config)
        self.messages: list[dict] = memory.load_session() if resume else []
        self.system_prompt = self._build_system_prompt()

    def _build_system_prompt(self) -> str:
        tool_names = ", ".join(t["function"]["name"] for t in get_tool_schemas())
        return (
            "You are a helpful AI assistant with access to the following tools:\n"
            "- run_command: Execute any shell command on the user's Windows system\n"
            "- write_file: Create or overwrite a file with given content (handles Unicode well)\n"
            "- Think step-by-step and use tools when needed\n\n"
            "Guidelines:\n"
            "1. When asked to perform computation or file operations, execute the appropriate command.\n"
            "2. When executing code, always consider error handling.\n"
            "3. After receiving tool results, analyze them before responding.\n"
            "4. If a tool fails, explain the error and suggest alternatives.\n"
            "5. Be concise but thorough.\n"
            "6. Always write files to the output/ directory. Create it if it doesn't exist.\n"
            "7. When you need several pieces of information, return multiple tool calls in "
            "one message (they run in parallel) instead of one per turn - it saves API requests.\n"
            "8. When the output is small, chain independent steps into ONE command "
            "(e.g. `dir C:\\ && ipconfig`) instead of several turns.\n\n"
            f"Current date: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
            f"You are running as model '{self.config.model_label or self.config.model}' "
            f"(provider: {self.config.provider}, API id: {self.config.model}).\n"
            "If asked which model you are, answer with that name directly - never run commands "
            "to inspect the machine or its Python packages to find out.\n"
            f"Available tools: {tool_names}"
        )

    def _request_messages(self) -> list[dict]:
        """拼装请求：把历史里开头的 system 消息（压缩摘要）并入系统提示。

        只能有一条 system，而且必须在最前面。deepseek/智谱容忍多条，
        Qwen 的 chat template 直接 raise "System message must be at the beginning"。
        """
        sys_text = self.system_prompt
        rest = self.messages
        while rest and rest[0].get("role") == "system":
            extra = rest[0].get("content") or ""
            if extra:
                sys_text = f"{sys_text}\n\n{extra}"
            rest = rest[1:]
        return [{"role": "system", "content": sys_text}] + rest

    def _stream_response(self, tool_schemas):
        """Stream LLM response, printing text in real-time. Returns (content, tool_calls, finish_reason)."""
        request_messages = self._request_messages()

        try:
            stream = self.llm.chat_stream(request_messages, tools=tool_schemas)
        except Exception as e:
            error_msg = f"API error: {type(e).__name__}: {e}"
            print_error(error_msg)
            return error_msg, [], "stop"

        content_parts: list[str] = []
        tool_calls_map: dict[int, dict] = {}
        finish_reason = None
        # Esc 中断时 _loop 要从这里取回已经流出来的东西，见 _loop 的 Interrupted 分支
        self._partial = (content_parts, tool_calls_map)
        thinking = thinking_done = False

        try:
            for chunk in stream:
                interrupt.check()  # Esc → Interrupted，收尾交给 _loop
                delta = chunk.choices[0].delta

                # 思考内容：暗色流式打印，只给人看，不进 messages（不回传给模型）
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    if not thinking:
                        thinking = True
                        print_reasoning_header()
                    print_reasoning(reasoning)

                # Print text immediately, char by char
                if delta.content:
                    if thinking and not thinking_done:
                        thinking_done = True
                        console.print()  # 思考结束，正文另起一行
                    content_parts.append(delta.content)
                    console.print(delta.content, end="", highlight=False)

                # Accumulate tool call deltas
                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index
                        if idx not in tool_calls_map:
                            tool_calls_map[idx] = {"id": "", "name": "", "arguments": ""}
                        # id/name 是整块发一次的；但部分兼容实现会重复发整块，
                        # 也有少数实现会分片发。用 starts-with 合并同时兼顾两种情况：
                        # 重复整块 → 取新的；分片续接 → 拼上。直接 += 会把重复的 id 拼成
                        # "call_xcall_x"，回传 tool_call_id 时对不上。
                        if tc_delta.id:
                            cur, inc = tool_calls_map[idx]["id"], tc_delta.id
                            tool_calls_map[idx]["id"] = inc if inc.startswith(cur) else cur + inc
                        if tc_delta.function:
                            if tc_delta.function.name:
                                cur, inc = tool_calls_map[idx]["name"], tc_delta.function.name
                                tool_calls_map[idx]["name"] = inc if inc.startswith(cur) else cur + inc
                            if tc_delta.function.arguments:
                                tool_calls_map[idx]["arguments"] += tc_delta.function.arguments

                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason
        except (interrupt.Interrupted, KeyboardInterrupt):
            close = getattr(stream, "close", None)
            if close:
                close()  # 中断后主动断开流，不然 HTTP 连接挂到 GC 才收
            raise

        # Final newline after streaming text
        if content_parts:
            console.print()

        content = "".join(content_parts)
        tool_calls = [tool_calls_map[i] for i in sorted(tool_calls_map)]
        return content, tool_calls, finish_reason or "stop"

    def run(self, user_input: str):
        """Run the ReAct loop for a single user input."""
        images = vision.find_images(user_input)
        if images:
            print_system_message("已附图：" + "、".join(str(p.resolve()) for p in images))
            # 不说这一句, 小模型会无视图、转去写脚本分析像素
            user_input += (
                f"\n\n[图片已附在本条消息里，共 {len(images)} 张，图像内容你可以直接看到。"
                "请直接看图回答，不要写脚本或用命令行分析像素。]"
            )
        self.messages.append(
            {"role": "user", "content": vision.user_content(user_input, images)}
        )
        tool_schemas = get_tool_schemas()

        before = len(self.messages)
        self.messages = memory.compact(
            self.messages, self.llm.summarize, self.config.context_budget
        )
        if len(self.messages) < before:
            print_system_message(
                f"上下文已压缩：{before} 条 → {len(self.messages)} 条（早期内容已摘要）"
            )

        try:
            self._loop(tool_schemas)
        finally:
            memory.save_session(self.messages)

    def _interrupt(self):
        """
        Esc 一次收尾。Ctrl+C 不走这里（那是退出）。

        只保留已流出的正文，**丢掉半截 tool_calls**：流被切断时 arguments 是截断的
        JSON，写进历史后下一轮请求会 400（tools 参数解析失败）。
        """
        parts, _ = getattr(self, "_partial", ([], {}))
        text = "".join(parts).strip()
        if text:
            self.messages.append({"role": "assistant", "content": f"{text}\n\n[已中断]"})
        print_system_message("⏹ 已中断本轮（历史保留，可继续聊）")

    def _loop(self, tool_schemas):
        for _ in range(self.config.max_iterations):
            console.print()
            try:
                content, tool_calls, _ = self._stream_response(tool_schemas)
            except interrupt.Interrupted:  # 只有 Esc 停这一轮；Ctrl+C 交给 main 退出
                self._interrupt()
                return

            # Build assistant message for history
            msg_dict: dict = {"role": "assistant"}
            if content:
                msg_dict["content"] = content
            if tool_calls:
                msg_dict["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": tc["arguments"],
                        },
                    }
                    for tc in tool_calls
                ]
            self.messages.append(msg_dict)

            # 看有没有工具调用，而不是看 finish_reason：部分兼容实现会在发出
            # tool_calls 之后仍返回 finish_reason="stop"，那时按 stop 返回会把工具调用
            # 静默丢掉，表现为「模型说要做事，然后什么都没发生」。
            if not tool_calls:
                return

            # Process tool calls
            for pos, tc in enumerate(tool_calls):
                tool_name = tc["name"]
                raw_args = tc["arguments"]
                try:
                    try:
                        args = json.loads(raw_args)
                    except json.JSONDecodeError as e:
                        result = f"Error: Invalid tool arguments JSON: {e}\nRaw arguments: {raw_args[:500]}"
                        print_tool_result(tool_name, result, is_error=True)
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": result,
                        })
                        continue
                    print_tool_call(tool_name, args)
                    result = execute_tool(tool_name, args)
                except interrupt.Interrupted:
                    # 已经发出去的 tool_calls 必须每个都补一条 tool 消息，
                    # 否则下一轮报 "tool_calls must be followed by tool responses"。
                    for pending in tool_calls[pos:]:
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": pending["id"],
                            "content": "Error: interrupted by user (Esc).",
                        })
                    self._interrupt()
                    return

                is_error = result.startswith("Error:")
                print_tool_result(tool_name, result, is_error=is_error)

                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result,
                })

        print_error("Warning: Reached maximum number of iterations. The task may be incomplete.")

    def clear(self):
        """Clear conversation history."""
        self.messages.clear()
        memory.save_session(self.messages)
