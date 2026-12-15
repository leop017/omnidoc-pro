"""Regression tests for the third review round.

1  drag-and-drop: a folder passed to ``convert`` is a clear, failed item (not
   an IsADirectoryError); the docs no longer claim folders work.
2  web decode: UTF-32 BOMs are checked before UTF-16 ones; a ``<meta>``
   UTF-32 label means UTF-8 (like UTF-16).
3  web decode: EUC-KR labels → cp949, Shift_JIS labels → cp932.
4  web decode: ``undefined`` / ``idna`` / ``punycode`` labels count as unknown
   and never abort decoding.
5  Windows reserved stems include COM¹²³ / LPT¹²³.
"""

from __future__ import annotations

import codecs
import json
from pathlib import Path

import pytest

from omnidoc.core.document import ConversionStatus, DocumentResult, safe_download_stem
from omnidoc.engines.markitdown_engine import _decode_web, _web_charset

ROOT = Path(__file__).resolve().parents[1]


# ── 1: folders are not converted ────────────────────────────────


def _cli():
    pytest.importorskip("typer")
    from omnidoc.ui import cli

    return cli


def _runner():
    from typer.testing import CliRunner

    return CliRunner()


class _Ctl:
    def __init__(self):
        self.calls = []

    def convert_batch(self, sources, cfg):
        self.calls.append(list(sources))
        return [DocumentResult(source=s, markdown="ok") for s in sources]


def test_1_folder_only_is_failed_item(monkeypatch, tmp_path):
    cli = _cli()
    ctl = _Ctl()
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    res = _runner().invoke(cli.app, ["convert", str(tmp_path)])
    assert res.exit_code == 1, res.output
    assert f"❌ {tmp_path} 是文件夹，暂不支持，请拖入文件" in res.output
    assert "IsADirectoryError" not in res.output
    assert ctl.calls == [[]]  # the folder never reaches the controller


def test_1_folder_mixed_with_file_keeps_order(monkeypatch, tmp_path):
    cli = _cli()
    ctl = _Ctl()
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    d = tmp_path / "dir"
    d.mkdir()
    res = _runner().invoke(cli.app, ["convert", "--json", "a.txt", str(d), "b.txt"])
    assert res.exit_code == 0, res.output  # one success → exit 0, as before
    out = json.loads(res.output)
    assert [r["source"] for r in out] == ["a.txt", str(d), "b.txt"]
    assert [r["status"] for r in out] == ["ok", "error", "ok"]
    assert out[1]["success"] is False
    assert out[1]["errors"] == [f"{d} 是文件夹，暂不支持，请拖入文件"]
    assert ctl.calls == [["a.txt", "b.txt"]]


def test_1_folder_with_real_controller(tmp_path):
    cli = _cli()
    (tmp_path / "x.md").write_text("hi", encoding="utf-8")
    res = _runner().invoke(cli.app, ["convert", str(tmp_path)])
    assert res.exit_code == 1, res.output
    assert "是文件夹" in res.output and "IsADirectoryError" not in res.output


def test_1_folder_result_shape():
    cli = _cli()
    r = cli._folder_result("d")
    assert r.status is ConversionStatus.ERROR and not r.success
    assert r.errors == ["d 是文件夹，暂不支持，请拖入文件"]


def test_1_docs_say_files_only():
    notes = (ROOT / "RELEASE_NOTES" / "0.3.16.md").read_text(encoding="utf-8")
    assert "文件或文件夹拖到" not in notes
    cli = _cli()
    assert "directory" not in (cli._inject_convert.__doc__ or "")


# ── 2: UTF-32 BOM / meta label ──────────────────────────────────


@pytest.mark.parametrize("ctype", ["text/html; charset=utf-32", "text/html", "text/html; charset=gbk"])
def test_2_utf32_bom(ctype):
    assert _decode_web("héllo 中".encode("utf-32"), ctype) == "héllo 中"
    assert _decode_web(codecs.BOM_UTF32_LE + "中".encode("utf-32-le"), ctype) == "中"
    assert _decode_web(codecs.BOM_UTF32_BE + "中".encode("utf-32-be"), ctype) == "中"


def test_2_utf16_bom_unchanged():
    assert _decode_web(codecs.BOM_UTF16_LE + "hi".encode("utf-16-le"), "text/html") == "hi"
    assert _decode_web(codecs.BOM_UTF16_BE + "hi".encode("utf-16-be"), "text/html") == "hi"


def test_2_meta_utf32_means_utf8():
    for label in ("utf-32", "UTF-32LE", "utf-32be"):
        assert _web_charset(label, from_meta=True) == "utf-8"
    assert _web_charset("utf-32", from_meta=False) == "utf-32"
    page = '<meta charset="utf-32"><p>中</p>'.encode()
    assert _decode_web(page, "text/html") == '<meta charset="utf-32"><p>中</p>'


# ── 3: Korean / Japanese aliases ────────────────────────────────


@pytest.mark.parametrize(
    "label",
    ["euc-kr", "EUC_KR", "windows-949", "csksc56011987", "iso-ir-149", "ksc_5601", "ks_c_5601-1987"],
)
def test_3_korean_aliases(label):
    assert _web_charset(label, from_meta=False) == "cp949"
    assert _web_charset(label, from_meta=True) == "cp949"
    assert _decode_web("똠방각하".encode("cp949"), f"text/html; charset={label}") == "똠방각하"


@pytest.mark.parametrize(
    "label",
    ["shift_jis", "Shift-JIS", "sjis", "windows-31j", "x-sjis", "ms_kanji", "csshiftjis"],
)
def test_3_japanese_aliases(label):
    assert _web_charset(label, from_meta=False) == "cp932"
    assert _decode_web("①～髙".encode("cp932"), f"text/html; charset={label}") == "①～髙"


# ── 4: unusable codec labels ────────────────────────────────────


@pytest.mark.parametrize("label", ["undefined", "idna", "punycode", "IDNA"])
def test_4_invalid_codec_labels(label):
    assert _web_charset(label, from_meta=False) == ""
    assert _web_charset(label, from_meta=True) == ""
    assert _decode_web(b"<p>hi\xff</p>", f"text/html; charset={label}") == "<p>hi\ufffd</p>"
    page = f'<meta charset="{label}"><p>中</p>'.encode()
    assert _decode_web(page, "text/html") == page.decode()


def test_4_meta_wins_over_invalid_header():
    page = '<meta charset="gbk"><p>中</p>'.encode("gbk")
    assert _decode_web(page, "text/html; charset=undefined") == '<meta charset="gbk"><p>中</p>'


# ── 5: superscript COM / LPT ────────────────────────────────────


@pytest.mark.parametrize(
    "name,stem",
    [
        ("COM¹.docx", "_COM¹"),
        ("com².md", "_com²"),
        ("Com³", "_Com³"),
        ("LPT¹.txt", "_LPT¹"),
        ("lpt².a.b", "_lpt².a"),
        ("lPt³.x", "_lPt³"),
    ],
)
def test_5_superscript_reserved(name, stem):
    assert safe_download_stem(name) == stem


@pytest.mark.parametrize("name", ["COM⁴.docx", "LPT⁰.x", "ｃｏｎ.txt", "COM¹x.md", "报告.docx"])
def test_5_other_non_ascii_untouched(name):
    assert not safe_download_stem(name).startswith("_")
