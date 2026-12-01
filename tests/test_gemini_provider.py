"""Native Gemini contracts: real SDK types, injected transport, no API quota."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.genai import types

from secrev.providers.base import ChatRequest, ProviderError, ToolSchema
from secrev.providers.gemini_native import GeminiProvider
from tests.gemini_support import gemini_test_config


def chunk(parts, *, finish="STOP", usage=True):
    return types.GenerateContentResponse(
        model_version="served-gemini",
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=10,
            candidates_token_count=3,
            thoughts_token_count=7,
        )
        if usage
        else None,
    )


def provider_for(chunks):
    stream = Mock(wraps=iter(chunks))
    stream.close = Mock()
    stream.__iter__ = Mock(return_value=iter(chunks))
    client = Mock()
    client.models.generate_content_stream.return_value = stream
    return GeminiProvider("gemini-2.5-flash", client=client), client, stream


def request():
    return ChatRequest(
        messages=[{"role": "system", "content": "Review only"}, {"role": "user", "content": "Read file"}],
        tools=[ToolSchema("read_file", "Read source", {"type": "object", "properties": {}})],
        max_tokens=128,
    )


def test_native_tool_history_usage_and_signature_roundtrip():
    part = types.Part(
        function_call=types.FunctionCall(name="read_file", args={"path": "a.py"}), thought_signature=b"opaque-signature"
    )
    provider, client, stream = provider_for([chunk([part])])
    response = provider.chat(request(), lambda n: True)
    assert response.model == "served-gemini"
    assert response.usage.completion_tokens == 10  # Includes billed thinking tokens.
    assert response.finish_reason == "tool_calls"
    call = response.tool_calls[0]
    messages = [
        *request().messages,
        {
            "role": "assistant",
            "content": None,
            **response.reasoning,
            "tool_calls": [{"id": call.id, "function": {"name": call.name, "arguments": call.arguments}}],
        },
        {"role": "tool", "tool_call_id": call.id, "content": json.dumps({"ok": True})},
    ]
    contents, system = provider._contents_and_system(messages)
    assert system == "Review only"
    replay = types.Content.model_validate(contents[-2])
    assert replay.parts[0].thought_signature == b"opaque-signature"
    assert contents[-1]["parts"][0]["functionResponse"]["name"] == "read_file"
    config = types.GenerateContentConfig.model_validate(
        client.models.generate_content_stream.call_args.kwargs["config"]
    )
    assert config.max_output_tokens == 128
    assert config.automatic_function_calling.disable
    assert config.tools[0].function_declarations[0].parameters_json_schema == request().tools[0].parameters
    stream.close.assert_called_once()
    provider.close()
    client.close.assert_called_once()


@pytest.mark.parametrize(
    "part",
    [
        types.Part(text="visible"),
        types.Part(text="thinking", thought=True),
        types.Part(function_call=types.FunctionCall(name="read_file", args={"path": "a.py"})),
    ],
)
def test_abort_meters_every_channel_and_closes_stream(part):
    provider, _, stream = provider_for(
        [
            chunk([types.Part(function_call=types.FunctionCall(name="first", args={}))], finish=None, usage=False),
            chunk([part], usage=False),
        ]
    )
    meter = Mock(side_effect=[True, False])
    response = provider.chat(request(), meter)
    assert response.finish_reason == "aborted"  # Earlier tool calls cannot mask abort.
    assert response.usage.estimated
    assert meter.call_count == 2
    assert all(call.args[0] > 0 for call in meter.call_args_list)
    stream.close.assert_called_once()


def test_truncated_stream_is_retryable():
    provider, _, stream = provider_for([chunk([types.Part(text="partial")], finish=None, usage=False)])
    with pytest.raises(ProviderError, match="without a finish") as exc:
        provider.chat(request(), lambda n: True)
    assert exc.value.retryable
    stream.close.assert_called_once()


@pytest.mark.parametrize(("status", "retryable"), [(429, True), (503, True), (401, False)])
def test_sdk_errors_are_typed(status, retryable):
    error = RuntimeError("request rejected")
    error.code = status
    client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=Mock(side_effect=error)))
    with pytest.raises(ProviderError) as exc:
        GeminiProvider("gemini", client=client).chat(request(), lambda n: True)
    assert exc.value.status == status
    assert exc.value.retryable is retryable


def test_gemini_test_mode_uses_cli_resolution(tmp_path, monkeypatch):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    for name in ["SECREV_AUTO_SELECT_MODEL", "SECREV_PROVIDER_ROTATION"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("SECREV_PROVIDER_MODE", "openrouter")
    monkeypatch.setenv("SECREV_MODEL", "chosen-gemini")
    monkeypatch.setenv("SECREV_PRICE_IN_PER_MTOK", "0.3")
    monkeypatch.setenv("SECREV_PRICE_OUT_PER_MTOK", "2.5")
    cfg = gemini_test_config(workspace, tmp_path / "out.md")
    assert cfg.budget == 1.0
    assert cfg.provider == "gemini"
    assert cfg.api_key == "test-key"
    assert cfg.model == "chosen-gemini"
    assert (cfg.price_in_per_mtok, cfg.price_out_per_mtok) == (0.3, 2.5)
    from secrev.orchestrator import Orchestrator

    with pytest.MonkeyPatch.context() as patch:
        factory = Mock()
        patch.setattr("secrev.orchestrator.GeminiProvider", factory)
        orch = Orchestrator(cfg)
        assert orch.provider is factory.return_value
        factory.assert_called_once_with("chosen-gemini", "test-key", temperature=None)
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(SystemExit, match="GEMINI_API_KEY is not set"):
        gemini_test_config(workspace, tmp_path / "out.md")


@pytest.mark.parametrize("name", ["adversarial-repo", "boring-lib", "node-express-api", "vuln-flask-app"])
def test_native_adapter_completes_scripted_fixture(name, tmp_path, monkeypatch):
    """Exercise real translation/stream parsing through the complete agent loop offline."""
    from secrev.orchestrator import Orchestrator
    from tests.test_integration import FAKE_EXPECTATIONS, load_script, prepare_workspace

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("SECREV_PRICE_IN_PER_MTOK", "0.3")
    monkeypatch.setenv("SECREV_PRICE_OUT_PER_MTOK", "2.5")
    monkeypatch.delenv("SECREV_PROVIDER_ROTATION", raising=False)
    monkeypatch.delenv("SECREV_AUTO_SELECT_MODEL", raising=False)
    workspace = prepare_workspace(name, tmp_path)
    cfg = gemini_test_config(workspace, tmp_path / "out.md")
    cfg.price_in_per_mtok = cfg.price_out_per_mtok = 0
    client = Mock()
    steps = iter(load_script(name))

    def stream_response(**kwargs):
        # Validate the actual payload using SDK models, including all accumulated history.
        for content in kwargs["contents"]:
            types.Content.model_validate(content)
        types.GenerateContentConfig.model_validate(kwargs["config"])
        step = next(steps)
        parts = [
            types.Part(function_call=types.FunctionCall(name=c.name, args=json.loads(c.arguments)))
            for c in step.tool_calls
        ]
        return iter([chunk(parts)])

    client.models.generate_content_stream.side_effect = stream_response
    provider = GeminiProvider(cfg.model, client=client)
    result = Orchestrator(cfg, provider=provider).run()
    assert result.outcome == "completed"
    assert len(result.report.observations) == FAKE_EXPECTATIONS[name]["observations"]
    assert result.trajectory_json.exists()


def test_system_only_initial_turn_has_required_gemini_content():
    contents, system = GeminiProvider._contents_and_system([{"role": "system", "content": "Review repo"}])
    assert system == "Review repo"
    assert contents[0]["role"] == "user"
    assert contents[0]["parts"][0]["text"]


def test_sdk_retries_disabled_so_orchestrator_reserves_each_attempt(monkeypatch):
    factory = Mock()
    monkeypatch.setattr("google.genai.Client", factory)
    GeminiProvider("gemini-2.5-flash", api_key="test-key")
    assert factory.call_args.kwargs["http_options"].retry_options.attempts == 1


@pytest.mark.parametrize("price", ["0", "-1", "nan", "inf"])
def test_live_test_rejects_unaccounted_pricing(tmp_path, monkeypatch, price):
    from pydantic import ValidationError

    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("SECREV_AUTO_SELECT_MODEL", raising=False)
    monkeypatch.setenv("SECREV_PRICE_IN_PER_MTOK", price)
    monkeypatch.setenv("SECREV_PRICE_OUT_PER_MTOK", "2.5")
    with pytest.raises((SystemExit, ValidationError)):
        gemini_test_config(workspace, tmp_path / "out.md")


def test_approved_default_has_conservative_prices(tmp_path, monkeypatch):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    for key in [
        "SECREV_MODEL",
        "SECREV_PRICE_IN_PER_MTOK",
        "SECREV_PRICE_OUT_PER_MTOK",
        "SECREV_AUTO_SELECT_MODEL",
        "SECREV_PROVIDER_ROTATION",
    ]:
        monkeypatch.delenv(key, raising=False)
    cfg = gemini_test_config(workspace, tmp_path / "out.md", budget=0.25)
    assert cfg.model == "gemini-3.8-flash"
    assert cfg.budget == 0.25
    assert (cfg.price_in_per_mtok, cfg.price_out_per_mtok) == (1.5, 7.5)
    monkeypatch.setenv("SECREV_MODEL", "unknown-model")
    with pytest.raises(SystemExit, match="positive"):
        gemini_test_config(workspace, tmp_path / "out.md")


def test_synthetic_opening_turn_survives_tool_history_replay():
    initial = [{"role": "system", "content": "Review"}]
    first, _ = GeminiProvider._contents_and_system(initial)
    history = initial + [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "call_0", "function": {"name": "read_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "call_0", "content": "source"},
    ]
    replay, _ = GeminiProvider._contents_and_system(history)
    assert replay[0] == first[0]
    assert [c["role"] for c in replay] == ["user", "model", "user"]


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "1.01"])
def test_suite_budget_cannot_exceed_one_dollar(monkeypatch, value):
    from tests.gemini_support import gemini_suite_budget

    monkeypatch.setenv("SECREV_TEST_BUDGET", value)
    with pytest.raises(SystemExit):
        gemini_suite_budget()


@pytest.mark.parametrize("status", [400, 404, 429, 500, 503])
def test_google_http_rejections_are_confirmed_unbilled(status):
    from google.genai.errors import APIError

    error = APIError(status, {"error": {"code": status, "message": "rejected"}})
    wrapped = GeminiProvider._wrap(error, "failed")
    assert wrapped.billable is False
    assert GeminiProvider._wrap(error, "failed", response_started=True).billable is None
    assert GeminiProvider._wrap(ConnectionError("disconnected"), "failed").billable is None


@pytest.mark.parametrize("billable", [False, None])
def test_orchestrator_releases_only_confirmed_unbilled_failures(tmp_path, monkeypatch, billable):
    from secrev.orchestrator import Orchestrator

    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("SECREV_PRICE_IN_PER_MTOK", "1.5")
    monkeypatch.setenv("SECREV_PRICE_OUT_PER_MTOK", "7.5")
    monkeypatch.delenv("SECREV_AUTO_SELECT_MODEL", raising=False)
    cfg = gemini_test_config(workspace, tmp_path / "out.md")
    provider = Mock()
    provider.chat.side_effect = ProviderError("rejected", status=503, retryable=True, billable=billable)
    orch = Orchestrator(cfg, provider=provider)
    orch.rec = Mock()
    reservation = orch.budget.reserve(1200)
    with pytest.raises(ProviderError):
        orch._chat(request())
    expected = 0 if billable is False else reservation.worst_case_cost
    assert orch.cost_total == expected
    assert orch.budget.spent == expected
    payload = orch.rec.emit.call_args.args[1]
    assert payload["billing_status"] == ("unbilled" if billable is False else "unknown")
    assert payload["cost_is_upper_bound"] == (billable is None)
    next_reservation = orch.budget.reserve(1200)
    assert next_reservation.max_tokens == reservation.max_tokens
