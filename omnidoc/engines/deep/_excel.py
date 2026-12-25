"""Excel (.xls/.xlsx) builder (ported from ``docconvert.converters.excel``).

Preserves the full merged-cell -> Markdown table pipeline verbatim:
:class:`MergeInfo`, :meth:`_build_merged_map`,
:meth:`_filter_merges_for_dropped_rows`, :meth:`_remap_merged_rows` and the
standard / enhanced Markdown generators. The only structural change is that
this builder *produces content* (string or dict) instead of writing files;
the engine decides whether to serialise in-memory or persist to ``output_dir``.
"""

from __future__ import annotations

import html as html_mod
import re
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from openpyxl import load_workbook

from omnidoc.engines.deep._logger import get_logger
from omnidoc.engines.deep._models import MergeInfo
from omnidoc.engines.deep._utils import (
    clean_filename,
    comment_safe,
    escape_md_cell,
    get_excel_sheet_names,
    html_to_md,
    merge_fill_value,
    safe_str,
    unique_cleaned_suffixes,
)
from omnidoc.engines.deep._word import _INTRAWORD_UNDERSCORE_RE


class _XlsMergeRange:
    """Mimics openpyxl's merged cell range for use with _build_merged_map."""

    def __init__(self, min_col: int, min_row: int, max_col: int, max_row: int):
        self.bounds = (min_col, min_row, max_col, max_row)


# A number format made only of zeros (``000000``), optionally with ``;@``.
_ZERO_FORMAT_RE = re.compile(r"(0{2,})(?:;@)?")


def _zero_padded(value: Any, number_format: Optional[str]) -> Optional[str]:
    """``value`` as Excel shows it under a zero-only format, else ``None``."""
    m = _ZERO_FORMAT_RE.fullmatch(number_format or "")
    if (
        not m
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value < 0
        or value != int(value)
    ):
        return None
    return str(int(value)).zfill(len(m.group(1)))


def _zero_padded_cells(input_path: str, ext: str, sheet_names: list[str]):
    """Yield ``(sheet, row, col, text)`` (0-based) for zero-formatted numbers."""
    if ext == ".xls":
        import xlrd

        book = xlrd.open_workbook(input_path, formatting_info=True)
        for sn in sheet_names:
            sheet = book.sheet_by_name(sn)
            for r in range(sheet.nrows):
                for c in range(sheet.ncols):
                    if sheet.cell_type(r, c) != xlrd.XL_CELL_NUMBER:
                        continue
                    xf = book.xf_list[sheet.cell_xf_index(r, c)]
                    fmt = book.format_map[xf.format_key].format_str
                    text = _zero_padded(sheet.cell_value(r, c), fmt)
                    if text is not None:
                        yield sn, r, c, text
        return
    wb = load_workbook(input_path, read_only=True, data_only=True)
    try:
        for sn in sheet_names:
            ws = wb[sn]
            # As pandas does: a wrong stored dimension must not truncate rows.
            ws.reset_dimensions()
            for r, row in enumerate(ws.rows):
                for c, cell in enumerate(row):
                    text = _zero_padded(cell.value, getattr(cell, "number_format", None))
                    if text is not None:
                        yield sn, r, c, text
    finally:
        wb.close()


class ExcelBuilder:
    def __init__(self, merge_fill: str = "text", zero_pad: bool = False):
        # Opt-in: show numbers with a zero-only format as Excel does (000123).
        self.zero_pad = zero_pad
        self.logger = get_logger()
        # Enhanced Markdown only: what a cell covered by a merge shows
        # (see ``merge_fill_value``). html/json keep the merge spans.
        self.merge_fill = merge_fill

    # ── loading ────────────────────────────────────────────────

    def load_sheets(
        self, input_path: str, sheets: Optional[list[str]] = None
    ) -> dict[str, pd.DataFrame]:
        # ``dtype=object`` keeps each cell's own Python value. With
        # ``header=None`` there is no text header row to force a column to
        # ``object``, so pandas would otherwise promote an int column holding
        # a blank (or a float) to float64 and render ``1`` as ``1.0``.
        #
        # ``keep_default_na=False, na_values=[""]``: pandas' default NA list
        # would turn real *text* cells such as "NA", "N/A", "null", "None",
        # "nan" or "#N/A" into NaN and render them blank. Only the empty
        # string stays NA - that is what both readers (openpyxl and xlrd)
        # yield for an empty cell, so blank cells are still NaN and
        # ``dropna(how="all")`` / the merge remap behave exactly as before.
        # Excel *error* cells (a cached ``#N/A`` / ``#DIV/0!`` result) are
        # returned as NaN by the readers themselves, so they stay blank.
        ext = Path(input_path).suffix.lower()
        engine = "xlrd" if ext == ".xls" else "openpyxl"
        if ext == ".xls":
            try:
                import xlrd  # noqa: F401
            except ImportError:
                raise RuntimeError("需安装 xlrd 库以处理 .xls 文件")
        if sheets is not None:
            all_names = get_excel_sheet_names(input_path, ext)
            existing = [sn for sn in sheets if sn in all_names]
            if not existing:
                return {}
            all_sheets = pd.read_excel(
                input_path, sheet_name=existing, engine=engine, header=None, dtype=object,
                keep_default_na=False, na_values=[""],
            )
            if not isinstance(all_sheets, dict):
                all_sheets = {existing[0]: all_sheets}
            return all_sheets
        return pd.read_excel(
            input_path, sheet_name=None, engine=engine, header=None, dtype=object,
            keep_default_na=False, na_values=[""],
        )

    @staticmethod
    def _get_all_sheet_names(input_path: str, ext: str) -> list[str]:
        return get_excel_sheet_names(input_path, ext)

    @staticmethod
    def _load_merged_cache_xls(
        input_path: str, sheet_names: list[str]
    ) -> dict[str, list] | None:
        import xlrd

        log = get_logger()
        try:
            wb = xlrd.open_workbook(input_path, formatting_info=True)
        except Exception as e:
            log.warning("打开 .xls 工作簿 (formatting_info) 失败： %s", e)
            return None
        try:
            cache: dict[str, list] = {}
            for sn in sheet_names:
                try:
                    ws = wb.sheet_by_name(sn)
                except (KeyError, xlrd.XLRDError):
                    cache[sn] = []
                    continue
                merged = []
                for rlo, rhi, clo, chi in ws.merged_cells:
                    merged.append(_XlsMergeRange(clo + 1, rlo + 1, chi, rhi))
                cache[sn] = merged
            return cache
        except Exception as e:
            log.warning("读取 .xls 合并单元格失败： %s", e)
            return None
        finally:
            wb.release_resources()

    def _load_merged_cache(
        self, input_path: str, ext: str, sheet_names: list[str]
    ) -> Optional[dict[str, list]]:
        if ext == ".xls":
            return self._load_merged_cache_xls(input_path, sheet_names)
        if ext != ".xlsx":
            return None
        try:
            wb = load_workbook(input_path, data_only=True)
        except Exception as e:
            self.logger.warning("打开工作簿失败： %s", e)
            return None
        try:
            cache: dict[str, list] = {}
            for sn in sheet_names:
                try:
                    cache[sn] = list(wb[sn].merged_cells.ranges)
                except (KeyError, AttributeError) as e:
                    self.logger.debug("工作表 '%s' 合并单元格读取失败： %s", sn, e)
                    cache[sn] = []
            return cache
        except Exception as e:
            self.logger.warning("合并单元格读取失败： %s", e)
            return None
        finally:
            wb.close()

    # ── merge-cell algorithm (preserved verbatim) ─────────────

    def _build_merged_map(self, merged_ranges: list) -> dict:
        merged_map = {}
        for merged in merged_ranges:
            min_col, min_row, max_col, max_row = merged.bounds
            for row in range(min_row, max_row + 1):
                for col in range(min_col, max_col + 1):
                    key = (row, col)
                    if key not in merged_map:
                        merged_map[key] = MergeInfo(
                            rowspan=max_row - min_row + 1,
                            colspan=max_col - min_col + 1,
                            is_master=(row == min_row and col == min_col),
                            is_merged=True,
                            min_row=min_row,
                            min_col=min_col,
                            max_row=max_row,
                            max_col=max_col,
                        )
                    else:
                        merged_map[key].is_master = False
        return merged_map

    def _df_to_rows(self, df: pd.DataFrame) -> list[list[str]]:
        # With header=None, all rows are data rows (including the original
        # "header" row of the sheet). df.values.tolist() returns every row
        # directly; no column-name reconstruction needed.
        rows_data = []
        for row in df.values.tolist():
            rows_data.append([safe_str(v) for v in row])
        return rows_data

    @staticmethod
    def _filter_merges_for_dropped_rows(merged_ranges: list, dropped_df_indices: set) -> list:
        # With header=None, DataFrame index i corresponds to workbook row i+1.
        # A merge spans dropped rows if any of its workbook rows (1-indexed)
        # maps to a dropped DataFrame index.
        filtered: list = []
        for merged in merged_ranges:
            min_col, min_row, max_col, max_row = merged.bounds
            spans_dropped = any(
                (row - 1) in dropped_df_indices
                for row in range(min_row, max_row + 1)
            )
            if not spans_dropped:
                filtered.append(merged)
        return filtered

    @staticmethod
    def _remap_merged_rows(merged_ranges: list, df: pd.DataFrame) -> list:
        # With header=None, DataFrame index i = workbook row i+1 (identity).
        # After dropna(how="all"), df.index may be non-contiguous (e.g.
        # [0,1,2,4,5] if row 3 was all-NaN). The surviving rendered rows
        # re-number sequentially as 1..N. Build a workbook-row → rendered-row
        # map: rendered position of workbook row (index i + 1) is its rank+1
        # in the surviving index list.
        survivors_wb = [idx + 1 for idx in df.index]   # 1-based workbook rows
        wb_to_rendered = {wb_row: rank + 1 for rank, wb_row in enumerate(survivors_wb)}
        remapped: list = []
        for merged in merged_ranges:
            min_col, min_row, max_col, max_row = merged.bounds
            # A merge survives only if every workbook row it spans was kept
            # by dropna. (A merge spanning a dropped all-NaN row has no data
            # to render.)
            if any(r not in wb_to_rendered for r in range(min_row, max_row + 1)):
                continue
            remapped.append(
                _XlsMergeRange(
                    min_col,
                    wb_to_rendered[min_row],
                    max_col,
                    wb_to_rendered[max_row],
                )
            )
        return remapped

    @staticmethod
    def _iter_merge_legs(info):
        for row in range(info.min_row, info.max_row + 1):
            for col in range(info.min_col, info.max_col + 1):
                yield (row, col)

    def _apply_zero_pad(self, input_path: str, ext: str, all_sheets: dict) -> Optional[str]:
        """Pad zero-formatted numbers in place; return the reason on failure.

        Formats are read in full before any cell changes, so a failure leaves
        every value as it was rather than padding only some of them.
        """
        try:
            cells = list(_zero_padded_cells(input_path, ext, list(all_sheets)))
        except Exception as e:  # noqa: BLE001 - optional step, keep converting
            self.logger.warning("读取数字格式失败，跳过补零： %s", e)
            return str(e) or type(e).__name__
        # header=None: DataFrame positions are the sheet's own row/column.
        for sn, r, c, text in cells:
            df = all_sheets[sn]
            if r < df.shape[0] and c < df.shape[1]:
                df.iat[r, c] = text
        return None

    # ── content builders ───────────────────────────────────────

    def _prepare(
        self, df: pd.DataFrame, merged_ranges: Optional[list]
    ) -> tuple:
        """Return ``(rows_data, merged_map, max_cols, df)`` for one sheet."""
        if df.empty:
            raise ValueError("工作表为空")

        all_nan_mask = df.isna().all(axis=1)
        dropped_df_indices = set(df.index[all_nan_mask].tolist())
        if merged_ranges and dropped_df_indices:
            merged_ranges = self._filter_merges_for_dropped_rows(
                merged_ranges, dropped_df_indices
            )

        df = df.dropna(how="all")
        if df.empty:
            raise ValueError("工作表为空")

        rows_data = self._df_to_rows(df)
        max_cols = len(df.columns)
        merged_map = {}
        if merged_ranges:
            merged_ranges = self._remap_merged_rows(merged_ranges, df)
            # Clip merges to the sheet's data columns: a title merged across
            # the whole row (A1:XFD1) would otherwise widen the table to
            # 16384 columns. Columns past the data hold no values.
            ncols = len(df.columns)
            merged_ranges = [
                _XlsMergeRange(m.bounds[0], m.bounds[1], min(m.bounds[2], ncols), m.bounds[3])
                for m in merged_ranges if m.bounds[0] <= ncols
            ]
            merged_map = self._build_merged_map(merged_ranges)
            mc = max((key[1] for key in merged_map), default=0)
            max_cols = max(max_cols, mc)
            # Bug guard: a merge whose legs extend past the available rows
            # would render a rowspan no tbody row covers, so the browser
            # silently clamps it. Drop the merge entirely in that case.
            rows_after_dropna = len(rows_data)
            for key, info in list(merged_map.items()):
                if info.max_row > rows_after_dropna:
                    master_key = (info.min_row, info.min_col)
                    for leg in self._iter_merge_legs(info):
                        merged_map.pop(leg, None)
                    merged_map.pop(master_key, None)
        return rows_data, merged_map, max_cols, df

    def _md_content(
        self,
        df: pd.DataFrame,
        rows_data: list,
        merged_map: dict,
        max_cols: int,
        sheet_name: str,
        source_name: str,
        enhanced: bool,
    ) -> str:
        if enhanced:
            md = self._generate_md_via_html(rows_data, merged_map, max_cols, sheet_name)
        else:
            md = self._generate_md_standard(rows_data, max_cols)
        # Keep ids such as PO_2026_0115 searchable, as the Word path does.
        md = _INTRAWORD_UNDERSCORE_RE.sub("_", md)
        return (
            f"<!-- source: {comment_safe(source_name)} | sheet: {comment_safe(sheet_name)}"
            f" | rows: {len(rows_data) - 1} | cols: {max_cols} -->\n\n{md}"
        )

    def _generate_md_standard(self, rows_data: list, max_cols: int) -> str:
        # Build the table directly from rows_data (row 1 = <thead>, the rest
        # = <tbody>) instead of the DataFrame, whose column labels are
        # integer/``Unnamed`` under header=None and must never be rendered.
        def _cell(v: Any, tag: str) -> str:
            # Single-escape only: _escape_table_cells at L285 applies
            # escape_md_cell to this output. A second escape_md_cell here
            # would double-escape pipes (| -> \| -> \\|).
            text = html_mod.escape(safe_str(v))
            return f"<{tag}>&nbsp;</{tag}>" if text == "" else f"<{tag}>{text}</{tag}>"

        head = rows_data[0] if rows_data else []
        head_cells = "".join(_cell(head[c] if c < len(head) else "", "th") for c in range(max_cols))
        html_rows = [f"<tr>{head_cells}</tr>"]
        for row_data in rows_data[1:]:
            cells = "".join(_cell(row_data[c] if c < len(row_data) else "", "td") for c in range(max_cols))
            html_rows.append(f"<tr>{cells}</tr>")
        html_content = "<table>" + "\n".join(html_rows) + "</table>"
        return self._table_html_to_md(html_content)

    @staticmethod
    def _table_html_to_md(html_content: str) -> str:
        """Same Markdown as ``html_to_md(_escape_table_cells(html))``, parsed once.

        ``html_to_md`` would serialise the escaped soup and parse it twice
        more (its own pass, then markdownify's ``convert``), which dominates
        the run time of a large sheet. ``markdownify.markdownify(html)`` is
        ``MarkdownConverter(...).convert_soup(BeautifulSoup(html,
        "html.parser"))`` in every markdownify release from 0.11.0 to 1.2.4,
        so converting the escaped soup directly gives the same output. The
        table holds only ``table``/``tr``/``th``/``td`` tags and escaped text
        (no ``script``/``style`` for ``html_to_md`` to drop).
        tests/test_ext18_regression.py compares both paths on the installed
        markdownify.
        """
        import markdownify
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html_content, "html.parser")
        ExcelBuilder._escape_cells_in_soup(soup)
        converter = markdownify.MarkdownConverter(heading_style=markdownify.ATX)
        return converter.convert_soup(soup).strip()

    @staticmethod
    def _escape_table_cells(html_content: str) -> str:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html_content, "html.parser")
        ExcelBuilder._escape_cells_in_soup(soup)
        return str(soup)

    @staticmethod
    def _escape_cells_in_soup(soup) -> None:
        from bs4 import Tag

        for cell in soup.find_all(["th", "td"]):
            if not isinstance(cell, Tag):
                continue
            current = cell.get_text()
            # Only real newlines become <br>: a literal backslash-n in the
            # cell text (e.g. a path like ``C:\\new``) is data, not a break.
            escaped = escape_md_cell(current)
            if escaped != current:
                cell.string = escaped

    def _generate_md_via_html(
        self, rows_data: list, merged_map: dict, max_cols: int, sheet_name: str,
    ) -> str:
        # Note: Unlike _build_html_table (which emits rowspan/colspan
        # attributes), the markdown path renders a plain table with no
        # attributes.  Every merge leg therefore renders as its own cell so
        # that rows keep a consistent column count, and each leg repeats the
        # merge's (master) value: a Markdown row is read on its own (one row
        # per RAG chunk line), so a blank leg would lose which group the row
        # belongs to.  This was the original behaviour; 0.3.3 dropped it.
        # ``self.merge_fill`` decides what a leg shows: by default a number
        # stays in the master cell only, so totals are not counted twice.
        html_rows = ["<table>"]
        for row_idx, row_data in enumerate(rows_data, start=1):
            cells = []
            for col in range(1, max_cols + 1):
                value = row_data[col - 1] if col <= len(row_data) else ""
                key = (row_idx, col)
                cell_info = merged_map.get(key)
                tag = "th" if row_idx == 1 else "td"
                if cell_info and not cell_info.is_master:
                    master = rows_data[cell_info.min_row - 1]
                    value = master[cell_info.min_col - 1] if cell_info.min_col <= len(master) else ""
                    value = merge_fill_value(safe_str(value), self.merge_fill)
                if value is not None and str(value).strip() != "":
                    cell_value = html_mod.escape(escape_md_cell(str(value)))
                else:
                    cell_value = "&nbsp;"
                cells.append(f"<{tag}>{cell_value}</{tag}>")
            html_rows.append("<tr>" + "".join(cells) + "</tr>")
        html_rows.append("</table>")
        return html_to_md("\n".join(html_rows))

    # ── HTML / JSON builders ───────────────────────────────────

    def _build_html_table(
        self, rows_data: list, merged_map: dict, max_cols: int,
        sheet_name: str, source_name: str,
    ) -> str:
        header_row = rows_data[0] if rows_data else []
        html_rows = []
        header_cells = []
        header_covered: dict = {}

        for col_pos in range(1, max_cols + 1):
            h = header_row[col_pos - 1] if col_pos <= len(header_row) else ""
            key = (1, col_pos)
            cell_info = merged_map.get(key)
            if cell_info and cell_info.is_master:
                if cell_info.max_row > 1:
                    for r in range(1, cell_info.rowspan):
                        for c in range(cell_info.colspan):
                            header_covered[(1 + r, col_pos + c)] = True
                    span = ""
                    if cell_info.colspan > 1:
                        span += (
                            f' colspan="{cell_info.colspan}"'
                            f' data-colspan="{cell_info.colspan}"'
                        )
                    if cell_info.rowspan > 1:
                        span += (
                            f' rowspan="{cell_info.rowspan}"'
                            f' data-rowspan="{cell_info.rowspan}"'
                        )
                    cell_value = html_mod.escape(str(h)) if h is not None and str(h).strip() != "" else "&nbsp;"
                    header_cells.append(f'<th scope="col" data-row="1" data-col="{col_pos}"{span}>{cell_value}</th>')
                else:
                    attrs = self._cell_attrs(1, col_pos, cell_info)
                    cell_value = html_mod.escape(str(h)) if h is not None and str(h).strip() != "" else "&nbsp;"
                    header_cells.append(f"<th{attrs}>{cell_value}</th>")
            elif cell_info and not cell_info.is_master:
                continue
            else:
                cell_value = html_mod.escape(str(h)) if h is not None and str(h).strip() != "" else "&nbsp;"
                header_cells.append(f'<th scope="col" data-row="1" data-col="{col_pos}">{cell_value}</th>')
        html_rows.append('<tr data-row="1">' + "".join(header_cells) + "</tr>")

        row_spans: dict = {}
        for row_idx, row_data in enumerate(rows_data[1:], start=2):
            cells = []
            for col in range(1, max_cols + 1):
                if header_covered.get((row_idx, col)):
                    # Cell is already occupied by the header's rowspan:
                    # emit nothing (mirrors the row_spans skip below).
                    continue
                if row_spans.get((row_idx, col), False):
                    continue
                value = row_data[col - 1] if col <= len(row_data) else ""
                key = (row_idx, col)
                cell_info = merged_map.get(key)
                if cell_info and not cell_info.is_master:
                    continue
                if cell_info and cell_info.is_master:
                    attrs = self._cell_attrs(row_idx, col, cell_info)
                    for r in range(1, cell_info.rowspan):
                        for c in range(cell_info.colspan):
                            row_spans[(row_idx + r, col + c)] = True
                    cell_value = html_mod.escape(str(value)) if value is not None and str(value).strip() != "" else "&nbsp;"
                    cells.append(f"<td{attrs}>{cell_value}</td>")
                else:
                    cell_value = html_mod.escape(str(value)) if value is not None and str(value).strip() != "" else "&nbsp;"
                    cells.append(f"<td>{cell_value}</td>")
            html_rows.append(f'<tr data-row="{row_idx}">' + "".join(cells) + "</tr>")

        # HTML clips a rowspan at the end of its row group, so <thead> must
        # hold every row a header merge covers.
        # A merge starting inside the header may push the boundary further down.
        head_rows = 1
        for (r, _), i in sorted(merged_map.items()):
            if i.is_master and r <= head_rows:
                head_rows = max(head_rows, i.max_row)
        source_name = html_mod.escape(source_name)
        return (
            f'<table border="1" class="excel-data" id="data-table" '
            f'data-sheet="{html_mod.escape(sheet_name)}"'
            f' data-source="{source_name}">\n<thead>\n'
            + "\n".join(html_rows[:head_rows])
            + "\n</thead>\n<tbody>\n"
            + "\n".join(html_rows[head_rows:]) + "\n</tbody>\n</table>"
        )

    @staticmethod
    def _cell_attrs(row_idx: int, col_idx: int, info: MergeInfo) -> str:
        parts = [f'data-row="{row_idx}"', f'data-col="{col_idx}"']
        if info.rowspan > 1:
            parts.append(f'rowspan="{info.rowspan}"')
            parts.append(f'data-rowspan="{info.rowspan}"')
        if info.colspan > 1:
            parts.append(f'colspan="{info.colspan}"')
            parts.append(f'data-colspan="{info.colspan}"')
        return " " + " ".join(parts)

    # ── public entry point ─────────────────────────────────────

    def build(
        self,
        input_path: str,
        output_fmt: str = "md",
        enhanced_md: bool = False,
        sheets: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Build raw content for every sheet in the workbook.

        Returns a dict with per-sheet entries (``sheet``, ``sn_clean``,
        ``content``) plus any per-sheet ``errors`` and workbook-level
        ``metadata``. ``content`` is a string for md/html and a dict for json.
        """
        ext = Path(input_path).suffix.lower()
        source_name = Path(input_path).name
        stem = clean_filename(Path(input_path).stem)

        all_sheets = self.load_sheets(input_path, sheets)

        # A sheet the caller *named* but the workbook does not hold is a
        # skippable condition (no content was lost), not a conversion failure.
        # ``load_sheets`` filters to the names it actually found, so detect the
        # gap here and seed ``skipped`` — the per-sheet loop below only ever
        # sees sheets that exist in ``all_sheets``.
        #
        # This runs *before* the empty early-return so that "every requested
        # sheet is missing" still produces diagnostic info instead of a
        # zero-diagnostic result (empty sheets + empty skipped → ERROR with
        # no reason, downstream of _result_multi).
        requested: Optional[list[str]] = sheets
        skipped: list[tuple] = [
            (sn, "工作表不存在")
            for sn in requested
            if sn not in all_sheets
        ] if requested is not None else []

        out_sheets: list[dict[str, Any]] = []
        errors: list[tuple] = []

        if not all_sheets:
            return {
                "sheets": [],
                "errors": errors,
                "skipped": skipped,
                "stem": stem,
                "source_name": source_name,
                "metadata": {
                    "source": source_name,
                    "format": ext.lstrip("."),
                    "sheet_count": 0,
                    "skipped": [sn for sn, _ in skipped],
                },
            }

        sheet_names = list(all_sheets.keys())
        zero_pad_error = self._apply_zero_pad(input_path, ext, all_sheets) if self.zero_pad else None
        merged_cache = self._load_merged_cache(input_path, ext, sheet_names)
        sn_overrides = dict(zip(sheet_names, unique_cleaned_suffixes(sheet_names)))

        # Validate the output format *before* the per-sheet loop. ``_sheet_content``
        # raises ``ValueError`` for an unsupported format, which must surface as a
        # genuine per-sheet *error* (one recorded entry per sheet), NOT be caught
        # by the ``except ValueError`` handler that demotes empty sheets to
        # ``skipped``. Raising once here would abort the batch entirely, so instead
        # pre-check and record one error per sheet.
        fmt_ok = output_fmt in ("md", "html", "json")
        if not fmt_ok:
            errors.extend((sn, f"不支持的输出格式： {output_fmt}") for sn in sheet_names)
        for sn in sheet_names:
            if not fmt_ok:
                continue
            try:
                df = all_sheets.get(sn)
                mr = merged_cache.get(sn) if merged_cache else None
                rows_data, merged_map, max_cols, df_clean = self._prepare(df, mr)
                sn_clean = sn_overrides.get(sn) or clean_filename(sn)
                content = self._sheet_content(
                    output_fmt, df_clean, rows_data, merged_map, max_cols, sn,
                    source_name, enhanced_md,
                )
                out_sheets.append({
                    "sheet": sn,
                    "sn_clean": sn_clean,
                    "content": content,
                    "rows": len(rows_data) - 1,
                    "cols": max_cols,
                })
            except ValueError as e:
                # ``_prepare`` raises ValueError when a sheet holds no data at
                # all (``df.empty`` or entirely-NaN after dropna). An empty
                # sheet is a *normal* workbook state, not a conversion
                # failure, so it belongs in ``skipped`` — putting it in
                # ``errors`` would make a clean .xlsx containing one empty
                # sheet report DEGRADED downstream.
                self.logger.warning("工作表跳过 [%s]: %s", sn, str(e))
                skipped.append((sn, str(e)))
            except Exception as e:  # per-sheet isolation: one bad sheet never aborts the batch
                self.logger.error("工作表转换失败 [%s]: %s", sn, str(e))
                errors.append((sn, str(e)))

        uncached: list[tuple] = []
        # Sheets skipped as empty are checked too: a sheet holding only
        # uncached formulas reads as empty, and that is the case to explain.
        check = [s["sheet"] for s in out_sheets] + [
            sn for sn, _ in skipped if sn in all_sheets
        ]
        if ext == ".xlsx" and check:
            uncached = _uncached_formula_cells(input_path, check)

        return {
            "sheets": out_sheets,
            "errors": errors,
            "skipped": skipped,
            "uncached_formulas": uncached,
            "zero_pad_error": zero_pad_error,
            "stem": stem,
            "source_name": source_name,
            "metadata": {
                "source": source_name,
                "format": ext.lstrip("."),
                "sheet_count": len(out_sheets),
                "skipped": [sn for sn, _ in skipped],
            },
        }

    def _sheet_content(
        self, output_fmt, df, rows_data, merged_map, max_cols, sheet_name,
        source_name, enhanced_md,
    ):
        if output_fmt == "md":
            return self._md_content(
                df, rows_data, merged_map, max_cols, sheet_name, source_name, enhanced_md
            )
        if output_fmt == "html":
            return _html_document(
                self._build_html_table(rows_data, merged_map, max_cols, sheet_name, source_name),
                sheet_name,
            )
        if output_fmt == "json":
            return _generate_json_data(rows_data, merged_map, sheet_name)
        raise ValueError(f"不支持的输出格式： {output_fmt}")


# ── Module-level helpers ─────────────────────────────────────────


def _html_document(table_html: str, sheet_name: str) -> str:
    return (
        f'<!DOCTYPE html>\n<html lang="zh-CN" data-exported-by="OmniDoc" '
        f'data-sheet-name="{html_mod.escape(sheet_name)}">\n'
        f'<head>\n    <meta charset="UTF-8">\n    '
        f'<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'    <title>{html_mod.escape(sheet_name)}</title>\n'
        f'    <style>\n'
        f'        body {{ font-family: Arial, sans-serif; margin: 20px; }}\n'
        f'        table {{ border-collapse: collapse; width: 100%; }}\n'
        f'        th, td {{ border: 1px solid #ddd; padding: 8px; text-align: left; white-space: pre-wrap; }}\n'
        f'        th {{ background-color: #4CAF50; color: white; }}\n'
        f'        tr:nth-child(even) {{ background-color: #f2f2f2; }}\n'
        f'        tbody tr {{ cursor: pointer; }}\n'
        f'        tbody tr:hover {{ background-color: #e0e0e0; }}\n'
        f'    </style>\n</head>\n<body>\n{table_html}\n</body>\n</html>'
    )


def _generate_json_data(rows_data: list, merged_map: dict, sheet_name: str) -> dict:
    if not rows_data:
        return {
            "metadata": {"sheet": sheet_name, "total_rows": 0, "total_columns": 0, "headers": [], "merged_cells": []},
            "data": [],
        }

    headers = list(rows_data[0])
    borrowed: set[int] = set()
    for c in range(len(headers)):
        if not headers[c]:
            info = merged_map.get((1, c + 1))
            master = info.min_col - 1 if info is not None else -1
            if (
                info is not None and not info.is_master and info.min_row == 1
                and master not in borrowed and headers[master]
            ):
                # Leg of a merged header cell: it belongs to the merge's
                # master header, never to a data value below it. An empty
                # (or borrowed) master falls through to the borrow/placeholder path.
                headers[c] = headers[master]
                continue
            for r in range(1, len(rows_data)):
                if c < len(rows_data[r]) and rows_data[r][c]:
                    headers[c] = rows_data[r][c]
                    borrowed.add(c)
                    break

    # ``headers`` holds the sheet's own first-row cell text (``safe_str`` of
    # each value); with header=None pandas' ``0, 1, 2`` column labels never
    # reach it. So a real numeric header such as a year (``2023``) is kept as
    # written. ``Unnamed: N`` text (left behind by a pandas export) is still
    # replaced with a stable ``col_{n}`` placeholder, and so is a bare number
    # *borrowed* from a data row because the header cell itself was empty.
    import re
    _unnamed_re = re.compile(r'^Unnamed:\s*\d+$')
    _number_re = re.compile(r'^\d+$')
    for c, h in enumerate(headers):
        if _unnamed_re.match(str(h)) or (c in borrowed and _number_re.match(str(h))):
            headers[c] = f"col_{c + 1}"

    merged_cells_info = [
        {"row": k[0], "col": k[1], "rowspan": v.rowspan, "colspan": v.colspan}
        for k, v in merged_map.items() if v.is_master
    ]

    records = []
    for row_idx, row_data in enumerate(rows_data[1:], start=2):
        record: dict = {"_row": row_idx, "_cells": {}}
        for col_idx, value in enumerate(row_data, start=1):
            key = (row_idx, col_idx)
            cell_info = merged_map.get(key)
            header_name = headers[col_idx - 1] if col_idx <= len(headers) else f"col_{col_idx}"

            if cell_info and not cell_info.is_master:
                mr, mc = cell_info.min_row, cell_info.min_col
                value = rows_data[mr - 1][mc - 1] if mr <= len(rows_data) and mc <= len(rows_data[mr - 1]) else ""

            cell_data: dict = {"value": value, "col": col_idx, "header": header_name}
            if cell_info and cell_info.is_master:
                cell_data.update(rowspan=cell_info.rowspan, colspan=cell_info.colspan, merged=True)
            elif cell_info and not cell_info.is_master:
                cell_data.update(merged=True, skipped=True)
            else:
                cell_data["merged"] = False
            record["_cells"][str(col_idx)] = cell_data
            record[f"{header_name}_col{col_idx}"] = value
        records.append(record)

    return {
        "metadata": {
            "sheet": sheet_name,
            "total_rows": len(records),
            "total_columns": len(headers),
            "headers": headers,
            "merged_cells": merged_cells_info,
        },
        "data": records,
    }


_SML_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _uncached_formula_cells(input_path: str, sheet_names: list[str], sample: int = 3) -> list[tuple]:
    """``[(sheet, count, first_coords)]`` for formula cells saved without a
    cached result.

    The readers load cached values (``data_only``), so a formula cell written
    by a program that never calculated it (openpyxl, many report exporters)
    comes out empty. That looks exactly like a genuinely empty cell, so it is
    reported as a warning. A ``t="str"`` cell with an empty value is a formula
    that really returned ``""`` and is not reported. Detection is best effort:
    any problem reading the package returns ``[]`` and never affects the
    conversion.
    """
    import posixpath
    import zipfile

    from openpyxl.xml.functions import fromstring, iterparse

    found: list[tuple] = []
    try:
        with zipfile.ZipFile(input_path) as zf:
            wb = fromstring(zf.read("xl/workbook.xml"))
            rels = fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            targets = {r.get("Id"): r.get("Target") for r in rels.iter(f"{_PKG_REL_NS}Relationship")}
            parts = {}
            for sheet in wb.iter(f"{_SML_NS}sheet"):
                target = targets.get(sheet.get(f"{_REL_NS}id"))
                if target:
                    parts[sheet.get("name")] = (
                        target.lstrip("/") if target.startswith("/")
                        else posixpath.normpath(posixpath.join("xl", target))
                    )
            for sn in sheet_names:
                part = parts.get(sn)
                if not part or part not in zf.namelist():
                    continue
                if not _has_formula_tag(zf, part):
                    continue  # fast path: no <f> element, nothing to parse
                count = 0
                coords: list[str] = []
                with zf.open(part) as fh:
                    for _event, el in iterparse(fh):
                        if el.tag == f"{_SML_NS}c":
                            # inlineStr keeps its result in <is>, not <v>.
                            if el.get("t") != "inlineStr" and el.find(f"{_SML_NS}f") is not None:
                                v = el.find(f"{_SML_NS}v")
                                if v is None or (not v.text and el.get("t") != "str"):
                                    count += 1
                                    if len(coords) < sample:
                                        coords.append(el.get("r") or "?")
                            el.clear()
                        elif el.tag == f"{_SML_NS}row":
                            el.clear()
                if count:
                    found.append((sn, count, coords))
    except Exception as e:  # best effort: never fail a conversion over a diagnostic
        get_logger().debug("公式缓存值检查失败： %s", e)
        return []
    return found


# Any-prefix ``<f>`` start tag; a cell whose sheet part has none needs no parse.
_F_TAG = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?f[\s/>]")


def _has_formula_tag(zf, part: str) -> bool:
    """Cheap byte scan of a sheet part for an ``<f>`` start tag."""
    tail = b""
    with zf.open(part) as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                return False
            if _F_TAG.search(tail + chunk):
                return True
            tail = chunk[-64:]
