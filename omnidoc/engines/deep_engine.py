"""Deep Engine facade (Word / Excel / legacy .doc).

Wires the ported builders (:mod:`omnidoc.engines.deep`) to the
:class:`EngineInterface` contract. The router picks this engine for the four
depth formats (``.doc`` / ``.docx`` / ``.xls`` / ``.xlsx``); everything else
goes to the MarkItDown Engine. The facade keeps the UI layer decoupled: it
only reads a source path/URL and the flattened config dict and returns a
Markdown string (or a rich :class:`DocumentResult`).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from omnidoc.core.document import ConversionStatus, Document, DocumentResult, output_name_key
from omnidoc.core.interfaces import EngineInterface

_SUPPORTED = {".docx", ".xls", ".xlsx", ".doc"}
# Dependency that the engine actually needs in order to parse its formats.
_REQUIRED_DEPS = ("mammoth", "docx", "pandas", "openpyxl")


def _ext(source: str) -> str:
    return Path(source).suffix.lower()


def _parse_ext(source: str) -> str:
    """Extension that picks the builder: a ``.doc`` that is really a Word
    2007+ package (a zip holding ``word/document.xml``, as some systems save
    it) is parsed as ``.docx``; textract/antiword cannot read it."""
    ext = _ext(source)
    if ext == ".doc":
        import zipfile

        try:
            # Only a file that starts as a zip: an OLE .doc embedding a
            # .docx object must never be read as that embedded package.
            with open(source, "rb") as fh:
                if fh.read(4) != b"PK\x03\x04":
                    return ext
            with zipfile.ZipFile(source) as zf:
                if "word/document.xml" in zf.namelist():
                    return ".docx"
        except (OSError, zipfile.BadZipFile, ValueError):
            pass
    return ext


# Most filesystems (ext4, APFS, NTFS via UTF-8 tools) cap a single file name
# at 255 bytes; keep output names safely below that.
_MAX_NAME_BYTES = 240


def _fit_filename(stem: str, tail: str) -> str:
    """Return ``stem + tail`` cut to :data:`_MAX_NAME_BYTES` UTF-8 bytes.

    Only ``stem`` is shortened (on a character boundary), so the suffix and
    extension in ``tail`` survive. Names that already fit are returned as-is.
    """
    name = stem + tail
    if len(name.encode("utf-8")) <= _MAX_NAME_BYTES:
        return name
    budget = _MAX_NAME_BYTES - len(tail.encode("utf-8"))
    if budget < 16:
        # The tail alone is (nearly) too long: shorten the whole name and keep
        # only its extension.
        stem, tail = os.path.splitext(name)
        budget = _MAX_NAME_BYTES - len(tail.encode("utf-8"))
    cut = stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return (cut.rstrip() or "untitled") + tail


def _importable(mod: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(mod) is not None


_MISSING_DOC_MSG = (
    "Legacy .doc 支持需要 textract：请安装 omnidoc-pro[legacy-doc]"
)
_MISSING_DEPS_MSG = "Deep Engine 依赖缺失（mammoth/docx/pandas/openpyxl），请安装 omnidoc-pro"



def _merge_fill(config: dict[str, Any]) -> str:
    """What a cell covered by a merge shows in Markdown: text / all / none."""
    from omnidoc.engines.deep._utils import MERGE_FILL_MODES

    mode = str(config.get("merge_fill") or "text").strip().lower()
    return mode if mode in MERGE_FILL_MODES else "text"


def _word_enhanced(config: dict[str, Any]) -> bool:
    """Word Markdown goes through the HTML builder unless the legacy path is asked for.

    The legacy path (``mammoth.convert_to_markdown``) writes every table cell
    as its own paragraph. ``word_legacy_md`` keeps it for callers that rely
    on that output; ``enhanced_md`` still forces the HTML builder.
    """
    if config.get("enhanced_md", False):
        return True
    return not config.get("word_legacy_md", False)

class DeepEngine(EngineInterface):
    name = "deep"

    def supports(self, source: str) -> bool:
        if "://" in source:
            return False
        return _ext(source) in _SUPPORTED

    def available(self) -> bool:
        return all(_importable(m) for m in _REQUIRED_DEPS)

    # ── EngineInterface: in-memory Markdown ────────────────────

    def convert(self, source: str, config: dict[str, Any]) -> str:
        if not self.available():
            # In-memory convert() is a public API that the router normally
            # pre-guards with available(), but a direct caller bypassing the
            # router would otherwise hit an ImportError deep inside the
            # builders with no actionable message.
            raise ValueError(_MISSING_DEPS_MSG)
        ext = _parse_ext(source)
        if ext == ".doc" and not _importable("textract"):
            raise ValueError(_MISSING_DOC_MSG)
        output_fmt = config.get("output_fmt", "md")
        enhanced = bool(config.get("enhanced_md", False))
        rules = config.get("cleaning_rules") if config.get("cleaning_enabled", True) else {}
        sheets: Optional[list[str]] = config.get("sheets")

        if ext == ".docx":
            from omnidoc.engines.deep import WordBuilder

            built = WordBuilder(_merge_fill(config)).build(source, output_fmt, _word_enhanced(config), rules)
            return self._export(built["content"], output_fmt)
        if ext in (".xls", ".xlsx"):
            from omnidoc.engines.deep import ExcelBuilder

            built = ExcelBuilder(
                _merge_fill(config), bool(config.get("excel_zero_pad", False))
            ).build(source, output_fmt, enhanced, sheets)
            if not built["sheets"]:
                raise RuntimeError(f"Excel 转换失败： {built['errors']}")
            return self._join(built, output_fmt)
        if ext == ".doc":
            from omnidoc.engines.deep import DocBuilder

            built = DocBuilder().build(source, output_fmt, enhanced)
            return self._export(built["content"], output_fmt)
        raise ValueError(f"Deep Engine 不支持该格式： {ext}")

    # ── EngineInterface: rich result (+ optional file output) ──

    def convert_document(self, source: str, config: dict[str, Any]) -> DocumentResult:
        output_fmt = config.get("output_fmt", "md")
        enhanced = bool(config.get("enhanced_md", False))
        rules = config.get("cleaning_rules") if config.get("cleaning_enabled", True) else {}
        sheets: Optional[list[str]] = config.get("sheets")
        output_dir = config.get("output_dir")

        ext = _ext(source)
        kind = _parse_ext(source)
        if kind == ".doc" and not _importable("textract"):
            result = DocumentResult(
                source=source, source_format="doc", engine=self.name,
                status=ConversionStatus.ERROR,
            )
            result.add_error(_MISSING_DOC_MSG)
            return result
        try:
            if kind == ".docx":
                from omnidoc.engines.deep import WordBuilder

                built = WordBuilder(_merge_fill(config)).build(source, output_fmt, _word_enhanced(config), rules)
                result = self._result_single(built, output_fmt, source, config, output_dir)
            elif kind in (".xls", ".xlsx"):
                from omnidoc.engines.deep import ExcelBuilder

                built = ExcelBuilder(
                    _merge_fill(config), bool(config.get("excel_zero_pad", False))
                ).build(source, output_fmt, enhanced, sheets)
                result = self._result_multi(built, output_fmt, source, config, output_dir)
            elif kind == ".doc":
                from omnidoc.engines.deep import DocBuilder

                built = DocBuilder().build(source, output_fmt, enhanced)
                result = self._result_single(built, output_fmt, source, config, output_dir)
            else:
                raise ValueError(f"Deep Engine 不支持该格式： {ext}")
        except Exception as e:  # noqa: BLE001 - pipeline catches and degrades
            result = DocumentResult(
                source=source, source_format=ext.lstrip("."), engine=self.name,
                status=ConversionStatus.ERROR,
            )
            result.add_error(str(e))
            return result

        result.engine = self.name
        result.source_format = ext.lstrip(".")
        return result

    # ── helpers ────────────────────────────────────────────────

    @staticmethod
    def _export(content: Any, output_fmt: str) -> str:
        from omnidoc.engines.deep._exporters import get_exporter

        return get_exporter(output_fmt).export(content)

    def _join(self, built: dict[str, Any], output_fmt: str) -> str:
        if output_fmt == "json":
            import json

            payload = {"source": built["source_name"], "sheets": built["sheets"]}
            return json.dumps(payload, ensure_ascii=False, indent=2)
        parts = [self._export(s["content"], output_fmt) for s in built["sheets"]]
        return "\n\n".join(parts)

    def _result_single(
        self,
        built: dict[str, Any],
        output_fmt: str,
        source: str,
        config: dict[str, Any],
        output_dir: Optional[str],
    ) -> DocumentResult:
        serialized = self._export(built["content"], output_fmt)
        result = DocumentResult(source=source, source_format=_ext(source).lstrip("."), engine=self.name)
        result.markdown = serialized
        result.document = Document(text=serialized)
        result.metadata = dict(built.get("metadata", {}))
        if output_dir:
            name = self._claim_name(
                _fit_filename(built["stem"], f"_{built.get('suffix', 'doc')}.{output_fmt}"),
                config.get("_used_output_names"),
            )
            self._write_resilient(result, [os.path.join(output_dir, name)], [serialized])
        return result

    def _result_multi(
        self,
        built: dict[str, Any],
        output_fmt: str,
        source: str,
        config: dict[str, Any],
        output_dir: Optional[str],
    ) -> DocumentResult:
        if not built["sheets"]:
            result = DocumentResult(source=source, source_format=_ext(source).lstrip("."), engine=self.name,
                                    status=ConversionStatus.ERROR)
            for sn, err in built["errors"]:
                result.add_error(f"{sn}: {err}")
            for sn, err in built.get("skipped", []):
                # Surface why nothing was produced: an all-empty workbook
                # otherwise becomes a zero-diagnostic ERROR.
                result.add_error(f"工作表 {sn} 跳过： {err}")
            # As an error so the reason survives a fallback to another engine.
            self._warn_uncached(result, built, as_error=True)
            return result

        serialized = [self._export(s["content"], output_fmt) for s in built["sheets"]]
        result = DocumentResult(source=source, source_format=_ext(source).lstrip("."), engine=self.name)
        if output_fmt == "json" and len(serialized) > 1:
            # Several per-sheet JSON documents joined by blank lines are not
            # JSON: emit one object shaped like ``convert()``'s payload, minus
            # the internal file-name key ``sn_clean``. Files stay per sheet.
            import json

            sheets = [{k: v for k, v in s.items() if k != "sn_clean"} for s in built["sheets"]]
            result.markdown = json.dumps(
                {"source": built["source_name"], "sheets": sheets}, ensure_ascii=False, indent=2
            )
        else:
            result.markdown = "\n\n".join(serialized)
        result.document = Document(text=result.markdown)
        result.metadata = dict(built.get("metadata", {}))
        result.metadata["sheets"] = [
            {"sheet": s["sheet"], "rows": s["rows"], "cols": s["cols"]} for s in built["sheets"]
        ]
        for sn, err in built.get("skipped", []):
            # A skippable sheet (empty workbook state / caller named a
            # non-existent sheet) lost no content — surface it as a warning so
            # the result is still OK, not DEGRADED.
            result.add_warning(f"工作表 {sn} 跳过： {err}")
        for sn, err in built.get("errors", []):
            result.add_warning(f"工作表 {sn} 转换失败： {err}")
        self._warn_uncached(result, built)
        if built.get("errors"):
            # Genuine per-sheet failures (not empty/missing sheets): some
            # worksheets converted, some hit real errors. This is a *degraded*
            # result, not OK — otherwise the CLI exit code would report a
            # damaged .xlsx as clean.
            result.status = ConversionStatus.DEGRADED
        if output_dir:
            used = config.get("_used_output_names")
            if used is None:
                # Sheet suffixes are already unique, so a local registry only
                # matters when length capping makes two long names collide.
                used = set()
            paths = [
                os.path.join(
                    output_dir,
                    self._claim_name(_fit_filename(built["stem"], f"_{s['sn_clean']}.{output_fmt}"), used),
                )
                for s in built["sheets"]
            ]
            self._write_resilient(result, paths, serialized)
        return result

    @staticmethod
    def _warn_uncached(result: DocumentResult, built: dict, as_error: bool = False) -> None:
        # Content and status are unchanged; the message only tells an empty
        # formula cell apart from a genuinely empty one.
        add = result.add_error if as_error else result.add_warning
        if built.get("zero_pad_error"):
            add(f"读取数字格式失败，编号未补零： {built['zero_pad_error']}")
        for sn, count, coords in built.get("uncached_formulas", []):
            more = " 等" if count > len(coords) else ""
            add(
                f"工作表 {sn} 有 {count} 个公式单元格没有缓存计算结果，输出中为空或被省略"
                f"（{'、'.join(coords)}{more}）；用 Excel 打开并保存后再转换可得到计算值"
            )

    @staticmethod
    def _claim_name(candidate: str, used: Optional[set]) -> str:
        """Return ``candidate`` (or a numeric-suffixed variant) and claim it.

        Two same-stem sources in one batch would otherwise write the same
        output file, silently overwriting the first result. ``used`` is the
        batch-scoped registry seeded by the controller (``None`` disables
        claiming for single-source conversions). It holds
        :func:`output_name_key` keys, so names differing only by case collide.
        """
        candidate = _fit_filename(*os.path.splitext(candidate))
        if used is None:
            return candidate
        if output_name_key(candidate) not in used:
            used.add(output_name_key(candidate))
            return candidate
        stem, ext = os.path.splitext(candidate)
        n = 1
        while output_name_key(_fit_filename(stem, f"_{n}{ext}")) in used:
            n += 1
        unique = _fit_filename(stem, f"_{n}{ext}")
        used.add(output_name_key(unique))
        return unique

    @staticmethod
    def _write(paths: list[str], contents: list[str]) -> list[str]:
        written: list[str] = []
        for path, content in zip(paths, contents):
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            written.append(path)
        return written

    @staticmethod
    def _write_resilient(result: DocumentResult, paths: list[str], contents: list[str]) -> None:
        """Write output files without letting a disk failure abort a good result.

        The engine has already produced ``result.markdown``. A write failure
        (e.g. ``PermissionError`` on an unwritable ``output_dir``) must NOT be
        promoted to ``ERROR`` — that would discard the in-memory Markdown and
        mislead the caller into thinking the conversion itself failed. Instead
        the result is marked DEGRADED with a warning, the generated Markdown is
        preserved, and no output paths are recorded.
        """
        try:
            result.output_paths = DeepEngine._write(paths, contents)
        except Exception as e:  # noqa: BLE001 - degrade, never drop the markdown
            result.status = ConversionStatus.DEGRADED
            result.add_warning(f"输出文件写入失败（保留内存结果）：{e}")
            result.output_paths = []
