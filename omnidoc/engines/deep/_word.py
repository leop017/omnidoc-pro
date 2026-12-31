"""Word (.docx) builder (ported from ``docconvert.converters.word``).

The file-writing step of the original :class:`WordConverter` is removed; this
builder produces the raw content object plus metadata and leaves serialisation
to the exporter. The parsing pipeline (``mammoth`` + header/footer strip +
:class:`WordMdCleaner`) is preserved algorithm-for-algorithm.
"""

from __future__ import annotations

import copy
import html as html_mod
import io
import re
from pathlib import Path
from typing import Any, Optional

from docx import Document as DocxDocument

from omnidoc.engines.deep._logger import get_logger
from omnidoc.engines.deep._utils import (
    clean_filename,
    comment_safe,
    escape_html_like,
    merge_fill_value,
    unescape_redundant_md,
)

# Original default: every cleaning rule active.
_DEFAULT_RULES: dict[str, bool] = {
    "remove_page_numbers": True,
    "remove_duplicate_headers": True,
    "remove_empty_lines": True,
    "normalize_spaces": True,
}


class WordBuilder:
    def __init__(self, merge_fill: str = "text"):
        self.logger = get_logger()
        # Markdown only: what a cell covered by a merge shows
        # (see ``merge_fill_value``).
        self.merge_fill = merge_fill

    def build(
        self,
        input_path: str,
        output_fmt: str = "md",
        enhanced_md: bool = False,
        cleaning_rules: Optional[dict[str, bool]] = None,
    ) -> dict[str, Any]:
        rules = cleaning_rules if cleaning_rules is not None else _DEFAULT_RULES

        self.logger.info("读取文档： %s", input_path)
        doc = DocxDocument(input_path)
        self._strip_headers_footers(doc)

        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)
        paragraph_count = len([p for p in doc.paragraphs if p.text.strip()])

        if output_fmt == "html":
            content: Any = self._to_html(buf, input_path)
        elif output_fmt == "md":
            content = self._to_md(buf, input_path, paragraph_count, enhanced_md, rules)
        elif output_fmt == "json":
            content = self._to_json(buf, input_path, paragraph_count)
        else:
            raise ValueError(f"不支持的输出格式： {output_fmt}")

        return {
            "content": content,
            "stem": clean_filename(Path(input_path).stem),
            "suffix": "docx",
            "metadata": {
                "source": Path(input_path).name,
                "format": "docx",
                "paragraphs": paragraph_count,
            },
        }

    @staticmethod
    def _strip_headers_footers(doc: object):
        body_xml = doc.element.body  # type: ignore[attr-defined]
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        for sect_pr in body_xml.findall(f".//{ns}sectPr"):
            for child in list(sect_pr):
                tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                if tag in ("headerReference", "footerReference"):
                    sect_pr.remove(child)

    def _to_html(self, buf: io.BytesIO, input_path: str) -> str:
        import mammoth

        result = mammoth.convert_to_html(buf)
        content = result.value
        title = Path(input_path).stem
        return (
            f'<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n'
            f'    <meta charset="UTF-8">\n'
            f'    <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
            f'    <title>{html_mod.escape(title)}</title>\n'
            f'    <style>\n'
            f'        body {{ font-family: "Microsoft YaHei", Arial, sans-serif; margin: 20px; line-height: 1.6; }}\n'
            f'        table {{ border-collapse: collapse; width: 100%; }}\n'
            f'        th, td {{ border: 1px solid #ddd; padding: 8px; text-align: left; white-space: pre-wrap; }}\n'
            f'        img {{ max-width: 100%; }}\n'
            f'    </style>\n</head>\n<body>\n{content}\n</body>\n</html>'
        )

    def _to_md(
        self,
        buf: io.BytesIO,
        input_path: str,
        paragraph_count: int,
        enhanced_md: bool = False,
        cleaning_rules: Optional[dict[str, bool]] = None,
    ) -> str:
        import mammoth

        from omnidoc.processors.cleaners.word_md import WordMdCleaner

        if enhanced_md:
            result = mammoth.convert_to_html(buf)
            content = _word_html_to_md(
                _normalize_tables(
                    _escape_cell_pipes(_escape_html_like_text(result.value)), self.merge_fill
                )
            )
            # An underscore between two letters/digits can never start emphasis;
            # keep ids such as PO_2026_0115 searchable, as the legacy path does.
            content = _INTRAWORD_UNDERSCORE_RE.sub("_", content)
        else:
            result = mammoth.convert_to_markdown(buf)
            # mammoth backslash-escapes every punctuation char (e.g. in ids/dates);
            # drop the escapes that don't affect rendering so ids, dates and
            # amounts stay searchable. Anything that might matter is kept.
            content = unescape_redundant_md(result.value)

        rules = cleaning_rules if cleaning_rules is not None else _DEFAULT_RULES
        content = WordMdCleaner().clean(content, {"cleaning_rules": rules})

        header = (
            f"<!-- source: {comment_safe(Path(input_path).name)}"
            f" | paragraphs: {paragraph_count} -->\n\n"
        )
        return header + content

    def _to_json(self, buf: io.BytesIO, input_path: str, paragraph_count: int) -> dict:
        import mammoth

        result = mammoth.convert_to_html(buf)
        return {
            "metadata": {
                "source": Path(input_path).name,
                "format": "docx",
                "paragraphs": paragraph_count,
            },
            "content": result.value,
        }


_INTRAWORD_UNDERSCORE_RE = re.compile(r"(?<=[^\W_])\\_(?=[^\W_])")


def _word_html_to_md(html: str) -> str:
    """``html_to_md`` that keeps pictures in table cells and headings.

    markdownify writes only the alt text for an image in those places, so a
    picture without alt text vanished. Images elsewhere are converted as before.
    """
    import markdownify

    class _Converter(markdownify.MarkdownConverter):
        # ``*args``: the third parameter differs between markdownify releases.
        def convert_img(self, el, *args, **kwargs):
            cell = el.find_parent(["td", "th"])
            if cell is None and el.find_parent(re.compile(r"^h[1-6]$")) is None:
                return super().convert_img(el, *args, **kwargs)
            # A newline or a bare pipe in the alt text would break the row.
            alt = " ".join((el.get("alt") or "").split())
            alt = alt.replace("[", "(").replace("]", ")").replace("\\", "/")
            if cell is not None:
                alt = alt.replace("|", r"\|")
            return f"![{alt}]({el.get('src') or ''})"

    return _Converter(heading_style=markdownify.ATX).convert(html).strip()


def _escape_html_like_text(html: str) -> str:
    """Backslash-escape a literal ``<tag``-like run in the document's text.

    mammoth writes a literal ``<`` in Word text as ``&lt;``; markdownify
    turns it back into a bare ``<``, so text such as ``<inline-image>`` or
    ``</p>`` became raw HTML that Markdown readers drop. Each text node
    outside ``code``/``pre`` gets :func:`escape_html_like`. HTML without
    ``&lt;`` is returned unchanged.
    """
    if "&lt;" not in html:
        return html
    from bs4 import BeautifulSoup, NavigableString
    from bs4.element import PreformattedString

    soup = BeautifulSoup(html, "html.parser")
    changed = False
    for node in list(soup.find_all(string=True)):
        if isinstance(node, PreformattedString) or "<" not in node:
            continue
        if node.find_parent(["code", "pre"]) is not None:
            continue
        escaped = escape_html_like(str(node))
        if escaped != node:
            node.replace_with(NavigableString(escaped))
            changed = True
    return str(soup) if changed else html


def _escape_cell_pipes(html: str) -> str:
    """Backslash-escape ``|`` in the text of every table cell.

    A literal ``|`` in a cell would otherwise split it into two Markdown
    columns. Each text node is escaped on its own (not ``cell.string``), so
    formatting inside the cell (bold, links, line breaks) is kept. HTML
    without a ``|`` is returned unchanged, so the conversion is untouched.
    """
    if "|" not in html:
        return html
    from bs4 import BeautifulSoup, NavigableString
    from bs4.element import PreformattedString

    soup = BeautifulSoup(html, "html.parser")
    changed = False
    # Every text node once (a nested table's text is not escaped twice).
    for node in list(soup.find_all(string=True)):
        if isinstance(node, PreformattedString) or "|" not in node:
            continue
        if node.find_parent(["td", "th"]) is None:
            continue
        node.replace_with(NavigableString(node.replace("|", "\\|")))
        changed = True
    # A pipe in a link address would split the row too.
    for a in soup.select("td a[href], th a[href]"):
        if "|" in a["href"]:
            a["href"] = a["href"].replace("|", "%7C")
            changed = True
    return str(soup) if changed else html


def _expand_rowspans(html: str, merge_fill: str = "text") -> str:
    """Give every row one cell per column, repeating a merged cell's content.

    mammoth writes a vertically merged Word cell as one ``<td rowspan="N">``
    and leaves the covered cells out of the rows below; a horizontally
    merged cell is one ``<td colspan="N">``. A Markdown table has no spans:
    markdownify ignores ``rowspan`` (rows came out short, cells shifted left)
    and renders ``colspan`` as empty columns. Each covered position (below a
    ``rowspan`` cell, or right of a ``colspan`` cell) therefore gets its own
    cell holding a copy of the merged cell's content (a number only when
    ``merge_fill`` is ``all``, nothing when it is ``none``), so a Markdown row read
    on its own still says which group it belongs to. Images and nested
    tables are not copied (no repeated base64 data or image captions).
    HTML without a span > 1 is returned unchanged.
    """
    if "rowspan" not in html and "colspan" not in html:
        return html
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    return str(soup) if _expand_spans_in_soup(soup, merge_fill) else html


def _expand_spans_in_soup(soup, merge_fill: str = "text") -> bool:
    """In-place body of :func:`_expand_rowspans`; True when anything changed."""
    changed = False

    def _copy_of(cell):
        new = soup.new_tag(cell.name)
        if not merge_fill_value(cell.get_text(), merge_fill):
            return new
        for child in cell.contents:
            new.append(copy.copy(child))
        for tag in new.find_all(["img", "table"]):
            tag.decompose()
        return new

    for table in soup.find_all("table"):
        rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
        # Pass 1: rows. start column -> [rows still covered, colspan, source cell]
        pending: dict[int, list] = {}
        for tr in rows:
            col = 0

            def _placeholders(before) -> None:
                nonlocal col, changed
                while col in pending:
                    _, span, src = pending[col]
                    ph = _copy_of(src)
                    if span > 1:
                        ph["colspan"] = str(span)
                    if before is None:
                        tr.append(ph)
                    else:
                        before.insert_before(ph)
                    changed = True
                    col += span

            new_spans: dict[int, list] = {}
            for cell in tr.find_all(["td", "th"], recursive=False):
                _placeholders(cell)
                span = _int_attr(cell, "colspan")
                nrows = _int_attr(cell, "rowspan")
                if nrows > 1:
                    new_spans[col] = [nrows - 1, span, cell]
                col += span
            _placeholders(None)
            for start in list(pending):
                pending[start][0] -= 1
                if pending[start][0] <= 0:
                    del pending[start]
            pending.update(new_spans)
        # Pass 2: columns. Split every colspan cell into single cells.
        for tr in rows:
            for cell in tr.find_all(["td", "th"], recursive=False):
                span = _int_attr(cell, "colspan")
                if span > 1:
                    for _ in range(span - 1):
                        cell.insert_after(_copy_of(cell))
                    changed = True
                if cell.has_attr("colspan"):
                    del cell["colspan"]
                if cell.has_attr("rowspan"):
                    del cell["rowspan"]
    return changed


def _promote_header_row(html: str) -> str:
    """Make the first row of a table with no header cells its header row.

    mammoth writes ``<th>`` only for rows marked "repeat as header row" in
    Word. For any other table markdownify emits an empty header row (and its
    separator) above the first row. Turning that table's first row into
    ``<th>`` cells makes it the Markdown header instead; no text is lost.
    Tables that already have a ``<th>`` and HTML without a table are
    returned unchanged.
    """
    if "<table" not in html:
        return html
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    return str(soup) if _promote_header_in_soup(soup) else html


def _promote_header_in_soup(soup) -> bool:
    """In-place body of :func:`_promote_header_row`; True when anything changed."""
    changed = False
    for table in soup.find_all("table"):
        rows = [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]
        if not rows:
            continue
        if any(tr.find("th", recursive=False) for tr in rows):
            continue
        for cell in rows[0].find_all("td", recursive=False):
            cell.name = "th"
            changed = True
    return changed


def _normalize_tables(html: str, merge_fill: str = "text") -> str:
    """``_promote_header_row(_expand_rowspans(html))`` with one HTML parse.

    Each step alone parses the whole document (base64 images included),
    which dominates the run time of a large ``.docx``; both run on the same
    soup here and the document is serialised once.
    """
    if "<table" not in html:
        return html
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    # Before span expansion, which would split a merged frame cell into several.
    changed = _demote_headings_and_unframe(soup)
    if "rowspan" in html or "colspan" in html:
        changed = _expand_spans_in_soup(soup, merge_fill) or changed
    changed = _flatten_cell_blocks(soup) or changed
    changed = _promote_header_in_soup(soup) or changed
    return str(soup) if changed else html


def _demote_headings_and_unframe(soup) -> bool:
    """Headings in cells become paragraphs; one-cell frame tables are removed."""
    changed = False
    for head in soup.find_all(re.compile(r"^h[1-6]$")):
        if head.find_parent(["td", "th"]) is not None:
            head.name = "p"
            changed = True
    # A one-cell table around another table is only a layout frame: drop the
    # frame so the inner table keeps its columns. Outermost first.
    for table in soup.find_all("table"):
        if table.decomposed or table.find_parent(["td", "th"]) is not None:
            continue
        cells = [c for c in table.find_all(["td", "th"]) if c.find_parent("table") is table]
        if len(cells) == 1 and cells[0].find("table") is not None:
            inner = list(cells[0].contents)
            for child in inner:
                table.insert_before(child)
            table.decompose()
            changed = True
    return changed


def _flatten_cell_blocks(soup) -> bool:
    """Make block content that breaks a Markdown cell into paragraphs.

    A nested table becomes one paragraph per row (cells joined by " / ");
    a heading inside a cell becomes a paragraph.
    """
    changed = False
    # Innermost first, so a table is flattened after the tables inside it.
    for table in reversed(soup.find_all("table")):
        if table.find_parent(["td", "th"]) is None:
            continue
        for tr in table.find_all("tr"):
            line = soup.new_tag("p")
            for i, cell in enumerate(tr.find_all(["td", "th"], recursive=False)):
                if i:
                    line.append(" / ")
                for j, child in enumerate(list(cell.contents)):
                    if getattr(child, "name", None) == "p":
                        if j:
                            line.append(" ")
                        for part in list(child.contents):
                            line.append(part)
                    else:
                        line.append(child)
            table.insert_before(line)
        table.decompose()
        changed = True
    return changed


def _int_attr(cell, name: str) -> int:
    try:
        return max(1, int(cell.get(name, 1)))
    except (TypeError, ValueError):
        return 1
