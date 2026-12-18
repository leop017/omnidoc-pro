"""LLM reply shapes: choices null (MiniMax base_resp errors) and list content (Mistral reasoning)."""

from types import SimpleNamespace as NS

import pytest

from omnidoc.ai import llm_service as ls, pdf_vision as pv


class Client:
    def __init__(self, resp): self.chat = NS(completions=NS(create=lambda **k: resp))

def comp(content): return NS(choices=[NS(message=NS(content=content))])

def test_probe_choices_none_is_failure(monkeypatch):
    import openai
    resp = openai.types.chat.ChatCompletion.construct(choices=None, base_resp={"status_code": 1004, "status_msg": "login fail"})
    monkeypatch.setattr(openai, "OpenAI", lambda **k: Client(resp))
    out = ls.test_llm_connection({"base_url": "http://x/v1", "api_key": "sk-abcdefgh123", "model": "m"})
    assert out.startswith("❌") and "1004" in out

def test_probe_empty_choices_unchanged(monkeypatch):
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **k: Client(NS(choices=[])))
    out = ls.test_llm_connection({"base_url": "http://x/v1", "api_key": "sk-abcdefgh123", "model": "m"})
    assert out.startswith("✅") and "响应" not in out

def test_probe_content_list(monkeypatch):
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **k: Client(comp([{"type": "thinking", "thinking": []}, {"type": "text", "text": " ok "}])))
    out = ls.test_llm_connection({"base_url": "http://x/v1", "api_key": "sk-abcdefgh123", "model": "m"})
    assert out.endswith("响应: ok")

def test_describe_and_transcribe():
    llm = {"model": "m"}
    assert ls._describe_one(Client(comp([{"type": "text", "text": "cat"}])), llm, "https://e/a.png") == "cat"
    assert ls._describe_one(Client(comp(" cat ")), llm, "https://e/a.png") == "cat"
    assert ls._describe_one(Client(NS(choices=[])), llm, "https://e/a.png") == ""
    with pytest.raises(ValueError):
        ls._describe_one(Client(NS(choices=None)), llm, "https://e/a.png")
    assert pv._transcribe_one(Client(comp([{"type": "text", "text": "```markdown\n# T\n```"}])), llm, "data:x") == "# T"
    assert pv._transcribe_one(Client(comp("```markdown\n# T\n```")), llm, "data:x") == "# T"
    with pytest.raises(ValueError):
        pv._transcribe_one(Client(NS(choices=None)), llm, "data:x")
