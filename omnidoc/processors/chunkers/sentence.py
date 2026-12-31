"""Sentence-boundary chunker (ported from ``docconvert.chunkers.sentence``).

Greedily accumulates sentences until the running window reaches
``chunk_size`` characters, then emits a chunk and starts a new window that
reuses up to ``chunk_overlap`` characters of context. Boundary detection
is heuristic: any of ``.``, ``!``, ``?``, ``。``, ``！``, ``？`` followed by
whitespace or end-of-string; the CJK ``。！？`` also end a sentence when
followed directly by more text (CJK is not space-delimited). A single sentence longer than ``chunk_size``
is hard-split into ``chunk_size - chunk_overlap``-character pieces.

``chunk_size`` is a **target, not a hard cap**: emitted chunks can be
longer. Two things cause it: (1) after a flush the re-anchored overlap
context (up to ``chunk_overlap`` characters) is added to the next window
without re-checking the limit, and (2) the size accounting counts the gap
between two sentences as one character, while the chunk text is the exact
source slice, so runs of spaces / newlines between sentences add more.
For text whose sentences are separated by single spaces, chunks stay within
``chunk_size + chunk_overlap`` characters (measured by randomized testing);
with longer whitespace runs the overshoot is larger and not bounded by a
fixed amount.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from omnidoc.core.document import Chunk
from omnidoc.core.interfaces import ChunkerInterface
from omnidoc.processors.chunkers.base import coerce_to_document, make_chunk

# A boundary is (1) any terminator followed by whitespace, or (2) a CJK
# terminator (``。！？``) followed *directly* by more text: Chinese / Japanese
# normally put no space after a full stop, so (1) alone never fires there.
# (2) is zero-width and deliberately does not split before another terminator
# or a closing quote / bracket, which belongs to the sentence it closes
# (``他说：“走吧。”`` stays one sentence). ASCII ``.!?`` keep needing
# whitespace, so ``3.14`` / ``v1.2`` / ``e.g.x`` are never split.
_NO_SPLIT_BEFORE = "。！？.!?\\s\"'”’」』）)\\]】》〕］"
_BOUNDARY_RE = re.compile(
    r"(?<=[.!?。！？])\s+|(?<=[。！？])(?![" + _NO_SPLIT_BEFORE + r"])"
)

DEFAULT_CHUNK_SIZE = 512
DEFAULT_OVERLAP = 64


class _Sentence(NamedTuple):
    """A sentence with its exact start offset in the source text."""

    text: str
    start: int


def _split_with_offsets(text: str) -> list[_Sentence]:
    """Split ``text`` on sentence boundaries while recording each
    sentence's true start offset (required for accurate ``start_index`` /
    ``end_index`` metadata in :class:`Chunk`).
    """
    out: list[_Sentence] = []
    pos = 0
    for m in _BOUNDARY_RE.finditer(text):
        seg = text[pos:m.start()]
        seg_stripped = seg.rstrip()
        if seg_stripped:
            out.append(_Sentence(seg_stripped, pos + (len(seg) - len(seg_stripped))))
        pos = m.end()
    tail = text[pos:].rstrip()
    if tail:
        out.append(_Sentence(tail, pos + (len(text) - pos - len(tail))))
    return out


class SentenceChunker(ChunkerInterface):
    """Chunk on sentence boundaries, aiming for ``chunk_size`` characters.

    ``chunk_size`` is a target that chunks can exceed (see the module
    docstring for when and by how much).

    Reads ``chunk_size`` / ``chunk_overlap`` from the pipeline ``config``
    dict (falling back to the defaults below when absent).

    ``start_index`` / ``end_index`` on each emitted :class:`Chunk` are
    **character offsets into** ``doc.text``: the
    sentence-boundary walk records the exact position of every sentence,
    so offsets are not re-inferred via ``str.find`` heuristics.
    """

    name = "sentence"

    def chunk(self, content: Any, config: dict[str, Any]) -> list[Chunk]:
        config = config or {}
        size = int(config.get("chunk_size", DEFAULT_CHUNK_SIZE))
        overlap = int(config.get("chunk_overlap", DEFAULT_OVERLAP))
        if size <= 0:
            raise ValueError("chunk_size must be > 0")
        if overlap < 0 or overlap >= size:
            raise ValueError("chunk_overlap must be in [0, chunk_size)")

        doc = coerce_to_document(content)
        text = doc.text.strip()
        if not text:
            return []

        sentences = _split_with_offsets(text)
        if not sentences:
            return []
        # A sentence longer than ``size`` would otherwise become one
        # oversized chunk. Cut it into ``size - overlap`` pieces, so a piece
        # plus the re-anchored overlap context still fits in ``size``.
        # Sentences that already fit are left untouched.
        piece = size - overlap
        sentences = [
            _Sentence(s[i:i + piece], s_start + i) if len(s) > size else _Sentence(s, s_start)
            for s, s_start in sentences
            for i in (range(0, len(s), piece) if len(s) > size else (0,))
        ]

        # Walk the sentences greedily; for each emitted chunk we keep the
        # true source-text start offset of its first sentence and the end
        # offset of its last sentence.
        spans: list[tuple[int, int]] = []  # (start_off, end_off) per chunk
        pending: list[tuple[int, int]] = []  # (start_off, end_off) per sentence
        pending_len = 0

        def _flush() -> None:
            nonlocal pending, pending_len
            if pending:
                spans.append((pending[0][0], pending[-1][1]))
                pending, pending_len = [], 0

        for s, s_start in sentences:
            s_end = s_start + len(s)
            add_len = len(s) + (1 if pending else 0)
            if pending and pending_len + add_len > size:
                _flush()
                if overlap > 0 and spans:
                    # Re-anchor: the new window starts at the last
                    # ``overlap`` characters of the previous span so the
                    # next chunk can reuse that context without breaking
                    # its source offsets.
                    prev_end = spans[-1][1]
                    anchor = max(spans[-1][0], prev_end - overlap)
                    pending = [(anchor, prev_end)]
                    pending_len = prev_end - anchor
            pending.append((s_start, s_end))
            pending_len += add_len
        _flush()

        # Offsets are reported against the unstripped text, like the other chunkers.
        lead = len(doc.text) - len(doc.text.lstrip())
        total = len(spans)
        out: list[Chunk] = []
        for i, (start, end) in enumerate(spans):
            out.append(
                make_chunk(
                    text=text[start:end],
                    metadata=doc.metadata,
                    index=i,
                    total=total,
                    start=start + lead,
                    end=end + lead,
                )
            )
        return out
