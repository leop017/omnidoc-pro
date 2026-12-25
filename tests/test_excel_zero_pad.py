"""Opt-in zero padding for numbers with a zero-only Excel format."""

import openpyxl
import pytest

from omnidoc.core.config import OmniDocConfig
from omnidoc.engines.deep import _excel
from omnidoc.engines.deep._excel import ExcelBuilder, _zero_padded
from omnidoc.engines.deep_engine import DeepEngine


@pytest.mark.parametrize(
    "value,fmt,expected",
    [
        (123, "000000", "000123"),
        (123.0, "000000;@", "000123"),
        (1234567, "000000", "1234567"),
        (12.5, "000000", None),
        (-5, "000", None),
        (True, "000", None),
        ("00123", "000000", None),
        (5, "0", None),
        (5, "0.00", None),
    ],
)
def test_zero_padded(value, fmt, expected):
    assert _zero_padded(value, fmt) == expected


def _book(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    # A blank row and a blank column: positions must still line up.
    ws["B1"] = "code"
    ws["C1"] = "qty"
    ws["B3"] = 123
    ws["B3"].number_format = "000000"
    ws["C3"] = 45
    path = tmp_path / "a.xlsx"
    wb.save(path)
    return str(path)


@pytest.mark.parametrize("fmt,enhanced", [("md", False), ("md", True), ("html", False), ("json", False)])
def test_build_pads_only_when_enabled(tmp_path, fmt, enhanced):
    path = _book(tmp_path)
    off = str(ExcelBuilder().build(path, fmt, enhanced)["sheets"][0]["content"])
    on = str(ExcelBuilder(zero_pad=True).build(path, fmt, enhanced)["sheets"][0]["content"])
    assert "000123" not in off
    assert "000123" in on and "000045" not in on


def test_padded_value_stays_in_its_row_and_column(tmp_path):
    data = ExcelBuilder(zero_pad=True).build(_book(tmp_path), "md")["sheets"][0]["content"]
    assert "|  | 000123 | 45 |" in data


def test_xls_is_padded(tmp_path):
    xlwt = pytest.importorskip("xlwt")
    wb = xlwt.Workbook()
    ws = wb.add_sheet("s")
    ws.write(0, 0, "code")
    ws.write(2, 0, 123, xlwt.easyxf(num_format_str="000000"))
    path = tmp_path / "a.xls"
    wb.save(str(path))
    assert "000123" in ExcelBuilder(zero_pad=True).build(str(path))["sheets"][0]["content"]


def test_format_read_failure_keeps_values_and_warns(tmp_path, monkeypatch):
    def broken(*args):
        yield "Sheet", 2, 1, "000123"
        raise OSError("cannot reopen")

    monkeypatch.setattr(_excel, "_zero_padded_cells", broken)
    result = DeepEngine().convert_document(_book(tmp_path), {"excel_zero_pad": True})
    assert "123" in result.markdown and "000123" not in result.markdown
    assert any("编号未补零" in w for w in result.warnings)


def test_option_is_off_by_default_and_reaches_the_engine():
    assert OmniDocConfig().to_engine_kwargs()["excel_zero_pad"] is False
    assert OmniDocConfig(excel_zero_pad=True).to_engine_kwargs()["excel_zero_pad"] is True


def test_webui_build_config_excel_zero_pad_flag():
    webui = pytest.importorskip("omnidoc.ui.webui")
    args = ("md", False, True, True, False, "fixed", 512, 64, 0, False, False, "", "", "", "")
    assert webui._build_config(*args).excel_zero_pad is False
    assert webui._build_config(*args, excel_zero_pad=True).excel_zero_pad is True
