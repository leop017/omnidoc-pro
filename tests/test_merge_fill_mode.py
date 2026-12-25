"""``merge_fill``: numbers stay in the master cell by default; backslash
before ``<`` and intraword underscores (user patch for 0.6.0)."""

from __future__ import annotations

import re

import pytest


def _rows(md: str) -> list[list[str]]:
    out = []
    for line in md.split("\n"):
        if line.startswith("|") and "---" not in line:
            out.append([c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]])
    return [r for r in out if any(r)]


def _xlsx(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["部门", "项目", "金额"])
    ws.append(["销售", "A", 100])
    ws.append([None, "B", 200])
    ws.append(["合计", None, 300])
    ws.append(["小计", "1,234.50", None])
    ws.merge_cells("A2:A3")
    ws.merge_cells("A4:B4")
    ws.merge_cells("B5:C5")
    p = tmp_path / "n.xlsx"
    wb.save(p)
    return p


@pytest.mark.parametrize(
    "mode, expected",
    [
        ("text", [["销售", "B", "200"], ["合计", "合计", "300"], ["小计", "1,234.50", ""]]),
        ("all", [["销售", "B", "200"], ["合计", "合计", "300"], ["小计", "1,234.50", "1,234.50"]]),
        ("none", [["", "B", "200"], ["合计", "", "300"], ["小计", "1,234.50", ""]]),
    ],
)
def test_excel_merge_fill_modes(tmp_path, mode, expected):
    from omnidoc.engines.deep import ExcelBuilder

    md = ExcelBuilder(merge_fill=mode).build(str(_xlsx(tmp_path)), "md", True)["sheets"][0]["content"]
    assert _rows(md)[2:] == expected


def _docx(tmp_path):
    from docx import Document

    d = Document()
    t = d.add_table(rows=3, cols=3)
    for i, row in enumerate([["部门", "项目", "金额"], ["销售", "A", "¥1,000"], ["", "B", ""]]):
        for j, v in enumerate(row):
            t.cell(i, j).text = v
    t.cell(1, 0).merge(t.cell(2, 0)).text = "销售"
    t.cell(1, 2).merge(t.cell(2, 2)).text = "¥1,000"
    p = tmp_path / "n.docx"
    d.save(p)
    return p


@pytest.mark.parametrize(
    "mode, last",
    [("text", ["销售", "B", ""]), ("all", ["销售", "B", "¥1,000"]), ("none", ["", "B", ""])],
)
def test_word_merge_fill_modes(tmp_path, mode, last):
    from omnidoc.engines.deep import WordBuilder

    md = WordBuilder(merge_fill=mode).build(str(_docx(tmp_path)), "md", True)["content"]
    assert _rows(md)[-1] == last


def test_engine_default_and_config(tmp_path):
    from omnidoc.core.config import OmniDocConfig
    from omnidoc.engines.deep_engine import DeepEngine

    assert OmniDocConfig().to_engine_kwargs()["merge_fill"] == "text"
    assert OmniDocConfig(merge_fill="ALL").merge_fill == "all"
    with pytest.raises(ValueError):
        OmniDocConfig(merge_fill="x")
    md = DeepEngine().convert(str(_docx(tmp_path)), {"output_fmt": "md"})
    assert "| 销售 | B | |" in md
    md = DeepEngine().convert(str(_docx(tmp_path)), {"output_fmt": "md", "merge_fill": "all"})
    assert "| 销售 | B | ¥1,000 |" in md


def test_webui_build_config_merge_fill():
    webui = pytest.importorskip("omnidoc.ui.webui")
    args = ("md", False, True, True, False, "fixed", 512, 64, 0, True, False, "", "", "", "")
    assert webui._build_config(*args).merge_fill == "text"
    assert webui._build_config(*args, merge_fill="ALL").merge_fill == "all"


def test_cli_rejects_bad_merge_fill(tmp_path):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    res = CliRunner().invoke(cli.app, ["convert", str(_xlsx(tmp_path)), "--merge-fill", "x"])
    assert res.exit_code == 2


@pytest.mark.parametrize(
    "text, numeric",
    [
        ("1234", True), ("-1,234.50", True), ("12%", True), ("¥1,000", True),
        ("(500)", True), ("1e-05", True), ("（200）", True),
        ("RMB 1,000", True), ("US$5", True), ("HK$ 5", True), ("1,000元", True),
        ("5万元", True), ("1,000 USD", True), ("RMB 1,000 元", True),
        ("2026-12-21", False), ("A1", False), ("合计", False), ("-", False), ("", False),
        ("RMB", False), ("元", False), ("2025年", False), ("合计 100元", False),
        ("rmb 100", True), ("人民币1000", True), ("(RMB 500)", True),
        ("（人民币500元）", True), ("500美元", True), ("3亿港元", True),
        ("1,000 欧元", True), ("100万日元", True),
        ("美元", False), ("人民币", False), ("单元", False), ("第3单元", False),
        ("( RMB )", False), ("100元/月", False), ("3元5角", False),
    ],
)
def test_looks_numeric(text, numeric):
    from omnidoc.engines.deep._utils import looks_numeric

    assert looks_numeric(text) is numeric


def test_backslash_before_lt_stays_literal():
    markdown_it = pytest.importorskip("markdown_it")
    from omnidoc.engines.deep._utils import escape_html_like

    md = markdown_it.MarkdownIt("commonmark")
    assert escape_html_like("\\<b>x") == "\\\\\\<b>x"
    assert md.renderInline(escape_html_like("\\<b>x")) == "\\&lt;b&gt;x"
    assert "<b>" not in md.renderInline(escape_html_like("a\\\\<b>y"))


def test_word_intraword_underscore_unescaped(tmp_path):
    from docx import Document

    from omnidoc.engines.deep import WordBuilder

    d = Document()
    d.add_paragraph("PO_2026_0115 和 snake_case 以及 _边界_")
    p = tmp_path / "u.docx"
    d.save(p)
    md = WordBuilder().build(str(p), "md", True)["content"]
    assert "PO_2026_0115 和 snake_case 以及 \\_边界\\_" in md


def test_signed_currency_code_is_numeric():
    from omnidoc.engines.deep._utils import looks_numeric

    for text in ("-RMB 500", "-US$500", "+CNY 5", "-人民币500元"):
        assert looks_numeric(text), text
    assert not looks_numeric("- 条款1")
