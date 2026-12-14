import json

from sentry_sdk.consts import GenAIOperationName


def test_gen_ai_operation_name_wire_values():
    expected = {
        GenAIOperationName.CHAT: "chat",
        GenAIOperationName.CREATE_AGENT: "create_agent",
        GenAIOperationName.DECIDE: "decide",
        GenAIOperationName.EMBEDDINGS: "embeddings",
        GenAIOperationName.EXECUTE_TOOL: "execute_tool",
        GenAIOperationName.HANDOFF: "handoff",
        GenAIOperationName.INVOKE_AGENT: "invoke_agent",
        GenAIOperationName.RESPONSES: "responses",
        GenAIOperationName.TEXT_COMPLETION: "text_completion",
    }
    for member, wire in expected.items():
        assert isinstance(member, str)
        assert member == wire
        assert member.value == wire
        assert json.dumps(member) == json.dumps(wire)
