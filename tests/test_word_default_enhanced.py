"""Word Markdown defaults to the HTML builder; ``<tag``-like text is escaped.

OfficeDocBench v2.1 showed the old default (``mammoth.convert_to_markdown``)
writing every table cell as its own paragraph, and enhanced Markdown dropping
literal text such as ``<inline-image>`` as raw HTML.
"""

from __future__ import annotations

import pytest


def _docx(tmp_path):
    from docx import Document

    d = Document()
    d.add_paragraph("见 <inline-image> 和 a < b，代码 `<code>`")
    t = d.add_table(rows=2, cols=2)
    for i, row in enumerate([["k", "v"], ["<tag>", "1"]]):
        for j, v in enumerate(row):
            t.cell(i, j).text = v
    p = tmp_path / "w.docx"
    d.save(p)
    return p


def _md(path, **cfg):
    from omnidoc.engines.deep_engine import DeepEngine

    return DeepEngine().convert(str(path), {"output_fmt": "md", **cfg})


def test_word_default_keeps_tables(tmp_path):
    md = _md(_docx(tmp_path))
    assert "| k | v |" in md
    assert "| \\<tag> | 1 |" in md


def test_word_legacy_md_opt_out(tmp_path):
    md = _md(_docx(tmp_path), word_legacy_md=True)
    assert "| k |" not in md
    # --enhanced-md wins over the legacy switch
    md2 = _md(_docx(tmp_path), word_legacy_md=True, enhanced_md=True)
    assert "| k | v |" in md2


def test_word_text_html_like_escaped(tmp_path):
    md = _md(_docx(tmp_path))
    assert "见 \\<inline-image> 和 a < b，代码 `<code>`" in md


def test_config_and_cli_carry_word_legacy_md():
    from omnidoc.core.config import OmniDocConfig

    assert OmniDocConfig().to_engine_kwargs()["word_legacy_md"] is False
    assert OmniDocConfig(word_legacy_md=True).to_engine_kwargs()["word_legacy_md"] is True
    pytest.importorskip("typer")
    from omnidoc.ui.cli import _build_config

    args = ("md", False, True, True, False, "fixed", 512, 64, 0, True, False, "", "", "", "")
    assert _build_config(*args, word_legacy_md=True).word_legacy_md is True
    webui = pytest.importorskip("omnidoc.ui.webui")
    assert webui._build_config(*args).word_legacy_md is False
    assert webui._build_config(*args, word_legacy_md=True).word_legacy_md is True


@pytest.mark.parametrize(
    "text, expected",
    [
        ("<inline-image>", "\\<inline-image>"),
        ("</p> <!-- x --> <http://a.b>", "\\</p> \\<!-- x --> \\<http://a.b>"),
        ("a < b <= c <3", "a < b <= c <3"),
        ("`<code>` <b>", "`<code>` \\<b>"),
        ("plain", "plain"),
    ],
)
def test_escape_html_like(text, expected):
    from omnidoc.engines.deep._utils import escape_html_like

    assert escape_html_like(text) == expected


def test_excel_cell_html_like_escaped(tmp_path):
    from openpyxl import Workbook

    from omnidoc.engines.deep import ExcelBuilder

    wb = Workbook()
    wb.active.append(["h", "k"])
    wb.active.append(["<inline-image>", "a<b"])
    p = tmp_path / "e.xlsx"
    wb.save(p)
    for enhanced in (False, True):
        md = ExcelBuilder().build(str(p), "md", enhanced)["sheets"][0]["content"]
        assert "| \\<inline-image> | a\\<b |" in md
