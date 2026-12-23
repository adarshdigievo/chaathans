"""Regression cases for the permission evidence retained by the ACP transport."""
import pytest

from chaathans.acp_transport import RedactedTool, redact_payload


@pytest.mark.parametrize("kind", ["tool_call", "tool_call_update"])
def test_modified_cached_diff_is_never_approval_evidence(kind):
    message = {"method": "session/update", "params": {"sessionId": "s", "update": {
        "sessionUpdate": kind, "toolCallId": "t",
        "content": [{"type": "diff", "path": "notes", "newText": "fixture value"}],
    }}}
    clean = redact_payload(message, "params", None, "fixture")
    assert clean["update"]["content"][0]["newText"] == "[redacted] value"
    assert isinstance(clean["update"], RedactedTool)
    message["params"] = clean
    assert isinstance(redact_payload(message, "params", None, "unused")["update"], RedactedTool)


@pytest.mark.parametrize("secret,changed", [("Allow", False), ("choice", True), ("command", True)])
def test_permission_label_is_independent_of_decision_fields(secret, changed):
    message = {"method": "session/request_permission", "params": {
        "sessionId": "s", "toolCall": {"toolCallId": "t", "rawInput": {"command": "demo"}},
        "options": [{"kind": "allow_once", "optionId": "choice", "name": "Allow once"}],
    }}
    clean = redact_payload(message, "params", None, secret)
    assert isinstance(clean, RedactedTool) is changed
    if not changed:
        assert clean["options"] == [{"kind": "allow_once", "optionId": "choice", "name": "[redacted] once"}]
