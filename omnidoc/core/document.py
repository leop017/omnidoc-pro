"""Unified document data model for OmniDoc Pro.

The :class:`Document` / :class:`Chunk` / :class:`Element` primitives are the
common currency between parsers, engines, chunkers and the LLM enrichment
layer (migrated from ``docconvert.parsers.models``). :class:`DocumentResult`
is the top-level return value of the pipeline: it carries both the raw
Markdown produced by an engine and the RAG-ready chunks / metadata, plus the
diagnostics needed to surface graceful-degradation warnings to callers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ConversionStatus(str, Enum):
    """Outcome of a single source through the pipeline."""

    OK = "ok"
    DEGRADED = "degraded"          # engine fell back (e.g. deep -> markitdown)
    ERROR = "error"                # no engine could produce a result


@dataclass
class Element:
    """A single block-level unit recovered from the source document.

    ``element_type`` is one of: ``heading``, ``paragraph``, ``list``,
    ``code``, ``table``, ``image``, ``other``. The string is intentionally
    loose (no enum) so third-party parsers can introduce new types without
    breaking the public contract.
    """

    element_type: str = "other"
    text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Document:
    """A parsed document — the shared currency between parsers and chunkers.

    ``text`` is the flattened plain/Markdown view (always safe to use as a
    fallback). ``elements`` preserves structural information when the parser
    recovered it. ``metadata`` carries format-specific hints.
    """

    text: str = ""
    elements: list[Element] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Chunk:
    """A contiguous slice of a :class:`Document`, ready for embedding.

    ``text`` is what downstream consumers feed to an embedding model;
    ``metadata`` is copied (shallow) from the parent and augmented with
    chunk-local hints such as ``chunk_index`` and ``chunk_count``.
    """

    text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    start_index: int = 0
    end_index: int = 0


@dataclass
class DocumentResult:
    """Top-level result of running one source through the pipeline.

    Callers (controllers, UI, CLI) consume this single object. It is
    deliberately self-describing: ``status`` tells you whether the result is
    trustworthy, ``engine`` + ``fallback_used`` explain which path was taken,
    and ``warnings`` / ``errors`` carry non-fatal diagnostics so that a
    single degraded file never aborts a whole batch.
    """

    source: str
    source_format: str = ""
    engine: str = ""
    status: ConversionStatus = ConversionStatus.OK
    fallback_used: bool = False

    markdown: str = ""
    document: Document = field(default_factory=Document)
    chunks: list[Chunk] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    output_paths: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    elapsed: float = 0.0
    # When chunking was enabled but produced 0 chunks for a non-empty
    # document, the RAG index would be empty even though ``markdown`` is
    # present.  Callers (CLI exit code, WebUI download gating) must treat
    # that as a functional failure — ``success`` therefore returns False
    # whenever ``rag_failed`` is set, regardless of markdown presence.
    rag_failed: bool = False

    @property
    def success(self) -> bool:
        if self.rag_failed:
            return False
        return self.status in (ConversionStatus.OK, ConversionStatus.DEGRADED) and bool(
            self.markdown or self.chunks
        )

    def add_warning(self, message: str) -> None:
        self.warnings.append(message)

    def add_error(self, message: str) -> None:
        self.errors.append(message)

    def to_dict(self, include_markdown: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source": self.source,
            "source_format": self.source_format,
            "engine": self.engine,
            "status": self.status.value,
            "fallback_used": self.fallback_used,
            "success": self.success,
            "chunk_count": len(self.chunks),
            "metadata": self.metadata,
            "output_paths": self.output_paths,
            "warnings": self.warnings,
            "errors": self.errors,
            "elapsed": self.elapsed,
        }
        if include_markdown:
            payload["markdown"] = self.markdown
        payload["chunks"] = [
            {
                "text": c.text,
                "metadata": c.metadata,
                "start_index": c.start_index,
                "end_index": c.end_index,
            }
            for c in self.chunks
        ]
        return payload


# ── shared serialization helpers (importable without UI deps) ────

def redact_url_userinfo(source: str) -> str:
    """Drop ``user:pass@`` from a URL source so credentials are never shown.

    Only the userinfo is removed; scheme, host, port, path, query and
    fragment are kept exactly as written. The authority ends at the first
    ``/``, ``?`` or ``#`` (as in :func:`urllib.parse.urlsplit`). Local paths
    and URLs without userinfo are returned unchanged.
    """
    if not isinstance(source, str) or "://" not in source or "@" not in source:
        return source
    scheme, _, rest = source.partition("://")
    end = len(rest)
    for ch in "/?#":
        i = rest.find(ch)
        if i != -1 and i < end:
            end = i
    authority = rest[:end]
    if "@" not in authority:
        return source
    return f"{scheme}://{authority.rpartition('@')[2]}{rest[end:]}"


def safe_download_stem(source: str) -> str:
    """Sanitized stem of a source path or URL (no extension/suffix).

    Non-ASCII characters are preserved; illegal filename characters are
    replaced with ``_``. Returns ``safe`` (never empty). Stems longer than
    200 UTF-8 bytes are shortened (see :func:`_cap_stem_bytes`) so the final
    file name stays within the common 255-byte limit.
    """
    import os
    import re
    from urllib.parse import urlparse

    # Schemes are case-insensitive (``HTTPS://`` is fetched like ``https://``).
    if source[:8].lower().startswith(("http://", "https://")):
        parsed = urlparse(source)
        # Drop ``user:pass@`` so credentials never end up in a file name.
        raw = (parsed.netloc.rpartition("@")[2] + parsed.path).rstrip("/")
        if "/" in raw:
            raw = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", raw)
    else:
        raw = os.path.splitext(os.path.basename(source.replace("\\", "/")))[0]
    stem = re.sub(r"[^\w.-]+", "_", raw).strip("._-") or "untitled"
    # Windows refuses device names (``con.md``, ``NUL.chunks.jsonl``) whatever
    # the extension, so such stems get a ``_`` prefix. Applied before the byte
    # cap, which keeps the head of the stem and so keeps the prefix.
    head = stem.split(".")[0].rstrip(" .")
    if head.upper() in _WINDOWS_RESERVED_STEMS:
        stem = "_" + stem
    return _cap_stem_bytes(stem)


_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
    # Windows also reserves COM/LPT followed by superscript 1-3 (U+00B9,
    # U+00B2, U+00B3); ``str.upper()`` leaves those digits unchanged.
    | {f"{dev}{sup}" for dev in ("COM", "LPT") for sup in "\u00b9\u00b2\u00b3"}
)


# Most filesystems cap a single file name at 255 BYTES. Callers append at most
# ``_N`` + ``.chunks.jsonl`` (well under 55 bytes) to the stem, so stems are
# kept to 200 UTF-8 bytes. Over-long stems are cut on a character boundary to
# 191 bytes and suffixed with ``-`` + 8 hex chars of the full stem's SHA-1, so
# two long names sharing a prefix still map to distinct files. Stems within
# the cap are returned unchanged.
_STEM_MAX_BYTES = 200
_STEM_CUT_BYTES = 191


def _cap_stem_bytes(stem: str) -> str:
    encoded = stem.encode("utf-8")
    if len(encoded) <= _STEM_MAX_BYTES:
        return stem
    import hashlib

    digest = hashlib.sha1(encoded).hexdigest()[:8]
    head = encoded[:_STEM_CUT_BYTES].decode("utf-8", errors="ignore")
    return f"{head}-{digest}"


def output_name_key(name: str) -> str:
    """Registry key for an output file name: NFC-normalised, simple case mapping.

    Windows and macOS file systems treat ``Report.md`` / ``report.md`` (and
    NFC / NFD spellings of ``café.md``) as the same file, so every batch
    name registry (``_used_output_names``, CLI / WebUI download names)
    stores and checks this key. The written / displayed name keeps its
    original spelling; only the collision check ignores case.

    Case is mapped per character with the *simple* (1:1) upper-case mapping,
    as NTFS does, not ``casefold()``: ``straße`` / ``strasse`` and ``ﬁ`` /
    ``fi`` are different files there and must not collide. Characters whose
    upper case is several characters (``ß`` -> ``SS``) are kept as-is;
    ``ς`` / ``σ`` / ``Σ`` all share one key. Keys are stored lower-case.
    Greek letters with a subscript iota (``ᾀ``: full upper ``ἈΙ``) take their
    single-character simple upper case (``ᾈ``), which is their title case.
    """
    import unicodedata

    def fold(c: str) -> str:
        u = c.upper()
        if len(u) != 1:
            u = c.title()  # simple upper case when the full one is several chars
            if len(u) != 1:
                return c
        low = u.lower()
        return low if len(low) == 1 else u

    return "".join(fold(c) for c in unicodedata.normalize("NFC", name))


def safe_download_name(source: str, ext: str = "md") -> str:
    """Derive a safe download filename from a source path or URL.

    Returns ``safe.{ext}`` where ``safe`` comes from
    :func:`safe_download_stem`; ``ext`` may itself contain dots (e.g.
    ``chunks.jsonl``) and is appended as-is.
    """
    return f"{safe_download_stem(source)}.{ext}"


def export_chunks_jsonl(result: DocumentResult, path: str) -> str:
    """Write one JSONL chunk file for a result that carries RAG chunks.

    Each line is one chunk: source / engine / offsets / metadata / text —
    ready to feed straight into an embedding pipeline. Shared by the WebUI
    download area and the CLI ``--export-chunks`` flag.
    """
    import json
    import os

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for c in result.chunks:
            line = json.dumps(
                {
                    "source": result.source,
                    "engine": result.engine,
                    "start_index": c.start_index,
                    "end_index": c.end_index,
                    "metadata": c.metadata,
                    "text": c.text,
                },
                ensure_ascii=False,
                default=str,
            )
            # json.dumps(ensure_ascii=False) leaves these three as raw
            # characters; readers that split on Unicode line breaks
            # (``str.splitlines``) would cut the record apart.
            line = (
                line.replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029")
                .replace("\x85", "\\u0085")
            )
            f.write(line + "\n")
    return path
