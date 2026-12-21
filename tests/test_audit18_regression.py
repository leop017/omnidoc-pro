"""Regression tests for the fixes found by the 0.3.18 audit (C2-C5, C7-C9).

* C2 the default cleaner only runs on the formats it is designed for:
  plain-text / data / code files (.tsv .json .jsonl .log .txt .xml .yaml
  .sql .py ...) come out unchanged; .md / .rst / .csv / Word keep cleaning.
* C3 a multi-sheet workbook converted with ``-f json`` gives one valid JSON
  object (without the internal ``sn_clean`` key); files stay per sheet.
* C4 LLM captions go after the line (or table) holding the image, never
  inside a link or a table row, and never pull the next line into the quote.
* C5 a merge across the whole row (``A1:XFD1``) no longer widens the table
  to 16384 columns.
* C7 an unusable ``--output-dir`` is an argument error (exit 2), not a
  traceback.
* C8 ``--export-chunks`` without ``--chunk`` warns on stderr.
* C9 uncaught CLI exceptions never print locals (the API key); typer floor.

LLM calls are mocked.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from omnidoc import get_controller
from omnidoc.core.config import OmniDocConfig

ROOT = Path(__file__).resolve().parent.parent


def _convert(path, **kw):
    return get_controller().convert(str(path), OmniDocConfig(**kw))


# ── C2: cleaner allow-list ───────────────────────────────────────

_RAW_SAMPLES = {
    "tsv": "id\tname\tqty\n1\tapple\t3\n2\t\t5\n2\t\t5\n",
    "json": '[\n 1,\n 1,\n "a  b"\n]\n',
    "jsonl": '{"a": 1}\n{"a": 1}\n',
    "ndjson": '{"a": 1}\n{"a": 1}\n',
    "log": "INFO  start\nINFO  start\n- 1 -\n",
    "txt": "line\nline\n第 3 页\na  b\n",
    "xml": "<r>\n  <b>1</b>\n  <b>1</b>\n</r>\n",
    "yaml": "a:\n  - x\n  - x\n",
    "yml": "a:\n  - x\n  - x\n",
    "sql": "INSERT INTO t VALUES (1);\nINSERT INTO t VALUES (1);\nSELECT  a,  b FROM t;\n",
    "py": "x = 1\nx = 1\ny  =  2\n",
}


class TestCleanerAllowList:
    @pytest.mark.parametrize("ext", sorted(_RAW_SAMPLES))
    def test_plain_text_formats_pass_through_convert(self, tmp_path, ext):
        src = _RAW_SAMPLES[ext]
        p = tmp_path / f"data.{ext}"
        p.write_text(src, encoding="utf-8")
        r = _convert(p)
        assert r.success, r.errors
        # Tabs, repeated records, runs of spaces and page-number-like lines
        # are all data here: nothing is dropped or merged.
        assert r.markdown.strip() == src.strip()

    def test_tsv_cells_stay_aligned_in_cli_json(self, tmp_path):
        from typer.testing import CliRunner

        from omnidoc.ui import cli

        p = tmp_path / "d.tsv"
        p.write_text(_RAW_SAMPLES["tsv"], encoding="utf-8")
        res = CliRunner().invoke(cli.app, ["convert", str(p), "--json"])
        assert res.exit_code == 0
        md = json.loads(res.stdout)[0]["markdown"]
        assert md.splitlines()[2:] == ["2\t\t5", "2\t\t5"]

    def test_markdown_is_still_cleaned(self, tmp_path):
        p = tmp_path / "d.md"
        p.write_text("# T\n\nline\nline\n\n第 3 页\n\na  b\n", encoding="utf-8")
        md = _convert(p).markdown
        assert "第 3 页" not in md
        assert md.count("line") == 1
        assert "a b" in md

    def test_rst_is_still_cleaned(self, tmp_path):
        p = tmp_path / "d.rst"
        p.write_text("T\n=\n\nline\nline\n\nPage 3\n", encoding="utf-8")
        md = _convert(p).markdown
        assert "Page 3" not in md and md.count("line") == 1

    def test_docx_is_still_cleaned(self, tmp_path):
        from docx import Document as Docx

        doc = Docx()
        for text in ("正文", "第 3 页", "a  b"):
            doc.add_paragraph(text)
        p = tmp_path / "d.docx"
        doc.save(p)
        md = _convert(p).markdown
        assert "第 3 页" not in md and "a b" in md

    @pytest.mark.parametrize(
        ("fmt", "is_url", "expected"),
        [
            (".docx", False, True),
            (".PDF", False, True),
            (".csv", False, True),
            (".md", False, True),
            (".html", True, True),
            (".url", True, True),  # URL without an extension = web page
            (".php", True, True),
            (".php", False, False),  # a local .php file is code
            (".json", True, False),
            (".txt", False, False),
            (".tsv", False, False),
            (".", False, False),
        ],
    )
    def test_accepts_source(self, fmt, is_url, expected):
        from omnidoc.processors.cleaners.word_md import WordMdCleaner

        assert WordMdCleaner.accepts_source(fmt, is_url) is expected

    def test_pipeline_skips_by_source_format(self):
        from omnidoc.core.document import Document, DocumentResult
        from omnidoc.processors.pipeline import default_pipeline

        rules = {"cleaning_rules": {"remove_duplicate_headers": True, "normalize_spaces": True}}
        url_json = DocumentResult(
            source="https://ex.com/api/data.json", source_format="json", markdown="a  b\na  b"
        )
        url_json.document = Document(text=url_json.markdown)
        default_pipeline()._clean(url_json, rules)
        assert url_json.markdown == "a  b\na  b"
        page = DocumentResult(source="https://ex.com/", source_format="url", markdown="a  b\nx")
        page.document = Document(text=page.markdown)
        default_pipeline()._clean(page, rules)
        assert page.markdown == "a b\nx"


# ── C3: multi-sheet xlsx -f json ─────────────────────────────────


def _two_sheet_book(path):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "A"
    ws.append(["k", "v"])
    ws.append(["a", 1])
    ws2 = wb.create_sheet("B")
    ws2.append(["k", "v"])
    ws2.append(["b", 2])
    wb.save(path)
    return path


class TestMultiSheetJson:
    def test_markdown_is_one_json_object(self, tmp_path):
        out = tmp_path / "out"
        out.mkdir()
        r = _convert(_two_sheet_book(tmp_path / "two.xlsx"), output_fmt="json", output_dir=str(out))
        payload = json.loads(r.markdown)
        assert payload["source"] == "two.xlsx"
        assert [s["sheet"] for s in payload["sheets"]] == ["A", "B"]
        assert all("sn_clean" not in s for s in payload["sheets"])
        assert payload["sheets"][1]["content"]["data"][0]["k_col1"] == "b"
        # Files on disk stay one valid JSON document per sheet.
        assert sorted(Path(p).name for p in r.output_paths) == ["two_A.json", "two_B.json"]
        for p in r.output_paths:
            assert "sheet" in json.loads(Path(p).read_text(encoding="utf-8"))["metadata"]

    def test_cli_json_markdown_parses(self, tmp_path):
        from typer.testing import CliRunner

        from omnidoc.ui import cli

        p = _two_sheet_book(tmp_path / "two.xlsx")
        res = CliRunner().invoke(cli.app, ["convert", str(p), "-f", "json", "--json"])
        assert res.exit_code == 0
        assert len(json.loads(json.loads(res.stdout)[0]["markdown"])["sheets"]) == 2

    def test_single_sheet_json_unchanged(self, tmp_path):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.active.append(["k", "v"])
        wb.active.append(["a", 1])
        wb.save(tmp_path / "one.xlsx")
        payload = json.loads(_convert(tmp_path / "one.xlsx", output_fmt="json").markdown)
        assert "sheets" not in payload and "data" in payload


# ── C4: LLM caption placement ────────────────────────────────────


def _render(md: str) -> str:
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark").enable("table").render(md)


class TestCaptionPlacement:
    @staticmethod
    def _apply(md, descs):
        from omnidoc.ai.llm_service import _apply_descriptions

        return _apply_descriptions(md, descs)

    def test_linked_image_keeps_link(self):
        out = self._apply("[![](https://ex.com/logo.png)](https://ex.com/)\nnext text", ["LOGO"])
        assert out == (
            "[![](https://ex.com/logo.png)](https://ex.com/)\n\n> 🖼️ 图片描述：LOGO\n\nnext text"
        )
        html = _render(out)
        assert '<a href="https://ex.com/"><img src="https://ex.com/logo.png"' in html
        assert "<p>next text</p>" in html  # not pulled into the quote

    def test_table_row_image_goes_after_table(self):
        md = "| a | b |\n| --- | --- |\n| ![](x.png) | 1 |\n| ![](y.png) | 2 |\nafter"
        out = self._apply(md, ["X", "Y"])
        assert out == (
            "| a | b |\n| --- | --- |\n| ![](x.png) | 1 |\n| ![](y.png) | 2 |\n\n"
            "> 🖼️ 图片描述：X\n\n> 🖼️ 图片描述：Y\n\nafter"
        )
        html = _render(out)
        assert html.count("<tr>") == 3  # header + both rows survive
        assert "<p>after</p>" in html

    def test_blank_line_after_caption_only_when_needed(self):
        assert self._apply("![](a.png)\n\nPara", ["A"]) == "![](a.png)\n\n> 🖼️ 图片描述：A\n\nPara"
        assert self._apply("![](a.png)\nPara", ["A"]) == "![](a.png)\n\n> 🖼️ 图片描述：A\n\nPara"
        assert self._apply("![](a.png)", ["A"]) == "![](a.png)\n\n> 🖼️ 图片描述：A"

    def test_alignment_skips_alt_refs_and_empty_descs(self):
        md = "![alt](q.png) ![](a.png)\n![](b.png)\n![](c.png)"
        out = self._apply(md, ["A", "", "C"])
        assert out == (
            "![alt](q.png) ![](a.png)\n\n> 🖼️ 图片描述：A\n\n![](b.png)\n![](c.png)\n\n"
            "> 🖼️ 图片描述：C"
        )

    def test_linear_time_for_many_images(self):
        md = "\n".join(f"text {i} ![](img{i}.png)" for i in range(3000)) + "x" * 3_000_000
        t = time.perf_counter()
        out = self._apply(md, ["d"] * 3000)
        assert time.perf_counter() - t < 1.0
        assert out.count("> 🖼️ 图片描述：d") == 3000

    def test_through_enhancer(self, monkeypatch):
        import omnidoc.ai.llm_service as ls
        from omnidoc.core.document import Document, DocumentResult

        monkeypatch.setattr(ls, "build_client", lambda llm: object())
        monkeypatch.setattr(ls, "_describe_one", lambda client, llm, url: "一只猫")
        md = (
            "[![](https://ex.com/logo.png)](https://ex.com/)\n\n"
            "| 名称 | 图 |\n| --- | --- |\n| 猫 | ![](https://ex.com/cat.png) |\n| 狗 | 无 |\n"
        )
        r = DocumentResult(source="https://ex.com/page", markdown=md, document=Document(text=md))
        cfg = {"llm": {"enabled": True, "base_url": "http://x/v1", "model": "m", "api_key": "k"}}
        out = ls.LlmEnhancer().enhance(r, cfg).markdown
        html = _render(out)
        assert '<a href="https://ex.com/"><img' in html
        assert html.count("<tr>") == 3
        assert out.count("一只猫") == 2


# ── C5: whole-row merge ──────────────────────────────────────────


def _full_row_book(path, title_range, start_col, rows):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.cell(1, start_col, "标题")
    ws.merge_cells(title_range)
    for j in range(3):
        ws.cell(2, start_col + j, f"h{j}")
    for i in range(rows):
        for j in range(3):
            ws.cell(3 + i, start_col + j, i * 10 + j)
    wb.save(path)
    return path


class TestFullRowMerge:
    @pytest.mark.parametrize("enhanced", [False, True])
    def test_a1_xfd1_is_clipped_and_fast(self, tmp_path, enhanced):
        p = _full_row_book(tmp_path / "full.xlsx", "A1:XFD1", 1, 200)
        t = time.perf_counter()
        r = _convert(p, enhanced_md=enhanced)
        assert time.perf_counter() - t < 10  # was > 2 min before the fix
        assert r.metadata["sheets"][0]["cols"] == 3
        assert len(r.markdown) < 20_000
        assert "| 标题 |" in r.markdown

    @pytest.mark.parametrize("enhanced", [False, True])
    def test_data_starting_at_column_c_stays_aligned(self, tmp_path, enhanced):
        p = _full_row_book(tmp_path / "c.xlsx", "C1:XFD1", 3, 3)
        r = _convert(p, enhanced_md=enhanced)
        assert r.metadata["sheets"][0]["cols"] == 5
        rows = [ln for ln in r.markdown.splitlines() if ln.startswith("|")]
        title = "| | | 标题 | 标题 | 标题 |" if enhanced else "| | | 标题 | | |"
        assert rows[0] == title
        assert rows[2] == "| | | h0 | h1 | h2 |"
        assert rows[3] == "| | | 0 | 1 | 2 |"

    def test_partial_merge_inside_data_untouched(self, tmp_path):
        p = _full_row_book(tmp_path / "w.xlsx", "A1:C1", 1, 2)
        r = _convert(p)
        assert r.metadata["sheets"][0]["cols"] == 3


# ── C7 / C8 / C9: CLI ────────────────────────────────────────────


def _cli(args):
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    return CliRunner().invoke(cli.app, ["convert", *args])


class TestCliArgs:
    def test_output_dir_is_a_file_is_argument_error(self, tmp_path):
        src = tmp_path / "a.md"
        src.write_text("# T\n", encoding="utf-8")
        blocker = tmp_path / "afile"
        blocker.write_text("x", encoding="utf-8")
        res = _cli([str(src), "--output-dir", str(blocker), "--llm-api-key", "sk-SECRET123"])
        assert res.exit_code == 2
        assert "--output-dir" in res.output and "❌" in res.output
        assert res.exception is None or isinstance(res.exception, SystemExit)
        assert "Traceback" not in res.output and "sk-SECRET123" not in res.output

    def test_output_dir_under_a_file_is_argument_error(self, tmp_path):
        src = tmp_path / "a.md"
        src.write_text("# T\n", encoding="utf-8")
        (tmp_path / "afile").write_text("x", encoding="utf-8")
        res = _cli([str(src), "--output-dir", str(tmp_path / "afile" / "sub")])
        assert res.exit_code == 2

    def test_export_chunks_without_chunk_warns(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        src = tmp_path / "a.md"
        src.write_text("# T\n\nhello\n", encoding="utf-8")
        res = _cli([str(src), "--export-chunks", "--json"])
        assert res.exit_code == 0
        assert "--export-chunks" in res.stderr and "--chunk" in res.stderr
        assert json.loads(res.stdout)[0]["source"] == str(src)  # stdout stays pure JSON
        assert not list(tmp_path.glob("*.chunks.jsonl"))

    def test_export_chunks_with_chunk_no_warning(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        src = tmp_path / "a.md"
        src.write_text("# T\n\nhello\n", encoding="utf-8")
        res = _cli([str(src), "--chunk", "--export-chunks"])
        assert res.exit_code == 0
        assert "需要同时启用" not in res.stderr
        assert list(tmp_path.glob("*.chunks.jsonl"))


class TestNoLocalsInTracebacks:
    def test_app_disables_locals(self):
        from omnidoc.ui import cli

        assert cli.app.pretty_exceptions_show_locals is False

    def test_app_disables_locals_explicitly(self, monkeypatch):
        # Newer typer already defaults to False; typer < 0.12 defaulted to
        # True, so the app must pass it explicitly. Rebuild the module with a
        # Typer that records its arguments.
        import importlib

        import typer

        from omnidoc.ui import cli

        seen: dict = {}

        class _Recording(typer.Typer):
            def __init__(self, *args, **kwargs):
                seen.update(kwargs)
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(typer, "Typer", _Recording)
        try:
            importlib.reload(cli)
        finally:
            monkeypatch.undo()
            importlib.reload(cli)
        assert seen.get("pretty_exceptions_show_locals") is False

    def test_typer_floor_supports_current_click(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'^cli = \["typer>=([\d.]+)"\]', text, re.M)
        assert m, "cli extra must pin a typer floor"
        floor = tuple(int(x) for x in m.group(1).split("."))
        # typer < 0.13 misparses options with click >= 8.3; gradio needs >= 0.12.
        assert floor >= (0, 13, 0)
