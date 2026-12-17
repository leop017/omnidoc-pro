"""Regression tests for audit C fixes (processors / llm_service)."""

from __future__ import annotations

import dataclasses
import types

from omnidoc.ai import llm_service
from omnidoc.core.document import Document, DocumentResult
from omnidoc.core.interfaces import EnhancerInterface
from omnidoc.processors.chunkers.markdown import MarkdownChunker, _fenced_ranges
from omnidoc.processors.pipeline import ProcessingPipeline

LLM = {"enabled": True, "base_url": "http://x", "model": "m", "api_key": "k"}


class _FakeClient:
    def __init__(self):
        self.urls: list[str] = []
        outer = self

        class _Completions:
            @staticmethod
            def create(model, messages, timeout):
                outer.urls.append(messages[0]["content"][1]["image_url"]["url"])
                msg = types.SimpleNamespace(content="A CAT")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

        self.chat = types.SimpleNamespace(completions=_Completions())


# C1 ─ image syntax inside a fenced code block is not an image


def test_image_ref_inside_closed_fence_is_not_described(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(llm_service, "build_client", lambda llm: client)
    md = (
        "Intro\n\n![](https://ex.com/real.png)\n\n"
        "```markdown\n![](https://ex.com/example.png)\nmore code\n```\n\nEnd\n"
    )
    res = DocumentResult(source="https://ex.com/p", source_format="url", markdown=md,
                         document=Document(text=md))
    out = llm_service.LlmEnhancer().enhance(res, {"llm": LLM}).markdown
    assert client.urls == ["https://ex.com/real.png"]
    assert "```markdown\n![](https://ex.com/example.png)\nmore code\n```" in out
    assert out.count("图片描述") == 1


def test_image_ref_after_unclosed_fence_still_described():
    # An unclosed fence keeps the previous behaviour (refs after it are described).
    md = "```\n![](a.png)\n"
    assert llm_service._describeable_image_refs(md) == [("![](a.png)", "a.png")]
    assert "图片描述：D" in llm_service._apply_descriptions(md, ["D"])


def test_fenced_ranges_closed_only():
    text = "```\na\n```\n\n~~~\nb\n"
    assert _fenced_ranges(text) == [(0, 9), (11, len(text))]
    assert _fenced_ranges(text, closed_only=True) == [(0, 9)]


# C2 ─ pipeline adopts a new DocumentResult returned by the enhancer


class _CopyingEnhancer(EnhancerInterface):
    def enhance(self, result, config):
        md = result.markdown + "\n\n> caption"
        return dataclasses.replace(result, markdown=md, document=Document(text=md))


class _MetaEnhancer(EnhancerInterface):
    def enhance(self, result, config):
        return dataclasses.replace(result, metadata={"enriched": True}, chunks=[])


def _res(md="# Title\n\nbody"):
    return DocumentResult(source="a.md", source_format="md", markdown=md, document=Document(text=md))


def test_pipeline_keeps_new_result_when_chunking_off():
    out = ProcessingPipeline(enhancer=_CopyingEnhancer()).run(_res(), {"llm": {"enabled": True}})
    assert out.markdown.endswith("> caption")


def test_pipeline_keeps_new_result_and_chunks_when_text_unchanged():
    cfg = {"llm": {"enabled": True}, "chunking": {"enabled": True, "strategy": "markdown"}}
    out = ProcessingPipeline(enhancer=_MetaEnhancer()).run(_res(), cfg)
    assert out.metadata == {"enriched": True}
    assert [c.text for c in out.chunks] == ["# Title\n\nbody"]


# C3 ─ ATX closing sequence is not part of the header metadata


def test_markdown_header_strips_closing_hashes():
    doc = "## Setup ##\n\nbody\n\n# Intro #   \n\ntext\n\n# C#\n\nx\n\n# #\n\ny"
    chunks = MarkdownChunker().chunk(doc, {})
    assert [c.metadata["header"] for c in chunks] == ["Setup", "Intro", "C#", ""]
    assert all(doc[c.start_index:c.end_index] == c.text for c in chunks)
