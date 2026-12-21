"""Enhanced Markdown repeats a merged cell's value in every cell it covers.

A Markdown table has no rowspan/colspan, and a RAG chunk often holds a few
rows of it, so each row must carry its own group value. Excel enhanced md
did this until 0.3.3; Word enhanced md now does the same. Standard md and
html/json output are unchanged.
"""

from __future__ import annotations

import re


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
    ws.append(["部门", "姓名", "分数"])
    ws.append(["销售", "张三", 1])
    ws.append([None, "李四", 2])
    ws.append([None, "王五", 3])
    ws.append(["研发", "赵六", 4])
    ws.append(["合计", None, 10])
    ws.merge_cells("A2:A4")
    ws.merge_cells("A6:B6")
    p = tmp_path / "m.xlsx"
    wb.save(p)
    return p


def test_excel_enhanced_md_fills_vertical_and_horizontal(tmp_path):
    from omnidoc.engines.deep import ExcelBuilder

    md = ExcelBuilder().build(str(_xlsx(tmp_path)), "md", True)["sheets"][0]["content"]
    assert _rows(md) == [
        ["部门", "姓名", "分数"],
        ["销售", "张三", "1"],
        ["销售", "李四", "2"],
        ["销售", "王五", "3"],
        ["研发", "赵六", "4"],
        ["合计", "合计", "10"],
    ]


def test_excel_standard_md_and_html_unchanged(tmp_path):
    from omnidoc.engines.deep import ExcelBuilder

    p = _xlsx(tmp_path)
    md = ExcelBuilder().build(str(p), "md", False)["sheets"][0]["content"]
    assert _rows(md)[2] == ["", "李四", "2"]
    html = ExcelBuilder().build(str(p), "html")["sheets"][0]["content"]
    assert html.count("销售") == 1
    assert 'rowspan="3"' in html


def test_excel_fill_escapes_master_value(tmp_path):
    from openpyxl import Workbook

    from omnidoc.engines.deep import ExcelBuilder

    wb = Workbook()
    ws = wb.active
    ws.append(["k", "v"])
    ws.append(["a|b <x>", 1])
    ws.append([None, 2])
    ws.merge_cells("A2:A3")
    p = tmp_path / "e.xlsx"
    wb.save(p)
    md = ExcelBuilder().build(str(p), "md", True)["sheets"][0]["content"]
    body = [ln for ln in md.splitlines() if ln.startswith("|")][2:]
    assert body[0].split(" | ")[0] == body[1].split(" | ")[0]
    assert "a\\|b" in body[1]


def test_word_enhanced_md_fills_vertical_and_horizontal(tmp_path):
    from docx import Document

    from omnidoc.engines.deep import WordBuilder

    d = Document()
    t = d.add_table(rows=3, cols=3)
    for i, row in enumerate([["H", "", "C"], ["a", "b", "c"], ["x", "y", "z"]]):
        for j, v in enumerate(row):
            t.cell(i, j).text = v
    t.cell(0, 0).merge(t.cell(0, 1)).text = "H"
    t.cell(1, 0).merge(t.cell(2, 1)).text = "AB"
    p = tmp_path / "w.docx"
    d.save(p)
    md = WordBuilder().build(str(p), "md", True)["content"]
    assert _rows(md) == [["H", "H", "C"], ["AB", "AB", "c"], ["AB", "AB", "z"]]


def test_word_fill_skips_images_and_nested_tables():
    from omnidoc.engines.deep._word import _expand_rowspans

    html = (
        '<table><tr><td rowspan="2"><p>G</p><img src="data:image/png;base64,AAAA"/>'
        "<table><tr><td>n</td></tr></table></td><td>a</td></tr>"
        "<tr><td>b</td></tr></table>"
    )
    out = _expand_rowspans(html)
    assert out.count("base64,AAAA") == 1
    assert out.count("<p>G</p>") == 2
    assert out.count("<td>n</td>") == 1


def test_word_standard_md_untouched_without_spans():
    from omnidoc.engines.deep._word import _expand_rowspans

    html = "<table><tr><td>a</td></tr></table>"
    assert _expand_rowspans(html) is html


def test_word_enhanced_md_first_row_is_header_not_blank(tmp_path):
    from docx import Document

    from omnidoc.engines.deep import WordBuilder

    d = Document()
    t = d.add_table(rows=2, cols=2)
    for i, row in enumerate([["k", "v"], ["a", "1"]]):
        for j, v in enumerate(row):
            t.cell(i, j).text = v
    p = tmp_path / "h.docx"
    d.save(p)
    md = WordBuilder().build(str(p), "md", True)["content"]
    lines = [ln for ln in md.splitlines() if ln.startswith("|")]
    assert lines == ["| k | v |", "| --- | --- |", "| a | 1 |"]


def test_promote_header_row_keeps_existing_header_and_plain_html():
    from omnidoc.engines.deep._word import _promote_header_row

    with_th = "<table><tr><th>k</th></tr><tr><td>a</td></tr></table>"
    assert _promote_header_row(with_th) is with_th
    plain = "<p>no table</p>"
    assert _promote_header_row(plain) is plain
    nested = (
        "<table><tr><td>a<table><tr><td>n</td></tr></table></td></tr>"
        "<tr><td>b</td></tr></table>"
    )
    out = _promote_header_row(nested)
    assert out.count("<th>") == 2
    assert "<td>b</td>" in out


def test_normalize_tables_matches_two_step_markdown():
    import random

    from omnidoc.engines.deep._utils import html_to_md
    from omnidoc.engines.deep._word import (
        _expand_rowspans,
        _normalize_tables,
        _promote_header_row,
    )

    rng = random.Random(7)

    def cell():
        attrs = ""
        if rng.random() < 0.25:
            attrs += f' rowspan="{rng.randint(1, 4)}"'
        if rng.random() < 0.25:
            attrs += f' colspan="{rng.randint(1, 3)}"'
        tag = "th" if rng.random() < 0.1 else "td"
        inner = rng.choice(["x", "<p>a</p><p>b</p>", '<img src="i.png"/>', "a|b", ""])
        return f"<{tag}{attrs}>{inner}</{tag}>"

    for _ in range(500):
        rows = "".join(
            "<tr>" + "".join(cell() for _ in range(rng.randint(1, 4))) + "</tr>"
            for _ in range(rng.randint(1, 5))
        )
        html = f"<p>t</p><table>{rows}</table>"
        two_step = _promote_header_row(_expand_rowspans(html))
        assert html_to_md(_normalize_tables(html)) == html_to_md(two_step)
    plain = "<p>no table</p>"
    assert _normalize_tables(plain) is plain
