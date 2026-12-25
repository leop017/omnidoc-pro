"""Keep inline base64 image data out of RAG chunks.

Word output embeds pictures as ``data:`` URIs. Chunked as text they become
hundreds of meaningless chunks, so the chunk stage works on a copy with each
payload shortened to ``...``. ``result.markdown`` is not changed: exports and
the LLM enhancer still see the image.
"""

from __future__ import annotations

import re
from bisect import bisect_right

from omnidoc.core.document import Chunk, Document
from omnidoc.core.interfaces import ChunkerInterface

# Only image references: Markdown ``](data:image/...`` and HTML / JSON
# ``src="data:image/...``. Group 1 is kept, group 2 is the payload (at least 64
# characters). The legacy Word path writes ``+`` in a payload as ``\+``.
_IMAGE_DATA_RE = re.compile(
    r"""((?:\]\(\s*<?|src=\\?["'])data:image/(?:[\w.+-]|\\[+.-])+;base64,)"""
    r"""((?=[A-Za-z0-9+/=\\]{64})[A-Za-z0-9+/=]*(?:\\\+[A-Za-z0-9+/=]*)*)"""
)
_PLACEHOLDER = "..."


def chunk_without_image_data(
    chunker: ChunkerInterface, document: Document, config: dict
) -> list[Chunk]:
    """``chunker.chunk`` with image payloads shortened.

    ``start_index`` / ``end_index`` are mapped back to ``document.text``.
    Documents without image data are passed to the chunker untouched.
    """
    text = document.text or ""
    if document.elements or ";base64," not in text:
        return chunker.chunk(document, config)

    parts: list[str] = []
    # (start, end) of each placeholder in the short text, and of its payload
    # in the original text.
    short: list[tuple[int, int]] = []
    original: list[tuple[int, int]] = []
    pos = length = 0
    for m in _IMAGE_DATA_RE.finditer(text):
        start, end = m.span(2)
        parts += [text[pos:start], _PLACEHOLDER]
        length += start - pos
        short.append((length, length + len(_PLACEHOLDER)))
        original.append((start, end))
        length += len(_PLACEHOLDER)
        pos = end
    if not short:
        return chunker.chunk(document, config)
    parts.append(text[pos:])
    reduced = "".join(parts)

    chunks = chunker.chunk(
        Document(text=reduced, metadata=dict(document.metadata)), config
    )

    starts = [s for s, _ in short]

    def to_original(p: int, is_end: bool) -> int:
        i = bisect_right(starts, p) - 1
        if i < 0 or p == starts[i]:
            return p if i <= 0 else p + original[i - 1][1] - short[i - 1][1]
        if p < short[i][1]:  # inside a placeholder: cover the whole payload
            return original[i][1] if is_end else original[i][0]
        return p + original[i][1] - short[i][1]

    # The sentence chunker counts offsets in the stripped text.
    lead = 0
    if getattr(chunker, "name", "") == "sentence":
        lead = len(text) - len(text.lstrip())
    for c in chunks:
        c.start_index = to_original(c.start_index + lead, False) - lead
        c.end_index = to_original(c.end_index + lead, True) - lead
    return chunks
