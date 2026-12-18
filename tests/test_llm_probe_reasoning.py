"""test_llm_connection works with models that reject ``max_tokens``."""

import sys
import types
from unittest import mock

import pytest

from omnidoc.ai.llm_service import test_llm_connection as probe

openai = pytest.importorskip("openai")


def _bad_request(msg):
    import httpx

    req = httpx.Request("POST", "http://h/v1/chat/completions")
    return openai.BadRequestError(msg, response=httpx.Response(400, request=req), body=None)


def _ok():
    msg = types.SimpleNamespace(content="hi")
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


LLM = {"base_url": "http://h/v1", "api_key": "sk-12345678", "model": "gpt-5"}


def test_retries_without_max_tokens():
    client = mock.MagicMock()
    client.chat.completions.create.side_effect = [
        _bad_request("Unsupported parameter: 'max_tokens' is not supported with this model."),
        _ok(),
    ]
    with mock.patch.object(openai, "OpenAI", return_value=client):
        out = probe(LLM)
    assert out.startswith("✅"), out
    first, second = client.chat.completions.create.call_args_list
    assert first.kwargs["max_tokens"] == 1 and "max_tokens" not in second.kwargs


def test_other_bad_request_is_reported_without_retry():
    client = mock.MagicMock()
    client.chat.completions.create.side_effect = [_bad_request("model not found")]
    with mock.patch.object(openai, "OpenAI", return_value=client):
        out = probe(LLM)
    assert out.startswith("❌") and "model not found" in out
    assert client.chat.completions.create.call_count == 1


def test_working_endpoint_sends_one_request_unchanged():
    client = mock.MagicMock()
    client.chat.completions.create.return_value = _ok()
    with mock.patch.object(openai, "OpenAI", return_value=client):
        assert probe(LLM).startswith("✅")
    assert client.chat.completions.create.call_count == 1
    assert client.chat.completions.create.call_args.kwargs["max_tokens"] == 1
    assert "openai" in sys.modules
