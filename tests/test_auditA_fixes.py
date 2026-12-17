"""Regression tests for audit A fixes (upper-case URL scheme names, WebUI
cleared chunk strategy, case-insensitive OmniDocConfig.output_fmt)."""

from __future__ import annotations

import pytest

from omnidoc.core.config import OmniDocConfig
from omnidoc.core.document import safe_download_stem


@pytest.mark.parametrize(
    "upper, lower",
    [
        ("HTTPS://example.com/", "https://example.com/"),
        ("HTTPS://example.com", "https://example.com"),
        ("Https://example.com/docs/guide.html", "https://example.com/docs/guide.html"),
        ("HTTP://example.com/a/report.pdf", "http://example.com/a/report.pdf"),
    ],
)
def test_safe_download_stem_scheme_case_insensitive(upper, lower):
    assert safe_download_stem(upper) == safe_download_stem(lower)


def test_safe_download_stem_lowercase_and_paths_unchanged():
    assert safe_download_stem("https://example.com/") == "example.com"
    assert safe_download_stem("/tmp/http_notes.md") == "http_notes"
    assert safe_download_stem("dir/report.docx") == "report"


def test_webui_build_config_cleared_strategy_uses_validated_default():
    pytest.importorskip("gradio")
    from omnidoc.ui.webui import _build_config

    cfg = _build_config(
        "md", False, True, True, True, None, 512, 64, 0,
        False, False, "", "", "", "",
    )
    assert cfg.chunking.strategy == "fixed"
    cfg = _build_config(
        "md", False, True, True, True, "sentence", 512, 64, 0,
        False, False, "", "", "", "",
    )
    assert cfg.chunking.strategy == "sentence"


def test_webui_convert_cleared_strategy_still_chunks(tmp_path):
    pytest.importorskip("gradio")
    from omnidoc.ui.webui import _on_convert

    p = tmp_path / "a.md"
    p.write_text("# T\n\nhello world paragraph.\n", encoding="utf-8")
    _md, status, count, _files = _on_convert(
        [str(p)], "", "md", False, True, True, True, None, 512, 64, 0,
        False, False, "", "", "", "",
    )
    assert "分块失败" not in status
    assert "个分块" in count


@pytest.mark.parametrize("raw, want", [("HTML", "html"), ("Md", "md"), (" json ", "json"), ("md", "md")])
def test_output_fmt_canonical_on_construct_and_assign(raw, want):
    assert OmniDocConfig(output_fmt=raw).output_fmt == want
    cfg = OmniDocConfig()
    cfg.output_fmt = raw
    assert cfg.output_fmt == want
    assert cfg.to_engine_kwargs()["output_fmt"] == want


def test_output_fmt_unsupported_value_passes_through():
    assert OmniDocConfig(output_fmt="pdf").output_fmt == "pdf"


def test_output_fmt_upper_case_uses_deep_engine(tmp_path):
    docx = pytest.importorskip("docx")
    from omnidoc import get_controller

    p = tmp_path / "w.docx"
    d = docx.Document()
    d.add_paragraph("Hello world")
    d.save(str(p))
    r = get_controller().convert(str(p), OmniDocConfig(output_fmt="HTML"))
    assert r.engine == "deep"
    assert not r.fallback_used
    assert r.status.value == "ok"
