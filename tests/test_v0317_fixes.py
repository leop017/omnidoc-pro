"""Regression tests for v0.3.17.

1  A ``text/plain`` / ``text/markdown`` URL body is the content itself, as for
   a local .txt / .md file (no HTML conversion); bodies that start with
   ``<!doctype`` / ``<html`` keep the HTML path.
2  Output / download names that differ only by case (or Unicode
   normalisation) count as a collision in every name registry.
3  A backtick fence opener whose info string contains a backtick is not a
   fence (one predicate shared by the cleaner and the Markdown chunker).
4  The PDF raw-echo check never loads the whole file and keeps the exact
   comparison semantics.
5  Relative image refs are retried percent-decoded without ``?query`` /
   ``#fragment``; the decoded path must stay inside the source folder.
6  The README's JSON / JSONL output samples match the real output.
"""

from __future__ import annotations

import codecs
import json
import os
import random
import re
from pathlib import Path
from unittest import mock

import pytest

from omnidoc.core.document import Document
from omnidoc.engines import markitdown_engine as me

ROOT = Path(__file__).resolve().parent.parent

# ── 1: text/plain and text/markdown URLs ───────────────────────

_RAW_MD = (
    "# Title\n\nSome **bold** and `code_x`.\n\n```python\ndef f(a_b):\n    return a_b*2\n```\n\n"
    "Use <tag> and a < b > c, x &amp; y, snake_case_name.\n\n\n\nAfter three blank lines\n"
)


class _Resp:
    def __init__(self, ctype, data):
        self.status = 200
        self.headers = {"Content-Type": ctype} if ctype is not None else {}
        self.data = data


def _convert_url(ctype, data, url="http://93.184.216.34/f.md"):
    pytest.importorskip("markitdown")
    resp = _Resp(ctype, data)
    with mock.patch.object(
        me, "_resolve_ip", lambda _u: [me.ipaddress.ip_address("93.184.216.34")]
    ), mock.patch.object(me, "_fetch_via_ip", lambda _u, _ip, _t: resp):
        return me.MarkItDownEngine().convert_document(url, {})


@pytest.mark.parametrize(
    "ctype",
    ["text/plain", "text/plain; charset=utf-8", "TEXT/MARKDOWN", "text/x-markdown; charset=UTF-8"],
)
def test_1_plain_text_url_returned_as_is(ctype):
    r = _convert_url(ctype, _RAW_MD.encode("utf-8"))
    assert r.status.value == "ok"
    assert r.markdown == _RAW_MD  # no escaping, indentation and blank lines kept


def test_1_plain_text_url_matches_local_txt_after_pipeline(tmp_path):
    pytest.importorskip("markitdown")
    from omnidoc import get_controller

    local = tmp_path / "f.txt"
    local.write_bytes(_RAW_MD.encode("utf-8"))
    resp = _Resp("text/plain; charset=utf-8", local.read_bytes())
    with mock.patch.object(
        me, "_resolve_ip", lambda _u: [me.ipaddress.ip_address("93.184.216.34")]
    ), mock.patch.object(me, "_fetch_via_ip", lambda _u, _ip, _t: resp):
        url_result = get_controller().convert("http://93.184.216.34/f.txt")
    assert url_result.markdown == get_controller().convert(str(local)).markdown


def test_1_plain_text_charset_detected_like_local_and_bom_stripped():
    text = "中文内容，GBK 编码的纯文本文件。" * 20
    # raw file hosts send ``charset=utf-8`` whatever the file's encoding
    assert _convert_url("text/plain; charset=utf-8", text.encode("gb18030")).markdown == text
    assert _convert_url("text/plain", codecs.BOM_UTF8 + b"hello").markdown == "hello"


@pytest.mark.parametrize(
    "body",
    [b"<!DOCTYPE html><html><body><h1>Hi</h1></body></html>",
     b"\xef\xbb\xbf \n  <HTML><body><h1>Hi</h1></body></HTML>"],
)
def test_1_html_body_under_text_plain_keeps_html_path(body):
    r = _convert_url("text/plain", body)
    assert "# Hi" in r.markdown and "<h1>" not in r.markdown


def test_1_other_types_unchanged():
    page = me._fetch_safe_html  # html path still returns a plain str
    resp = _Resp("text/html", b"<p>a_b</p>")
    with mock.patch.object(
        me, "_resolve_ip", lambda _u: [me.ipaddress.ip_address("93.184.216.34")]
    ), mock.patch.object(me, "_fetch_via_ip", lambda _u, _ip, _t: resp):
        out = page("http://93.184.216.34/x")
    assert out == "<p>a_b</p>" and not isinstance(out, me._PlainTextPage)
    for ctype in ("text/html", "text/csv", None, ""):
        r = _convert_url(ctype, b"<p>a_b</p>")
        assert r.markdown.strip() == "a\\_b", ctype  # converted as HTML, as before


@pytest.mark.parametrize(
    ("text", "charset"),
    [
        ("café résumé naïve", "iso-8859-1"),
        ("café", "latin-1"),
        ("“quoted” – dash … €5", "windows-1252"),
        ("日本", "shift_jis"),
        ("中文", "gbk"),
        ("繁體中文測試", "big5"),
        ("Привет мир", "koi8-r"),
    ],
)
def test_1_plain_text_correct_header_charset_respected(text, charset):
    # short legacy-encoded bodies: detection alone guesses wrong, the header is right
    r = _convert_url(f"text/plain; charset={charset}", text.encode(charset))
    assert r.status.value == "ok"
    assert r.markdown == text


@pytest.mark.parametrize("ctype", ["text/plain", "text/plain; charset=utf-8", 'text/markdown; charset="UTF-8"'])
def test_1_plain_text_ascii_head_over_64k_then_utf8_tail(ctype):
    text = "hello world line\n" * 5000 + "尾部中文 café\n"
    assert len(text) > 65536
    r = _convert_url(ctype, text.encode("utf-8"))
    assert r.markdown == text and "\ufffd" not in r.markdown


@pytest.mark.parametrize(
    "body",
    [
        b"<!-- c --><html><body><h1>Hi</h1></body></html>",
        b"<?xml version='1.0'?><html><body><h1>Hi</h1></body></html>",
        b"\xef\xbb\xbf <!--a-->\n<!-- b --> <?XML version='1.0'?>\n<!DOCTYPE html><h1>Hi</h1>",
        b"<head><title>t</title></head><body><h1>Hi</h1></body>",
        b"  <BODY><h1>Hi</h1></BODY>",
    ],
)
def test_1_html_after_comments_or_xml_decl_keeps_html_path(body):
    r = _convert_url("text/plain", body)
    assert "# Hi" in r.markdown and "<h1>" not in r.markdown


def test_1_html_sniff_skips_prolog_and_needs_a_real_tag():
    for text in ("<!--a--> <!--b-->\n<?XML v?><!--c--><HEAD>", "\ufeff <!-- c --><body>", "<head>"):
        assert me._looks_like_html(text), text
    for text in ("<bodyguard> x", "<!-- unclosed <html>", "# T <html>", "<htmlish>", "<headline>"):
        assert not me._looks_like_html(text), text


def test_1_utf16_bom_html_after_comment_keeps_html_path():
    data = codecs.BOM_UTF16_LE + "<!-- c -->\n<html><body><h1>Hi</h1></body></html>".encode("utf-16-le")
    r = _convert_url("text/plain", data)
    assert "# Hi" in r.markdown and "<h1>" not in r.markdown
    # a UTF-16 BOM still wins over a wrong header charset for real plain text
    plain = codecs.BOM_UTF16_LE + "hi 中文\n".encode("utf-16-le")
    assert _convert_url("text/plain; charset=iso-8859-1", plain).markdown == "hi 中文\n"


# ── 2: case-insensitive output name collisions ────────────────


def _fs_key(name):
    """How a case-insensitive file system (Windows / macOS) compares names."""
    import unicodedata

    return unicodedata.normalize("NFC", name).casefold()


def test_2_key_is_nfc_casefold():
    from omnidoc.core.document import output_name_key

    assert output_name_key("Report.MD") == output_name_key("report.md")
    assert output_name_key("cafe\u0301.txt") == output_name_key("Caf\u00e9.TXT")
    assert output_name_key("STRASSE.md") == output_name_key("straße.md")


def test_2_claim_sites_case_insensitive():
    from omnidoc.engines.deep_engine import DeepEngine

    used: set[str] = set()
    assert DeepEngine._claim_name("Report_docx.md", used) == "Report_docx.md"
    assert DeepEngine._claim_name("report_docx.md", used) == "report_docx_1.md"
    webui = pytest.importorskip("omnidoc.ui.webui")
    used = set()
    assert webui._unique_download_name("a/Notes.txt", "md", used) == "Notes.md"
    assert webui._unique_download_name("b/notes.txt", "md", used) == "notes_1.md"
    cli = pytest.importorskip("omnidoc.ui.cli")
    used = set()
    assert cli._unique_cli_name("Notes", "chunks.jsonl", used) == "Notes.chunks.jsonl"
    assert cli._unique_cli_name("NOTES", "chunks.jsonl", used) == "NOTES_1.chunks.jsonl"


def _case_corpus(tmp_path):
    docx = pytest.importorskip("docx")
    pytest.importorskip("markitdown")
    files = []
    for sub, name, text in (
        ("a", "Report.docx", "AAA upper report"),
        ("b", "report.docx", "BBB lower report"),
        ("c", "Notes.txt", "CCC upper notes"),
        ("d", "notes.txt", "DDD lower notes"),
    ):
        d = tmp_path / sub
        d.mkdir()
        p = d / name
        if name.endswith(".docx"):
            doc = docx.Document()
            doc.add_paragraph(text)
            doc.save(p)
        else:
            p.write_text(text, encoding="utf-8")
        files.append((str(p), text))
    return files


def _assert_distinct_and_intact(listed, out_dir, files):
    names = [os.path.basename(p) for p in listed]
    assert sorted(names) == sorted(os.listdir(out_dir))
    keys = [_fs_key(n) for n in names]
    assert len(keys) == len(set(keys)), names  # no case-insensitive overwrite
    # every source's text survives in exactly one Markdown and one chunk file
    for _src, text in files:
        md_hits = [n for n in names if not n.endswith(".jsonl")
                   and text in Path(out_dir, n).read_text(encoding="utf-8")]
        chunk_hits = [n for n in names if n.endswith(".jsonl")
                      and text in Path(out_dir, n).read_text(encoding="utf-8")]
        assert len(md_hits) == 1 and len(chunk_hits) == 1, (text, names)


def test_2_cli_output_dir_chunks_no_case_overwrite(tmp_path):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    files = _case_corpus(tmp_path)
    out = tmp_path / "out"
    res = CliRunner().invoke(
        cli.app,
        ["convert", *[f for f, _ in files], "--output-dir", str(out), "--chunk", "--export-chunks", "--json"],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout[res.stdout.index("["):])
    listed = [p for r in payload for p in r["output_paths"]]
    listed += re.findall(r"已导出分块：(.+)", res.output)
    # breadth (.txt) results write no file in the CLI; only deep outputs + chunks
    _assert_distinct_and_intact(listed, out, files[:2])
    assert sorted(os.path.basename(p) for p in listed) == sorted([
        "Report_docx.md", "report_docx_1.md",
        "Report.chunks.jsonl", "report_1.chunks.jsonl", "Notes.chunks.jsonl", "notes_1.chunks.jsonl",
    ])


def test_2_webui_downloads_no_case_overwrite(tmp_path):
    webui = pytest.importorskip("omnidoc.ui.webui")
    files = _case_corpus(tmp_path)
    _md, _status, _count, downloads = webui._on_convert(
        [f for f, _ in files], "", "md", False, True, True, True, "fixed", 512, 64, 0,
        True, False, "", "", "", "",
    )
    out_dir = os.path.dirname(downloads[0])
    _assert_distinct_and_intact(downloads, out_dir, files)
    assert len(downloads) == 8


# ── 3: backtick fence opener with a backtick in its info string ─

from omnidoc.processors.chunkers.markdown import _fenced_ranges  # noqa: E402
from omnidoc.processors.cleaners.word_md import WordMdCleaner  # noqa: E402

_FENCE_CASES = [
    "```x``` is inline\n\ntext\n```py\ncode\n```\nafter\n",
    "``` a`b\nnot code\n",
    "~~~ a`b\ncode\n~~~\nafter\n",
    "```py\nx\n~~~\ny\n```\nz\n",
    "````\n```\nstill code\n````\nout\n",
    "```\nunclosed\nto the end\n",
    "``` js\ncode ```py\n```\nafter ``` x`y\n",
    "text\n```` a ` b\nnot code\n````\n",
]


def _cleaner_fence_lines(text):
    return {i for i, m in enumerate(WordMdCleaner()._code_mask(text.split("\n"))) if m}


def _chunker_fence_lines(text):
    lines = set()
    for s, e in _fenced_ranges(text):
        first = text.count("\n", 0, s)
        last = text.count("\n", 0, max(s, e - 1))
        lines.update(range(first, last + 1))
    return lines


def test_3_predicate():
    from omnidoc.processors.markdown_fences import is_fence_opener

    assert not is_fence_opener("```", "x``` is inline")
    assert is_fence_opener("```", "python")
    assert is_fence_opener("~~~", "a`b")  # tilde fences may have backticks
    assert is_fence_opener("````", "")


def _clean(md):
    from omnidoc.core.config import OmniDocConfig
    from omnidoc.core.document import DocumentResult
    from omnidoc.processors.pipeline import ProcessingPipeline

    r = DocumentResult(source="x.docx", source_format="docx", engine="t")
    r.markdown = md
    r.document = Document(text=md)
    return ProcessingPipeline(cleaner=WordMdCleaner()).run(r, OmniDocConfig.default().to_engine_kwargs())


def test_3_cleaner_keeps_real_code_block_after_inline_triple_backticks():
    code = "```py\n[1]\ndef f():\n\n\n\n    a  =  1\n```\n"
    out = _clean("```x``` is inline\n\n\n\nPage 1\nHeader\nHeader\n" + code + "after\n").markdown
    assert code in out  # code block untouched (blank lines, spaces, "[1]")
    assert "Page 1" not in out and "\n\n\n" not in out.split("```py")[0]  # prose still cleaned


def test_3_chunker_splits_headings_after_inline_triple_backticks():
    from omnidoc.processors.chunkers import get_chunker

    chunks = get_chunker("markdown").chunk(Document(text="# A\n```x``` inline\n# B\nbody\n"), {})
    assert [c.metadata.get("header") for c in chunks] == ["A", "B"]


@pytest.mark.parametrize("text", _FENCE_CASES)
def test_3_cleaner_and_chunker_agree(text):
    n_lines = len(text.rstrip("\n").split("\n"))  # ignore the "" after the final newline
    assert {i for i in _cleaner_fence_lines(text) if i < n_lines} == {
        i for i in _chunker_fence_lines(text) if i < n_lines}


@pytest.mark.parametrize("text", _FENCE_CASES)
def test_3_matches_markdown_it(text):
    markdown_it = pytest.importorskip("markdown_it")
    tokens = markdown_it.MarkdownIt("commonmark").parse(text)
    expected = set()
    for t in tokens:
        if t.type == "fence":
            expected.update(range(t.map[0], t.map[1]))
    # markdown-it's map of an unclosed fence stops at the last line; ours
    # also covers the empty string after the final "\n" — compare real lines.
    n_lines = len(text.rstrip("\n").split("\n"))
    assert {i for i in _chunker_fence_lines(text) if i < n_lines} == expected
    assert {i for i in _cleaner_fence_lines(text) if i < n_lines} == expected


# ── 4: PDF echo check without reading the whole file ──────────


def _old_echo(path, markdown):
    raw = Path(path).read_bytes().decode("utf-8", errors="replace")

    def norm(t):
        return t.replace("\r\n", "\n").replace("\r", "\n").strip()

    return norm(markdown) == norm(raw)


def test_4_length_bound_skips_reading(tmp_path, monkeypatch):
    p = tmp_path / "big.pdf"
    p.write_bytes(b"%PDF-1.4\n" + b"\x00" * 200_000 + b"%%EOF\n")
    monkeypatch.setattr(me, "_stream_equals_normalized", lambda *a: pytest.fail("must not stream"))
    assert me._is_plain_text_echo(str(p), "Hello text layer") is False


def test_4_prefix_match_is_not_echo(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"same start\r\nand more text after")
    assert me._is_plain_text_echo(str(p), "same start\n") is False
    assert me._is_plain_text_echo(str(p), "same start\nand more text after  \n") is True


def test_4_whitespace_beyond_edge_window_still_echo(tmp_path):
    p = tmp_path / "w.docx"
    p.write_bytes(b" " * 10_000 + b"abc" + b"\r\n" * 10_000)
    assert me._is_plain_text_echo(str(p), "abc") is True
    p.write_bytes("\u3000".encode() * 3000 + b"abc")  # Unicode space at the start
    assert me._is_plain_text_echo(str(p), "abc") is True


def test_4_matches_old_semantics_fuzz(tmp_path, monkeypatch):
    rng = random.Random(17)
    alphabet = [b"a", b"\r", b"\n", b" ", b"\t", "中".encode(), b"\xff", "\u3000".encode(),
                "\u00a0".encode(), "😀".encode(), b"\xe4", b"\x1c", b"x"]
    p = tmp_path / "f.pdf"
    for chunk, edge in ((1, 1), (2, 2), (3, 4), (5, 4096), (64, 3)):
        monkeypatch.setattr(me, "_ECHO_CHUNK", chunk)
        monkeypatch.setattr(me, "_ECHO_EDGE", edge)
        for _ in range(400):
            data = b"".join(rng.choice(alphabet) for _ in range(rng.randint(0, 25)))
            p.write_bytes(data)
            raw = data.decode("utf-8", errors="replace")
            md = rng.choice([raw, raw.replace("\r\n", "\n") + " \n", raw[:-1], "a\n", "中 a"])
            assert me._is_plain_text_echo(str(p), md) == _old_echo(p, md), (chunk, data, md)


def test_4_crlf_split_across_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(me, "_ECHO_CHUNK", 4)
    p = tmp_path / "c.xlsx"
    p.write_bytes(b"abc\r\ndef\r\r\nghi\r")
    assert me._is_plain_text_echo(str(p), "abc\ndef\n\nghi") is True
    assert me._is_plain_text_echo(str(p), "abc\n\ndef\n\nghi") is False


# ── 5: percent-encoded / query / fragment image paths ─────────


def _png(path):
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    return path


def test_5_decoded_relative_paths_resolve(tmp_path):
    from omnidoc.ai.llm_service import _resolve_relative_image

    docs = tmp_path / "docs"
    (docs / "img").mkdir(parents=True)
    src = str(docs / "doc.md")
    _png(docs / "my img.png")
    _png(docs / "q.png")
    _png(docs / "img" / "中.png")
    assert _resolve_relative_image("my%20img.png", src) == str(docs / "my img.png")
    assert _resolve_relative_image("q.png?v=2", src) == str(docs / "q.png")
    assert _resolve_relative_image("q.png#frag", src) == str(docs / "q.png")
    assert _resolve_relative_image("img/%E4%B8%AD.png", src) == str(docs / "img" / "中.png")
    # a literal file wins over its decoded spelling
    _png(docs / "lit%20eral.png")
    assert _resolve_relative_image("lit%20eral.png", src) == str(docs / "lit%20eral.png")
    assert _resolve_relative_image("missing%20x.png", src) == "missing%20x.png"


@pytest.mark.parametrize(
    "ref",
    ["..%2f..%2fsecret.png", "%2e%2e/%2e%2e/secret.png", "%2E%2E%2Fsecret.png",
     "..%2fsecret.png?x=1", "SECRET_ABS"],
)
def test_5_encoded_traversal_rejected(tmp_path, ref):
    from omnidoc.ai.llm_service import _resolve_relative_image

    secret = _png(tmp_path / "secret.png")
    docs = tmp_path / "a" / "docs"
    docs.mkdir(parents=True)
    _png(tmp_path / "a" / "secret.png")
    if ref == "SECRET_ABS":
        ref = "%2F" + str(secret).lstrip("/").replace("/", "%2F")
    assert _resolve_relative_image(ref, str(docs / "doc.md")) == ref


def test_5_symlink_escape_rejected(tmp_path):
    from omnidoc.ai.llm_service import _resolve_relative_image

    secret = _png(tmp_path / "secret.png")
    docs = tmp_path / "docs"
    docs.mkdir()
    try:
        (docs / "link dir").symlink_to(tmp_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert secret.exists()
    assert _resolve_relative_image("link%20dir/secret.png", str(docs / "doc.md")) == "link%20dir/secret.png"


# ── 6: README JSON samples match the real output ──────────────


def _readme_blocks(lang):
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    return re.findall(rf"^```{lang}\n(.*?)^```$", text, re.M | re.S), text


def _sample_xlsx(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "销售汇总"
    ws.append(["部门", "金额", "状态"])
    for row in (("华东", 1234, "已审核"), ("华南", 5678, "待审批"), ("华北", 3210, "已审核")):
        ws.append(row)
    ws2 = wb.create_sheet("明细")
    ws2.append(["客户", "订单号", "金额", "备注"])
    ws2.append(["张三", "ORD-2025-001", 200, "首单"])
    ws2.append(["李四", "ORD-2025-002", 450, "VIP"])
    path = tmp_path / "sales_2025.xlsx"
    wb.save(path)
    return path


def _key_shape(obj):
    """Nested key structure (dict keys, list element shapes) without values."""
    if isinstance(obj, dict):
        return {k: _key_shape(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_key_shape(v) for v in obj]
    return type(obj).__name__ if isinstance(obj, (bool, str)) else "num" if obj is not None else None


def test_6_readme_json_sample_matches_real_output(tmp_path, monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    blocks, text = _readme_blocks("json")
    assert "sheet_name" not in text and "3 种分块器" not in text
    sample = next(json.loads(b) for b in blocks if '"chunk_count"' in b)
    monkeypatch.chdir(tmp_path)
    _sample_xlsx(tmp_path)
    res = CliRunner().invoke(
        cli.app, ["convert", "sales_2025.xlsx", "--chunk", "--chunk-strategy", "markdown", "--json"]
    )
    assert res.exit_code == 0, res.output
    real = json.loads(res.stdout)
    assert _key_shape(sample) == _key_shape(real)
    assert set(sample[0]) == set(real[0]) and set(sample[0]["chunks"][0]["metadata"]) >= {
        "chunk_index", "chunk_count"}
    # values that do not vary between runs are the real ones too
    for key in ("markdown", "chunks", "metadata", "status", "chunk_count"):
        assert sample[0][key] == real[0][key], key
    md_blocks = re.findall(r"^````markdown\n(.*?)^````$", text, re.M | re.S)
    assert md_blocks[0].rstrip("\n") == real[0]["markdown"]


def test_6_readme_jsonl_sample_matches_export(tmp_path, monkeypatch):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    blocks, _ = _readme_blocks("jsonl")
    sample = [json.loads(line) for line in blocks[0].splitlines() if line.strip()]
    monkeypatch.chdir(tmp_path)
    _sample_xlsx(tmp_path)
    res = CliRunner().invoke(cli.app, [
        "convert", "sales_2025.xlsx", "--chunk", "--chunk-strategy", "markdown",
        "--output-dir", "out", "--export-chunks",
    ])
    assert res.exit_code == 0, res.output
    real = [json.loads(line) for line in (tmp_path / "out" / "sales_2025.chunks.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert sample == real
