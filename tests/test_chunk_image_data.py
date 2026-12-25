"""Inline base64 image data stays out of chunks but stays in the Markdown."""

import re

import pytest

from omnidoc.core.document import Document, DocumentResult
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.image_data import chunk_without_image_data
from omnidoc.processors.pipeline import ProcessingPipeline

PAYLOAD = "QUJD" * 2000
IMG = f"![章](data:image/png;base64,{PAYLOAD})"
TEXT = f"  # 合同\n\n甲方应按期付款。 {IMG}\n\n## 附件\n\n乙方按期交货。{IMG}{IMG}\n\n结束。"


def _short(s):
    return s.replace(PAYLOAD, "...")


@pytest.mark.parametrize("strategy", ["fixed", "sentence", "markdown", "token"])
@pytest.mark.parametrize("size", [7, 20, 512])
def test_no_payload_and_offsets_point_into_original(strategy, size):
    cfg = {"chunk_size": size, "chunk_overlap": 3, "max_chunk_size": size}
    chunks = chunk_without_image_data(get_chunker(strategy), Document(text=TEXT), cfg)
    base = TEXT.strip() if strategy == "sentence" else TEXT
    assert chunks
    for c in chunks:
        assert "QUJD" not in c.text
        covered = base[c.start_index:c.end_index]
        # A cut inside a placeholder widens the span to the whole payload.
        assert c.text in _short(covered)


@pytest.mark.parametrize("strategy", ["fixed", "sentence", "markdown", "token"])
def test_text_without_image_data_is_unchanged(strategy):
    text = "# t\n\n普通段落。\n\n`data:image/png;base64,` 说明\n"
    cfg = {"chunk_size": 10, "chunk_overlap": 2}
    chunker = get_chunker(strategy)
    assert chunk_without_image_data(chunker, Document(text=text), cfg) == chunker.chunk(
        Document(text=text), cfg
    )


def test_html_src_is_shortened():
    text = f'<img src="data:image/jpeg;base64,{PAYLOAD}" />'
    chunks = chunk_without_image_data(get_chunker("fixed"), Document(text=text), {})
    assert [c.text for c in chunks] == ['<img src="data:image/jpeg;base64,..." />']


def test_pipeline_keeps_markdown_and_rechunks_after_enhance():
    class Caption:
        def enhance(self, result, config):
            assert PAYLOAD in result.markdown  # the enhancer still gets the image
            result.markdown += "\n\n> 图片描述：公章"
            result.document = Document(text=result.markdown)
            return result

    result = DocumentResult(source="a.docx", markdown=TEXT, document=Document(text=TEXT))
    config = {"chunking": {"enabled": True, "strategy": "fixed"}, "llm": {"enabled": True}}
    ProcessingPipeline(enhancer=Caption()).run(result, config)

    assert result.markdown.count(PAYLOAD) == 3
    joined = "".join(c.text for c in result.chunks)
    assert "公章" in joined
    assert not re.search("QUJD", joined)
    assert result.chunks[-1].end_index == len(result.markdown)


def test_escaped_plus_from_legacy_word_markdown():
    payload = "QUJD\\+RE/F" * 50
    text = f"前 ![](data:image/jpeg;base64,{payload}) 后"
    chunks = chunk_without_image_data(get_chunker("fixed"), Document(text=text), {})
    assert [c.text for c in chunks] == ["前 ![](data:image/jpeg;base64,...) 后"]
    assert (chunks[0].start_index, chunks[0].end_index) == (0, len(text))
