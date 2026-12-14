"""Token-window chunker (sliding window measured in tokenizer tokens).

Embedding models and LLMs limit input by *tokens*, not characters, and the
character-to-token ratio differs widely between languages (CJK text is
roughly one token per character, English roughly four characters per
token). ``fixed`` / ``sentence`` measure in characters, so a ``chunk_size``
of 512 can mean very different token counts. This strategy measures
``chunk_size`` / ``chunk_overlap`` in tokens of a ``tiktoken`` encoding.

``tiktoken`` is an optional dependency (``pip install "omnidoc-pro[tokens]"``).
The encoding defaults to ``cl100k_base`` and can be changed with
``chunking.encoding``. ``start_index`` / ``end_index`` are character offsets
into ``document.text``, like the other chunkers.
"""

from __future__ import annotations

from typing import Any

from omnidoc.core.document import Chunk
from omnidoc.core.interfaces import ChunkerInterface
from omnidoc.processors.chunkers.base import coerce_to_document, make_chunk

DEFAULT_CHUNK_SIZE = 512
DEFAULT_OVERLAP = 64
DEFAULT_ENCODING = "cl100k_base"


def _load_encoding(name: str):
    try:
        import tiktoken
    except ImportError as e:  # pragma: no cover - exercised via monkeypatch in tests
        raise RuntimeError(
            '按 token 分块需要 tiktoken：pip install "omnidoc-pro[tokens]"'
        ) from e
    return tiktoken.get_encoding(name)


def _char_boundaries(enc, tokens: list[int], text: str) -> list[int]:
    """Character offset of each token start, plus ``len(text)`` at the end.

    A token can start in the middle of a multi-byte character; such a
    boundary is moved forward to the next character start so every slice is
    a whole-character substring of ``text``. Offsets stay non-decreasing.
    """
    decoded, offsets = enc.decode_with_offsets(tokens)
    if decoded != text:
        # Not a lossless round trip (should not happen for valid str input);
        # refuse rather than emit chunks that don't match the source.
        raise ValueError("tokenizer round trip does not reproduce the source text")
    bounds = list(offsets) + [len(text)]
    for i in range(1, len(bounds)):
        if bounds[i] < bounds[i - 1]:
            bounds[i] = bounds[i - 1]
    return bounds


class TokenChunker(ChunkerInterface):
    """Sliding window of ``chunk_size`` tokens with ``chunk_overlap`` overlap."""

    name = "token"

    def chunk(self, content: Any, config: dict[str, Any]) -> list[Chunk]:
        config = config or {}
        size = int(config.get("chunk_size", DEFAULT_CHUNK_SIZE))
        overlap = int(config.get("chunk_overlap", DEFAULT_OVERLAP))
        if size <= 0:
            raise ValueError("chunk_size must be > 0")
        if overlap < 0 or overlap >= size:
            raise ValueError("chunk_overlap must be in [0, chunk_size)")

        doc = coerce_to_document(content)
        text = doc.text
        if not text:
            return []

        enc = _load_encoding(str(config.get("encoding") or DEFAULT_ENCODING))
        tokens = enc.encode(text, disallowed_special=())
        if not tokens:
            return []
        bounds = _char_boundaries(enc, tokens, text)

        step = size - overlap
        spans: list[tuple[int, int]] = []
        n = len(tokens)
        t = 0
        while t < n:
            t_end = min(t + size, n)
            s, e = bounds[t], bounds[t_end]
            if e > s and (not spans or (s, e) != spans[-1]):
                spans.append((s, e))
            if t_end == n:
                break
            t += step

        total = len(spans)
        return [
            make_chunk(
                text=text[s:e],
                metadata=doc.metadata,
                index=i,
                total=total,
                start=s,
                end=e,
            )
            for i, (s, e) in enumerate(spans)
        ]
