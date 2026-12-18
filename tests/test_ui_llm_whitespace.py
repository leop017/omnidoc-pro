"""Pasted LLM settings with stray whitespace are trimmed (CLI + WebUI)."""

from unittest import mock

import pytest


def test_cli_resolve_llm_strips_flags_and_env(monkeypatch):
    from omnidoc.ui.cli import _resolve_llm

    monkeypatch.setenv("OMNIDOC_LLM_API_KEY", "sk-env-123456 ")
    monkeypatch.setenv("OMNIDOC_LLM_MODEL", "\tgpt-4o\n")
    s = _resolve_llm(True, " https://api.example.com/v1 ", "", "", "", False)
    assert (s.base_url, s.api_key, s.model) == ("https://api.example.com/v1", "sk-env-123456", "gpt-4o")
    # unchanged for clean values; a blank flag falls back to env
    monkeypatch.setenv("OMNIDOC_LLM_API_KEY", "sk-env-123456")
    s = _resolve_llm(True, "https://x/v1", "  ", "m", "", False)
    assert (s.base_url, s.api_key, s.model) == ("https://x/v1", "sk-env-123456", "m")


def test_cli_test_llm_strips_env_key(monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    seen = {}

    def fake(llm):
        seen.update(llm)
        return "✅ ok"

    monkeypatch.setattr(cli, "test_llm_connection", fake)
    r = CliRunner().invoke(
        cli.app, ["test-llm", "--base-url", "http://h/v1", "--model", "m "],
        env={"OMNIDOC_LLM_API_KEY": "sk-abc-123456 "},
    )
    assert r.exit_code == 0
    assert seen["api_key"] == "sk-abc-123456" and seen["model"] == "m"


def test_webui_strips_llm_fields():
    pytest.importorskip("gradio")
    from omnidoc.ui import webui

    cfg = webui._build_config(
        "md", False, True, True, False, "fixed", 512, 64, 0, False,
        True, " http://h/v1\n", "sk-abc-123456 ", " gpt-4o", "", "openai",
    )
    assert (cfg.llm.base_url, cfg.llm.api_key, cfg.llm.model) == ("http://h/v1", "sk-abc-123456", "gpt-4o")
    with mock.patch.object(webui, "test_llm_connection", return_value="✅") as t:
        webui._on_test_llm(" http://h/v1", "sk-abc-123456\n", "gpt-4o ", "openai")
    llm = t.call_args[0][0]
    assert (llm["base_url"], llm["api_key"], llm["model"]) == ("http://h/v1", "sk-abc-123456", "gpt-4o")
