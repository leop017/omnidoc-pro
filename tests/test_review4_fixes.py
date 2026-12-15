"""Regression tests for the fourth review round.

A  A failed / empty re-chunk after the LLM enhancer rewrote the Markdown must
   not leave the stale pre-enrichment chunks behind with status OK: chunks are
   cleared, ``rag_failed`` is set and the result is DEGRADED with a warning
   (same convention as the main chunk stage).
B  Chunk-strategy aliases (``md`` / ``fixed_size``, any case) are stored as
   the canonical name, so a dumped config reloads and consumers see one
   spelling.
"""

from __future__ import annotations

import pytest

from omnidoc.core.config import ChunkingSettings, OmniDocConfig
from omnidoc.core.document import ConversionStatus, Document, DocumentResult
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.pipeline import ProcessingPipeline

# ── A: re-chunk after LLM enhance ───────────────────────────────

_LLM_CFG = {"enabled": True, "base_url": "x", "api_key": "k", "model": "m"}


class _CaptionEnhancer:
    """Rewrites the markdown like the real LlmEnhancer (mirrored into document)."""

    def enhance(self, result, cfg):
        result.markdown = result.markdown + "\n\n> LLM caption"
        result.document = Document(
            text=result.markdown,
            elements=result.document.elements,
            metadata=result.document.metadata,
        )
        return result


def _factory(second):
    """First call: real chunker (chunk stage). Later calls: ``second``."""
    calls = {"n": 0}

    def factory(strategy):
        calls["n"] += 1
        return get_chunker(strategy) if calls["n"] == 1 else second

    return factory


class _Raising:
    def chunk(self, document, config):
        raise RuntimeError("boom")


class _Empty:
    def chunk(self, document, config):
        return []


def _run(second):
    result = DocumentResult(
        source="a.md", markdown="# T\n\nbody text", document=Document(text="# T\n\nbody text")
    )
    pipeline = ProcessingPipeline(enhancer=_CaptionEnhancer(), chunker_factory=_factory(second))
    return pipeline.run(
        result, {"chunking": {"enabled": True, "strategy": "markdown"}, "llm": _LLM_CFG}
    )


def test_a_rechunk_raises_clears_stale_chunks_and_degrades():
    result = _run(_Raising())
    assert "LLM caption" in result.markdown
    assert result.chunks == []  # no pre-enrichment chunks left behind
    assert result.status == ConversionStatus.DEGRADED
    assert result.rag_failed is True
    assert not result.success
    assert any("re-chunk after LLM enhance" in w and "boom" in w for w in result.warnings)


def test_a_rechunk_returns_nothing_degrades():
    result = _run(_Empty())
    assert result.chunks == []
    assert result.status == ConversionStatus.DEGRADED
    assert result.rag_failed is True
    assert any("produced 0 chunks" in w for w in result.warnings)


def test_a_rechunk_success_still_ok():
    result = _run(get_chunker("markdown"))
    assert result.status == ConversionStatus.OK
    assert result.rag_failed is False
    assert any("LLM caption" in c.text for c in result.chunks)


def test_a_rechunk_failure_does_not_override_error_or_degraded():
    result = DocumentResult(
        source="a.md",
        markdown="body",
        document=Document(text="body"),
        status=ConversionStatus.DEGRADED,
    )
    result.chunks = ["stale"]
    ProcessingPipeline(chunker_factory=lambda s: _Raising())._rechunk_if_stale(
        result, {"chunking": {"enabled": True}}
    )
    assert result.status == ConversionStatus.DEGRADED
    assert result.chunks == []


# ── B: strategy alias canonicalised ─────────────────────────────


@pytest.mark.parametrize(
    "alias,canonical",
    [("md", "markdown"), ("MD", "markdown"), ("Markdown", "markdown"),
     ("fixed_size", "fixed"), ("FIXED", "fixed"), ("Token", "token"), ("SENTENCE", "sentence")],
)
def test_b_alias_canonical_on_construct_and_assign(alias, canonical):
    assert ChunkingSettings(enabled=True, strategy=alias).strategy == canonical
    settings = ChunkingSettings(enabled=True)
    settings.strategy = alias
    assert settings.strategy == canonical
    assert settings.validate_issues() == []


def test_b_dumped_config_reloads():
    cfg = OmniDocConfig()
    cfg.chunking.enabled = True
    cfg.chunking.strategy = "md"
    assert OmniDocConfig.model_validate(cfg.model_dump()).chunking.strategy == "markdown"
    assert OmniDocConfig.model_validate_json(cfg.model_dump_json()).chunking.strategy == "markdown"
    assert cfg.to_engine_kwargs()["chunking"]["strategy"] == "markdown"
    # An older saved config that still says "md" loads too.
    assert OmniDocConfig.model_validate({"chunking": {"strategy": "md"}}).chunking.strategy == "markdown"


def test_b_unknown_strategy_behaviour_unchanged():
    with pytest.raises(Exception):
        ChunkingSettings(strategy="bogus")
    settings = ChunkingSettings(enabled=True)
    settings.strategy = "bogus"  # assignment does not raise (CLI reports it)
    assert settings.strategy == "bogus"
    assert settings.validate_issues()


def test_b_cli_and_webui_build_config_store_canonical():
    from omnidoc.ui import cli

    cfg = cli._build_config(
        "md", False, True, True, True, "MD", 512, 64, 0, True, False, "", "", "", ""
    )
    assert cfg.chunking.strategy == "markdown"
    webui = pytest.importorskip("omnidoc.ui.webui")
    cfg = webui._build_config(
        "md", False, True, True, True, "md", 512, 64, 0, True, False, "", "", "", ""
    )
    assert cfg.chunking.strategy == "markdown"
    assert webui._validate_chunking(True, "MD", 512, 64, 0) is None
