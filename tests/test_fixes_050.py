"""Regression tests for three 0.5.0 fixes: Excel html thead, PDF vision errors, chunk export errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnidoc.core.document import ConversionStatus

# ── Excel -f html: header rows covered by a vertical merge stay in <thead> ──


def _two_level_header(tmp_path: Path) -> str:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["地区", "销售额", None])
    ws.append([None, "Q1", "Q2"])
    ws.append(["华东", 1, 2])
    ws.append(["华南", 3, 4])
    ws.merge_cells("A1:A2")
    ws.merge_cells("B1:C1")
    path = tmp_path / "hdr.xlsx"
    wb.save(str(path))
    return str(path)


def test_excel_html_thead_holds_rows_of_header_rowspan(tmp_path):
    from omnidoc.engines.deep._excel import ExcelBuilder

    html = ExcelBuilder().build(_two_level_header(tmp_path), "html")["sheets"][0]["content"]
    thead = html.split("<thead>")[1].split("</thead>")[0]
    tbody = html.split("<tbody>")[1].split("</tbody>")[0]
    assert 'rowspan="2"' in thead
    assert 'data-row="2"' in thead and "Q1" in thead
    assert 'data-row="2"' not in tbody
    assert "华东" in tbody and "华南" in tbody


def test_excel_html_without_header_rowspan_unchanged(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from omnidoc.engines.deep._excel import ExcelBuilder

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["k", "v"])
    ws.append(["a", 1])
    path = tmp_path / "plain.xlsx"
    wb.save(str(path))
    html = ExcelBuilder().build(str(path), "html")["sheets"][0]["content"]
    assert "<thead>\n<tr data-row=\"1\">" in html
    assert html.split("<thead>")[1].split("</thead>")[0].count("<tr") == 1


def test_excel_md_unaffected_by_header_rowspan(tmp_path):
    from omnidoc.engines.deep._excel import ExcelBuilder

    md = ExcelBuilder().build(_two_level_header(tmp_path), "md")["sheets"][0]["content"]
    assert "华东" in md and "| --- |" in md


# ── PDF vision: an exception keeps the text MarkItDown extracted ──


def test_pdf_vision_exception_keeps_text(monkeypatch, tmp_path):
    from omnidoc.ai import pdf_vision
    from omnidoc.engines import markitdown_engine as me

    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(me.MarkItDownEngine, "_convert", lambda self, s, c: "Hello text layer\n")
    monkeypatch.setattr(pdf_vision, "is_enabled", lambda s, c: True)

    def boom(*_a, **_k):
        raise RuntimeError("render failed sk-secret-123456")

    monkeypatch.setattr(pdf_vision, "apply_pdf_vision", boom)
    cfg = {"llm": {"api_key": "sk-secret-123456"}, "output_fmt": "md"}
    r = me.MarkItDownEngine().convert_document(str(pdf), cfg)
    assert r.status == ConversionStatus.OK
    assert r.markdown.startswith("Hello text layer")
    assert r.errors == []
    assert any("PDF 视觉转写失败" in w for w in r.warnings)
    assert not any("sk-secret-123456" in w for w in r.warnings)
    assert "pdf_vision" not in r.metadata


# ── CLI --export-chunks: one failed write does not abort the batch ──


def test_export_chunks_oserror_keeps_batch(tmp_path, monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.md").write_text("# T\n\n" + "内容。" * 50, encoding="utf-8")
    (tmp_path / "b.md").write_text("# U\n\n" + "文本。" * 50, encoding="utf-8")
    out = tmp_path / "out"
    (out / "a.chunks.jsonl").mkdir(parents=True)  # blocks the first export
    res = CliRunner().invoke(
        cli.app,
        ["convert", "a.md", "b.md", "--chunk", "--export-chunks", "--output-dir", str(out), "--json"],
    )
    assert res.exit_code == 1
    assert not isinstance(res.exception, OSError)
    assert (out / "b.chunks.jsonl").is_file()
    stdout = res.stdout if hasattr(res, "stdout") else res.output
    start = stdout.index("[")
    data = json.loads(stdout[start:])
    assert [d["success"] for d in data] == [True, True]


def test_excel_html_thead_follows_merge_starting_inside_header(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from omnidoc.engines.deep._excel import ExcelBuilder

    wb = openpyxl.Workbook()
    ws = wb.active
    for row in (["a", "b", "c"], [None, "x", 1], ["y", None, 2], ["z", "w", 3]):
        ws.append(row)
    ws.merge_cells("A1:A2")
    ws.merge_cells("B2:B3")
    path = tmp_path / "chain.xlsx"
    wb.save(str(path))
    html = ExcelBuilder().build(str(path), "html")["sheets"][0]["content"]
    thead = html.split("<thead>")[1].split("</thead>")[0]
    assert thead.count("<tr") == 3
