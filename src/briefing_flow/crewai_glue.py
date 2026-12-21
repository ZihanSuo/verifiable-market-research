"""CrewAI 1.14.7 的两处衔接问题，在这里补上，升级 CrewAI 后可以重新评估要不要删。

1. 工具名：CrewAI 用“启动命令 + 工具名”给 stdio MCP 工具命名，超长后变成
   users_xxx_venv_bin_pyth_0c37593c 这种哈希名。提示词里写的 search_and_open 模型根本看不到，
   本机路径还会发给模型厂商。这里把名字改回 server 上的原名。
2. Responses 接口：CrewAI 在这个模式下返回的工具调用格式，自己的执行器不认识，工具一次都不会执行；
   历史消息也没有转成 Responses 的格式。gpt-6 系列用工具必须走这个接口，所以两头都转一下。
"""

from __future__ import annotations

import json
from typing import Any

from crewai.llms.providers.openai.completion import OpenAICompletion


def restore_tool_names(tools: list) -> list:
    for tool in tools:
        tool.name = tool.original_tool_name
    return tools


def chat_to_responses_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """chat/completions 格式的历史消息转成 Responses 的 input 条目。"""
    items: list[dict[str, Any]] = []
    for m in messages:
        if m.get("role") == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": str(m.get("content") or "")})
            continue
        if m.get("content"):
            items.append({"role": m["role"], "content": m["content"]})
        for call in m.get("tool_calls") or []:
            args = call["function"]["arguments"]
            items.append({"type": "function_call", "call_id": call["id"], "name": call["function"]["name"],
                          "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)})
    return items


class ResponsesLLM(OpenAICompletion):
    def _prepare_responses_params(self, messages, tools=None, response_model=None):
        params = super()._prepare_responses_params(messages, tools, response_model)
        params["input"] = chat_to_responses_input(params["input"])
        return params

    def _extract_function_calls_from_response(self, response):
        return [{"id": c["id"], "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in super()._extract_function_calls_from_response(response)]


def build_llm(model: str, options: dict):
    from crewai import LLM

    if options.get("api") == "responses":
        return ResponsesLLM(model=model, **options)
    return LLM(model=model, **options)
