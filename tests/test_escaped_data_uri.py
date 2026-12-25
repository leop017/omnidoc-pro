"""Legacy Word Markdown escapes data URIs; LLM failures must stay readable."""

from omnidoc.ai.llm_service import _describeable_image_refs, _run_bounded, _to_data_uri
from omnidoc.core.document import Document
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.image_data import chunk_without_image_data


def test_escaped_mime_payload_stays_out_of_chunks():
    for mime in (r"x\-emf", r"x\-wmf", r"svg\+xml"):
        text = f"![](data:image/{mime};base64,{'A' * 5000})"
        chunks = chunk_without_image_data(
            get_chunker("fixed"), Document(text=text), {"chunk_size": 100, "chunk_overlap": 0}
        )
        assert len(chunks) == 1 and "AAAA" not in chunks[0].text


def test_to_data_uri_unescapes_only_base64():
    assert _to_data_uri(r"data:image/png;base64,ab\+c") == "data:image/png;base64,ab+c"
    svg = r"data:image/svg+xml;utf8,<svg><text>a\b</text></svg>"
    assert _to_data_uri(svg) == svg


def test_failure_message_keeps_the_reason():
    def boom(client, llm, url):
        raise ValueError("model has no vision")

    refs = _describeable_image_refs(f"![](data:image/png;base64,{'A' * 5000})")
    _, failures = _run_bounded(None, {"api_key": "k"}, refs, worker=boom)
    assert "model has no vision" in failures[0]
