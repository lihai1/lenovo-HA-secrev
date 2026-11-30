"""Smoke probe (PLAN T03): verify the configured model can emit well-formed tool calls.

Runs 3 forced steps: list_dir → read_file → record_observation, printing PASS/FAIL per
step. Usage: uv run python scripts/probe.py [--base-url URL] [--model NAME]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from secrev.providers.base import ChatRequest, Message, ToolSchema  # noqa: E402
from secrev.providers.openai_compat import OpenAICompatProvider, ProviderError  # noqa: E402

LIST_DIR = ToolSchema(
    name="list_dir",
    description="List directory entries.",
    parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
)
READ_FILE = ToolSchema(
    name="read_file",
    description="Read numbered lines of a file.",
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}},
        "required": ["path"],
    },
)
RECORD = ToolSchema(
    name="record_observation",
    description="Record a grounded observation.",
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "file_path": {"type": "string"},
            "line_start": {"type": "integer"},
            "line_end": {"type": "integer"},
            "quote": {"type": "string"},
        },
        "required": ["title", "file_path", "line_start", "line_end", "quote"],
    },
)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", default=os.environ.get("SECREV_BASE_URL", "http://localhost:11434/v1"))
    p.add_argument("--model", default=os.environ.get("SECREV_MODEL", "qwen3:8b"))
    args = p.parse_args()

    provider = OpenAICompatProvider(args.base_url, args.model)
    messages: list[Message] = [
        {"role": "system", "content": "You are a code reviewer. Use the provided tools. /no_think"},
        {"role": "user", "content": "List the repository root with list_dir."},
    ]
    ok = 0
    for step, expect_tool in ((1, "list_dir"), (2, "read_file"), (3, "record_observation")):
        try:
            resp = provider.chat(
                ChatRequest(messages=messages, tools=[LIST_DIR, READ_FILE, RECORD], max_tokens=512),
                lambda n: True,
            )
        except ProviderError as e:
            print(f"step {step}: FAIL provider error: {e}")
            return 1
        call = resp.tool_calls[0] if resp.tool_calls else None
        good = call is not None and call.name == expect_tool
        try:
            args_obj = json.loads(call.arguments) if call else None
            good = good and isinstance(args_obj, dict)
        except json.JSONDecodeError:
            good = False
        verdict = "PASS" if good else "FAIL"
        tool_name = call.name if call else None
        args_snip = call.arguments[:120] if call else repr(resp.text)
        print(f"step {step}: {verdict} tool={tool_name} args={args_snip} usage={resp.usage}")
        if not good:
            return 1
        ok += 1
        result = json.dumps({"ok": True, "note": f"simulated {call.name} result"})  # simulated tool result
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        if step == 1:
            messages.append({"role": "user", "content": "Now read app.py lines 1-10 with read_file."})
        if step == 2:
            messages.append(
                {
                    "role": "user",
                    "content": "Record one observation about app.py with record_observation.",
                }
            )
    print(f"smoke probe: {ok}/3 steps passed with {args.model} at {args.base_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
