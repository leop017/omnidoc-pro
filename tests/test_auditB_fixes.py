"""Regression tests for audit B fixes (Word rowspan, Excel JSON one-row,
chartsheet in ``sheets``, URL ``;params``)."""

from __future__ import annotations

import http.server
import threading

import pytest


def _md_rows(md: str) -> list[list[str]]:
    import re

    out = []
    for line in md.split("\n"):
        if line.startswith("|") and "---" not in line:
            out.append([c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]])
    return out


def test_word_enhanced_md_vertical_merge_keeps_columns(tmp_path):
    from docx import Document

    from omnidoc.engines.deep import WordBuilder

    d = Document()
    t = d.add_table(rows=3, cols=3)
    t.cell(0, 0).merge(t.cell(1, 0))
    t.cell(0, 0).text = "G"
    for r, c, v in [(0, 1, "a"), (0, 2, "b"), (1, 1, "c"), (1, 2, "d"), (2, 0, "e"), (2, 1, "f"), (2, 2, "g")]:
        t.cell(r, c).text = v
    p = tmp_path / "m.docx"
    d.save(p)
    rows = _md_rows(WordBuilder().build(str(p), "md", True)["content"])
    rows = [r for r in rows if any(r)]
    assert rows == [["G", "a", "b"], ["G", "c", "d"], ["e", "f", "g"]]


def test_expand_rowspans_noop_without_rowspan():
    from omnidoc.engines.deep._word import _expand_rowspans

    html = "<table><tr><td>a</td><td>a2</td></tr><tr><td>b</td><td>c</td></tr></table><p>x</p>"
    assert _expand_rowspans(html) is html
    html2 = "<p>the word rowspan in text</p>"
    assert _expand_rowspans(html2) is html2


def test_expand_rowspans_trailing_and_colspan():
    from omnidoc.engines.deep._utils import html_to_md
    from omnidoc.engines.deep._word import _expand_rowspans

    html = (
        "<table><tr><td>a</td><td>b</td><td colspan=\"2\" rowspan=\"2\">M</td></tr>"
        "<tr><td>c</td><td>d</td></tr><tr><td>e</td><td>f</td><td>g</td><td>h</td></tr></table>"
    )
    rows = _md_rows(html_to_md(_expand_rowspans(html)))
    assert [r for r in rows if any(r)] == [["a", "b", "M", "M"], ["c", "d", "M", "M"], ["e", "f", "g", "h"]]


def test_excel_json_single_row_sheet_keeps_headers(tmp_path):
    from openpyxl import Workbook

    from omnidoc.engines.deep import ExcelBuilder

    wb = Workbook()
    wb.active.append(["Name", "Age", "City"])
    p = tmp_path / "one.xlsx"
    wb.save(p)
    content = ExcelBuilder().build(str(p), "json")["sheets"][0]["content"]
    assert content["metadata"]["headers"] == ["Name", "Age", "City"]
    assert content["metadata"]["total_columns"] == 3
    assert content["metadata"]["total_rows"] == 0
    assert content["data"] == []


def test_excel_sheets_naming_chartsheet_skips_it(tmp_path):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference

    from omnidoc.core.document import ConversionStatus
    from omnidoc.engines.deep_engine import DeepEngine

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    for r in [["k", "v"], ["a", 1]]:
        ws.append(r)
    cs = wb.create_chartsheet("Chart1")
    ch = BarChart()
    ch.add_data(Reference(ws, min_col=2, min_row=1, max_row=2), titles_from_data=True)
    cs.add_chart(ch)
    p = tmp_path / "c.xlsx"
    wb.save(p)
    r = DeepEngine().convert_document(str(p), {"output_fmt": "md", "sheets": ["Chart1", "Data"]})
    assert r.status == ConversionStatus.OK
    assert "| a | 1 |" in r.markdown
    assert any("Chart1" in w for w in r.warnings)


@pytest.mark.parametrize(
    "path",
    ["/page;jsessionid=ABC?x=1", "/a;v=1/b", "/plain?q=1", "/p;x"],
)
def test_fetch_via_ip_keeps_path_params(path):
    from omnidoc.engines import markitdown_engine as me

    seen: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)
            body = b"<html>ok</html>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        me._fetch_via_ip(f"http://example.test:{srv.server_port}{path}", "127.0.0.1", 5)
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen == [path]
