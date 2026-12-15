"""Regressions fixed in 0.3.15.

* CLI ``-f`` is validated (case-insensitive); an unsupported value exits 2
  instead of silently falling back to MarkItDown Markdown.
* When the controller falls back, the earlier engines' failure reasons are
  kept as warnings instead of being dropped.
* ``markitdown.charset`` / ``--encoding`` decodes local text files with an
  explicit encoding (short GBK files are misdetected by auto-detection), is
  authoritative (a wrong encoding fails clearly instead of producing garbled
  text), and never touches binary formats or URLs.
"""

from __future__ import annotations

import pytest

from omnidoc.controller.conversion import ConversionController
from omnidoc.controller.router import EngineRouter
from omnidoc.core.config import MarkItDownSettings, OmniDocConfig
from omnidoc.core.document import ConversionStatus, DocumentResult

# ── B: fallback keeps the earlier engines' reasons ────────────────


class _Engine:
    def __init__(self, name, *, markdown=None, exc=None, error=None, available=True):
        self.name, self._md, self._exc, self._error, self._avail = name, markdown, exc, error, available

    def supports(self, source):
        return True

    def available(self):
        return self._avail

    def convert_document(self, source, cfg):
        if self._exc:
            raise self._exc
        r = DocumentResult(source=source, engine=self.name)
        if self._error:
            r.status = ConversionStatus.ERROR
            r.add_error(self._error)
        else:
            r.status, r.markdown = ConversionStatus.OK, self._md
        return r


class _Pipeline:
    def run(self, result, cfg):
        return result


def _ctl(deep, breadth):
    return ConversionController(router=EngineRouter(deep=deep, breadth=breadth), pipeline=_Pipeline())


class TestFallbackKeepsReasons:
    def test_error_result_reason_kept_before_fell_back(self):
        res = _ctl(_Engine("deep", error="Package not found"), _Engine("markitdown", markdown="B")).convert("x.docx", {})
        assert res.status is ConversionStatus.DEGRADED
        assert res.warnings == ["engine 'deep' failed: Package not found", "fell back to engine 'markitdown'"]

    def test_exception_reason_kept(self):
        res = _ctl(_Engine("deep", exc=RuntimeError("boom")), _Engine("markitdown", markdown="B")).convert("x.docx", {})
        assert res.warnings[0] == "engine 'deep' failed: RuntimeError: boom"
        assert res.warnings[-1] == "fell back to engine 'markitdown'"

    def test_unavailable_reason_kept(self):
        res = _ctl(_Engine("deep", available=False), _Engine("markitdown", markdown="B")).convert("x.docx", {})
        assert res.warnings[0] == "engine 'deep' unavailable (dependencies not importable)"

    def test_all_fail_keeps_first_reason_once(self):
        res = _ctl(_Engine("deep", error="d"), _Engine("markitdown", error="m")).convert("x.docx", {})
        assert res.status is ConversionStatus.ERROR
        assert res.errors == ["m"]
        assert res.warnings == ["engine 'deep' failed: d"]

    def test_first_engine_success_adds_nothing(self):
        res = _ctl(_Engine("deep", markdown="D"), _Engine("markitdown", markdown="B")).convert("x.docx", {})
        assert res.status is ConversionStatus.OK and res.warnings == []

    def test_no_fallback_adds_nothing(self):
        res = _ctl(_Engine("deep", error="d"), _Engine("markitdown", markdown="B")).convert(
            "x.docx", {"allow_fallback": False}
        )
        assert res.errors == ["d"] and res.warnings == []


# ── A: CLI -f validation ──────────────────────────────────────────


class TestCliOutputFmt:
    def test_normalize(self):
        from omnidoc.ui import cli

        assert cli._normalize_output_fmt("MD") == "md"
        assert cli._normalize_output_fmt(" Html ") == "html"
        assert cli._normalize_output_fmt("json") == "json"
        assert cli._normalize_output_fmt("pdf") is None
        assert cli._normalize_output_fmt("") is None

    def test_unsupported_exits_2_without_converting(self, monkeypatch):
        pytest.importorskip("typer")
        from typer.testing import CliRunner

        import omnidoc.ui.cli as cli

        called = []
        monkeypatch.setattr(cli, "get_controller", lambda: called.append(1))
        out = CliRunner().invoke(cli.app, ["convert", "-f", "pdf", "a.docx"])
        assert out.exit_code == 2
        assert "不支持的输出格式：pdf" in out.output
        assert called == []

    def test_uppercase_is_accepted(self, monkeypatch):
        pytest.importorskip("typer")
        from typer.testing import CliRunner

        import omnidoc.ui.cli as cli

        seen = {}

        class _Ctl:
            def convert_batch(self, sources, cfg):
                seen["fmt"] = cfg.output_fmt
                r = DocumentResult(source=sources[0], engine="deep", status=ConversionStatus.OK, markdown="x")
                return [r]

        monkeypatch.setattr(cli, "get_controller", lambda: _Ctl())
        out = CliRunner().invoke(cli.app, ["convert", "-f", "HTML", "a.docx"])
        assert out.exit_code == 0, out.output
        assert seen["fmt"] == "html"


# ── C: explicit text encoding ─────────────────────────────────────


class TestCharsetSetting:
    def test_validation(self):
        assert MarkItDownSettings().charset_issue() is None
        assert MarkItDownSettings(charset="gbk").charset_issue() is None
        assert MarkItDownSettings(charset=" GB18030 ").charset_issue() is None
        assert MarkItDownSettings(charset="nope").charset_issue() == "未知的文本编码：nope"
        assert "未知的文本编码：nope" in MarkItDownSettings(charset="nope").validate_issues()

    def test_cli_unknown_encoding_exits_2(self, monkeypatch):
        pytest.importorskip("typer")
        from typer.testing import CliRunner

        import omnidoc.ui.cli as cli

        monkeypatch.setattr(cli, "get_controller", lambda: pytest.fail("must not convert"))
        out = CliRunner().invoke(cli.app, ["convert", "--encoding", "nope", "a.csv"])
        assert out.exit_code == 2 and "未知的文本编码：nope" in out.output

    def test_cli_passes_encoding(self):
        from omnidoc.ui import cli

        cfg = cli._build_config(
            "md", False, True, True, False, "fixed", 512, 64, 0, False, False, "", "", "", "",
            encoding=" gbk ",
        )
        assert cfg.markitdown.charset == "gbk"
        assert cfg.to_engine_kwargs()["markitdown"]["charset"] == "gbk"

    def test_webui_rejects_unknown_encoding(self):
        webui = pytest.importorskip("omnidoc.ui.webui")
        md, status, _, _ = webui._on_convert(
            ["a.csv"], "", "md", False, True, True, False, "fixed", 512, 64, 0,
            False, False, "", "", "", "", "openai", False, "nope",
        )
        assert status == "校验失败" and "未知的文本编码：nope" in md


def _convert(path, charset=""):
    pytest.importorskip("markitdown")
    from omnidoc import get_controller

    cfg = OmniDocConfig()
    cfg.markitdown.charset = charset
    return get_controller().convert(str(path), cfg)


class TestCharsetConversion:
    def test_short_gbk_csv_auto_detection_vs_explicit(self, tmp_path):
        p = tmp_path / "g.csv"
        p.write_bytes("姓名,城市\n张三,北京\n".encode("gbk"))
        res = _convert(p, "gbk")
        assert res.status is ConversionStatus.OK
        assert "| 姓名 | 城市 |" in res.markdown and "| 张三 | 北京 |" in res.markdown

    def test_short_gbk_txt(self, tmp_path):
        p = tmp_path / "g.txt"
        p.write_bytes("你好\n".encode("gbk"))
        assert _convert(p, "gbk").markdown.strip() == "你好"

    def test_wrong_encoding_fails_clearly_instead_of_garbling(self, tmp_path):
        p = tmp_path / "g.csv"
        p.write_bytes("姓名,城市\n张三,北京\n".encode("gbk"))
        res = _convert(p, "utf-8")
        assert res.status is ConversionStatus.ERROR
        assert any("按指定编码 utf-8 无法解码该文件" in e for e in res.errors)

    def test_utf8_bom_stripped(self, tmp_path):
        p = tmp_path / "b.csv"
        p.write_bytes(b"\xef\xbb\xbfa,b\n1,2\n")
        res = _convert(p, "utf-8")
        assert res.markdown.startswith("| a | b |")

    def test_gbk_html(self, tmp_path):
        p = tmp_path / "g.html"
        p.write_bytes("<html><body><h1>标题</h1></body></html>".encode("gbk"))
        assert "# 标题" in _convert(p, "gbk").markdown

    def test_default_unchanged_for_utf8(self, tmp_path):
        p = tmp_path / "u.csv"
        p.write_text("名前,都市\n山田,東京\n", encoding="utf-8")
        assert "| 山田 | 東京 |" in _convert(p).markdown

    def test_binary_format_ignores_charset(self, tmp_path, monkeypatch):
        pytest.importorskip("markitdown")
        from omnidoc.engines import markitdown_engine as me

        monkeypatch.setattr(
            me, "_convert_text_with_charset", lambda *a, **k: pytest.fail("must not decode binary as text")
        )
        p = tmp_path / "x.pdf"
        p.write_bytes(b"%PDF-1.4 broken")
        _convert(p, "gbk")  # whatever MarkItDown does, the charset path is not used

    def test_url_ignores_charset(self, monkeypatch):
        pytest.importorskip("markitdown")
        from omnidoc.engines import markitdown_engine as me

        monkeypatch.setattr(
            me, "_convert_text_with_charset", lambda *a, **k: pytest.fail("URL must not use charset")
        )
        monkeypatch.setattr(me, "_fetch_safe_html", lambda url: "<h1>hi</h1>")
        out = me.MarkItDownEngine()._convert("https://example.com/a.txt", {"markitdown": {"charset": "gbk"}})
        assert "hi" in out
