"""Regression tests for the processors / core review fixes.

P1  duplicate Markdown table rows survive ``remove_duplicate_headers``.
P2  CommonMark fence pairing in the cleaner's code mask.
P3  ``safe_download_stem`` keeps final file names within 255 bytes.
P5  U+3000 inside code is preserved by ``normalize_spaces``.
P6  a bare ``#`` line is an empty heading, not a heading for the next line.
"""

from pathlib import Path
import os
import sys

import pytest

from omnidoc.core.document import Document, safe_download_name, safe_download_stem
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.cleaners.word_md import WordMdCleaner

ALL_RULES = {
    "remove_page_numbers": True,
    "remove_empty_lines": True,
    "normalize_spaces": True,
    "remove_duplicate_headers": True,
}


def _clean(text: str, rules: dict | None = None) -> str:
    return WordMdCleaner().clean(text, {"cleaning_rules": rules or ALL_RULES})


# ── P1 ─────────────────────────────────────────────────────────

class TestTableRowDedupe:

    def test_duplicate_table_row_kept(self):
        md = "| Qty | Item |\n|---|---|\n| 1 | Bolt |\n| 1 | Bolt |\n| 2 | Nut |\n"
        out = _clean(md, {"remove_duplicate_headers": True})
        assert out.count("| 1 | Bolt |") == 2

    def test_plain_duplicate_line_still_deduped(self):
        out = _clean("Header\nHeader\nbody\n", {"remove_duplicate_headers": True})
        assert out.count("Header") == 1
        assert "body" in out


# ── P2 ─────────────────────────────────────────────────────────

class TestFencePairing:

    def test_tilde_fence_inside_backtick_block_is_content(self):
        t = "```bash\ncat <<EOF\n~~~\nEOF\n[3]\nfoo   bar\n```\n"
        out = _clean(t)
        # still inside the ``` block: page-number line and spacing untouched
        assert "[3]" in out
        assert "foo   bar" in out
        assert WordMdCleaner()._code_mask(t.split("\n"))[:7] == [True] * 7

    def test_shorter_inner_fence_does_not_close(self):
        t = "````md\n```py\nPage 2\n```\na  =  b\n````\nafter  text\n"
        out = _clean(t)
        assert "Page 2" in out
        assert "a  =  b" in out
        # the real closer closed the block: text after it is normalised
        assert "after text" in out

    def test_closer_with_info_string_does_not_close(self):
        t = "```\ncode\n```python\nPage 2\n```\nPage 3\n"
        out = _clean(t)
        assert "Page 2" in out      # still code
        assert "Page 3" not in out  # after the real closer: removed

    def test_plain_fence_pair_unchanged(self):
        t = "```\nPage 2\n```\nPage 3\n"
        out = _clean(t)
        assert "Page 2" in out
        assert "Page 3" not in out


# ── P5 ─────────────────────────────────────────────────────────

class TestFullwidthSpaceInCode:

    def test_u3000_kept_in_fenced_code(self):
        t = "```python\ns = 'a\u3000b'\n```\n"
        out = _clean(t, {"normalize_spaces": True})
        assert "'a\u3000b'" in out

    def test_u3000_kept_in_indented_code(self):
        out = _clean("    s = 'a\u3000b'\n", {"normalize_spaces": True})
        assert "\u3000" in out

    def test_u3000_replaced_outside_code(self):
        out = _clean("你好\u3000世界\n", {"normalize_spaces": True})
        assert "\u3000" not in out
        assert "你好 世界" in out


# ── P6 ─────────────────────────────────────────────────────────

class TestBareHeading:

    def test_bare_hash_does_not_swallow_next_line(self):
        chunks = get_chunker("markdown").chunk(
            Document(text="Intro\n#\n\nThis paragraph is body text.\n"), {}
        )
        headers = [c.metadata.get("header") for c in chunks]
        assert "This paragraph is body text." not in headers
        assert any("This paragraph is body text." in c.text for c in chunks)

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("# Title\nbody\n", "Title"),
            ("## Sub  \nbody\n", "Sub"),
            ("###\tTabbed\nbody\n", "Tabbed"),
            ("#\u3000标题\nbody\n", "标题"),
        ],
    )
    def test_normal_headings_unchanged(self, text, expected):
        chunks = get_chunker("markdown").chunk(Document(text=text), {})
        assert any(c.metadata.get("header") == expected for c in chunks)
        for c in chunks:
            assert text[c.start_index:c.end_index] == c.text


# ── P3 ─────────────────────────────────────────────────────────

class TestLongDownloadNames:

    LONG_CJK = "/tmp/" + "项目年度总结报告" * 10 + "版.docx"
    LONG_URL = "https://news.example.com/" + "/".join(["section-with-a-long-slug-name"] * 9) + "/article"

    @pytest.mark.parametrize("src", [LONG_CJK, LONG_URL])
    @pytest.mark.skipif(
        sys.platform == "win32" and not os.environ.get("PYTHON_LONGPATH"),
        reason="Windows MAX_PATH (260); set PYTHON_LONGPATH=1 to test",
    )
    def test_long_name_fits_255_bytes(self, src, tmp_path: Path):
        stem = safe_download_stem(src)
        assert len(stem.encode("utf-8")) <= 200
        # worst-case suffixes used by the CLI / WebUI
        for name in (f"{stem}.md", f"{stem}_9999.chunks.jsonl", safe_download_name(src, "chunks.jsonl")):
            assert len(name.encode("utf-8")) <= 255
            (tmp_path / name).write_text("x", encoding="utf-8")

    def test_distinct_long_names_differ(self):
        a = safe_download_stem("/tmp/" + "报告" * 60 + "A.docx")
        b = safe_download_stem("/tmp/" + "报告" * 60 + "B.docx")
        assert a != b

    def test_cut_on_char_boundary(self):
        stem = safe_download_stem(self.LONG_CJK)
        stem.encode("utf-8").decode("utf-8")  # valid UTF-8, no split char
        assert stem.startswith("项目年度总结报告")

    @pytest.mark.parametrize(
        "src,expected",
        [
            ("/tmp/report.docx", "report"),
            ("https://example.com/docs/a.html", "example.com_docs_a"),
            ("/tmp/" + "a" * 200 + ".docx", "a" * 200),
        ],
    )
    def test_short_names_unchanged(self, src, expected):
        assert safe_download_stem(src) == expected


# ── end-to-end: duplicate table rows through the real pipeline ──

ROWS = [("Qty", "Item"), ("1", "Bolt"), ("1", "Bolt"), ("2", "Nut")]


def _cfg(enhanced_md: bool = False):
    from omnidoc.core.config import OmniDocConfig

    cfg = OmniDocConfig.default()
    for k in ALL_RULES:
        setattr(cfg.cleaning, k, True)
    cfg.enhanced_md = enhanced_md
    return cfg


class TestE2EDuplicateTableRows:

    def test_pptx_table_keeps_duplicate_rows(self, tmp_path: Path):
        pptx = pytest.importorskip("pptx")
        from pptx.util import Inches

        from omnidoc.controller import ConversionController

        prs = pptx.Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        table = slide.shapes.add_table(4, 2, Inches(1), Inches(1), Inches(4), Inches(2)).table
        for i, row in enumerate(ROWS):
            for j, v in enumerate(row):
                table.cell(i, j).text = v
        path = tmp_path / "order.pptx"
        prs.save(path)

        result = ConversionController().convert(str(path), _cfg())
        assert result.success
        assert result.markdown.count("| 1 | Bolt |") == 2

    def test_docx_enhanced_md_table_keeps_duplicate_rows(self, tmp_path: Path):
        from docx import Document as DocxDocument

        from omnidoc.controller import ConversionController

        doc = DocxDocument()
        table = doc.add_table(rows=4, cols=2)
        for i, row in enumerate(ROWS):
            for j, v in enumerate(row):
                table.cell(i, j).text = v
        path = tmp_path / "order.docx"
        doc.save(path)

        result = ConversionController().convert(str(path), _cfg(enhanced_md=True))
        assert result.success
        assert result.engine == "deep"
        assert result.markdown.count("| 1 | Bolt |") == 2
