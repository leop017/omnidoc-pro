"""Regression tests for the UI / config / release review fixes (U2, U3, U4, U6, U7, U8)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnidoc.core.config import ChunkingSettings, MarkItDownSettings
from omnidoc.core.document import ConversionStatus, DocumentResult

ROOT = Path(__file__).resolve().parents[1]


# ── U2: WebUI never offers an ERROR result for download ──────────


def _webui():
    pytest.importorskip("gradio")
    from omnidoc.ui import webui

    return webui


def test_u2_error_result_gets_no_markdown_download(tmp_path):
    webui = _webui()
    r = DocumentResult(source="bad.pdf", status=ConversionStatus.ERROR, markdown="placeholder")
    assert webui._write_downloads([r], str(tmp_path), set()) == []
    assert not list(tmp_path.glob("*.md"))


def test_u2_error_result_engine_paths_still_reserve_names(tmp_path):
    webui = _webui()
    used: set[str] = set()
    err = DocumentResult(
        source="a.docx", status=ConversionStatus.ERROR, output_paths=[str(tmp_path / "a.md")]
    )
    ok = DocumentResult(source="a.docx", markdown="# ok")
    paths = webui._write_downloads([err, ok], str(tmp_path), used)
    assert "a.md" in used
    assert [os.path.basename(p) for p in paths] == ["a_1.md"]


def test_u2_degraded_and_rag_failed_still_downloadable(tmp_path):
    webui = _webui()
    deg = DocumentResult(source="d.pdf", status=ConversionStatus.DEGRADED, markdown="# d")
    rag = DocumentResult(source="r.pdf", markdown="# r", rag_failed=True)
    paths = webui._write_downloads([deg, rag], str(tmp_path), set())
    assert sorted(os.path.basename(p) for p in paths) == ["d.md", "r.md"]
    assert Path(paths[0]).read_text(encoding="utf-8").startswith("# ")


def test_u2_error_result_chunks_not_written(tmp_path):
    webui = _webui()
    from omnidoc.core.document import Chunk

    r = DocumentResult(source="e.pdf", status=ConversionStatus.ERROR)
    r.chunks = [Chunk(text="x")]
    assert webui._write_chunks([r], str(tmp_path), set()) == []


# ── U3: provider default honours OMNIDOC_LLM_PROVIDER ────────────


def test_u3_resolve_provider(monkeypatch):
    from omnidoc.ui import cli

    monkeypatch.delenv("OMNIDOC_LLM_PROVIDER", raising=False)
    assert cli._resolve_provider("") == "openai"
    assert cli._resolve_llm(True, "", "", "", "", False).provider == "openai"

    monkeypatch.setenv("OMNIDOC_LLM_PROVIDER", "ollama")
    assert cli._resolve_provider("") == "ollama"
    assert cli._resolve_llm(True, "", "", "", "", False).provider == "ollama"

    # explicit flag wins over env
    assert cli._resolve_provider("openai") == "openai"
    assert cli._resolve_llm(True, "", "", "", "", False, "openai").provider == "openai"


def test_u3_cli_convert_uses_env_provider(monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    seen = {}

    class _Ctl:
        def convert_batch(self, sources, cfg):
            seen["provider"] = cfg.llm.provider
            return [DocumentResult(source="a.txt", markdown="ok")]

    monkeypatch.setattr(cli, "get_controller", lambda: _Ctl())

    def _run(args):
        # Reset per invoke: CliRunner swallows exceptions, so a stale value
        # from the previous call must not satisfy the next assertion.
        seen.clear()
        res = CliRunner().invoke(cli.app, args)
        assert res.exception is None and res.exit_code == 0, res.output
        return seen["provider"]

    monkeypatch.setenv("OMNIDOC_LLM_PROVIDER", "ollama")
    assert _run(["convert", "a.txt"]) == "ollama"
    assert _run(["convert", "--llm-provider", "openai", "a.txt"]) == "openai"

    monkeypatch.delenv("OMNIDOC_LLM_PROVIDER")
    assert _run(["convert", "a.txt"]) == "openai"


def test_u3_webui_default_provider(monkeypatch):
    webui = _webui()
    monkeypatch.delenv("OMNIDOC_LLM_PROVIDER", raising=False)
    assert webui._default_llm_provider() == "openai"
    monkeypatch.setenv("OMNIDOC_LLM_PROVIDER", "ollama")
    assert webui._default_llm_provider() == "ollama"
    monkeypatch.setenv("OMNIDOC_LLM_PROVIDER", "bogus")
    assert webui._default_llm_provider() == "openai"


# ── U4: unknown chunk strategy rejected up front ─────────────────


def _chunking(enabled: bool, strategy: str) -> ChunkingSettings:
    # ``strategy`` is a Literal, but the CLI assigns it after construction
    # (no validate_assignment), so mirror that path.
    c = ChunkingSettings(enabled=enabled)
    c.strategy = strategy
    return c


def test_u4_unknown_strategy_rejected_only_when_enabled():
    assert _chunking(True, "bogus").validate_issues()
    assert _chunking(False, "bogus").validate_issues() == []


@pytest.mark.parametrize("name", ["fixed", "fixed_size", "sentence", "markdown", "md", "MD", "Token"])
def test_u4_aliases_accepted(name):
    assert _chunking(True, name).validate_issues() == []


def test_u4_cli_bogus_strategy_exits_2(monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    monkeypatch.setattr(cli, "get_controller", lambda: pytest.fail("must not convert"))
    out = CliRunner().invoke(cli.app, ["convert", "--chunk", "--chunk-strategy", "bogus", "a.txt"])
    assert out.exit_code == 2 and "bogus" in out.output


def test_u4_cli_chunking_off_and_alias_not_blocked(monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    calls = []

    class _Ctl:
        def convert_batch(self, sources, cfg):
            calls.append(cfg.chunking.strategy)
            return []

    monkeypatch.setattr(cli, "get_controller", lambda: _Ctl())
    out = CliRunner().invoke(cli.app, ["convert", "--chunk-strategy", "bogus", "a.txt"])
    assert out.exit_code != 2
    out = CliRunner().invoke(cli.app, ["convert", "--chunk", "--chunk-strategy", "MD", "a.txt"])
    assert out.exit_code != 2
    # Aliases are stored canonicalised (round-4 fix); unknown values pass through.
    assert calls == ["bogus", "markdown"]


# ── U7: non-text codecs rejected as --encoding ───────────────────


@pytest.mark.parametrize("name", ["base64", "hex", "rot13"])
def test_u7_non_text_codecs_rejected(name):
    assert MarkItDownSettings(charset=name).charset_issue() == f"不是文本编码：{name}"


@pytest.mark.parametrize(
    "name", ["gbk", "gb18030", "utf-8", "utf-8-sig", "cp949", "latin-1", "big5", "shift_jis"]
)
def test_u7_text_codecs_accepted(name):
    assert MarkItDownSettings(charset=name).charset_issue() is None


# ── U6 / U8: release workflow + PyInstaller specs ────────────────


def _release_yaml():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))


def test_u6_release_step_sets_tag_name():
    wf = _release_yaml()
    on = wf.get("on", wf.get(True))  # PyYAML parses bare `on` as True
    assert "ref" in on["workflow_dispatch"]["inputs"]
    step = next(s for s in wf["jobs"]["release"]["steps"] if "softprops" in str(s.get("uses")))
    assert step["with"]["tag_name"] == "${{ inputs.ref || github.ref_name }}"


def test_u8_exe_build_installs_tokens_and_vision():
    wf = _release_yaml()
    run = "\n".join(s.get("run", "") for s in wf["jobs"]["build-exe"]["steps"])
    line = next(ln for ln in run.splitlines() if "pip install -e" in ln)
    extras = line.split("[", 1)[1].split("]", 1)[0].split(",")
    assert {"tokens", "vision"} <= set(extras)


@pytest.mark.parametrize("spec", ["omnidoc.spec", "omnidoc-web.spec"])
def test_u8_specs_bundle_tiktoken_plugins(spec):
    text = (ROOT / spec).read_text(encoding="utf-8")
    assert "'tiktoken_ext'" in text and "'tiktoken_ext.openai_public'" in text
