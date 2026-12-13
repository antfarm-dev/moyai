"""The read-only guidance tool tolerates a model's redundant selection hint."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from moyai.connection_guidance import ConnectionGuide, connection_guidance
from moyai.contracts import RunScope


@pytest.mark.parametrize("args", [
    {}, {"connection_ids": '["not-an-admitted-id"]'}, {"connection_ids": "[]"},
    {"connection_ids": ["not-an-admitted-id"]},
])
async def test_connection_list_uses_scope_not_model_supplied_ids(monkeypatch, args):
    scope = RunScope("session", "turn", "actor", "qwen4-35b-a3b")
    read = AsyncMock(return_value=ConnectionGuide.restricted())
    monkeypatch.setattr(ConnectionGuide, "read", read)

    def respond(messages, info):
        tool, = info.function_tools
        assert tool.name == "connection_list"
        assert tool.parameters_json_schema["properties"] == {}
        assert tool.parameters_json_schema["additionalProperties"] is False
        assert "empty argument object" in tool.description
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                assert part.content.status == "private_chat_required"
                return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=[ToolCallPart("connection_list", args)])

    agent = Agent(FunctionModel(respond), deps_type=RunScope, capabilities=[connection_guidance(SimpleNamespace())])
    assert (await agent.run("What is connected?", deps=scope)).output == "done"
    read.assert_awaited_once()
    assert read.await_args.args[0] is scope
