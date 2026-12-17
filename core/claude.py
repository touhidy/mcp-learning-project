import json
import os
import urllib.request
import uuid

from anthropic import Anthropic
from anthropic.types import Message


def _bridge_enabled() -> bool:
    # Read at call time: main.py runs load_dotenv() after importing this module.
    return os.getenv("CLAUDE_CODE_BRIDGE_ENABLED", "").lower() == "true"

# The bridge returns JSON matching this schema instead of native tool_use blocks.
BRIDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "input": {"type": "object"},
                },
                "required": ["name", "input"],
            },
        },
    },
    "required": ["text", "tool_calls"],
}


def _field(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _render_content(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content:
        kind = _field(block, "type")
        if kind == "text":
            parts.append(_field(block, "text", ""))
        elif kind == "tool_use":
            parts.append(
                f"[tool call id={_field(block, 'id')}] "
                f"{_field(block, 'name')}({json.dumps(_field(block, 'input', {}))})"
            )
        elif kind == "tool_result":
            parts.append(
                f"[tool result id={_field(block, 'tool_use_id')}"
                f"{' ERROR' if _field(block, 'is_error') else ''}] "
                f"{_render_content(_field(block, 'content', ''))}"
            )
    return "\n".join(parts)


class Claude:
    def __init__(self, model: str):
        self.client = None if _bridge_enabled() else Anthropic()
        self.model = model

    def _chat_via_bridge(self, messages, system=None, tools=None) -> Message:
        sys_prompt = system or "You are a helpful assistant."
        if tools:
            sys_prompt += (
                "\n\nThe tools below are NOT in your own tool list: never try to "
                "invoke them directly. They run on the client. To use one or "
                "more, list them in the `tool_calls` field of your JSON reply "
                "(name + input matching its input_schema) and keep `text` short; "
                "the client runs them and sends the results back in the next "
                "USER turn as [tool result ...]. When you have the final answer, "
                "return it in `text` with an empty `tool_calls`.\n"
                + json.dumps(tools, indent=1)
            )
        else:
            sys_prompt += "\n\nPut your answer in `text`; `tool_calls` must be empty."

        prompt = "\n\n".join(
            f"### {m['role'].upper()}\n{_render_content(m['content'])}"
            for m in messages
        ) + "\n\n### ASSISTANT (your turn)"

        body = {"system": sys_prompt, "prompt": prompt, "schema": BRIDGE_SCHEMA}
        if self.model:
            body["model"] = self.model
        req = urllib.request.Request(
            os.getenv("CLAUDE_CODE_BRIDGE_URL", "http://127.0.0.1:8791").rstrip("/") + "/generate",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=900) as resp:
            result = json.loads(resp.read())

        output = result["output"]
        content = []
        if output.get("text"):
            content.append({"type": "text", "text": output["text"]})
        tool_calls = (output.get("tool_calls") or []) if tools else []
        for call in tool_calls:
            content.append({
                "type": "tool_use",
                "id": f"toolu_{uuid.uuid4().hex[:24]}",
                "name": call["name"],
                "input": call.get("input") or {},
            })
        if not content:
            content.append({"type": "text", "text": ""})
        usage = result.get("usage", {})
        return Message.model_validate({
            "id": f"msg_{uuid.uuid4().hex[:24]}",
            "type": "message",
            "role": "assistant",
            "model": result.get("model") or self.model or "claude-code-bridge",
            "content": content,
            "stop_reason": "tool_use" if tool_calls else "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": usage.get("input", 0),
                "output_tokens": usage.get("output", 0),
            },
        })

    def add_user_message(self, messages: list, message):
        user_message = {
            "role": "user",
            "content": message.content
            if isinstance(message, Message)
            else message,
        }
        messages.append(user_message)

    def add_assistant_message(self, messages: list, message):
        assistant_message = {
            "role": "assistant",
            "content": message.content
            if isinstance(message, Message)
            else message,
        }
        messages.append(assistant_message)

    def text_from_message(self, message: Message):
        return "\n".join(
            [block.text for block in message.content if block.type == "text"]
        )

    def chat(
        self,
        messages,
        system=None,
        temperature=1.0,
        stop_sequences=[],
        tools=None,
        thinking=False,
        thinking_budget=1024,
    ) -> Message:
        if _bridge_enabled():
            return self._chat_via_bridge(messages, system=system, tools=tools)

        params = {
            "model": self.model,
            "max_tokens": 8000,
            "messages": messages,
            "temperature": temperature,
            "stop_sequences": stop_sequences,
        }

        if thinking:
            params["thinking"] = {
                "type": "enabled",
                "budget_tokens": thinking_budget,
            }

        if tools:
            params["tools"] = tools

        if system:
            params["system"] = system

        message = self.client.messages.create(**params)
        return message
