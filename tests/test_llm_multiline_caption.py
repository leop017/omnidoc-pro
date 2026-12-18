"""A multi-line LLM image description stays inside its caption quote."""

from omnidoc.ai.llm_service import _apply_descriptions


def test_single_line_caption_unchanged():
    md = "# T\n\n![](a.png)\n\nText"
    assert _apply_descriptions(md, ["A cat"]) == "# T\n\n![](a.png)\n\n> 🖼️ 图片描述：A cat\n\nText"


def test_multiline_caption_is_fully_quoted():
    md = "# T\n\n![](a.png)\n\n## Next\n\nBody"
    desc = "A bar chart.\n\n## Key points\n\n- Q1: 10\n- Q2: 12"
    out = _apply_descriptions(md, [desc])
    assert out == (
        "# T\n\n![](a.png)\n\n"
        "> 🖼️ 图片描述：A bar chart.\n>\n> ## Key points\n>\n> - Q1: 10\n> - Q2: 12\n\n"
        "## Next\n\nBody"
    )


def test_multiline_caption_does_not_add_markdown_sections():
    from omnidoc.core.document import Document
    from omnidoc.processors.chunkers.markdown import MarkdownChunker

    md = "# T\n\n![](a.png)\n\n## Next\n\nBody"
    out = _apply_descriptions(md, ["Chart.\n\n## Key points\n\n```\nx = 1\n"])
    chunks = MarkdownChunker().chunk(Document(text=out), {"chunk_size": 512})
    headers = [c.metadata.get("header") for c in chunks]
    assert "Key points" not in headers
    assert "Next" in headers
