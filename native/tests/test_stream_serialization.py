"""OpenAI-compatible raw reasoning must not make model activities fail to complete."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.durable_exec._utils import StreamedActivityResult
from pydantic_ai.durable_exec.temporal import PydanticAIPayloadConverter
from pydantic_ai.messages import ModelResponse, PartDeltaEvent, TextPart, ThinkingPart, ThinkingPartDelta
from pydantic_core import PydanticSerializationError
from temporalio.worker import ExecuteActivityInput

from moyai.contracts import RunScope
from moyai.execution import AuthorizedActivity
from moyai.live_events import root_events


def raw_reasoning_events():
    callback = PartDeltaEvent(index=0, delta=ThinkingPartDelta(
        content_delta="synthetic reasoning", provider_name="litellm",
        provider_details=lambda _: {"raw_content": ["synthetic reasoning"]},
    ))
    ordinary = PartDeltaEvent(index=0, delta=ThinkingPartDelta(
        content_delta="summary", provider_name="litellm", provider_details={"other": "detail"},
    ))
    return callback, ordinary


async def test_model_activity_result_keeps_reasoning_data_but_not_the_merge_callback(monkeypatch):
    callback, ordinary = raw_reasoning_events()
    assert isinstance(callback.delta, ThinkingPartDelta)
    completed = callback.delta.apply(ThinkingPart("", provider_name="litellm"))
    response = ModelResponse(parts=[completed, TextPart("answer")])
    result = StreamedActivityResult(response=response, events=[callback, ordinary])
    converter = PydanticAIPayloadConverter()
    with pytest.raises(PydanticSerializationError, match="function"):
        converter.to_payload(result)

    scope = RunScope("session", "turn", "actor", "qwen4-router")
    database = SimpleNamespace(authorize_scope=AsyncMock())
    next_activity = SimpleNamespace(execute_activity=AsyncMock(return_value=result))
    monkeypatch.setattr("moyai.execution.activity.info", lambda: SimpleNamespace(
        activity_type="agent__moyai__model_request_stream", workflow_namespace="moyai",
        workflow_id="workflow", workflow_run_id="run", activity_id="22", attempt=1,
    ))
    translated = await AuthorizedActivity(next_activity, database).execute_activity(
        ExecuteActivityInput(fn=lambda: None, args=[scope], executor=None, headers={}),
    )
    decoded = converter.from_payload(converter.to_payload(translated), StreamedActivityResult)
    assert decoded.response == response
    assert decoded.response.parts[0].provider_details == {"raw_content": ["synthetic reasoning"]}
    saved_callback, saved_ordinary = decoded.events
    assert isinstance(saved_callback, PartDeltaEvent) and isinstance(saved_callback.delta, ThinkingPartDelta)
    assert saved_callback.index == 0 and saved_callback.delta.content_delta == "synthetic reasoning"
    assert saved_callback.delta.provider_details is None and callable(callback.delta.provider_details)
    assert saved_ordinary == ordinary


async def test_legacy_public_stream_can_publish_a_copy_of_the_reasoning_delta():
    callback, ordinary = raw_reasoning_events()

    async def source():
        yield callback
        yield ordinary

    scope = RunScope("session", "turn", "actor", "qwen4-router", workflow_public_events=False)
    context = SimpleNamespace(deps=scope, run_id=scope.root_run_id, run_step=1)
    converter = PydanticAIPayloadConverter()
    events = [event async for event in root_events(context, source())]
    assert len(events) == 3  # ResponseStart and both deltas, unchanged in order.
    assert events[2] is ordinary
    for event in events:
        converter.to_payload(event)
    assert isinstance(callback.delta, ThinkingPartDelta) and callable(callback.delta.provider_details)
