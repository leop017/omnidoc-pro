"""Regression tests for the external review fixes on top of 0.3.18.

* 2b enhanced Word tables: a ``|`` inside a cell is escaped, so the row keeps
  its column count (header behaviour unchanged).
* 3  Excel standard Markdown is built from one parse; output is identical to
  the previous ``html_to_md(_escape_table_cells(...))`` path.
* 4  ``user:pass@`` is dropped from URL sources (result, ``--json``, human
  header, JSONL, SSRF-blocked result); the query string is kept.
* 5  the LLM API key is masked in image-caption / PDF-vision warnings,
  before the 200-character cut.
* 6  JSONL chunk export escapes U+2028 / U+2029 / U+0085.
* 7  ``-f html/json`` on a MarkItDown format warns; CLI help says so.
* 8a ``--`` in a sheet / file name cannot close the ``<!-- -->`` header.

LLM calls are mocked; no network.
"""

from __future__ import annotations

import html as html_mod
import json
import random
import sys

import pytest

from omnidoc import get_controller
from omnidoc.core.config import OmniDocConfig

KEY = "sk-LEAKED-0123456789abcdef"


def _convert(path, **kw):
    return get_controller().convert(str(path), OmniDocConfig(**kw))


def _llm_cfg(**extra):
    cfg = OmniDocConfig()
    cfg.llm.enabled = True
    cfg.llm.base_url = "http://gateway.invalid/v1"
    cfg.llm.model = "m"
    cfg.llm.api_key = KEY
    for k, v in extra.items():
        setattr(cfg, k, v)
    return cfg


# ── 2b: enhanced Word table cells with "|" ──────────────────────


def _pipe_docx(path):
    from docx import Document as Docx

    d = Docx()
    d.add_paragraph("before a | b outside")
    t = d.add_table(rows=2, cols=3)
    for c, text in enumerate(["或运算", "x", "y"]):
        t.rows[0].cells[c].text = text
    t.rows[1].cells[0].text = "op"
    t.rows[1].cells[1].text = "a | b"
    cell = t.rows[1].cells[2]
    cell.paragraphs[0].add_run("含").bold = True
    cell.paragraphs[0].add_run("|竖线")
    d.save(str(path))
    return path


class TestWordEnhancedCellPipes:
    def test_pipe_in_cell_keeps_column_count(self, tmp_path):
        p = _pipe_docx(tmp_path / "pipe.docx")
        md = _convert(p, enhanced_md=True).markdown
        rows = [ln for ln in md.splitlines() if ln.startswith("|") and "a" in ln and "op" in ln]
        assert rows, md
        row = rows[0]
        assert "a \\| b" in row
        assert "\\|竖线" in row
        # 3 columns -> 4 unescaped separators
        assert len([i for i, ch in enumerate(row) if ch == "|" and row[i - 1:i] != "\\"]) == 4

    def test_text_outside_tables_untouched(self, tmp_path):
        p = _pipe_docx(tmp_path / "pipe.docx")
        md = _convert(p, enhanced_md=True).markdown
        assert "before a | b outside" in md

    def test_html_without_cell_pipe_returned_as_is(self):
        from omnidoc.engines.deep._word import _escape_cell_pipes

        h = "<p>a | b</p><table><tr><td>x</td></tr></table>"
        assert _escape_cell_pipes(h) is h
        h2 = "<table><tr><td>x</td></tr></table>"
        assert _escape_cell_pipes(h2) is h2

    def test_nested_table_escaped_once(self):
        from omnidoc.engines.deep._word import _escape_cell_pipes

        h = "<table><tr><td><table><tr><td>a|b</td></tr></table></td></tr></table>"
        out = _escape_cell_pipes(h)
        assert "a\\|b" in out and "\\\\|" not in out

    def test_header_row_unchanged(self, tmp_path):
        # No header inference: mammoth emits no <th>, the first row stays a
        # data row exactly as before (only the pipe escape is new).
        from docx import Document as Docx

        d = Docx()
        t = d.add_table(rows=2, cols=2)
        t.rows[0].cells[0].text = "h1"
        t.rows[0].cells[1].text = "h2"
        t.rows[1].cells[0].text = "a|b"
        t.rows[1].cells[1].text = "c"
        d.save(str(tmp_path / "h.docx"))
        md = _convert(tmp_path / "h.docx", enhanced_md=True).markdown
        lines = [ln for ln in md.splitlines() if ln.startswith("|")]
        assert lines[0].replace(" ", "") == "|||"
        assert "h1" in lines[2] and "a\\|b" in lines[3]


# ── 3: Excel standard Markdown, one parse, same output ───────────


def _reference_md_standard(rows_data, max_cols):
    """The previous implementation, verbatim (three html.parser passes)."""
    import markdownify
    from bs4 import BeautifulSoup, Tag

    from omnidoc.engines.deep._utils import escape_md_cell, safe_str

    def _cell(v, tag):
        text = html_mod.escape(safe_str(v))
        return f"<{tag}>&nbsp;</{tag}>" if text == "" else f"<{tag}>{text}</{tag}>"

    head = rows_data[0] if rows_data else []
    rows = ["<tr>" + "".join(_cell(head[c] if c < len(head) else "", "th") for c in range(max_cols)) + "</tr>"]
    for r in rows_data[1:]:
        rows.append("<tr>" + "".join(_cell(r[c] if c < len(r) else "", "td") for c in range(max_cols)) + "</tr>")
    soup = BeautifulSoup("<table>" + "\n".join(rows) + "</table>", "html.parser")
    for cell in soup.find_all(["th", "td"]):
        if isinstance(cell, Tag):
            cur = cell.get_text()
            esc = escape_md_cell(cur)
            if esc != cur:
                cell.string = esc
    soup2 = BeautifulSoup(str(soup), "html.parser")
    for tag in soup2(["script", "style"]):
        tag.extract()
    return markdownify.markdownify(str(soup2), heading_style=markdownify.ATX).strip()


_FUZZ = list("ab_*|#-<>&;\\`\t \n\r\xa0\u3000\x0b\x0c\x85\u2028中文1.)") + [
    "&nbsp;", "&amp;", "<br>", "<b>x</b>", "<!--", "-->", "\x00", "\x01", "  ", "<script>x</script>",
    "</td>", "<![CDATA[", "\U0001F600",
]


class TestExcelStandardMdIdentical:
    @pytest.mark.parametrize("seed", [0, 1, 2])
    def test_fuzz_identical_to_previous_path(self, seed):
        from omnidoc.engines.deep._excel import ExcelBuilder

        rnd = random.Random(seed)
        mc = rnd.randint(1, 6)
        rows = [
            ["".join(rnd.choice(_FUZZ) for _ in range(rnd.randint(0, 9))) for _ in range(rnd.randint(0, mc))]
            for _ in range(300)
        ]
        assert ExcelBuilder()._generate_md_standard(rows, mc) == _reference_md_standard(rows, mc)

    @pytest.mark.parametrize("rows", [
        [["x"]], [[""]], [[" "]], [["\n"]], [["h"], ["  \t "]], [["|"], ["\\|"]],
        [["*_*"], ["a__b"]], [["<script>alert(1)</script>"], ["<style>p{}</style>"]],
    ])
    def test_edge_cases_identical(self, rows):
        from omnidoc.engines.deep._excel import ExcelBuilder

        mc = max(len(r) for r in rows)
        assert ExcelBuilder()._generate_md_standard(rows, mc) == _reference_md_standard(rows, mc)

    def test_escape_table_cells_still_returns_html(self):
        from omnidoc.engines.deep._excel import ExcelBuilder

        out = ExcelBuilder._escape_table_cells("<table><tr><td>a|b</td></tr></table>")
        assert out == "<table><tr><td>a\\|b</td></tr></table>"


# ── 4: URL userinfo ──────────────────────────────────────────────


class TestUrlUserinfo:
    @pytest.mark.parametrize("src,want", [
        ("http://u:p@h:1/a?t=1#f", "http://h:1/a?t=1#f"),
        ("https://user@example.com", "https://example.com"),
        ("http://u:p@h?token=T", "http://h?token=T"),
        ("https://h/p?x=a@b", "https://h/p?x=a@b"),
        ("http://h/a@b/c", "http://h/a@b/c"),
        ("C:/dir/x@y.docx", "C:/dir/x@y.docx"),
        ("/tmp/a@b.md", "/tmp/a@b.md"),
        ("http://example.com/x", "http://example.com/x"),
    ])
    def test_redact(self, src, want):
        from omnidoc.core.document import redact_url_userinfo

        assert redact_url_userinfo(src) == want

    URL = "http://user:s3cretPW@127.0.0.1:8766/page.html?token=TOK123"

    def test_blocked_url_result_has_no_password(self):
        r = get_controller().convert(self.URL, OmniDocConfig())
        assert r.source == "http://127.0.0.1:8766/page.html?token=TOK123"
        blob = json.dumps(r.to_dict(), ensure_ascii=False)
        assert "s3cretPW" not in blob and "user:" not in blob
        assert "TOK123" in r.source  # query strings are not hidden

    def test_cli_json_and_human_header(self):
        from typer.testing import CliRunner

        from omnidoc.ui import cli

        for extra in ([], ["--json"]):
            res = CliRunner().invoke(cli.app, ["convert", self.URL, *extra])
            assert "s3cretPW" not in res.output
            assert "127.0.0.1:8766/page.html" in res.output

    def test_engine_error_message_redacted(self, monkeypatch):
        from omnidoc.engines import markitdown_engine as me

        monkeypatch.setattr(me, "_is_safe_url", lambda u: True)

        def boom(self, source, config):
            raise RuntimeError(f"fetch failed for {source} (auth user:s3cretPW@)")

        monkeypatch.setattr(me.MarkItDownEngine, "_convert", boom)
        r = me.MarkItDownEngine().convert_document(self.URL, {})
        assert "s3cretPW" not in r.markdown and "s3cretPW" not in " ".join(r.errors)
        assert r.source == "http://127.0.0.1:8766/page.html?token=TOK123"

    def test_fetch_still_gets_credentials_and_jsonl_is_clean(self, monkeypatch, tmp_path):
        from omnidoc.core.document import export_chunks_jsonl
        from omnidoc.engines import markitdown_engine as me

        seen = []
        monkeypatch.setattr(me, "_is_safe_url", lambda u: True)

        def fake(self, source, config):
            seen.append(source)
            return "# Page\n\nhello world " * 5

        monkeypatch.setattr(me.MarkItDownEngine, "_convert", fake)
        cfg = OmniDocConfig()
        cfg.chunking.enabled = True
        r = get_controller().convert(self.URL, cfg)
        assert seen == [self.URL]
        assert r.chunks
        out = export_chunks_jsonl(r, str(tmp_path / "c.jsonl"))
        text = open(out, encoding="utf-8").read()
        assert "s3cretPW" not in text
        assert json.loads(text.splitlines()[0])["source"] == "http://127.0.0.1:8766/page.html?token=TOK123"

    def test_webui_rejected_list_redacted(self):
        from omnidoc.ui.webui import _url_rejected_markdown

        md = _url_rejected_markdown(["ftp://u:s3cretPW@host/x"])
        assert "s3cretPW" not in md and "ftp://host/x" in md


# ── 5: LLM key masking ───────────────────────────────────────────


class TestMaskApiKey:
    def test_mask_helper(self):
        from omnidoc.ai.llm_service import mask_api_key

        assert mask_api_key(f"bad key {KEY}!", {"api_key": KEY}) == "bad key ****!"
        assert mask_api_key(f"bad key {KEY}!", KEY) == "bad key ****!"
        assert mask_api_key("nothing", {"api_key": KEY}) == "nothing"
        assert mask_api_key("x", {}) == "x"
        # Short keys are not masked (would garble ordinary text).
        assert mask_api_key("test test", {"api_key": "test"}) == "test test"

    def test_run_bounded_masks_before_cut(self):
        from omnidoc.ai.llm_service import _run_bounded

        def worker(client, llm, url):
            raise RuntimeError(f"Invalid API key provided: {KEY}")

        # A label long enough that the key straddles the 200-char cut.
        url = "http://img.example/" + "a" * 150 + ".png"
        _, failures = _run_bounded(object(), {"api_key": KEY}, [("r", url)], worker=worker)
        assert failures and len(failures[0]) <= 200
        assert "sk-LEAKED" not in failures[0]

    def test_enhancer_failure_warnings_masked(self, monkeypatch, tmp_path):
        import omnidoc.ai.llm_service as ls

        monkeypatch.setattr(ls, "build_client", lambda llm: object())

        def bad(client, llm, url):
            raise RuntimeError(f"401 Invalid API key provided: {KEY}")

        monkeypatch.setattr(ls, "_describe_one", bad)
        md = tmp_path / "a.md"
        md.write_text("x ![](http://img.example/a.png)\n\n![](http://img.example/b.png)\n", encoding="utf-8")
        r = get_controller().convert(str(md), _llm_cfg())
        joined = " ".join(r.warnings)
        assert "LLM" in joined or "图像" in joined
        assert "sk-LEAKED" not in joined

    def test_enhancer_exception_masked(self, monkeypatch, tmp_path):
        import omnidoc.ai.llm_service as ls

        monkeypatch.setattr(ls, "build_client", lambda llm: object())

        def explode(*a, **k):
            raise RuntimeError(f"boom {KEY}")

        monkeypatch.setattr(ls, "_run_bounded", explode)
        md = tmp_path / "a.md"
        md.write_text("![](http://img.example/a.png)\n", encoding="utf-8")
        r = get_controller().convert(str(md), _llm_cfg())
        assert any("****" in w for w in r.warnings)
        assert KEY not in " ".join(r.warnings)

    def test_pipeline_enhance_exception_masked(self):
        from omnidoc.core.document import DocumentResult
        from omnidoc.processors.pipeline import ProcessingPipeline

        class Bad:
            name = "bad"

            def enhance(self, result, config):
                raise RuntimeError(f"gateway said {KEY}")

        r = DocumentResult(source="a.md", markdown="x")
        cfg = {"llm": {"enabled": True, "api_key": KEY}}
        out = ProcessingPipeline(enhancer=Bad())._enhance(r, cfg)
        assert any("****" in w for w in out.warnings)
        assert KEY not in " ".join(out.warnings)

    def test_pdf_vision_failures_masked(self, monkeypatch, tmp_path):
        import pypdfium2 as pdfium

        from omnidoc.ai import pdf_vision

        pdf = pdfium.PdfDocument.new()
        pdf.new_page(200, 200)
        p = tmp_path / "blank.pdf"
        pdf.save(str(p))
        pdf.close()

        def bad(client, llm, uri):
            raise RuntimeError(f"Invalid API key provided: {KEY}")

        monkeypatch.setattr(pdf_vision, "_transcribe_one", bad)
        _, warnings, _ = pdf_vision.apply_pdf_vision(
            str(p), "", {"llm": {"api_key": KEY, "model": "m"}}, client=object()
        )
        joined = " ".join(warnings)
        assert "PDF" in joined and "sk-LEAKED" not in joined

    def test_markitdown_engine_exception_masked(self, monkeypatch, tmp_path):
        from omnidoc.engines import markitdown_engine as me

        def boom(self, source, config):
            raise RuntimeError(f"vision failed: {KEY}")

        monkeypatch.setattr(me.MarkItDownEngine, "_convert", boom)
        src = tmp_path / "a.csv"
        src.write_text("a,b\n1,2\n", encoding="utf-8")
        r = me.MarkItDownEngine().convert_document(str(src), {"llm": {"api_key": KEY}})
        assert KEY not in r.markdown and KEY not in " ".join(r.errors)


# ── 6: JSONL line separators ─────────────────────────────────────


class TestJsonlLineSeparators:
    def test_export_escapes_unicode_line_breaks(self, tmp_path):
        from omnidoc.core.document import Chunk, DocumentResult, export_chunks_jsonl

        texts = ["a\u2028b", "c\u2029d", "e\x85f", "plain"]
        r = DocumentResult(source="s\u2028.md", chunks=[Chunk(text=t) for t in texts])
        out = export_chunks_jsonl(r, str(tmp_path / "c.jsonl"))
        raw = open(out, encoding="utf-8").read()
        assert "\u2028" not in raw and "\u2029" not in raw and "\x85" not in raw
        lines = raw.splitlines()
        assert len(lines) == len(texts)
        assert [json.loads(ln)["text"] for ln in lines] == texts
        assert json.loads(lines[0])["source"] == "s\u2028.md"

    def test_plain_lines_unchanged(self, tmp_path):
        from omnidoc.core.document import Chunk, DocumentResult, export_chunks_jsonl

        r = DocumentResult(source="a.md", chunks=[Chunk(text="中文 \"q\" \\ \n x")])
        raw = open(export_chunks_jsonl(r, str(tmp_path / "c.jsonl")), encoding="utf-8").read()
        assert raw == json.dumps(
            {"source": "a.md", "engine": "", "start_index": 0, "end_index": 0, "metadata": {},
             "text": "中文 \"q\" \\ \n x"},
            ensure_ascii=False,
        ) + "\n"


# ── 7: -f html/json on MarkItDown formats ────────────────────────


class TestOutputFmtIgnoredWarning:
    @pytest.mark.parametrize("fmt", ["html", "json"])
    def test_csv_warns(self, tmp_path, fmt):
        p = tmp_path / "t.csv"
        p.write_text("a,b\n1,2\n", encoding="utf-8")
        r = _convert(p, output_fmt=fmt)
        assert r.engine == "markitdown" and r.success
        assert any("仅对 Word/Excel" in w for w in r.warnings)

    def test_csv_md_no_warning(self, tmp_path):
        p = tmp_path / "t.csv"
        p.write_text("a,b\n1,2\n", encoding="utf-8")
        r = _convert(p)
        assert not any("仅对 Word/Excel" in w for w in r.warnings)

    def test_excel_html_no_warning(self, tmp_path):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.active.append(["a", "b"])
        wb.active.append([1, 2])
        wb.save(str(tmp_path / "t.xlsx"))
        r = _convert(tmp_path / "t.xlsx", output_fmt="html")
        assert r.engine == "deep"
        assert not any("仅对 Word/Excel" in w for w in r.warnings)

    def test_cli_help_says_word_excel_only(self):
        import typer

        from omnidoc.ui import cli

        cmd = typer.main.get_command(cli.app).commands["convert"]
        opt = next(p for p in cmd.params if "--output-fmt" in p.opts)
        assert "html/json 仅对 Word/Excel 生效" in opt.help


# ── 8a: "--" in names inside comment headers ─────────────────────


class TestCommentHeaderNames:
    def test_comment_safe(self):
        from omnidoc.engines.deep._utils import comment_safe

        assert comment_safe("a-->b") == "a- ->b"
        assert comment_safe("x---y") == "x- - -y"
        assert comment_safe("plain-name") == "plain-name"
        assert "--" not in comment_safe("<!--a-->")

    def test_sheet_name_cannot_close_comment(self, tmp_path):
        import openpyxl
        from bs4 import BeautifulSoup

        wb = openpyxl.Workbook()
        wb.active.title = "a-->b"
        wb.active.append(["h"])
        wb.active.append(["v"])
        p = tmp_path / "x--y.xlsx"
        wb.save(str(p))
        md = _convert(p).markdown
        header = md.splitlines()[0]
        assert header.startswith("<!-- ") and header.endswith(" -->")
        assert header.count("-->") == 1
        visible = BeautifulSoup(header, "html.parser").get_text()
        assert visible.strip() == ""

    def test_docx_name_cannot_close_comment(self, tmp_path):
        from docx import Document as Docx

        d = Docx()
        d.add_paragraph("hi")
        # Windows 文件名不允许 ">"，那里只测 "--"；其他平台额外覆盖 "-->"
        name = "re--port--x.docx" if sys.platform == "win32" else "re--port-->x.docx"
        p = tmp_path / name
        d.save(str(p))
        header = _convert(p).markdown.splitlines()[0]
        assert header.startswith("<!--") and header.endswith("-->")
        assert header.count("-->") == 1
        assert "--" not in header[len("<!--") : -len("-->")]

    def test_plain_names_unchanged(self, tmp_path):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.active.title = "Sheet-1"
        wb.active.append(["h"])
        wb.active.append(["v"])
        wb.save(str(tmp_path / "my-file.xlsx"))
        md = _convert(tmp_path / "my-file.xlsx").markdown
        assert md.splitlines()[0] == "<!-- source: my-file.xlsx | sheet: Sheet-1 | rows: 1 | cols: 1 -->"


class TestWebUISignature:
    def test_signature_has_author_repo_and_version(self):
        import omnidoc
        from omnidoc.ui.webui import AUTHOR_URL, REPO_URL, _signature_markdown

        sig = _signature_markdown()
        assert "Made by " in sig and ">Leopold</a>" in sig
        assert AUTHOR_URL == "https://leopold.loc.cc"
        assert f'href="{AUTHOR_URL}"' in sig
        assert REPO_URL == "https://github.com/leop017/omnidoc-pro"
        assert f'href="{REPO_URL}"' in sig
        assert f"v{omnidoc.__version__}" in sig

    def test_build_app_includes_signature(self):
        from omnidoc.ui.webui import build_app

        app = build_app()
        texts = [getattr(b, "value", "") or "" for b in app.blocks.values()]
        assert any(">Leopold</a>" in str(t) for t in texts)
