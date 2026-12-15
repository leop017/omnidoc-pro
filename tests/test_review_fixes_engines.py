"""Regression tests for the engine review fixes E1-E8."""

from __future__ import annotations

import os
import types
from unittest import mock

import pytest

from omnidoc.engines import markitdown_engine
from omnidoc.engines.markitdown_engine import (
    MarkItDownEngine,
    _fetch_safe_html,
    _is_plain_text_echo,
    _sniff_meta_charset,
)

# ── helpers ──


class _Resp:
    def __init__(self, status, headers, data):
        self.status = status
        self.headers = headers
        self.data = data


def _fetch(headers, data):
    resp = _Resp(200, headers, data)
    with mock.patch.object(
        markitdown_engine, "_resolve_ip",
        lambda _url: [markitdown_engine.ipaddress.ip_address("93.184.216.34")],
    ), mock.patch.object(markitdown_engine, "_fetch_via_ip", lambda _u, _ip, _t: resp):
        return _fetch_safe_html("http://93.184.216.34/x")


def _minimal_pdf(text: str) -> bytes:
    """A tiny valid one-page PDF showing ``text`` (Helvetica)."""
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


# ── E1: Excel cells keep their own type ──


def _excel_md(tmp_path, rows):
    openpyxl = pytest.importorskip("openpyxl")
    from omnidoc.engines.deep_engine import DeepEngine

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    for r in rows:
        ws.append(r)
    src = tmp_path / "t.xlsx"
    wb.save(src)
    return DeepEngine().convert_document(str(src), {"output_fmt": "md"}).markdown


def test_e1_int_column_with_blank_stays_int(tmp_path):
    md = _excel_md(tmp_path, [["k", "n"], ["a", 1], ["b", None], ["c", 13800138000]])
    assert "| 1 |" in md
    assert "13800138000" in md
    assert "1.0" not in md
    assert "13800138000.0" not in md


def test_e1_float_stays_float(tmp_path):
    md = _excel_md(tmp_path, [["k", "n"], ["a", 1], ["b", 1.5]])
    assert "1.5" in md
    assert "| 1 |" in md


def test_e1_load_sheets_uses_object_dtype(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from omnidoc.engines.deep._excel import ExcelBuilder

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws.append([1])
    ws.append([None])
    src = tmp_path / "t.xlsx"
    wb.save(src)
    builder = ExcelBuilder.__new__(ExcelBuilder)
    for sheets in (None, ["S"]):
        df = ExcelBuilder.load_sheets(builder, str(src), sheets)["S"]
        assert df[0].dtype == object
        assert isinstance(df.iloc[0, 0], int)


# ── E2: a literal backslash-n is data, not a line break ──


def test_e2_literal_backslash_n_preserved(tmp_path):
    md = _excel_md(tmp_path, [["path"], ["C:\\new\\table"], ["two\nlines"]])
    assert "C:\\new\\table" in md
    assert "C:<br>ew" not in md
    assert "two<br>lines" in md


# ── E3: <meta charset> sniffing when the header has no charset ──


def test_e3_gbk_meta_charset_decoded():
    body = '<html><head><meta charset="gbk"></head><body>中文测试</body></html>'.encode("gbk")
    assert "中文测试" in _fetch({"Content-Type": "text/html"}, body)


def test_e3_http_equiv_meta_charset_decoded():
    body = (
        '<meta http-equiv="Content-Type" content="text/html; charset=gb2312">你好'
    ).encode("gb2312")
    assert "你好" in _fetch({}, body)


def test_e3_header_charset_wins_over_meta():
    body = '<meta charset="gbk">中文'.encode()
    assert "中文" in _fetch({"Content-Type": "text/html; charset=utf-8"}, body)


def test_e3_bogus_or_binary_meta_charset_falls_back_to_utf8():
    for cs in ("nosuchcodec", "base64", "zlib"):
        body = f'<meta charset="{cs}">中文'.encode()
        assert _sniff_meta_charset(body) == ""
        assert "中文" in _fetch({"Content-Type": "text/html"}, body)


def test_e3_meta_only_in_first_4kb():
    body = b"<html>" + b" " * 5000 + '<meta charset="gbk">中文'.encode()
    assert _sniff_meta_charset(body) == ""
    assert "中文" in _fetch({"Content-Type": "text/html"}, body)


# ── E4: non-HTML Content-Type is rejected ──


def test_e4_png_content_type_raises():
    with pytest.raises(ValueError, match="不是网页"):
        _fetch({"Content-Type": "image/png"}, b"\x89PNG\r\n\x1a\n")


def test_e4_png_content_type_is_conversion_error():
    resp = _Resp(200, {"Content-Type": "image/png"}, b"\x89PNG\r\n\x1a\n")
    with mock.patch.object(markitdown_engine, "_is_safe_url", lambda _u: True), mock.patch.object(
        markitdown_engine, "_resolve_ip",
        lambda _url: [markitdown_engine.ipaddress.ip_address("93.184.216.34")],
    ), mock.patch.object(markitdown_engine, "_fetch_via_ip", lambda _u, _ip, _t: resp):
        r = MarkItDownEngine().convert_document("http://93.184.216.34/a.png", {})
    assert r.status.name == "ERROR"
    assert any("Content-Type: image/png" in e for e in r.errors)


def test_e4_html_like_types_allowed():
    for ct in ("text/html", "TEXT/HTML; charset=utf-8", "text/plain",
               "application/xhtml+xml", "application/xml"):
        assert "ok" in _fetch({"Content-Type": ct}, b"<p>ok</p>")


def test_e4_missing_content_type_unchanged():
    assert _fetch({}, b"<p>ok</p>") == "<p>ok</p>"
    assert _fetch({"Content-Type": ""}, b"<p>ok</p>") == "<p>ok</p>"


# ── E7: CRLF echo is still detected ──


def test_e7_crlf_echo_detected(tmp_path):
    p = tmp_path / "a.docx"
    p.write_bytes(b"not a zip\r\nline2\r\n")
    assert _is_plain_text_echo(str(p), "not a zip\nline2\n")
    q = tmp_path / "b.xlsx"
    q.write_bytes(b"x\ry\r")
    assert _is_plain_text_echo(str(q), "x\ny")
    assert not _is_plain_text_echo(str(p), "real converted text")


def test_e7_crlf_echo_is_conversion_error(tmp_path):
    p = tmp_path / "a.docx"
    p.write_bytes(b"not a zip\r\nline2\r\n")
    r = MarkItDownEngine().convert_document(str(p), {})
    assert r.status.name == "ERROR"


# ── E8: a raw-echoed PDF is a failure; real PDFs still convert ──


def test_e8_garbage_pdf_echo_is_error(tmp_path):
    p = tmp_path / "d.pdf"
    p.write_bytes(b"%PDF-1.4 garbage")
    r = MarkItDownEngine().convert_document(str(p), {})
    assert r.status.name == "ERROR"


def test_e8_real_pdf_still_converts(tmp_path):
    pytest.importorskip("pdfminer")
    p = tmp_path / "ok.pdf"
    p.write_bytes(_minimal_pdf("Hello OmniDoc"))
    r = MarkItDownEngine().convert_document(str(p), {})
    assert r.status.name == "OK", r.errors
    assert "Hello OmniDoc" in r.markdown


# ── E5: relative image paths resolve against the source document ──


def _fake_client(sent):
    def create(model, messages, timeout):
        url = messages[0]["content"][1]["image_url"]["url"]
        sent.append(url)
        if not url.startswith("data:"):
            raise ValueError("400 invalid image url")
        msg = types.SimpleNamespace(content="red square")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    return types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))
    )


_LLM_CFG = {"llm": {"enabled": True, "base_url": "http://x", "model": "m", "api_key": "k"}}
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02"
    b"\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03"
    b"\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _enhance(source, markdown, sent):
    from omnidoc.ai import llm_service
    from omnidoc.core.document import DocumentResult

    r = DocumentResult(source=source, source_format="md", engine="markitdown")
    r.markdown = markdown
    with mock.patch.object(llm_service, "build_client", lambda _llm: _fake_client(sent)):
        return llm_service.LlmEnhancer().enhance(r, _LLM_CFG)


def test_e5_relative_image_resolved_against_source(tmp_path, monkeypatch):
    doc = tmp_path / "doc"
    (doc / "img").mkdir(parents=True)
    (doc / "img" / "x.png").write_bytes(_PNG)
    (doc / "a.md").write_text("# T\n\n![](img/x.png)\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)  # cwd is NOT the document folder
    sent: list[str] = []
    r = _enhance(str(doc / "a.md"), "# T\n\n![](img/x.png)\n", sent)
    assert sent and sent[0].startswith("data:image/png;base64,")
    assert "![](img/x.png)" in r.markdown  # the ref itself is untouched
    assert "red square" in r.markdown


def test_e5_url_source_never_reads_local_files(tmp_path, monkeypatch):
    (tmp_path / "secret.png").write_bytes(_PNG)
    monkeypatch.chdir(tmp_path)
    sent: list[str] = []
    r = _enhance("https://example.com/page", "![](secret.png)\n", sent)
    assert sent == []
    assert r.markdown == "![](secret.png)\n"


def test_e5_resolver_leaves_other_refs_alone(tmp_path):
    from omnidoc.ai.llm_service import _resolve_relative_image

    src = str(tmp_path / "a.md")
    for url in ("http://x/i.png", "data:image/png;base64,AA", str(tmp_path / "abs.png"), "missing.png"):
        assert _resolve_relative_image(url, src) == url


# ── E6: output file names fit in 240 UTF-8 bytes ──


def test_e6_long_cjk_name_written(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from omnidoc.engines.deep_engine import DeepEngine

    stem = "季度财务报表汇总" * 10  # 240 bytes before "_销售明细.md"
    src = tmp_path / f"{stem}.xlsx"
    wb = openpyxl.Workbook()
    wb.active.title = "销售明细"
    wb.active.append(["a", "b"])
    wb.active.append([1, 2])
    wb.save(src)
    out = tmp_path / "out"
    r = DeepEngine().convert_document(str(src), {"output_fmt": "md", "output_dir": str(out)})
    assert r.status.name == "OK", r.warnings
    (path,) = r.output_paths
    name = os.path.basename(path)
    assert len(name.encode("utf-8")) <= 240
    assert name.endswith("_销售明细.md")  # sheet suffix and extension survive
    assert os.path.exists(path)


def test_e6_fit_filename():
    from omnidoc.engines.deep_engine import DeepEngine, _fit_filename

    assert _fit_filename("report", "_S.md") == "report_S.md"  # short: identical
    long = _fit_filename("中" * 200, "_doc.md")
    assert len(long.encode("utf-8")) <= 240 and long.endswith("_doc.md")
    assert "\ufffd" not in long
    huge_tail = _fit_filename("a", "_" + "表" * 180 + ".md")
    assert len(huge_tail.encode("utf-8")) <= 240 and huge_tail.endswith(".md")
    used: set = set()
    a = DeepEngine._claim_name("中" * 200 + ".md", used)
    b = DeepEngine._claim_name("中" * 200 + ".md", used)
    assert a != b and b.endswith("_1.md")
    assert all(len(n.encode("utf-8")) <= 240 for n in (a, b))
    assert DeepEngine._claim_name("x_S.md", None) == "x_S.md"
