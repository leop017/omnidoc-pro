"""Regression tests for the 0.3.19 audit (A1-A4)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from omnidoc import OmniDocConfig, get_controller
from omnidoc.core.document import ConversionStatus, DocumentResult
from omnidoc.processors.pipeline import default_pipeline

ROOT = Path(__file__).resolve().parents[1]


# ── A1: the Markdown cleaner must not rewrite Deep Engine html/json output ──


def _deep_result(text: str, fmt: str, engine: str = "deep") -> DocumentResult:
    r = DocumentResult(source="x.xlsx", source_format="xlsx", engine=engine)
    r.markdown = text
    return r


@pytest.mark.parametrize("fmt", ["html", "json"])
def test_a1_cleaner_skips_deep_html_json(fmt):
    text = '<td>see note\n[1]\nPage 3\nok</td>\n<td>x    y</td>'
    cfg = OmniDocConfig(output_fmt=fmt).to_engine_kwargs()
    r = default_pipeline().run(_deep_result(text, fmt), cfg)
    assert r.markdown == text


def test_a1_cleaner_still_runs_for_md_and_markitdown():
    text = "a    b\n\n\n\nPage 3\nc"
    for fmt, engine in (("md", "deep"), ("json", "markitdown"), ("html", "markitdown")):
        cfg = OmniDocConfig(output_fmt=fmt).to_engine_kwargs()
        r = default_pipeline().run(_deep_result(text, fmt, engine), cfg)
        assert r.markdown == "a b\n\nc", (fmt, engine)


def test_a1_xlsx_html_preview_matches_written_file(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws.append(["id", "note"])
    ws.append([1, "see note\n[1]\nOK"])
    ws.append([2, "x    y"])
    src = tmp_path / "cell.xlsx"
    wb.save(src)
    for fmt in ("html", "json"):
        out = tmp_path / fmt
        cfg = OmniDocConfig(output_fmt=fmt, output_dir=str(out))
        r = get_controller().convert(str(src), cfg)
        assert r.status == ConversionStatus.OK
        (path,) = r.output_paths
        assert r.markdown == Path(path).read_text(encoding="utf-8")
        if fmt == "html":
            assert "[1]" in r.markdown and "x    y" in r.markdown
        else:
            cells = json.loads(r.markdown)["data"]
            assert cells[0]["note_col2"] == "see note\n[1]\nOK"
            assert cells[1]["note_col2"] == "x    y"


def test_a1_docx_json_keeps_spaces(tmp_path):
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_paragraph("Code:   x  =  1")
    src = tmp_path / "sp.docx"
    d.save(src)
    r = get_controller().convert(str(src), OmniDocConfig(output_fmt="json"))
    assert "Code:   x  =  1" in json.loads(r.markdown)["content"]
    # md output is still cleaned as before
    r = get_controller().convert(str(src), OmniDocConfig(output_fmt="md"))
    assert "Code: x = 1" in r.markdown


# ── A2: a non-http(s) URL gets a scheme error, not an SSRF/private-IP one ──


@pytest.mark.parametrize("url", ["ftp://example.com/a.pdf", "file:///etc/passwd", "FTP://Example.com/x"])
def test_a2_non_http_scheme_message(url):
    from omnidoc.engines.markitdown_engine import MarkItDownEngine

    r = MarkItDownEngine().convert_document(url, {})
    assert r.status == ConversionStatus.ERROR
    assert not r.success
    assert r.errors and "仅支持 http:// 或 https://" in r.errors[0]
    assert r.errors[0].endswith(f"{url.split('://')[0].lower()}://")
    assert "SSRF" not in r.markdown and "内网" not in "".join(r.errors + r.warnings)


def test_a2_scheme_message_redacts_userinfo():
    from omnidoc.engines.markitdown_engine import MarkItDownEngine

    r = MarkItDownEngine().convert_document("ftp://u:s3cretPW@host/x", {})
    assert "s3cretPW" not in r.markdown + r.source + "".join(r.errors)


def test_a2_private_ip_block_unchanged():
    from omnidoc.engines.markitdown_engine import MarkItDownEngine

    r = MarkItDownEngine().convert_document("http://127.0.0.1/x", {})
    assert r.status == ConversionStatus.ERROR
    assert r.warnings == ["已阻止：该地址解析为内网 / 保留 IP（SSRF 防护）"]
    assert r.errors == []


# ── A3: WebUI reports rejected URL lines even when other sources convert ──


def test_a3_webui_reports_rejected_urls_with_valid_sources(tmp_path):
    pytest.importorskip("gradio")
    from omnidoc.ui.webui import _on_convert

    note = tmp_path / "note.md"
    note.write_text("hello world\n", encoding="utf-8")
    args = ["md", False, True, True, False, "fixed", 512, 64, 0, True, False, "", "", "", ""]
    md, status, count, downloads = _on_convert(
        [str(note)], "www.example.com/report.pdf\nftp://u:pw1234567@h/x", *args
    )
    assert "www.example.com/report.pdf" in md and "ftp://h/x" in md
    assert "pw1234567" not in md
    assert "hello world" in md
    assert "已忽略 2 个" in status
    assert count == "1 个源"
    assert downloads and len(downloads) == 1


def test_a3_webui_no_rejection_text_when_all_valid(tmp_path):
    pytest.importorskip("gradio")
    from omnidoc.ui.webui import _on_convert

    note = tmp_path / "note.md"
    note.write_text("hello world\n", encoding="utf-8")
    args = ["md", False, True, True, False, "fixed", 512, 64, 0, True, False, "", "", "", ""]
    md, status, _, _ = _on_convert([str(note)], "", *args)
    assert md.startswith("## ") and "URL 输入框" not in md
    assert "已忽略" not in status


# ── A4: README lists only image formats MarkItDown converts ──


def test_a4_readme_image_formats_and_chunker_count():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    row = next(ln for ln in readme.splitlines() if "| 图片 " in ln)
    assert ".webp" not in row and ".gif" not in row
    from omnidoc.processors import chunkers

    n = len([n for n in chunkers.__all__ if n.endswith("Chunker")])
    assert re.search(rf"{n} 种分块器", readme)
