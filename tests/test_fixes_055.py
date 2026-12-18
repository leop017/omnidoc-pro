"""Regression tests for the v0.5.5 audit fixes (C1, C2, C3, M1)."""

import pytest

from omnidoc.processors.cleaners.word_md import WordMdCleaner

RULES = {"cleaning_rules": {"remove_empty_lines": True, "normalize_spaces": True,
                            "remove_duplicate_headers": True, "remove_page_numbers": True}}


def test_whitespace_only_blank_lines_collapse():
    out = WordMdCleaner().clean("Intro\n    \n    \n    \nNext", RULES)
    assert out == "Intro\n\nNext"


def test_whitespace_blank_collapse_is_idempotent():
    c = WordMdCleaner()
    once = c.clean("Intro\n     \n\t\t\t\t\n    \nNext", RULES)
    assert c.clean(once, RULES) == once


def test_blank_lines_inside_fence_kept():
    src = "Text\n\n```python\n\n\n    \nx = 1\n\n\n```\n\nEnd"
    out = WordMdCleaner().clean(src, RULES)
    assert "```python\n\n\n\nx = 1\n\n\n```" in out


def test_blank_lines_inside_unclosed_fence_kept():
    out = WordMdCleaner().clean("Text\n\n```\na\n    \n    \n", RULES)
    assert out.startswith("Text\n\n```\na\n\n\n")


def test_xhtml_exempt_from_duplicate_line_removal():
    from omnidoc.processors import pipeline

    assert ".xhtml" in pipeline._TABLE_FORMATS


@pytest.mark.parametrize("src,fmt", [
    ("https://example.com/docs/report.pdf", "pdf"),
    ("https://example.com/wiki/page", "url"),
    ("https://example.com", "url"),
    ("https://example.com/a.b/page?x=1.txt", "url"),
    ("/tmp/a.DOCX", "docx"),
])
def test_interface_source_format(src, fmt):
    from omnidoc.core.interfaces import _source_format

    assert _source_format(src) == fmt


@pytest.mark.parametrize("url", ["ftp://example.com/a.pdf", "file:///etc/hostname"])
def test_convert_non_http_scheme_message(url):
    from omnidoc.engines.markitdown_engine import MarkItDownEngine

    with pytest.raises(PermissionError) as ei:
        MarkItDownEngine().convert(url, {})
    assert "SSRF" not in str(ei.value)
    assert "http" in str(ei.value)
