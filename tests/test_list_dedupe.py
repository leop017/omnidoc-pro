"""Consecutive identical Markdown list items are data, not repeated headers."""

from __future__ import annotations

import json

import pytest

from omnidoc.processors.cleaners.word_md import WordMdCleaner

RULES = {
    "remove_duplicate_headers": True,
    "remove_page_numbers": True,
    "remove_empty_lines": True,
    "normalize_spaces": True,
}


def _clean(text: str) -> str:
    return WordMdCleaner(RULES).clean(text, {})


@pytest.mark.parametrize(
    "text",
    [
        "- 是\n- 是\n- 否\n- 否",
        "* a\n* a",
        "+ a\n+ a",
        "1. 是\n1. 是",
        "1) x\n1) x",
        "> - 是\n> - 是",
        "  - 子项\n  - 子项",
    ],
)
def test_repeated_list_items_kept(text):
    assert _clean(text) == text


def test_tab_after_bullet_kept_after_space_normalization():
    assert _clean("-\t是\n-\t是") == "- 是\n- 是"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("页眉\n页眉\n正文", "页眉\n正文"),
        ("> 页眉\n> 页眉", "> 页眉"),
        ("-是\n-是", "-是"),
        ("*强调*\n*强调*", "*强调*"),
        ("正文\n- 1 -\n- 1 -\n正文2", "正文\n正文2"),
    ],
)
def test_non_list_duplicates_still_removed(text, expected):
    assert _clean(text) == expected


def test_docx_bullet_list_end_to_end(tmp_path):
    docx = pytest.importorskip("docx")
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    src = tmp_path / "survey.docx"
    d = docx.Document()
    d.add_paragraph("结果")
    for t in ("是", "是", "否", "否"):
        d.add_paragraph(t, style="List Bullet")
    d.save(src)
    res = CliRunner().invoke(cli.app, ["convert", str(src), "--json"])
    assert res.exit_code == 0, res.output
    out = res.stdout if hasattr(res, "stdout") else res.output
    data = json.loads(out[out.index("["):] if out.lstrip().startswith("[") else out[out.index("{"):])
    md = (data[0] if isinstance(data, list) else data)["markdown"]
    # Word Markdown goes through the HTML builder by default (``*`` bullets).
    assert "* 是\n* 是\n* 否\n* 否" in md
