"""Post-processing pipeline: cleaner → chunker → (optional) LLM enhancer.

This is the core post-processing seam (System Rule #2: no UI imports). Each
stage degrades gracefully (System Rule #3) so a single failing stage never
aborts a batch — it records a warning on the :class:`DocumentResult` and keeps
whatever Markdown the engine already produced.
"""

from __future__ import annotations

from typing import Any, Optional

from omnidoc.core.document import ConversionStatus, Document, DocumentResult
from omnidoc.core.interfaces import (
    ChunkerInterface,
    CleanerInterface,
    EnhancerInterface,
)
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.image_data import chunk_without_image_data

# Spreadsheet / HTML conversions emit real data rows — consecutive duplicate
# table lines are common and meaningful in those outputs. The generic
# "duplicate header" rule would silently delete them, so it is scoped out.
_TABLE_FORMATS = {".xls", ".xlsx", ".csv", ".html", ".htm", ".xhtml"}


class ProcessingPipeline:
    """Runs the post-engine stages against a :class:`DocumentResult` in place.

    Stages (all optional / degradable):

    * **clean** — :class:`CleanerInterface` (page numbers / duplicate headers /
      whitespace). Skipped when ``cleaning_rules`` is absent or all rules are
      disabled, or when the cleaner's ``accepts_source`` rejects the source
      format (the default cleaner skips plain-text / data / code files).
    * **chunk** — a :class:`ChunkerInterface` chosen by
      ``chunking.strategy``. Skipped unless ``chunking.enabled``.
    * **enhance** — an :class:`EnhancerInterface` (LLM image description).
      Skipped when the LLM is not enabled, ``offline_mode`` is set, or no
      enhancer is wired in (recorded as a warning, not a failure).
    """

    def __init__(
        self,
        cleaner: Optional[CleanerInterface] = None,
        enhancer: Optional[EnhancerInterface] = None,
        chunker_factory=get_chunker,
    ):
        self.cleaner = cleaner
        self.enhancer = enhancer
        self.chunker_factory = chunker_factory

    def run(
        self,
        result: DocumentResult,
        config: dict[str, Any],
    ) -> DocumentResult:
        """Apply the enabled stages to ``result`` and return it.

        clean / chunk mutate in place; enhance honours the enhancer contract
        and may return a new :class:`DocumentResult`.
        """
        if result.status == ConversionStatus.ERROR:
            # A failed conversion's placeholder Markdown (warning header +
            # error text) must not leak into the RAG index as chunks, get
            # cleaned as if it were document content, or be sent to the LLM.
            return result
        self._clean(result, config)
        self._chunk(result, config)
        markdown_before = result.markdown
        enhanced = self._enhance(result, config)
        # The LLM enhancer rewrites ``result.markdown`` (inserting image
        # descriptions) *after* the chunk stage has already run, so the chunks
        # it produced no longer line up with the final text. Re-chunk when the
        # enhancer actually changed the document AND chunking was active —
        # otherwise the chunks would index pre-enrichment text and the RAG
        # index would miss the new captions. When nothing changed (no
        # describable refs / LLM off / offline) the markdown is identical and
        # this is a no-op.
        #
        # ``_enhance`` normally mutates ``result`` in place and returns it
        # (so ``enhanced is result``); but the EnhancerInterface contract
        # permits returning a *new* DocumentResult (``enhanced is not
        # result``). Re-chunk both cases whenever the final document text
        # actually changed, comparing against the pre-enhance snapshot.
        if result.chunks and enhanced.markdown != markdown_before:
            if enhanced is not result:
                # The enhancer returned a fresh object; rebind so the
                # re-chunked chunks land on the object that actually carries
                # the enriched text.
                result = enhanced
            self._rechunk_if_stale(result, config)
        elif enhanced is not result and isinstance(enhanced, DocumentResult):
            # The enhancer returned a new DocumentResult (allowed by the
            # contract) without a stale-chunk re-chunk being needed: adopt it
            # instead of silently discarding its enrichment. When the text is
            # unchanged the existing chunks still match it, so carry them over
            # if the new object has none.
            if result.chunks and not enhanced.chunks:
                enhanced.chunks = result.chunks
            result = enhanced
        return result

    def _rechunk_if_stale(self, result: DocumentResult, config: dict[str, Any]) -> None:
        """Re-run the chunk stage when the LLM enhancer desynced the chunks.

        ``_enhance`` rewrites ``result.markdown`` *after* the chunk stage ran,
        so ``result.chunks`` still slice the pre-enrichment text. Re-chunking
        restores the invariant that every chunk slice is locatable in the
        final document. The guard in :meth:`run` only calls this when the
        enhancer actually changed the markdown, so this is a no-op when the
        LLM was skipped (no describable refs / offline / not enabled).
        """
        chunking = config.get("chunking") or {}
        if not chunking.get("enabled"):
            return
        strategy = chunking.get("strategy", "fixed")
        # The existing chunks slice the pre-enrichment text. Drop them before
        # re-chunking so a failed / empty re-chunk never leaves chunks that do
        # not match the final markdown (stale chunks reported as OK).
        result.chunks = []
        try:
            chunker: ChunkerInterface = self.chunker_factory(strategy)
            result.chunks = chunk_without_image_data(chunker, result.document, dict(chunking)) or []
        except Exception as e:  # noqa: BLE001 - degrade, never abort the batch
            result.add_warning(f"re-chunk after LLM enhance ({strategy}) failed: {e}")
            self._mark_rag_failed(result)
            return
        if not result.chunks and (result.document.text or "").strip():
            result.add_warning(
                f"re-chunk after LLM enhance ({strategy}) produced 0 chunks "
                f"for a non-empty document"
            )
            self._mark_rag_failed(result)

    @staticmethod
    def _mark_rag_failed(result: DocumentResult) -> None:
        """Same convention as :meth:`_chunk`: no RAG chunks → DEGRADED + flag."""
        if result.status == ConversionStatus.OK:
            result.status = ConversionStatus.DEGRADED
        result.rag_failed = True

    # ── individual stages ──────────────────────────────────────

    def _clean(self, result: DocumentResult, config: dict[str, Any]) -> None:
        if self.cleaner is None:
            return
        if not config.get("cleaning_enabled", True):
            return
        rules = config.get("cleaning_rules")
        if not rules or not any(rules.values()):
            return
        if not result.markdown:
            return
        # The Deep Engine's ``-f html`` / ``-f json`` output is HTML / JSON,
        # not Markdown (its builders clean only the md path). The Markdown
        # cleaner would collapse spaces inside JSON strings and HTML cells and
        # drop a cell line such as ``[1]`` or ``Page 3``, so the preview,
        # ``--json`` and chunks would differ from the file the engine wrote.
        if result.engine == "deep" and str(config.get("output_fmt") or "md").lower() in ("html", "json"):
            return
        fmt = f".{(result.source_format or '').lower()}"
        is_url = "://" in (result.source or "")
        # A cleaner may declare the source formats it is designed for (the
        # default WordMdCleaner does); other formats are passed through as is.
        accepts = getattr(self.cleaner, "accepts_source", None)
        if accepts is not None and not accepts(fmt, is_url):
            return
        try:
            # Web pages (any URL source) repeat lines legitimately too
            # (nav items, list entries, table rows), so they are exempt as well.
            if (fmt in _TABLE_FORMATS or is_url) and rules.get("remove_duplicate_headers"):
                config = {
                    **config,
                    "cleaning_rules": {**rules, "remove_duplicate_headers": False},
                }
            cleaned = self.cleaner.clean(result.markdown, config)
            result.markdown = cleaned
            # Preserve the engine-populated structure (elements + metadata) so
            # the header-aware chunker can still use it after cleaning. Only the
            # text is replaced by the cleaned form; rebuilding a bare
            # ``Document(text=...)`` would silently drop ``elements`` and force
            # the chunker onto the text-reparse fallback path every time.
            result.document = Document(
                text=cleaned,
                elements=list(result.document.elements) if result.document else [],
                metadata=dict(result.document.metadata) if result.document else {},
            )
        except Exception as e:  # noqa: BLE001 - degrade, never abort the batch
            result.add_warning(f"cleaning stage failed: {e}")

    def _chunk(self, result: DocumentResult, config: dict[str, Any]) -> None:
        chunking = config.get("chunking") or {}
        if not chunking.get("enabled"):
            return
        strategy = chunking.get("strategy", "fixed")
        try:
            chunker: ChunkerInterface = self.chunker_factory(strategy)
            result.chunks = chunk_without_image_data(chunker, result.document, dict(chunking))
            if not result.chunks and (result.document.text or "").strip():
                result.add_warning(
                    f"chunking stage ({strategy}) produced 0 chunks for a non-empty document; "
                    f"the chosen strategy may not apply to this input"
                )
                # 0 chunks for a non-empty document is a *functional* failure
                # for RAG (the index would be empty), so the result must not
                # stay OK — degrade it so the CLI exit code / success flag
                # reflect that nothing chunkable was produced.
                if result.status == ConversionStatus.OK:
                    result.status = ConversionStatus.DEGRADED
                result.rag_failed = True
        except Exception as e:  # noqa: BLE001
            result.add_warning(f"chunking stage ({strategy}) failed: {e}")
            # A chunking failure means no RAG-ready chunks were produced — same
            # functional failure as the 0-chunks path above, so mark it too.
            if result.status == ConversionStatus.OK:
                result.status = ConversionStatus.DEGRADED
            result.rag_failed = True

    def _enhance(self, result: DocumentResult, config: dict[str, Any]) -> DocumentResult:
        llm = config.get("llm") or {}
        offline = bool(config.get("offline_mode", False))
        if not llm.get("enabled") or offline:
            return result
        if self.enhancer is None:
            result.add_warning("LLM enabled but no enhancer wired in; skipping enrichment")
            return result
        try:
            return self.enhancer.enhance(result, config)
        except Exception as e:  # noqa: BLE001 - LLM is optional enrichment
            from omnidoc.ai.llm_service import mask_api_key

            result.add_warning(mask_api_key(f"LLM enrichment failed: {e}", config.get("llm")))
            return result


def default_pipeline(
    cleaner: Optional[CleanerInterface] = None,
    enhancer: Optional[EnhancerInterface] = None,
) -> ProcessingPipeline:
    """Pipeline pre-wired with the default Word/Markdown cleaner + LLM enhancer.

    The LLM enhancer is a no-op (records a warning) unless the run config has
    the LLM enabled and ``offline_mode`` is off, so wiring it in is always safe.
    """
    if cleaner is None:
        from omnidoc.processors.cleaners.word_md import WordMdCleaner

        cleaner = WordMdCleaner()
    if enhancer is None:
        from omnidoc.processors.enhancers import get_enhancer

        enhancer = get_enhancer()
    return ProcessingPipeline(cleaner=cleaner, enhancer=enhancer)
