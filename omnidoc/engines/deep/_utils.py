"""File/content helpers ported from ``docconvert.utils``.

Preserved verbatim (algorithm-identical) so the Excel merged-cell and
Word -> Markdown behaviour of OmniDoc Pro matches the original DocConvert
release. These helpers are dependency-light and shared by the Word/Excel
converters in this package.
"""

from __future__ import annotations

import re
from typing import Any

INVALID_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def get_excel_sheet_names(filepath: str, ext: str) -> list[str]:
    """Return the list of sheet names in an Excel workbook.

    ``ext`` is the lowercased suffix (``.xls`` or ``.xlsx``); ``.xls`` is
    read via xlrd and ``.xlsx`` via openpyxl (streaming ``read_only``).
    """
    if ext == '.xls':
        import xlrd
        wb = xlrd.open_workbook(filepath)
        try:
            return wb.sheet_names()
        finally:
            wb.release_resources()
    from openpyxl import load_workbook
    wb = load_workbook(filepath, read_only=True)
    try:
        # Worksheets only: a chartsheet holds no cells and pandas cannot
        # read it ("Worksheet named ... not found"), so naming one in
        # ``sheets`` aborted the whole workbook instead of skipping it.
        return [ws.title for ws in wb.worksheets]
    finally:
        wb.close()


def safe_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and str(value) == 'nan':
        return ""
    try:
        import pandas as pd
        if pd.isna(value):
            return ""
    except (ImportError, TypeError, ValueError):
        pass
    s = str(value)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s


def clean_filename(name: str) -> str:
    name = re.sub(r'[\x00-\x1f]', '', str(name))
    name = re.sub(r'[\/\\:*?"<>|]', "_", name)
    if not name.strip():
        name = "untitled"
    stem = name.split('.')[0].upper()
    if stem in INVALID_NAMES:
        name = f"_{name}"
    if len(name) > 180:
        name = name[:180].rstrip() or "untitled"
    return name


def unique_cleaned_suffixes(names: list[str]) -> list[str]:
    """Return a clean_filename-escaped, batch-unique suffix per name.

    Inputs that differ but clean to the same value (e.g. sheet names
    ``Q"1`` and ``Q<1`` both become ``Q_1``) would otherwise produce
    identical output paths and the later item would silently overwrite
    the earlier one. Subsequent collisions get a numeric suffix:
    ``name``, ``name_2``, ``name_3``...
    """
    used: set[str] = set()
    result: list[str] = []
    for name in names:
        base = clean_filename(name)
        candidate = base
        n = 2
        while candidate in used:
            candidate = f'{base}_{n}'
            n += 1
        used.add(candidate)
        result.append(candidate)
    return result


def decode_text(raw: bytes) -> str:
    """Decode byte output from external tools (textract/antiword).

    Their output encoding depends on the document and the system locale
    (UTF-8 on most systems, GBK on zh-CN Windows, Latin-1 on Western).
    Try UTF-8 first, then GB18030 (a superset of GBK/GB2312), then fall
    back to Latin-1, which can never fail.
    """
    for enc in ('utf-8', 'gb18030', 'latin-1'):
        try:
            s = raw.decode(enc)
            if '\ufffd' not in s:
                return s
        except (UnicodeDecodeError, ValueError):
            continue
    return raw.decode('latin-1', errors='replace')


def escape_md_cell(text: str) -> str:
    """Escape Markdown-significant characters inside a table cell.

    Markdown table cells containing a literal ``|`` break the row layout
    because the pipe is also the column separator. Cells containing a
    newline are joined by ``markdownify`` into a single space, losing the
    visible line break. This helper returns a Markdown-safe form of the
    cell text so the rendered table keeps its column count and the line
    break is preserved as ``<br>``. A ``<`` that would open an HTML tag,
    comment or autolink (``<tag>``, ``</p>``, ``<!--``, ``<http://..>``) is
    backslash-escaped so a Markdown reader shows it as text instead of
    dropping it as HTML.

    Apply this only to text that will be embedded inside a ``<th>`` /
    ``<td>``. Do not apply it to the surrounding HTML structure.
    """
    if not text:
        return text
    text = escape_html_like(text.replace("|", "\\|"))
    return text.replace("\n", "<br>")


MERGE_FILL_MODES = ("text", "all", "none")

_NUMERIC_RE = re.compile(
    r"^[(（]?[-+−]?\s*[¥￥$€£]?\s*[-+−]?"
    r"(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:[eE][-+]?\d+)?"
    r"\s*%?[)）]?$"
)


# Currency words around an amount: ``RMB 1,000``, ``US$5``, ``人民币1000``,
# ``1,000元``, ``500美元``. Case-insensitive, so ``rmb 100`` counts too.
_CURRENCY_AFFIX_RE = re.compile(
    r"^(?:(?:RMB|CNY|USD|HKD|EUR)\s*|人民币\s*|(?:US|HK)(?=\$))"
    r"|\s*(?:[万亿]?(?:元|美元|港元|港币|欧元|日元)|RMB|CNY|USD|HKD|EUR)$",
    re.IGNORECASE,
)


def _strip_currency(t: str) -> str:
    # ``(RMB 500)``: the currency sits inside the brackets of a negative
    # amount, so strip it there and keep the brackets.
    if len(t) > 2 and t[0] in "(（" and t[-1] in ")）":
        return t[0] + _CURRENCY_AFFIX_RE.sub("", t[1:-1].strip()) + t[-1]
    if t[:1] in ("-", "+", "−"):
        return t[0] + _CURRENCY_AFFIX_RE.sub("", t[1:].lstrip())
    return _CURRENCY_AFFIX_RE.sub("", t)


def looks_numeric(text: str) -> bool:
    """True for a cell that holds a number: ``1234``, ``-1,234.50``, ``12%``,
    ``¥1,000``, ``(500)``, ``1e-05``, ``1,000元``, ``(RMB 500)``. Used so
    merged numbers are not copied into every covered cell, where a sum would
    count them more than once.
    """
    t = text.strip()
    if not t or not any(c.isdigit() for c in t):
        return False
    return bool(_NUMERIC_RE.match(_strip_currency(t)))


def merge_fill_value(value: str, mode: str) -> str:
    """What a cell covered by a merge shows, given the master cell's value.

    ``all`` repeats the value; ``text`` (the default) repeats it unless it is
    a number; ``none`` leaves the covered cell empty.
    """
    if mode == "none":
        return ""
    if mode == "text" and looks_numeric(value):
        return ""
    return value


_HTML_LIKE_RE = re.compile(r"(\\*)<(?=[A-Za-z/!?])")


def _escape_lt(m: re.Match) -> str:
    # Double any literal backslashes first, otherwise ``\\<`` would become an
    # escaped backslash followed by a live ``<``.
    return m.group(1) * 2 + "\\<"


def escape_html_like(text: str) -> str:
    """Backslash-escape each ``<`` that a Markdown reader would take as HTML.

    Only a ``<`` followed by a letter, ``/``, ``!`` or ``?`` can start a raw
    HTML tag, comment or autolink; ``a < b`` and ``<=`` stay as they are.
    Text between matching backticks is left alone: Markdown shows it as a
    code span, where a backslash would be printed literally.
    """
    if "<" not in text:
        return text
    if "`" not in text:
        return _HTML_LIKE_RE.sub(_escape_lt, text)
    out, pos = [], 0
    for m in _CODE_SPAN_RE.finditer(text):
        out.append(_HTML_LIKE_RE.sub(_escape_lt, text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_HTML_LIKE_RE.sub(_escape_lt, text[pos:]))
    return "".join(out)


_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)


def comment_safe(name: str) -> str:
    """Make ``name`` safe inside an HTML comment (``<!-- ... -->``).

    A sheet or file name holding ``--`` (e.g. ``a-->b``) would close the
    comment header early and leak the rest of the header as visible text.
    Each ``--`` gets a space between the dashes; names without ``--`` are
    returned unchanged.
    """
    if "--" not in name:
        return name
    return re.sub(r"-(?=-)", "- ", name)


def html_to_md(html_content: str) -> str:
    import markdownify
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html_content, 'html.parser')
    for tag in soup(['script', 'style']):
        tag.extract()
    return markdownify.markdownify(str(soup), heading_style=markdownify.ATX).strip()


# ---------------------------------------------------------------------------
# mammoth Markdown de-escaping
# ---------------------------------------------------------------------------
#
# ``mammoth.convert_to_markdown`` backslash-escapes every character in
# ``\`*_{}[]()#+-.!<>&`` (and ``\`` itself) in *all* text, so a contract number
# ``PO-2026-0115`` becomes ``PO\-2026\-0115`` and ``1,234.56`` becomes
# ``1,234\.56``. That renders identically but is poison for RAG: exact-match /
# BM25 / embedding lookups on amounts, dates and ids no longer match.
#
# ``unescape_redundant_md`` removes only the escapes that are *redundant*, i.e.
# whose removal cannot change how a CommonMark renderer parses the text. Any
# escape that is (or might be) needed stays. When in doubt it keeps the escape.

_BLOCK_PREFIX_RE = re.compile(r"[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)*")
_ORDERED_PREFIX_RE = re.compile(r"[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)*\d{1,9}")
_ENTITY_RE = re.compile(r"#?[A-Za-z0-9]+;")
_TRAILING_HASH_RE = re.compile(r"(?:\\#|[ \t])*")
_LINK_REST_RE = re.compile(r"((?:[^\\\[\]]|\\[^\[\]])*)\\\]")
_ESCAPE_STRIP_RE = re.compile(r"\\(.)")
_MD_ESCAPABLE = "\\`*_{}[]()#+-.!<>&"


_DELIM_LIKE_RE = re.compile(r"[\s|:+\-]*")
_BLOCK_PREFIX_MAX = 128  # longer "prefixes" are never real indentation + markers


def _trail_start(line: str) -> int:
    """Index from which ``line`` is only spaces / tabs / ``\\#`` escapes."""
    j = len(line)
    while j > 0:
        if line[j - 1] in " \t":
            j -= 1
        elif line[j - 2:j] == "\\#":
            j -= 2
        else:
            break
    return j


def _unescape_md_line(line: str) -> str:
    # Everything here is O(1) per escape (no slicing of the line, per-line
    # facts computed once and cached): a single paragraph can be 100s of KB.
    if "\\" not in line:
        return line
    out: list[str] = []
    drop_close: set[int] = set()  # indexes of ``\]`` whose opener was dropped
    n = len(line)
    i = 0
    in_dest = False
    delim_like: bool | None = None
    trail: int | None = None
    while i < n:
        c = line[i]
        if in_dest:
            # Link / image destination: copied verbatim (parens are balanced
            # by the escapes mammoth wrote, so touching them could break it).
            if c == "\\" and i + 1 < n:
                out.append(line[i:i + 2])
                i += 2
                continue
            out.append(c)
            if c == ")":
                in_dest = False
            i += 1
            continue
        if c == "]" and line.startswith("(", i + 1):
            out.append("](")
            i += 2
            in_dest = True
            continue
        if c != "\\" or i + 1 >= n or line[i + 1] not in _MD_ESCAPABLE:
            out.append(c)
            i += 1
            continue

        e = line[i + 1]
        nxt = line[i + 2:i + 3]
        prev = line[i - 1] if i else ""
        at_block_start = (
            i <= _BLOCK_PREFIX_MAX and _BLOCK_PREFIX_RE.fullmatch(line, 0, i) is not None
        )
        keep = True
        if e in "{}":
            keep = False
        elif e == "_":
            keep = not (prev.isalnum() and nxt.isalnum())
        elif e in ".)":
            # ``1.`` / ``1)`` only starts a list when a space, tab or the end of
            # the line follows, so ``5\.00`` / ``3\.2`` can drop the escape.
            keep = (
                nxt in ("", " ", "\t", "\r")
                and i <= _BLOCK_PREFIX_MAX
                and _ORDERED_PREFIX_RE.fullmatch(line, 0, i) is not None
            )
        elif e == "(":
            keep = prev == "]" or line[max(0, i - 2):i] == "\\]"
        elif e == "!":
            keep = line.startswith("[", i + 2) or line.startswith("\\[", i + 2)
        elif e == "#":
            if at_block_start:
                keep = True
            else:
                if trail is None:
                    trail = _trail_start(line)
                keep = i + 2 >= trail
        elif e == "+":
            keep = at_block_start
        elif e == "-":
            if at_block_start:
                keep = True
            else:
                if delim_like is None:
                    delim_like = _DELIM_LIKE_RE.fullmatch(line.replace("\\", "")) is not None
                keep = delim_like
        elif e == ">":
            keep = at_block_start
        elif e == "<":
            keep = not (nxt == "" or nxt in " \t=" or nxt.isdigit())
        elif e == "&":
            # Entity names are short; a bounded window avoids slicing the rest.
            window = _ESCAPE_STRIP_RE.sub(r"\1", line[i + 2:i + 98])
            keep = _ENTITY_RE.match(window) is not None
        elif e == "[":
            m = _LINK_REST_RE.match(line, i + 2)
            if m and m.group(1) not in ("", " ", "x", "X"):
                after = line[m.end():m.end() + 2]
                if after[:1] not in ("(", "[", ":") and not after.startswith("\\["):
                    keep = False
                    drop_close.add(m.end() - 2)
        elif e == "]":
            keep = i not in drop_close
        # "\\", "`", "*" are always kept.
        out.append(line[i:i + 2] if keep else e)
        i += 2
    return "".join(out)


def unescape_redundant_md(text: str) -> str:
    """Strip mammoth's redundant backslash escapes (see module notes above)."""
    if "\\" not in text:
        return text
    return "\n".join(_unescape_md_line(ln) for ln in text.split("\n"))
