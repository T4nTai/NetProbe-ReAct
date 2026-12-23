"""OpenAI-compatible tool binding. Network calls always go through ToolSession."""

from __future__ import annotations

from typing import Any

from langchain_core.utils.function_calling import convert_to_openai_tool

from agent.a2_prompt import investigation_tools
from agent.llm import FATAL_STATUS_CODES, DeepSeekClient
from baselines.base import FatalSystemError
from tools.schemas import Diagnosis

SUBMIT = "submit_diagnosis"


def bound_tools() -> list[dict[str, Any]]:
    submit = convert_to_openai_tool(Diagnosis)
    submit["function"].update(
        name=SUBMIT,
        description="Finish the incident. Call alone after observation. No network operations.",
    )
    return [{"type": "function", "function": spec} for spec in investigation_tools()] + [submit]


class NativeClient(DeepSeekClient):
    """Use the existing SDK transport to match A2's generation settings and token accounting."""

    def native(self, messages: list[dict], tools: list[dict]) -> tuple[dict, int, int]:
        from openai import APIStatusError

        cfg = self.config
        try:
            result = self._client.chat.completions.create(
                model=cfg.model,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                temperature=cfg.temperature,
                max_tokens=cfg.max_output_tokens,
                extra_body={"thinking": {"type": cfg.thinking}},
            )
        except APIStatusError as exc:
            if exc.status_code in FATAL_STATUS_CODES or exc.status_code == 400:
                raise FatalSystemError(f"Native request rejected (HTTP {exc.status_code})") from exc
            raise
        message = result.choices[0].message
        calls = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.function.name, "arguments": c.function.arguments},
            }
            for c in message.tool_calls or []
        ]
        reply = {"role": "assistant", "content": message.content or ""}
        if calls:
            reply["tool_calls"] = calls
        return (
            reply,
            getattr(result.usage, "prompt_tokens", 0) or 0,
            getattr(result.usage, "completion_tokens", 0) or 0,
        )
