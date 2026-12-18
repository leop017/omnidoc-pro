"""A .doc file that is really a Word 2007+ (.docx) package is parsed as .docx."""

import shutil

import docx

from omnidoc.engines.deep_engine import DeepEngine


def _make(tmp_path):
    d = docx.Document()
    d.add_paragraph("PO-2026-0115 合同正文")
    src = tmp_path / "real.docx"
    d.save(src)
    dst = tmp_path / "misnamed.doc"
    shutil.copy(src, dst)
    return src, dst


def test_doc_named_docx_package_converts(tmp_path):
    src, dst = _make(tmp_path)
    res = DeepEngine().convert_document(str(dst), {"output_fmt": "md"})
    assert res.status.value == "ok", res.errors
    assert res.source_format == "doc"
    assert "PO-2026-0115 合同正文" in res.markdown
    body = res.markdown.split("-->", 1)[1]
    assert body == DeepEngine().convert_document(str(src), {"output_fmt": "md"}).markdown.split("-->", 1)[1]
    assert "PO-2026-0115 合同正文" in DeepEngine().convert(str(dst), {"output_fmt": "md"})


def test_real_doc_still_needs_textract(tmp_path, monkeypatch):
    import omnidoc.engines.deep_engine as de

    monkeypatch.setattr(de, "_importable", lambda m: m != "textract")
    p = tmp_path / "old.doc"
    p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)
    res = DeepEngine().convert_document(str(p), {})
    assert res.status.value == "error"
    assert "textract" in res.errors[0]


def test_ole_doc_with_embedded_docx_package_is_not_read_as_docx(tmp_path):
    from omnidoc.engines.deep_engine import _parse_ext

    src, _ = _make(tmp_path)
    p = tmp_path / "ole.doc"
    p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600 + src.read_bytes())
    assert _parse_ext(str(p)) == ".doc"
    assert _parse_ext(str(tmp_path / "missing.doc")) == ".doc"
