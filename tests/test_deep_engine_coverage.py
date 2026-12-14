"""Direct tests for the Deep Engine and the legacy .doc builder.

These paths were previously only reached indirectly (deep_engine ~54%,
deep/_doc ~32% line coverage). No behaviour is changed by this file.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest
from docx import Document as DocxDocument
from openpyxl import Workbook

from omnidoc.core.document import ConversionStatus
from omnidoc.engines.deep_engine import DeepEngine


def _make_docx(path: Path) -> Path:
    doc = DocxDocument()
    doc.add_heading("标题一", level=1)
    doc.add_paragraph("第一段正文。")
    doc.save(path)
    return path


def _make_xlsx(path: Path, sheets: int = 2) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "S1"
    ws.append(["name", "qty"])
    ws.append(["apple", 3])
    for i in range(2, sheets + 1):
        extra = wb.create_sheet(f"S{i}")
        extra.append(["k", "v"])
        extra.append([f"row{i}", i])
    wb.save(path)
    return path


@pytest.fixture
def fake_textract(monkeypatch):
    """Install a stand-in ``textract`` module returning fixed bytes."""
    mod = types.ModuleType("textract")
    mod.process = lambda path: "旧版 doc 文本 & <tag>".encode()
    monkeypatch.setitem(sys.modules, "textract", mod)
    monkeypatch.setattr("omnidoc.engines.deep_engine._importable", lambda m: True)
    return mod


class TestSupports:
    def test_urls_are_never_claimed(self):
        assert DeepEngine().supports("https://example.com/a.docx") is False

    def test_depth_extensions(self):
        e = DeepEngine()
        for name in ("a.docx", "b.xlsx", "c.xls", "d.doc"):
            assert e.supports(name)
        assert not e.supports("e.pdf")


class TestConvertInMemory:
    def test_docx_md(self, tmp_path):
        out = DeepEngine().convert(str(_make_docx(tmp_path / "a.docx")), {})
        assert "标题一" in out and "第一段正文" in out

    def test_xlsx_md_joins_all_sheets(self, tmp_path):
        out = DeepEngine().convert(str(_make_xlsx(tmp_path / "a.xlsx")), {})
        assert "apple" in out and "row2" in out

    def test_xlsx_json_payload(self, tmp_path):
        out = DeepEngine().convert(str(_make_xlsx(tmp_path / "a.xlsx")), {"output_fmt": "json"})
        payload = json.loads(out)
        assert payload["source"] == "a.xlsx"
        assert len(payload["sheets"]) == 2

    def test_unsupported_extension(self, tmp_path):
        p = tmp_path / "x.txt"
        p.write_text("hi")
        with pytest.raises(ValueError):
            DeepEngine().convert(str(p), {})

    def test_missing_deps_message(self, tmp_path):
        with mock.patch.object(DeepEngine, "available", return_value=False):
            with pytest.raises(ValueError, match="依赖缺失"):
                DeepEngine().convert(str(tmp_path / "a.docx"), {})

    def test_doc_without_textract(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "omnidoc.engines.deep_engine._importable", lambda m: m != "textract"
        )
        with pytest.raises(ValueError, match="textract"):
            DeepEngine().convert(str(tmp_path / "a.doc"), {})

    def test_xlsx_all_sheets_failing_raises(self, tmp_path):
        built = {"sheets": [], "errors": [("S1", "boom")], "source_name": "a.xlsx"}
        with mock.patch("omnidoc.engines.deep.ExcelBuilder") as eb:
            eb.return_value.build.return_value = built
            with pytest.raises(RuntimeError, match="Excel"):
                DeepEngine().convert(str(tmp_path / "a.xlsx"), {})

    def test_doc_via_textract(self, tmp_path, fake_textract):
        out = DeepEngine().convert(str(tmp_path / "old.doc"), {})
        assert "旧版 doc 文本" in out


class TestConvertDocument:
    def test_docx_writes_output_file(self, tmp_path):
        src = _make_docx(tmp_path / "a.docx")
        res = DeepEngine().convert_document(
            str(src), {"output_dir": str(tmp_path / "out"), "_used_output_names": set()}
        )
        assert res.status == ConversionStatus.OK
        assert len(res.output_paths) == 1
        assert Path(res.output_paths[0]).read_text(encoding="utf-8") == res.markdown
        assert res.source_format == "docx" and res.engine == "deep"

    def test_xlsx_writes_one_file_per_sheet(self, tmp_path):
        src = _make_xlsx(tmp_path / "a.xlsx", sheets=3)
        res = DeepEngine().convert_document(str(src), {"output_dir": str(tmp_path / "out")})
        assert len(res.output_paths) == 3
        assert [s["sheet"] for s in res.metadata["sheets"]] == ["S1", "S2", "S3"]

    def test_partial_sheet_errors_degrade(self, tmp_path):
        built = {
            "sheets": [{"sheet": "S1", "rows": 1, "cols": 1, "content": "| a |", "sn_clean": "S1"}],
            "errors": [("S2", "boom")],
            "skipped": [("S3", "empty")],
            "stem": "a",
            "source_name": "a.xlsx",
        }
        with mock.patch("omnidoc.engines.deep.ExcelBuilder") as eb:
            eb.return_value.build.return_value = built
            res = DeepEngine().convert_document(str(tmp_path / "a.xlsx"), {})
        assert res.status == ConversionStatus.DEGRADED
        assert any("S2" in w for w in res.warnings)
        assert any("S3" in w for w in res.warnings)

    def test_unsupported_extension_is_error_result(self, tmp_path):
        res = DeepEngine().convert_document(str(tmp_path / "x.txt"), {})
        assert res.status == ConversionStatus.ERROR

    def test_doc_without_textract_is_error_result(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "omnidoc.engines.deep_engine._importable", lambda m: m != "textract"
        )
        res = DeepEngine().convert_document(str(tmp_path / "a.doc"), {})
        assert res.status == ConversionStatus.ERROR
        assert res.source_format == "doc"

    def test_doc_via_textract(self, tmp_path, fake_textract):
        res = DeepEngine().convert_document(str(tmp_path / "old.doc"), {})
        assert res.status == ConversionStatus.OK
        assert res.metadata["format"] == "doc"

    def test_unwritable_output_dir_degrades_but_keeps_markdown(self, tmp_path):
        src = _make_docx(tmp_path / "a.docx")
        with mock.patch.object(DeepEngine, "_write", side_effect=PermissionError("ro")):
            res = DeepEngine().convert_document(str(src), {"output_dir": str(tmp_path)})
        assert res.status == ConversionStatus.DEGRADED
        assert res.markdown and res.output_paths == []


class TestClaimName:
    def test_none_registry_disables_claiming(self):
        assert DeepEngine._claim_name("a.md", None) == "a.md"

    def test_collisions_get_numeric_suffixes(self):
        used: set[str] = set()
        names = [DeepEngine._claim_name("a.md", used) for _ in range(3)]
        assert names == ["a.md", "a_1.md", "a_2.md"]


class TestDocBuilder:
    @pytest.mark.parametrize("fmt", ["md", "html", "json"])
    def test_formats(self, tmp_path, fake_textract, fmt):
        from omnidoc.engines.deep import DocBuilder

        built = DocBuilder().build(str(tmp_path / "old.doc"), fmt)
        assert built["suffix"] == "doc"
        assert built["metadata"]["chars"] > 0
        if fmt == "json":
            assert built["content"]["content"].startswith("旧版")
        elif fmt == "html":
            assert "&lt;tag&gt;" in built["content"]
        else:
            assert built["content"].startswith("<!-- source: old.doc")

    def test_enhanced_md(self, tmp_path, fake_textract):
        from omnidoc.engines.deep import DocBuilder

        built = DocBuilder().build(str(tmp_path / "old.doc"), "md", enhanced_md=True)
        assert "旧版 doc 文本" in built["content"]

    def test_unknown_format(self, tmp_path, fake_textract):
        from omnidoc.engines.deep import DocBuilder

        with pytest.raises(ValueError):
            DocBuilder().build(str(tmp_path / "old.doc"), "pdf")

