from omnidoc.engines.deep._utils import html_to_md
from omnidoc.engines.deep._word import _normalize_tables


def test_nested_table_keeps_outer_columns():
    html = ("<table><tr><td>k</td><td>v</td><td>amt</td></tr><tr><td>a</td><td>"
            "<table><tr><td><p>n0</p></td><td><p>n1</p></td></tr></table>"
            "</td><td>999</td></tr></table>")
    assert "| a | n0 / n1 | 999 |" in html_to_md(_normalize_tables(html))


def test_headings_in_cell_are_not_glued():
    html = "<table><tr><td>h</td></tr><tr><td><h2>100</h2><h2>200</h2></td></tr></table>"
    assert "100200" not in html_to_md(_normalize_tables(html))


def test_one_cell_frame_keeps_inner_columns():
    inner = "<table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>"
    for html in (f"<table><tr><td>{inner}</td></tr></table>",
                 f"<table><tr><td><table><tr><td>{inner}</td></tr></table></td></tr></table>"):
        md = html_to_md(_normalize_tables(html))
        assert "| a | b |" in md and "| 1 | 2 |" in md


def test_merged_single_cell_frame_is_unwrapped():
    from omnidoc.engines.deep._word import _normalize_tables

    out = _normalize_tables(
        '<table><tr><td colspan="3"><table><tr><td><p>a</p></td><td><p>b</p></td>'
        "</tr></table></td></tr></table>"
    )
    assert out == "<table><tr><th><p>a</p></th><th><p>b</p></th></tr></table>"
