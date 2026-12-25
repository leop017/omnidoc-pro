"""Excel Markdown keeps intraword underscores unescaped (0.6.9)."""

import pytest

from omnidoc.engines.deep import ExcelBuilder


@pytest.mark.parametrize("enhanced", [False, True])
def test_excel_intraword_underscore_unescaped(tmp_path, enhanced):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active.append(["id"])
    wb.active.append(["PO_2026_0115"])
    path = tmp_path / "ids.xlsx"
    wb.save(path)

    built = ExcelBuilder().build(str(path), "md", enhanced_md=enhanced)

    assert "PO_2026_0115" in built["sheets"][0]["content"]
