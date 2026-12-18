"""Word -> Markdown cleaner (ported from ``docconvert.cleaners.word_md``).

A faithful migration of the original :class:`WordMdCleaner` algorithm: five
page-number regex rules, fenced/indented code-block masking, and the four
document-level passes (line rules -> collapse empty -> normalize spaces ->
dedupe consecutive). The only change is the signature, which now conforms to
:class:`CleanerInterface` and reads its rule flags from the flattened engine
kwargs dict (``config["cleaning_rules"]``) instead of an ``AppConfig``.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from omnidoc.core.interfaces import CleanerInterface
from omnidoc.processors.markdown_fences import is_fence_opener

_UNESCAPE_PATTERN = re.compile(r"\\([\\\[\]\-.\(\)])")
_HORIZ_WS_PATTERN = re.compile(r"[ \t]+")
_FULLWIDTH_SPACE = "\u3000"
# A line that opens or closes a fenced code block (``` or ~~~), possibly
# with a language tag: "```python". Used to keep code-block whitespace intact.
# Group 1 is the fence run itself, group 2 whatever follows it on the line.
# Leading indentation is accepted at any depth (``\s*``, wider than
# CommonMark's 0-3 spaces) so fences nested in list items keep being masked.
_FENCE_PATTERN = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
# Leading blockquote markers and indentation (``> > | a |`` -> ``| a |``).
_QUOTE_PREFIX_PATTERN = re.compile(r"^[\s>]*")
# GFM table delimiter row (``|---|:--:|``, ``--- | ---``), checked after the
# blockquote prefix is removed. At least two columns are required: a
# single-column table always uses leading pipes, which are protected anyway.
_TABLE_DELIM_PATTERN = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$")
# A Markdown list item (``- 是``, ``* a``, ``+ a``, ``1. a``, ``1) a``),
# checked after the blockquote prefix is removed. Consecutive identical items
# are real data (a survey column of "是 / 是 / 否"), never a page header.
_LIST_ITEM_PATTERN = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
# Source formats the cleaner is designed for: Markdown produced from paged or
# laid-out documents (Word, PDF, PPT, EPUB, HTML, spreadsheets) and
# Markdown / reST text. Anything else -- plain text, data and code files
# (.txt .tsv .json .jsonl .log .xml .yaml .sql .py ...) -- is passed through
# as is: there every byte is content (tabs separate TSV cells, repeated lines
# are repeated records, runs of spaces are significant).
CLEAN_SOURCE_FORMATS = frozenset({
    ".doc", ".docx", ".docm", ".pdf", ".ppt", ".pptx", ".epub",
    ".html", ".htm", ".xhtml", ".xls", ".xlsx", ".xlsm", ".csv",
    ".md", ".markdown", ".rst",
})
# A URL's path extension only hints at the content: a page with no extension
# (source format ``url``) or a server-side script extension is an HTML page.
_WEB_PAGE_FORMATS = frozenset({
    ".url", ".php", ".asp", ".aspx", ".jsp", ".jspx", ".shtml", ".cfm", ".cgi",
})


class WordMdCleaner(CleanerInterface):
    """Defense-in-depth post-processor for Word -> Markdown output.

    Page-number rules (line-level, anchored to ``strip()`` so they only
    match standalone markers, never page numbers embedded in body text):

    - Inline refs: [1], [12]
    - Chinese: 第3页, 第 5 页
    - Bordered: - 1 -, -12-
    - Western: Page 1, page 5, Pág. 3, P. 7
    - Multi-form: Page 1 of 10, Page 3 / 10

    Document-level rules: ``remove_duplicate_headers`` (drop consecutive
    duplicate lines, except Markdown table rows starting with ``|``),
    ``remove_empty_lines`` (collapse >=2 empty lines to one),
    ``normalize_spaces`` (U+3000 + tabs -> single space, collapse
    internal horizontal whitespace, strip trailing). All four skip lines
    inside fenced (```` ``` ```` / ``~~~``) or indented (>=4 leading
    spaces) code blocks.
    """

    _RULES = (
        re.compile(r"^\[\d+\]$"),
        re.compile(r"^第\s*\d+\s*页$"),
        re.compile(r"^-\s*\d+\s*-$"),
        re.compile(r"^page\s*\d+\s*(?:of|/)\s*\d+\s*$", re.IGNORECASE),
        re.compile(r"^(?:Page|Pág\.|P\.)\s*\d+\s*$", re.IGNORECASE),
    )

    _LINE_RULE_GROUPS: dict[str, tuple] = {
        "remove_page_numbers": (0, 1, 2, 3, 4),
    }

    def __init__(self, cleaning_rules: Optional[dict[str, bool]] = None):
        # Optional override used when the cleaner is driven directly rather
        # than through the pipeline. When provided, ``clean`` ignores the
        # per-call ``config`` rules and uses these.
        self._fixed_rules = cleaning_rules

    @staticmethod
    def accepts_source(fmt: str, is_url: bool = False) -> bool:
        """True when output converted from ``fmt`` (``".docx"``) should be
        cleaned. Plain-text, data and code formats are not: cleaning them
        would merge TSV cells and drop repeated records."""
        fmt = fmt.lower()
        return fmt in CLEAN_SOURCE_FORMATS or (is_url and fmt in _WEB_PAGE_FORMATS)

    # ── CleanerInterface ───────────────────────────────────────

    def clean(self, content: str, config: dict[str, Any]) -> str:
        rules = config.get("cleaning_rules", {}) if self._fixed_rules is None else self._fixed_rules
        active = self._resolve_line_rules(rules)
        collapse_empty = bool(rules.get("remove_empty_lines", False))
        normalize = bool(rules.get("normalize_spaces", False))
        dedupe = bool(rules.get("remove_duplicate_headers", False))

        if not any((active, collapse_empty, normalize, dedupe)):
            return content

        lines = content.split("\n")
        # Classify code-block lines ONCE so every rule below can leave code
        # untouched: page markers, blank lines, repeated lines and internal
        # spacing are all significant inside code.
        code_mask = self._code_mask(lines)

        # Stage 1: line-level rules (page numbers).
        if active:
            lines, code_mask = self._apply_line_rules(lines, code_mask, active)

        # Stage 2: collapse empty lines.
        if collapse_empty:
            lines, code_mask = self._collapse_empty_lines(lines, code_mask)

        # Stage 3: normalize spaces within each line.
        if normalize:
            lines = self._normalize_lines_spaces(lines, code_mask)

        # Stage 4: drop consecutive duplicate lines.
        if dedupe:
            lines = self._dedupe_consecutive_lines(lines, code_mask)

        return "\n".join(lines)

    # ── internals (algorithm-identical to the original) ───────

    def _resolve_line_rules(self, cleaning_rules: dict[str, bool]) -> tuple:
        active: list[int] = []
        for key, indices in self._LINE_RULE_GROUPS.items():
            if cleaning_rules.get(key, False):
                active.extend(indices)
        return tuple(self._RULES[i] for i in active)

    def _code_mask(self, lines: list[str]) -> list[bool]:
        return [
            role is not None or self._is_code_line(line)
            for line, role in zip(lines, self._fence_roles(lines)[0])
        ]

    @staticmethod
    def _fence_roles(lines: list[str]) -> tuple[list[Optional[str]], bool]:
        # CommonMark fence pairing (mirrors ``chunkers.markdown._fenced_ranges``):
        # a fence closes only on the SAME character with a run at least as long
        # as the opener and nothing but whitespace after it. A ``~~~`` line
        # inside a ```` ``` ```` block (or ```` ``` ```` inside ```` ```` ````)
        # is content, not a toggle. An unclosed fence runs to end of input.
        # A backtick run whose info string contains a backtick does not open
        # a fence (``is_fence_opener``, shared with the chunker).
        # Each line's role is "open" / "close" (a fence line that opens /
        # closes a block), "in" (inside a block) or None (outside any fence);
        # the flag tells whether a fence is still open at the end.
        open_char = ""
        open_len = 0
        roles: list[Optional[str]] = []
        for line in lines:
            m = _FENCE_PATTERN.match(line)
            if m:
                fence, rest = m.group(1), m.group(2)
                if not open_char:
                    if is_fence_opener(fence, rest):
                        open_char, open_len = fence[0], len(fence)
                        roles.append("open")
                    else:
                        roles.append(None)
                    continue
                if fence[0] == open_char and len(fence) >= open_len and not rest.strip():
                    open_char, open_len = "", 0
                    roles.append("close")
                    continue
            roles.append("in" if open_char else None)
        return roles, bool(open_char)

    def _apply_line_rules(
        self, lines: list[str], code_mask: list[bool], active: tuple
    ):
        kept: list[str] = []
        kept_mask: list[bool] = []
        for line, code in zip(lines, code_mask):
            stripped = line.strip()
            if not stripped:
                kept.append(line)
                kept_mask.append(code)
                continue
            if code:
                kept.append(line)
                kept_mask.append(True)
                continue
            normalized = _UNESCAPE_PATTERN.sub(r"\1", stripped)
            if any(rx.match(normalized) for rx in active):
                continue
            kept.append(line)
            kept_mask.append(code)
        return kept, kept_mask

    @staticmethod
    def _collapse_empty_lines(lines: list[str], code_mask: list[bool]):
        # A whitespace-only line of >= 4 spaces is flagged as indented code,
        # but it is code only inside a code block: when the nearest non-blank
        # line before it is code and the nearest one after it is code too (or
        # there is none, as in an unclosed fence). Any other one is an
        # ordinary blank line, so a run of them collapses like empty lines.
        # Blank lines inside fences always pass this test, as before.
        # A fence line bounds its block: the line after a closing fence and
        # the line before an opening fence are outside the block, so blank
        # lines between two code blocks (or after a fenced block and before
        # indented code) are ordinary blank lines too.
        roles = WordMdCleaner._fence_roles(lines)[0]
        blank_code = list(code_mask)
        seen = False
        for i, line in enumerate(lines):
            if line.strip():
                seen = code_mask[i] and roles[i] != "close"
            elif not seen:
                blank_code[i] = False
        seen = True
        for i in range(len(lines) - 1, -1, -1):
            if lines[i].strip():
                seen = code_mask[i] and roles[i] != "open"
            elif not seen:
                blank_code[i] = False
        result: list[str] = []
        result_mask: list[bool] = []
        prev_empty = False
        prev_code = False
        for line, code, blank_is_code in zip(lines, code_mask, blank_code):
            is_empty = not line.strip()
            in_code = blank_is_code if is_empty else code
            if is_empty and prev_empty and not (in_code and prev_code):
                continue
            result.append("" if is_empty else line)
            result_mask.append(code)
            prev_empty = is_empty
            prev_code = in_code
        return result, result_mask

    def _normalize_lines_spaces(self, lines: list[str], code_mask: list[bool]) -> list[str]:
        result: list[str] = []
        for line, code in zip(lines, code_mask):
            result.append(self._normalize_line_spaces(line, code_line=code))
        return result

    @staticmethod
    def _is_code_line(line: str) -> bool:
        return len(line) - len(line.lstrip(" \t")) >= 4

    @staticmethod
    def _normalize_line_spaces(line: str, code_line: bool = False) -> str:
        if code_line:
            # Code keeps its characters verbatim (U+3000 included, e.g. inside
            # a string literal); only trailing whitespace is trimmed, exactly
            # as before.
            if not line.strip():
                return line
            return line.rstrip()
        line = line.replace(_FULLWIDTH_SPACE, " ")
        if not line.strip():
            return line
        match = re.match(r"^([ \t]*)(.*?)([ \t]*)$", line, re.DOTALL)
        if not match:
            return line.rstrip()
        leading, middle, _trailing = match.groups()
        middle = _HORIZ_WS_PATTERN.sub(" ", middle)
        return leading + middle

    @staticmethod
    def _dedupe_consecutive_lines(lines: list[str], code_mask: list[bool]) -> list[str]:
        result: list[str] = []
        prev: Optional[str] = None
        prev_code = False
        in_table = False
        for line, code in zip(lines, code_mask):
            # Markdown table rows (and separator rows) are data: two identical
            # consecutive rows are two real records, never a repeated page
            # header, so they are always kept. A table line is one starting
            # with ``|`` (after any ``>`` quote markers), or a pipe-containing
            # line inside a table block: a GFM delimiter row followed only by
            # pipe-containing lines. Pipes in prose outside a table do not
            # protect a line. List items are kept for the same reason.
            body = _QUOTE_PREFIX_PATTERN.sub("", line)
            if not code and _TABLE_DELIM_PATTERN.match(body):
                in_table = True
            elif code or "|" not in line:
                in_table = False
            is_table = in_table or body.startswith("|") or (
                not code and _LIST_ITEM_PATTERN.match(body) is not None
            )
            if (
                line.strip()
                and line == prev
                and not (code and prev_code)
                and not is_table
            ):
                continue
            result.append(line)
            prev = line
            prev_code = code
        return result
