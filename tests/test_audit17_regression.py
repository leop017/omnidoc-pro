"""Regression tests for the fixes found by the 0.3.17 audit (R01-R04, R06-R09).

* R01 output-name registries ignore case / Unicode normalisation
  (``Report`` / ``report`` would overwrite each other on Windows / macOS).
* R02 a line starting with inline ```` ```code``` ```` is not a fence opener.
* R03 the plain-text echo check never loads the whole binary file.
* R04 percent-encoded / ``?query`` relative image refs resolve locally.
* R06 ``scripts/release.py pypi`` keeps the token out of argv.
* R07 legacy .doc -> md does not turn quotes into ``&#x27;`` / ``&quot;``.
* R08 Excel -> json: a merged header's leg keeps the merged header.
* R09 pdf_vision only strips ONE wrapping fence.

LLM / network calls are mocked and ``textract`` is stubbed.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import tracemalloc
import types
from pathlib import Path

import pytest

from omnidoc.core.config import OmniDocConfig

ROOT = Path(__file__).resolve().parent.parent

# ── R01: case-insensitive output-name collisions ─────────────────


class TestCaseInsensitiveOutputNames:
    def test_deep_engine_claim_name_ignores_case(self):
        from omnidoc.engines.deep_engine import DeepEngine

        used: set[str] = set()
        a = DeepEngine._claim_name("Report_docx.md", used)
        b = DeepEngine._claim_name("report_docx.md", used)
        assert a == "Report_docx.md"  # original spelling kept
        assert a.casefold() != b.casefold()
        assert b == "report_docx_1.md"

    def test_unicode_normalisation_counts_as_collision(self):
        from omnidoc.engines.deep_engine import DeepEngine

        used: set[str] = set()
        a = DeepEngine._claim_name("caf\u00e9.md", used)  # NFC
        b = DeepEngine._claim_name("cafe\u0301.md", used)  # NFD
        assert a != b and b.endswith("_1.md")

    def test_cli_chunk_names_ignore_case(self):
        from omnidoc.ui.cli import _unique_cli_name

        used: set[str] = set()
        names = [_unique_cli_name(s, "chunks.jsonl", used) for s in ("Report", "report", "REPORT")]
        assert len({n.casefold() for n in names}) == 3
        assert names[0] == "Report.chunks.jsonl"

    def test_webui_download_names_ignore_case(self):
        from omnidoc.ui.webui import _unique_download_name

        used: set[str] = set()
        a = _unique_download_name("A/Report.docx", "md", used)
        b = _unique_download_name("B/report.docx", "md", used)
        assert a == "Report.md" and b == "report_1.md"

    def test_batch_writes_distinct_files(self, tmp_path):
        from docx import Document as Docx

        from omnidoc import get_controller

        srcs = []
        for d, name, text in (("A", "Report.docx", "AAA"), ("B", "report.docx", "BBB")):
            (tmp_path / d).mkdir()
            doc = Docx()
            doc.add_paragraph(text)
            doc.save(tmp_path / d / name)
            srcs.append(str(tmp_path / d / name))
        out = tmp_path / "out"
        out.mkdir()
        res = get_controller().convert_batch(srcs, OmniDocConfig(output_dir=str(out)))
        names = [os.path.basename(r.output_paths[0]) for r in res]
        assert len({n.casefold() for n in names}) == 2, names


# ── R02: inline triple-backtick code is not a fence ──────────────

_R02_DOC = (
    "# 安装\n\n```pip install omnidoc-pro``` 即可安装。\n\n"
    "# 用法\n\n运行   omnidoc   convert。\n\n第 3 页\n\n# 许可证\n\nGPL-3.0\n"
)


class TestInlineTripleBacktick:
    def test_chunker_keeps_later_headings(self):
        from omnidoc.processors.chunkers.markdown import MarkdownChunker, _fenced_ranges

        assert _fenced_ranges(_R02_DOC) == []
        headers = [c.metadata["header"] for c in MarkdownChunker().chunk(_R02_DOC, {})]
        assert headers == ["安装", "用法", "许可证"]

    def test_cleaner_does_not_mask_rest_as_code(self):
        from omnidoc.processors.cleaners.word_md import WordMdCleaner

        rules = {"remove_page_numbers": True, "normalize_spaces": True}
        cleaned = WordMdCleaner().clean(_R02_DOC, {"cleaning_rules": rules})
        assert "第 3 页" not in cleaned
        assert "运行   omnidoc" not in cleaned

    def test_real_fences_still_detected(self):
        from omnidoc.processors.chunkers.markdown import _fenced_ranges
        from omnidoc.processors.markdown_fences import is_fence_opener

        text = "```py\n# not a heading\n```\n~~~ a`b\n# also code\n~~~\n"
        assert len(_fenced_ranges(text)) == 2
        assert is_fence_opener("~~~", " a`b")  # tilde info may contain backticks
        assert not is_fence_opener("```", "x``` tail")


# ── R03: echo check is bounded in memory ─────────────────────────


class TestEchoCheckMemory:
    @pytest.mark.parametrize("tail", [b"", b"\xff\xfe"], ids=["ascii-end", "non-ascii-end"])
    def test_large_binary_not_loaded_whole(self, tmp_path, monkeypatch, tail):
        from omnidoc.engines import markitdown_engine as me

        # A small read piece keeps the streaming path's own footprint tiny, so
        # the bound below separates "streams" from "reads the whole file".
        monkeypatch.setattr(me, "_ECHO_CHUNK", 64 * 1024, raising=False)
        size = 8 * 1024 * 1024
        path = tmp_path / "big.pdf"
        path.write_bytes(b"%PDF-1.7\n" + os.urandom(size) + b"%%EOF" + tail)
        tracemalloc.start()
        try:
            assert me._is_plain_text_echo(str(path), "Page one.\n\nPage two.") is False
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 2 * 1024 * 1024, f"peak {peak} bytes for a {size}-byte file"

    def test_echo_still_detected_across_chunks(self, tmp_path):
        from omnidoc.engines import markitdown_engine as me

        # CRLF text longer than one read piece, with a CRLF straddling the
        # piece boundary, must still be recognised as an echo of its LF form.
        body = ("x" * (me._ECHO_CHUNK - 1) + "\r\n" + "第二行 éß\r\n") * 2
        path = tmp_path / "fake.docx"
        path.write_bytes(("\n  " + body + "  \n").encode("utf-8"))
        md = body.replace("\r\n", "\n").strip()
        assert me._is_plain_text_echo(str(path), md) is True
        assert me._is_plain_text_echo(str(path), md + "!") is False
        assert me._is_plain_text_echo(str(path), md[:-1]) is False


# ── R04: encoded / query-string relative image refs ──────────────

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class TestRelativeImageDecoding:
    @pytest.fixture
    def folder(self, tmp_path):
        (tmp_path / "doc").mkdir()
        (tmp_path / "doc" / "my img.png").write_bytes(_PNG)
        (tmp_path / "doc" / "logo.png").write_bytes(_PNG)
        (tmp_path / "secret.png").write_bytes(_PNG)
        return tmp_path

    @pytest.mark.parametrize(
        "ref, name",
        [("my%20img.png", "my img.png"), ("logo.png?v=2", "logo.png"), ("logo.png#x", "logo.png")],
    )
    def test_decoded_ref_resolves(self, folder, ref, name):
        from omnidoc.ai.llm_service import _resolve_relative_image

        src = str(folder / "doc" / "page.html")
        assert _resolve_relative_image(ref, src) == str(folder / "doc" / name)

    @pytest.mark.parametrize("ref", ["..%2fsecret.png", "%2e%2e/secret.png", "missing%20x.png"])
    def test_decoded_ref_cannot_escape_or_invent(self, folder, ref):
        from omnidoc.ai.llm_service import _resolve_relative_image

        assert _resolve_relative_image(ref, str(folder / "doc" / "page.html")) == ref

    def test_all_images_described_end_to_end(self, folder, monkeypatch):
        import omnidoc.ai.llm_service as ls
        from omnidoc import get_controller

        src = folder / "doc" / "page.html"
        src.write_text(
            '<html><body><p>A</p><img src="my%20img.png"><p>B</p>'
            '<img src="logo.png?v=2"><p>C</p></body></html>',
            encoding="utf-8",
        )
        sent: list[str] = []

        class _Completions:
            def create(self, **kw):
                url = kw["messages"][0]["content"][1]["image_url"]["url"]
                sent.append(url)
                if not url.startswith("data:"):
                    raise ValueError("400 invalid image_url")
                msg = types.SimpleNamespace(content="一张图片")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=_Completions()))
        monkeypatch.setattr(ls, "build_client", lambda llm: client)
        cfg = OmniDocConfig()
        cfg.llm.enabled, cfg.llm.base_url, cfg.llm.api_key, cfg.llm.model = True, "http://x/v1", "k", "m"
        get_controller().convert(str(src), cfg)
        assert len(sent) == 2 and all(u.startswith("data:") for u in sent)


# ── R06: release script keeps the PyPI token out of argv ─────────


def _load_release():
    spec = importlib.util.spec_from_file_location("_omnidoc_release", ROOT / "scripts" / "release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pypi_token_not_in_argv(monkeypatch, tmp_path):
    rel = _load_release()
    token = "pypi-AgEIcHlwaS5vcmcSECRETTOKEN"
    monkeypatch.setenv("PYPI_TOKEN", token)
    calls = []
    monkeypatch.setattr(rel, "ensure_twine", lambda: None)
    monkeypatch.setattr(rel, "require_dist_artifacts", lambda: [tmp_path / "x-1.0.tar.gz"])
    monkeypatch.setattr(rel, "sh", lambda args, check=True, env=None: calls.append((args, env)) or 0)
    rel.cmd_pypi(types.SimpleNamespace())
    (args, env), = calls
    assert not any(token in a for a in args)
    assert env["TWINE_PASSWORD"] == token and env["TWINE_USERNAME"] == "__token__"


# ── R07: legacy .doc keeps quotes as-is ──────────────────────────


@pytest.mark.parametrize("enhanced", [False, True])
def test_doc_markdown_has_no_quote_entities(tmp_path, monkeypatch, enhanced):
    from omnidoc import get_controller

    fake = types.ModuleType("textract")
    fake.process = lambda path: "It's the \"Q3\" plan: O'Brien's team & <co>.\n合同“甲方”".encode()
    monkeypatch.setitem(sys.modules, "textract", fake)
    monkeypatch.setattr("omnidoc.engines.deep_engine._importable", lambda m: True)
    src = tmp_path / "memo.doc"
    src.write_bytes(b"\xd0\xcf\x11\xe0")
    r = get_controller().convert(str(src), OmniDocConfig(enhanced_md=enhanced))
    assert r.engine == "deep"
    assert "&#x27;" not in r.markdown and "&quot;" not in r.markdown
    assert "It's the \"Q3\" plan: O'Brien's" in r.markdown
    assert "合同“甲方”" in r.markdown


# ── R08: merged header legs in Excel -> json ─────────────────────


def test_excel_json_merged_header_leg(tmp_path):
    from openpyxl import Workbook

    from omnidoc import get_controller

    p = tmp_path / "sales.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["地区", None, "金额"])
    ws.merge_cells("A1:B1")
    ws.append(["华东", "上海", 100])
    ws.append(["华东", "杭州", 80])
    wb.save(p)
    r = get_controller().convert(str(p), OmniDocConfig(output_fmt="json"))
    d = json.loads(r.markdown)
    assert d["metadata"]["headers"] == ["地区", "地区", "金额"]
    assert "上海" not in d["metadata"]["headers"]
    assert d["data"][0]["地区_col2"] == "上海"


def test_excel_json_unmerged_empty_header_still_borrows():
    from omnidoc.engines.deep._excel import _generate_json_data

    d = _generate_json_data([["a", "", "c"], ["1", "x", "3"]], {}, "S")
    assert d["metadata"]["headers"] == ["a", "x", "c"]


# ── R09: pdf_vision strips only one wrapper fence ────────────────


class TestStripFence:
    def test_two_separate_blocks_left_intact(self):
        from omnidoc.ai.pdf_vision import _strip_fence

        answer = "```python\nprint(1)\n```\n\n## 2.3 小结\n\n正文。\n\n```bash\nls -l\n```"
        assert _strip_fence(answer) == answer

    def test_single_wrapper_still_stripped(self):
        from omnidoc.ai.pdf_vision import _strip_fence

        assert _strip_fence("```markdown\n# 标题\n正文\n```") == "# 标题\n正文"

    def test_following_page_headings_survive(self):
        from omnidoc.ai.pdf_vision import _assemble, _strip_fence
        from omnidoc.processors.chunkers.markdown import MarkdownChunker

        page = _strip_fence("```python\nprint(1)\n```\n\n## 小结\n\n```bash\nls\n```")
        doc = _assemble(["", "# 第 4 章\n\n正文。"], {0: page})
        headers = [c.metadata["header"] for c in MarkdownChunker().chunk(doc, {})]
        assert "第 4 章" in headers


# ── Follow-up review of PR #15: regressions introduced by the fixes ──


class TestStripFenceWrapperWithInnerBlocks:
    """The wrapper is stripped when its CommonMark closer is the last line."""

    @pytest.mark.parametrize(
        "answer, body",
        [
            (
                "```markdown\n# 第 2 章\n\n```python\nprint(1)\n```\n\n## 2.1 小结\n```",
                "# 第 2 章\n\n```python\nprint(1)\n```\n\n## 2.1 小结",
            ),
            ("```\n# T\n  ```js\n  x\n  ```\n```", "# T\n  ```js\n  x\n  ```"),
            ("```markdown\n# T\n~~~\ncode\n~~~\n```", "# T\n~~~\ncode\n~~~"),
            ("```md\n# T\n````py\n```\nstill code\n````\n```", "# T\n````py\n```\nstill code\n````"),
            # CRLF answers pair their inner fences too (body keeps its line endings)
            (
                "```markdown\r\n# 第 2 章\r\n\r\n```python\r\nprint(1)\r\n```\r\n\r\n## 2.1 小结\r\n```",
                "# 第 2 章\r\n\r\n```python\r\nprint(1)\r\n```\r\n\r\n## 2.1 小结",
            ),
            ("```markdown\r\n# T\r\n~~~\r\nx\r\n~~~\r\n```", "# T\r\n~~~\r\nx\r\n~~~"),
            # a final closer indented as the old regex allowed still closes the wrapper
            ("```markdown\n# T\n正文\n\t```", "# T\n正文"),
            ("```markdown\n# T\n正文\n    ```", "# T\n正文"),
        ],
    )
    def test_wrapper_with_inner_blocks_stripped(self, answer, body):
        from omnidoc.ai.pdf_vision import _strip_fence

        assert _strip_fence(answer) == body

    def test_nested_wrapper_keeps_page_headings(self):
        from omnidoc.ai.pdf_vision import _assemble, _strip_fence
        from omnidoc.processors.chunkers.markdown import MarkdownChunker

        page = _strip_fence("```markdown\n# 第 2 章 示例\n\n```python\nprint(1)\n```\n\n## 2.1 小结\n\n结束。\n```")
        headers = [c.metadata["header"] for c in MarkdownChunker().chunk(_assemble([""], {0: page}), {})]
        assert "第 2 章 示例" in headers and "2.1 小结" in headers

    @pytest.mark.parametrize(
        "answer",
        [
            "```python\nprint(1)\n```\n\n## 小结\n\n```bash\nls\n```",
            "```python\n  ```js\n  x\n  ```\n```\n\n## 小结\n\n```bash\nls\n```",
            "```markdown\n# T\n```python\nunclosed",
            "```markdown\n# T\n    ```\n```\ntail",
            "```markdown\n# T\n```python\nx\n    ```",  # indented line cannot close the inner block
            "```markdown\r\n# T\r\n```python\r\nunclosed\r\n```",
        ],
    )
    def test_independent_or_unbalanced_blocks_left_intact(self, answer):
        from omnidoc.ai.pdf_vision import _strip_fence

        assert _strip_fence(answer) == answer


@pytest.mark.parametrize(
    "rows, headers",
    [
        ([["", "", "金额"], ["7", "8", "100"], ["1", "2", "3"]], ["col_1", "col_2", "金额"]),
        ([["", "", "金额"], ["", "x", "100"]], ["", "x", "金额"]),
        ([["", "", "金额"], ["a", "b", "100"]], ["a", "b", "金额"]),
    ],
)
def test_excel_json_empty_merged_master_keeps_baseline_headers(rows, headers):
    from types import SimpleNamespace

    from omnidoc.engines.deep._excel import _generate_json_data

    def cell(is_master):
        return SimpleNamespace(is_master=is_master, min_row=1, min_col=1, rowspan=1, colspan=2)

    merged = {(1, 1): cell(True), (1, 2): cell(False)}
    d = _generate_json_data(rows, merged, "S")
    assert d["metadata"]["headers"] == headers


def test_output_name_key_simple_case_mapping():
    from omnidoc.core.document import output_name_key as k

    assert k("straße.md") != k("strasse.md")
    assert k("\ufb01le.md") != k("file.md")
    assert k("Report.md") == k("report.md") == k("REPORT.md")
    assert k("caf\u00e9.md") == k("cafe\u0301.md")
    assert k("ΟΔΟΣ.md") == k("οδος.md") == k("οδοσ.md")
    # full upper case of ᾀ is "ἈΙ"; NTFS uses the simple mapping ᾀ -> ᾈ
    assert k("\u1f80.md") == k("\u1f88.md") and k("\u1ff3.md") == k("\u1ffc.md")
    assert k("\u1f80.md") != k("\u1f00\u03b9.md")


def test_output_name_key_matches_simple_upper_case_everywhere():
    """Two names the simple (1:1) upper-case mapping makes equal always share a key."""
    import unicodedata

    from omnidoc.core.document import output_name_key as k

    groups: dict[str, set[str]] = {}
    for i in range(0x20000):  # every cased letter is in the BMP or plane 1
        c = chr(i)
        if 0xD800 <= i < 0xE000 or unicodedata.normalize("NFC", c) != c:
            continue
        u = c.upper() if len(c.upper()) == 1 else (c.title() if len(c.title()) == 1 else c)
        groups.setdefault(u, set()).add(k(c))
        assert k(k(c)) == k(c)
    assert [g for g in groups.values() if len(g) > 1] == []


def test_cli_names_sharp_s_not_suffixed():
    from omnidoc.ui.cli import _unique_cli_name

    used: set[str] = set()
    names = [_unique_cli_name(s, "chunks.jsonl", used) for s in ("straße.docx", "strasse.docx")]
    assert not any("_1" in n for n in names)


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs POSIX permissions as non-root")
def test_relative_image_unreadable_folder_returns_url(tmp_path, monkeypatch):
    from omnidoc.ai import llm_service as ls

    (tmp_path / "doc" / "locked").mkdir(parents=True)
    src = str(tmp_path / "doc" / "page.html")
    (tmp_path / "doc" / "locked").chmod(0)
    try:
        assert ls._resolve_relative_image("locked%2Fx.png", src) == "locked%2Fx.png"
    finally:
        (tmp_path / "doc" / "locked").chmod(0o755)


def test_relative_image_name_too_long_returns_url(tmp_path):
    """The literal-path check can raise ENAMETOOLONG too; it must not abort the document."""
    from omnidoc.ai.llm_service import _resolve_relative_image

    (tmp_path / "doc").mkdir()
    (tmp_path / "doc" / "a.png").write_bytes(b"x")
    src = str(tmp_path / "doc" / "page.html")
    long_ref = "x" * 300 + ".png"
    assert _resolve_relative_image(long_ref, src) == long_ref
    encoded = "%61" * 120 + ".png"  # literal name too long, decoded one fits
    assert _resolve_relative_image(encoded, src) == encoded
    assert _resolve_relative_image("%61.png", src) == str(tmp_path / "doc" / "a.png")


def test_relative_image_oserror_returns_url(tmp_path, monkeypatch):
    from pathlib import Path

    from omnidoc.ai import llm_service as ls

    (tmp_path / "doc").mkdir()
    src = str(tmp_path / "doc" / "page.html")
    real_is_file = Path.is_file

    def is_file(self):
        if "locked" in str(self) and "%" not in str(self):
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", is_file)
    assert ls._resolve_relative_image("locked%2Fx.png", src) == "locked%2Fx.png"
