"""Pictures in Word table cells and headings must reach the Markdown."""

import base64
import re

import pytest

docx = pytest.importorskip("docx")

from omnidoc.engines.deep._word import WordBuilder, _word_html_to_md  # noqa: E402

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhWpD4AAAAABJRU5ErkJggg=="
)


def test_images_in_cells_and_headings_are_kept(tmp_path):
    png = tmp_path / "i.png"
    png.write_bytes(_PNG)
    d = docx.Document()
    t = d.add_table(rows=2, cols=2)
    t.rows[0].cells[0].text = "id"
    t.rows[0].cells[1].text = "picture"
    t.rows[1].cells[0].text = "A001"
    run = t.rows[1].cells[1].paragraphs[0].add_run()
    run.bold = True
    run.add_picture(str(png))
    d.add_heading("Title", 1).add_run().add_picture(str(png))
    path = tmp_path / "a.docx"
    d.save(path)

    md = WordBuilder().build(str(path), "md", enhanced_md=True)["content"]

    assert md.count("data:image/png;base64,") == 2
    row = next(line for line in md.splitlines() if line.startswith("| A001"))
    assert "data:image/png" in row and len(re.findall(r"(?<!\\)\|", row)) == 3


def test_alt_text_cannot_break_a_table_row():
    md = _word_html_to_md(
        '<table><tr><th>h</th></tr><tr><td><img alt="a|b\n\n[c]" src="x.png"/></td></tr></table>'
    )
    assert "| ![a\\|b (c)](x.png) |" in md
