"""OmniDoc Pro adapter for OfficeDocBench (local, unofficial).

OmniDoc Pro is driven through its public Python API
(``omnidoc.get_controller().convert(path, OmniDocConfig(...))``) in its own
virtualenv (``OMNIDOC_PYTHON``, default ``python``). A persistent worker
process (``omnidoc_worker.py``, copied next to this file) receives one
path per line and answers with the Markdown OmniDoc produced. Settings are the
CLI defaults: deep engine first, MarkItDown fallback, offline (no LLM).

Two variants:
  omnidoc           default Markdown
  omnidoc-enhanced  --enhanced-md (Markdown rebuilt through OmniDoc's HTML builder)

Mapping follows the benchmark rule "read only features explicitly present in
the provider's output": the Markdown goes through the shared
``markdown_output`` reader, like MarkItDown. OmniDoc-specific evidence that is
explicit in its output is also mapped:
  * ``<!-- source: f | sheet: NAME | ... -->`` markers -> sheet containers and
    table scopes (OmniDoc names sheets in comments rather than headings).
  * PPTX output (OmniDoc routes PPTX to MarkItDown) -> MarkItDown's slide /
    "### Notes:" markers, mapped by the MarkItDown adapter's own logic.
  * mammoth-style footnote/endnote list items (link back to
    ``#footnote-ref-N`` / ``#endnote-ref-N``) -> ``footnotes``.
Ablations: OMNIDOC_ODB_NO_SHEETS=1, OMNIDOC_ODB_NO_FOOTNOTES=1, or
OMNIDOC_ODB_STRICT=1 for both.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .base_adapter import OfficeDocBenchAdapter
from .markitdown_adapter import MarkItDownAdapter, _SLIDE
from .structure import markdown_output, add_sheet_scopes

WORKER = Path(__file__).resolve().with_name("omnidoc_worker.py")
PYTHON = os.environ.get("OMNIDOC_PYTHON", "python")
_on = lambda k: os.environ.get(k, "") in ("1", "true", "yes")
STRICT = _on("OMNIDOC_ODB_STRICT")
NO_SHEETS = STRICT or _on("OMNIDOC_ODB_NO_SHEETS")
NO_FOOTNOTES = STRICT or _on("OMNIDOC_ODB_NO_FOOTNOTES")

_SOURCE_MARK = re.compile(r"^<!--\s*source:[^\n]*?-->[ \t]*$", re.M)
_SHEET_MARK = re.compile(r"^<!--\s*source:[^|\n]*\|\s*sheet:\s*(?P<name>[^|\n]*?)\s*(?:\|[^\n]*)?-->[ \t]*$", re.M)
_NOTE_ITEM = re.compile(r"\(\\?#(?:foot|end)note\\?-ref\\?-\d+\)")
_ANCHOR = re.compile(r"<a id=\"[^\"]*\"></a>")


class OmniDocAdapter(OfficeDocBenchAdapter):
    enhanced = False

    def __init__(self):
        self._proc = None
        self.last_raw: dict[str, Any] = {}

    def name(self) -> str:
        return "OmniDoc Pro (enhanced-md)" if self.enhanced else "OmniDoc Pro"

    def version(self) -> str:
        try:
            out = subprocess.run(
                [PYTHON, "-c", "import omnidoc;print(omnidoc.__version__)"],
                capture_output=True, text=True, timeout=120,
            ).stdout.strip()
            return out or "unknown"
        except Exception:
            return "unknown"

    def provider_config(self):
        return {"enhanced_md": self.enhanced, "deep_first": True,
                "allow_fallback": True, "offline_mode": True, "llm": False,
                "sheet_marker_mapping": not NO_SHEETS,
                "footnote_mapping": not NO_FOOTNOTES}

    # -- worker --------------------------------------------------------
    def _worker(self):
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [PYTHON, str(WORKER), "enhanced" if self.enhanced else "default"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        return self._proc

    def _convert(self, filepath: Path) -> dict:
        proc = self._worker()
        proc.stdin.write(str(filepath.resolve()) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            self._proc = None
            raise RuntimeError("OmniDoc worker died")
        return json.loads(line)

    # -- parse ---------------------------------------------------------
    def parse(self, filepath: Path) -> dict[str, Any]:
        rec = self._convert(filepath)
        self.last_raw[filepath.name] = rec
        if not rec["ok"]:
            raise RuntimeError(
                f"OmniDoc status={rec['status']} engine={rec['engine']}: "
                + "; ".join(rec["errors"][:1] + rec["warnings"][:1])
            )
        text = rec["markdown"] or ""
        suffix = filepath.suffix.lower()

        if suffix == ".pptx" and _SLIDE.search(text):
            return MarkItDownAdapter().convert_slides(text)

        sheet_names = [] if NO_SHEETS else [m.group("name") for m in _SHEET_MARK.finditer(text)]
        if sheet_names and suffix in (".xlsx", ".xls", ".ods"):
            return self._sheets(text)

        body = _SOURCE_MARK.sub("", text)
        output = markdown_output(body)
        if not NO_FOOTNOTES:
            self._footnotes(body, output)
        return add_sheet_scopes(output) if suffix == ".xlsx" else output

    def _sheets(self, text: str) -> dict[str, Any]:
        """One chunk per OmniDoc sheet marker; tables scoped to that sheet."""
        marks = list(_SHEET_MARK.finditer(text))
        chunks = []
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            chunks.append((m.group("name"), text[m.end():end]))
        output = markdown_output("\n\n".join(c for _, c in chunks))
        scopes = []
        for name, chunk in chunks:
            scopes += [name] * len(markdown_output(chunk)["tables"])
        for c in output["structure"]["table_cells"]:
            c["scope"] = scopes[c["table"]] if c["table"] < len(scopes) else ""
        names = []
        for name, _ in chunks:
            if name not in names:
                names.append(name)
        output["structure"]["containers"] = [{"kind": "sheet", "name": n} for n in names]
        output["metadata"]["sheet_names"] = names
        return output

    def _footnotes(self, body: str, output: dict) -> None:
        notes = []
        for line in body.splitlines():
            if _NOTE_ITEM.search(line):
                t = _ANCHOR.sub("", line)
                t = re.sub(r"\[↑\]\([^)]*\)", "", t)
                t = re.sub(r"^\s*(?:\d+\.|[-*])\s*", "", t)
                t = t.replace("\\", "").strip()
                if t:
                    notes.append({"text": t})
        if notes:
            output["footnotes"] = notes

    def supported_formats(self) -> set[str]:
        # OmniDoc has no ODF converter: odt/ods/odp are routed to MarkItDown,
        # which rejects them ("No converter attempted a conversion"). They are
        # declared unsupported, the same convention as the MarkItDown adapter;
        # the coverage-adjusted score is identical either way (zero).
        return {"docx", "pptx", "xlsx", "html", "csv", "tsv", "md", "epub"}


class OmniDocEnhancedAdapter(OmniDocAdapter):
    enhanced = True
