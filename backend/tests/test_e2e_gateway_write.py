import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.config import settings

NAME = "gateway_write_abcd1234"
PROMPT = f"E2E_GATEWAY_WRITE {NAME}"


@pytest.mark.parametrize(
    ("environment", "enabled", "bound", "prompt"),
    [
        pytest.param("production", True, NAME, PROMPT, id="production"),
        pytest.param("dev", False, NAME, PROMPT, id="disabled"),
        pytest.param("dev", True, "gateway_write_00000000", PROMPT, id="other-tool"),
        pytest.param("dev", True, NAME, f"{PROMPT} again", id="not-exact"),
        pytest.param("dev", True, "send_mail", "E2E_GATEWAY_WRITE send_mail", id="other-name"),
    ],
)
def test_write_fixture_requires_an_exact_isolated_tool(
    monkeypatch: pytest.MonkeyPatch, environment: str, enabled: bool, bound: str, prompt: str
) -> None:
    monkeypatch.setattr(settings, "app_env", environment)
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", enabled)
    model = E2EScriptedChatModel().bind_tools([{"name": bound}])
    assert not model.invoke([HumanMessage(prompt)]).tool_calls


def test_scripted_write_does_not_repeat_an_answered_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    model = E2EScriptedChatModel().bind_tools([{"name": NAME}])
    prompt = HumanMessage(PROMPT)
    first = model.invoke([prompt])
    (call,) = first.tool_calls
    assert call["name"] == NAME and call["args"] == {} and call["id"]
    error = ToolMessage("HTTP 503", status="error", name=NAME, tool_call_id=call["id"])
    answered = model.invoke([prompt, first, error])
    assert not answered.tool_calls
    assert answered.content == "E2E scripted tool result received."
