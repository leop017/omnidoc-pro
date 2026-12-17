"""Formula cells saved without a cached result get a warning; content is unchanged."""

import zipfile

import openpyxl

from omnidoc.controller.conversion import ConversionController
from omnidoc.core.config import OmniDocConfig
from omnidoc.core.document import ConversionStatus


def _convert(path, fmt="md"):
    return ConversionController().convert(str(path), OmniDocConfig(output_fmt=fmt))


def _uncached(tmp_path, name="nocache.xlsx"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws.append(["item", "qty", "double"])
    ws.append(["a", 3, "=B2*2"])
    ws.append(["b", 5, "=B3*2"])
    p = tmp_path / name
    wb.save(p)
    return p


def _rewrite_sheet(src, dst, rows_xml):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for fn in zin.namelist():
            data = zin.read(fn)
            if fn == "xl/worksheets/sheet1.xml":
                s = data.decode()
                a = s.index("<sheetData>") + len("<sheetData>")
                b = s.index("</sheetData>")
                data = (s[:a] + rows_xml + s[b:]).encode()
            zout.writestr(fn, data)


_HDR = '<row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="B1" t="inlineStr"><is><t>v</t></is></c></row>'


def test_uncached_formula_warns_and_keeps_content(tmp_path):
    p = _uncached(tmp_path)
    for fmt in ("md", "html", "json"):
        r = _convert(p, fmt)
        assert r.status == ConversionStatus.OK
        assert r.engine == "deep"
        assert any("公式单元格" in w and "C2" in w for w in r.warnings), r.warnings


def test_cached_formulas_do_not_warn(tmp_path):
    base = _uncached(tmp_path)
    cases = {
        "num": '<row r="2"><c r="A2"><v>3</v></c><c r="B2"><f>A2*2</f><v>6</v></c></row>',
        "emptystr": '<row r="2"><c r="A2"><v>3</v></c><c r="B2" t="str"><f>""</f><v></v></c></row>',
        "err": '<row r="2"><c r="A2"><v>3</v></c><c r="B2" t="e"><f>1/0</f><v>#DIV/0!</v></c></row>',
        "inline": '<row r="2"><c r="A2"><v>3</v></c><c r="B2" t="inlineStr"><f>"x"</f><is><t>x</t></is></c></row>',
    }
    for name, row in cases.items():
        dst = tmp_path / f"{name}.xlsx"
        _rewrite_sheet(base, dst, _HDR + row)
        r = _convert(dst)
        assert not any("公式单元格" in w for w in r.warnings), (name, r.warnings)


def test_plain_workbook_unchanged(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    ws.append([1, 2])
    p = tmp_path / "plain.xlsx"
    wb.save(p)
    r = _convert(p)
    assert r.status == ConversionStatus.OK
    assert r.warnings == []
