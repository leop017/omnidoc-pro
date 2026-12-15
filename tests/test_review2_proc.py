"""Regression tests for the second processors / core review round.

F2  pipe-less GFM table rows and blockquoted table rows survive
    ``remove_duplicate_headers``; pipes in prose do not protect a line.
F1  the Markdown chunker closes a fence only on a line with no info string.
F3  ``safe_download_stem`` prefixes Windows reserved device names with ``_``.
"""

import pytest

from omnidoc.core.document import safe_download_name, safe_download_stem
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.chunkers.markdown import _fenced_ranges
from omnidoc.processors.cleaners.word_md import WordMdCleaner

DEDUPE = {"remove_duplicate_headers": True}
ALL_RULES = {
    "remove_page_numbers": True,
    "remove_empty_lines": True,
    "normalize_spaces": True,
    "remove_duplicate_headers": True,
}


def _clean(text: str, rules: dict | None = None) -> str:
    return WordMdCleaner().clean(text, {"cleaning_rules": rules or DEDUPE})


# ── F2: table rows without a leading pipe / inside a blockquote ──

class TestTableDedupeRound2:

    def test_pipeless_table_duplicate_row_kept(self):
        md = "a | b\n--- | ---\n1 | 2\n1 | 2\n3 | 4\n"
        assert _clean(md) == md
        assert _clean(md, ALL_RULES).count("1 | 2") == 2

    def test_aligned_delimiter_pipeless_table(self):
        md = "Qty | Item\n:--- | ---:\nx | y\nx | y\n"
        assert _clean(md) == md

    def test_blockquoted_table_duplicate_kept(self):
        md = "> | a |\n> |---|\n> | 1 |\n> | 1 |"
        assert _clean(md) == md
        assert _clean(md, ALL_RULES).count("> | 1 |") == 2

    def test_blockquoted_pipeless_table_duplicate_kept(self):
        md = "> a | b\n> --- | ---\n> 1 | 2\n> 1 | 2"
        assert _clean(md) == md

    def test_plain_duplicate_line_still_removed(self):
        assert _clean("Header\nHeader\nbody\n") == "Header\nbody\n"

    def test_prose_with_pipe_outside_table_still_deduped(self):
        assert _clean("intro\nA | B\nA | B\nend\n") == "intro\nA | B\nend\n"

    def test_table_block_ends_at_line_without_pipe(self):
        md = "a | b\n--- | ---\n1 | 2\n\nx | y\nx | y\n"
        assert _clean(md) == "a | b\n--- | ---\n1 | 2\n\nx | y\n"

    def test_fenced_delimiter_does_not_start_table(self):
        md = "```\n--- | ---\n```\nx | y\nx | y\n"
        assert _clean(md) == "```\n--- | ---\n```\nx | y\n"


# ── F1: chunker fence closer must not carry an info string ──────

class TestChunkerFenceCloser:

    TEXT = "# A\n```\n# not heading\n```py\n# also not heading\n```\nbody\n"

    def test_info_string_line_does_not_close(self):
        assert _fenced_ranges(self.TEXT) == [(4, self.TEXT.index("```\nbody") + 3)]

    def test_no_fake_heading_after_info_string_line(self):
        chunks = get_chunker("markdown").chunk(self.TEXT, {})
        assert [c.metadata.get("header") for c in chunks] == ["A"]
        assert "".join(c.text for c in chunks) == self.TEXT

    @pytest.mark.parametrize("closer", ["```", "```  ", "````", "```\r"])
    def test_bare_closer_still_closes(self, closer):
        text = f"```\ncode\n{closer}\n# H\nbody\n"
        headers = [c.metadata.get("header") for c in get_chunker("markdown").chunk(text, {})]
        assert "H" in headers


# ── F3: Windows reserved device names ───────────────────────────

class TestReservedStems:

    @pytest.mark.parametrize(
        "src,expected",
        [
            ("C:\\docs\\con.docx", "_con"),
            ("/x/NUL.pdf", "_NUL"),
            ("/x/COM1.docx", "_COM1"),
            ("lpt1.txt", "_lpt1"),
            ("/x/aux.tar.gz", "_aux.tar"),
            ("/x/Prn.md", "_Prn"),
            ("/x/LPT9.docx", "_LPT9"),
        ],
    )
    def test_reserved_prefixed(self, src, expected):
        assert safe_download_stem(src) == expected
        assert safe_download_name(src) == expected + ".md"

    @pytest.mark.parametrize(
        "src,expected",
        [
            ("/x/console.docx", "console"),
            ("/x/com10.docx", "com10"),
            ("/x/COM0.docx", "COM0"),
            ("/x/lpt.docx", "lpt"),
            ("/x/conn.tar.gz", "conn.tar"),
            ("/x/my_con.docx", "my_con"),
            ("https://example.com/con", "example.com_con"),
            ("/x/report.docx", "report"),
        ],
    )
    def test_other_names_unchanged(self, src, expected):
        assert safe_download_stem(src) == expected

    def test_long_reserved_stem_keeps_prefix_and_cap(self):
        stem = safe_download_stem("/x/con." + "a" * 300 + ".docx")
        assert stem.startswith("_con.")
        assert len(stem.encode("utf-8")) <= 200
