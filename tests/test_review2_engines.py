"""Regression tests for the second engine review (F1 web charset, F2 Excel NA
text, F3 Excel JSON numeric headers)."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest

from omnidoc.engines import markitdown_engine
from omnidoc.engines.deep._excel import ExcelBuilder, _generate_json_data
from omnidoc.engines.markitdown_engine import (
    _charset_from_ctype,
    _fetch_safe_html,
    _sniff_meta_charset,
    _web_charset,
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


# GBK-only characters (outside GB2312): a page labelled gb2312 by a browser
# is decoded as GBK/GB18030, so they must survive.
_GBK_ONLY = "朱镕基 埇桥 喆"


# ── F1 (a): byte-order mark wins over header / meta ──


def test_f1_utf8_bom_wins_over_meta_and_is_stripped():
    body = b"\xef\xbb\xbf" + '<meta charset="gbk"><p>中文</p>'.encode()
    out = _fetch({"Content-Type": "text/html"}, body)
    assert "中文" in out
    assert not out.startswith("\ufeff")


def test_f1_utf8_bom_wins_over_header():
    body = b"\xef\xbb\xbf" + "<p>中文</p>".encode()
    assert _fetch({"Content-Type": "text/html; charset=gbk"}, body) == "<p>中文</p>"


@pytest.mark.parametrize("bom,codec", [(b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")])
def test_f1_utf16_bom_wins(bom, codec):
    body = bom + "<p>中文</p>".encode(codec)
    assert _fetch({"Content-Type": "text/html; charset=gbk"}, body) == "<p>中文</p>"
    assert _fetch({}, body) == "<p>中文</p>"


# ── F1 (b): WHATWG label normalisation ──


@pytest.mark.parametrize(
    "label", ["gb2312", "GB2312", "gbk", "x-gbk", "gb_2312-80", "chinese", "csgb2312"]
)
def test_f1_gb_family_decoded_as_gb18030_meta(label):
    body = f'<html><head><meta charset="{label}"></head><body>{_GBK_ONLY}</body></html>'
    assert _GBK_ONLY in _fetch({"Content-Type": "text/html"}, body.encode("gb18030"))


@pytest.mark.parametrize("label", ["gb2312", "gbk", "x-gbk", '"gb2312"'])
def test_f1_gb_family_decoded_as_gb18030_header(label):
    body = f"<p>{_GBK_ONLY}</p>".encode("gb18030")
    assert _GBK_ONLY in _fetch({"Content-Type": f"text/html; charset={label}"}, body)


def test_f1_gb2312_page_plain_text_unchanged():
    # Ordinary GB2312 text still decodes exactly as before.
    body = '<meta charset="gb2312">你好，世界'.encode("gb2312")
    assert "你好，世界" in _fetch({}, body)


@pytest.mark.parametrize("label", ["iso-8859-1", "latin1", "l1", "us-ascii", "ascii"])
def test_f1_latin1_and_ascii_decoded_as_windows_1252(label):
    body = "<p>\u201cquoted\u201d \u20ac</p>".encode("cp1252")
    assert "\u201cquoted\u201d \u20ac" in _fetch({"Content-Type": f"text/html; charset={label}"}, body)
    meta = f'<meta charset="{label}">'.encode() + body
    assert "\u201cquoted\u201d \u20ac" in _fetch({"Content-Type": "text/html"}, meta)


def test_f1_windows_1252_undefined_bytes_map_to_c1_like_latin1():
    # WHATWG windows-1252 maps 0x81/0x8D/0x8F/0x90/0x9D to the C1 code points
    # (what ISO-8859-1 gave before), not to U+FFFD.
    out = _fetch({"Content-Type": "text/html; charset=iso-8859-1"}, b"caf\xe9 \x81\x8d\x8f\x90\x9d")
    assert out == "caf\xe9 \x81\x8d\x8f\x90\x9d"


@pytest.mark.parametrize("label", ["utf-16", "utf-16le", "utf-16be", "UTF-16LE"])
def test_f1_meta_utf16_means_utf8(label):
    body = f'<meta charset="{label}"><p>中文 hello</p>'.encode()
    assert "中文 hello" in _fetch({"Content-Type": "text/html"}, body)


def test_f1_header_utf16_still_honoured():
    body = "<p>中文</p>".encode("utf-16-le")
    assert _fetch({"Content-Type": "text/html; charset=utf-16le"}, body) == "<p>中文</p>"


def test_f1_web_charset_helper():
    assert _web_charset("gb2312", from_meta=False) == "gb18030"
    assert _web_charset(" GBK ", from_meta=True) == "gb18030"
    assert _web_charset("latin1", from_meta=False) == "cp1252"
    assert _web_charset("utf-16", from_meta=True) == "utf-8"
    assert _web_charset("utf-16", from_meta=False) == "utf-16"
    assert _web_charset("utf-8", from_meta=False) == "utf-8"
    assert _web_charset("big5", from_meta=True) == "big5"
    for bad in ("", "nosuchcodec", "base64", "zlib"):
        assert _web_charset(bad, from_meta=False) == ""
        assert _web_charset(bad, from_meta=True) == ""


# ── F1 (c): empty / unknown / non-text header charset -> meta sniff runs ──


@pytest.mark.parametrize(
    "ctype",
    [
        "text/html; charset=",
        'text/html; charset=""',
        "text/html; charset=foobar",
        "text/html; charset=base64",
    ],
)
def test_f1_unusable_header_charset_falls_back_to_meta(ctype):
    body = '<meta charset="gbk"><p>中文</p>'.encode("gbk")
    assert "中文" in _fetch({"Content-Type": ctype}, body)


def test_f1_unusable_header_charset_without_meta_is_utf8():
    assert "中文" in _fetch({"Content-Type": "text/html; charset=foobar"}, "中文".encode())


def test_f1_valid_header_charset_still_wins_over_meta():
    body = '<meta charset="gbk"><p>中文</p>'.encode()
    assert "中文" in _fetch({"Content-Type": "text/html; charset=utf-8"}, body)


def test_f1_existing_helpers_unchanged():
    assert _charset_from_ctype("text/html; charset=gb2312") == "gb2312"
    assert _charset_from_ctype('text/html; charset="gbk"') == "gbk"
    assert _charset_from_ctype("text/html; charset=") == "utf-8"
    assert _charset_from_ctype("text/html") == "utf-8"
    assert _sniff_meta_charset(b'<meta charset="gb2312">') == "gb2312"
    assert _sniff_meta_charset(b'<meta charset="x-gbk">') == ""


# ── F2: Excel text cells that look like NA are kept ──


_NA_TEXTS = ["NA", "N/A", "null", "None", "nan", "NaN", "NULL", "#N/A", "n/a", "<NA>"]


def _wb_na(path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    ws.append(["id", "date", "txt"])
    for i, t in enumerate(_NA_TEXTS, start=1):
        ws.append([i, datetime.datetime(2024, 1, i), t])
        ws.cell(row=i + 1, column=3).data_type = "s"  # "#N/A" would otherwise be an error cell
    ws.append([None, None, None])          # empty row -> dropped
    ws.append([99, None, "x"])              # blank cell -> blank
    ws.append(["g", 1, 2])
    ws.append([None, 3, 4])
    ws.merge_cells(f"A{ws.max_row - 1}:A{ws.max_row}")
    wb.save(path)


def test_f2_na_text_preserved_blanks_and_rows_unchanged(tmp_path):
    p = tmp_path / "na.xlsx"
    _wb_na(p)
    res = ExcelBuilder().build(str(p), "json")
    assert res["errors"] == [] and res["skipped"] == []
    data = res["sheets"][0]["content"]["data"]
    txt = [r["_cells"]["3"]["value"] for r in data]
    assert txt[: len(_NA_TEXTS)] == _NA_TEXTS
    # empty row dropped: NA rows + "99" row + 2 merged rows
    assert len(data) == len(_NA_TEXTS) + 3
    blank_row = data[len(_NA_TEXTS)]
    assert blank_row["_cells"]["1"]["value"] == "99"
    assert blank_row["_cells"]["2"]["value"] == ""
    # ints stay ints, dates unchanged
    assert data[0]["_cells"]["1"]["value"] == "1"
    assert data[0]["_cells"]["2"]["value"] == "2024-01-01 00:00:00"
    # merged cell still aligned on the remapped rows
    merged_leg = data[-1]["_cells"]["1"]
    assert merged_leg["merged"] is True and merged_leg["skipped"] is True
    assert merged_leg["value"] == "g"


def test_f2_na_text_in_md_and_html(tmp_path):
    p = tmp_path / "na.xlsx"
    _wb_na(p)
    b = ExcelBuilder()
    md = b.build(str(p), "md")["sheets"][0]["content"]
    html = b.build(str(p), "html")["sheets"][0]["content"]
    for t in ("NA", "N/A", "null", "None", "nan", "#N/A"):
        assert f"| {t} |" in md
    assert "<td>N/A</td>" in html and "<td>&lt;NA&gt;</td>" in html


def test_f2_sheet_subset_path_also_keeps_na_text(tmp_path):
    p = tmp_path / "na.xlsx"
    _wb_na(p)
    res = ExcelBuilder().build(str(p), "json", sheets=["S"])
    txt = [r["_cells"]["3"]["value"] for r in res["sheets"][0]["content"]["data"]]
    assert txt[: len(_NA_TEXTS)] == _NA_TEXTS


def test_f2_error_cells_stay_blank_and_all_blank_sheet_skipped(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "E"
    ws.append(["h1", "h2"])
    ws["A2"] = "#N/A"       # openpyxl stores a real *error* cell
    ws["B2"] = 1
    wb.create_sheet("Empty")
    p = tmp_path / "err.xlsx"
    wb.save(p)
    res = ExcelBuilder().build(str(p), "json")
    row = res["sheets"][0]["content"]["data"][0]
    assert row["_cells"]["1"]["value"] == ""  # error value: reader yields NaN, as before
    assert row["_cells"]["2"]["value"] == "1"
    assert [sn for sn, _ in res["skipped"]] == ["Empty"]


# ── F3: real numeric header text is kept in JSON ──


def test_f3_numeric_headers_keep_names(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["item", 2023, 2024, "2025"])
    ws.append(["rev", 10, 12, 15])
    p = tmp_path / "p2.xlsx"
    wb.save(p)
    c = ExcelBuilder().build(str(p), "json")["sheets"][0]["content"]
    assert c["metadata"]["headers"] == ["item", "2023", "2024", "2025"]
    rec = {k: v for k, v in c["data"][0].items() if not k.startswith("_")}
    assert rec == {"item_col1": "rev", "2023_col2": "10", "2024_col3": "12", "2025_col4": "15"}


def test_f3_empty_duplicate_and_unnamed_headers_unchanged():
    rows = [
        ["item", "", "", "dup", "dup", "Unnamed: 5", "2023"],
        ["a", "42", "", "x", "y", "z", "1"],
        ["b", "", "", "x", "y", "z", "2"],
    ]
    c = _generate_json_data(rows, {}, "S")
    # empty header borrowing a bare number -> col_N (as before);
    # all-empty column -> "" (as before); duplicates kept; Unnamed -> col_N
    assert c["metadata"]["headers"] == ["item", "col_2", "", "dup", "dup", "col_6", "2023"]
    keys = [k for k in c["data"][0] if k not in ("_row", "_cells")]
    assert keys == ["item_col1", "col_2_col2", "_col3", "dup_col4", "dup_col5", "col_6_col6", "2023_col7"]
    assert len(set(keys)) == len(keys) and all(keys)


def test_f3_borrowed_text_header_unchanged():
    c = _generate_json_data([["H1", ""], ["A", "B"]], {}, "S")
    assert c["metadata"]["headers"] == ["H1", "B"]
