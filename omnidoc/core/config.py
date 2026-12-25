"""Unified, Pydantic-backed configuration for OmniDoc Pro.

One config object drives the whole pipeline: routing (which engine wins),
output format, the cleaning / chunking / enrichment stages, and LLM
settings. UI layers build a config and hand it to the controller — they
never reach into an engine directly.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class LlmSettings(BaseModel):
    """OpenAI- / Ollama-compatible LLM settings (optional enrichment).

    ``enabled`` is the master switch; the pipeline also skips enrichment when
    ``offline_mode`` is set at the top level. ``max_concurrency`` bounds the
    ``asyncio.Semaphore`` used to limit parallel image-description calls.
    """

    enabled: bool = False
    provider: str = "openai"          # "openai" | "ollama"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    prompt: str = ""
    timeout: float = 30.0
    max_concurrency: int = 3
    # PDF vision: transcribe PDF pages without a text layer (opt-in).
    pdf_vision: bool = False
    pdf_vision_prompt: str = ""       # empty = built-in transcription prompt
    pdf_vision_dpi: int = 150
    pdf_vision_min_chars: int = 16    # fewer chars than this = page lacks text
    pdf_vision_max_pages: int = 50    # per-file cap on transcribed pages

    def is_usable(self) -> bool:
        if not self.enabled or not self.base_url or not self.model:
            return False
        # Ollama's local OpenAI-compatible endpoint accepts any api_key
        # (typically a placeholder like "ollama"); require it only for
        # OpenAI-style providers.
        if self.provider == "ollama":
            return True
        return bool(self.api_key)


class CleaningSettings(BaseModel):
    """Rules for :class:`CleanerInterface` (migrated from WordMdCleaner)."""

    enabled: bool = True
    remove_page_numbers: bool = True
    remove_duplicate_headers: bool = True
    remove_empty_lines: bool = True
    normalize_spaces: bool = True

    def as_rules(self) -> dict[str, bool]:
        return {
            "remove_page_numbers": self.remove_page_numbers,
            "remove_duplicate_headers": self.remove_duplicate_headers,
            "remove_empty_lines": self.remove_empty_lines,
            "normalize_spaces": self.normalize_spaces,
        }


class MarkItDownSettings(BaseModel):
    """Resource limits passed to MarkItDown (>= 0.1.10).

    Empty dict = MarkItDown's own defaults. Keys are the field names of
    ``markitdown.PdfLimits`` (``max_input_bytes``, ``max_chars_per_page``,
    ``max_total_chars``, ``max_output_chars``) and ``markitdown.ArchiveLimits``
    (``max_member_bytes``, ``max_total_bytes``, ``max_entries``, ``max_depth``,
    ``max_compression_ratio``, ``ratio_grace_bytes``); only the keys given
    override the defaults. A conversion that exceeds a limit fails with a
    readable error and is not retried by another engine.
    """

    pdf_limits: dict[str, Any] = Field(default_factory=dict)
    archive_limits: dict[str, Any] = Field(default_factory=dict)
    # Text encoding of local text files (.csv/.txt/.md/.html/...), e.g.
    # "gbk". Empty = MarkItDown's automatic detection, which can misjudge
    # very short non-UTF-8 files. Binary formats and URLs ignore it.
    charset: str = ""

    def charset_issue(self) -> str | None:
        """Problem with ``charset`` (None = empty or a known codec)."""
        name = self.charset.strip()
        if not name:
            return None
        import codecs

        try:
            info = codecs.lookup(name)
        except LookupError:
            return f"未知的文本编码：{name}"
        # bytes-to-bytes / str-to-str codecs (base64, hex, zlib, rot13, ...)
        # are registered with ``_is_text_encoding=False`` and cannot decode a
        # text file; reject them before the run instead of failing per file.
        if not getattr(info, "_is_text_encoding", True):
            return f"不是文本编码：{name}"
        return None

    def validate_issues(self) -> list[str]:
        """Human-readable problems with the settings (empty list = valid)."""
        issues: list[str] = []
        charset_issue = self.charset_issue()
        if charset_issue:
            issues.append(charset_issue)
        try:
            from markitdown import ArchiveLimits, PdfLimits
        except ImportError:  # MarkItDown not installed / older than 0.1.10
            return issues
        for label, cls, values in (
            ("pdf_limits", PdfLimits, self.pdf_limits),
            ("archive_limits", ArchiveLimits, self.archive_limits),
        ):
            try:
                cls(**values)
            except (TypeError, ValueError) as e:
                issues.append(f"markitdown.{label} 无效：{e}")
        return issues


# Strategy names accepted by ``omnidoc.processors.chunkers.get_chunker``
# (case-insensitive, aliases included), mapped to their canonical name.
_CHUNK_STRATEGY_ALIASES = {
    "fixed": "fixed",
    "fixed_size": "fixed",
    "sentence": "sentence",
    "markdown": "markdown",
    "md": "markdown",
    "token": "token",
}


def _canonical_chunk_strategy(value: Any) -> Any:
    """Map a known alias (any case) to its canonical name; leave others as-is.

    Unknown values pass through untouched so the existing checks (the
    ``Literal`` on construction, :meth:`ChunkingSettings.validate_issues` for
    assigned values) still report them the same way.
    """
    if isinstance(value, str):
        return _CHUNK_STRATEGY_ALIASES.get(value.lower(), value)
    return value


class ChunkingSettings(BaseModel):
    """Settings for the RAG chunkers (fixed / sentence / markdown / token)."""

    enabled: bool = False
    strategy: Literal["fixed", "sentence", "markdown", "token"] = "fixed"
    chunk_size: int = 512            # characters (fixed/sentence) or tokens (token)
    chunk_overlap: int = 64
    encoding: str = "cl100k_base"    # tiktoken encoding for the token strategy
    max_chunk_size: int = 0          # >0 only caps the markdown chunker's split

    # Store the canonical name (``"md"`` → ``"markdown"``) both on construction
    # and on attribute assignment (CLI / WebUI assign ``cfg.chunking.strategy``
    # directly), so a dumped config always reloads and consumers that compare
    # against canonical names see one spelling.
    @field_validator("strategy", mode="before")
    @classmethod
    def _canonicalize_strategy(cls, value: Any) -> Any:
        return _canonical_chunk_strategy(value)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "strategy":
            value = _canonical_chunk_strategy(value)
        super().__setattr__(name, value)

    def validate_issues(self) -> list[str]:
        """Mirror the chunker-side ValueError rules as human-readable strings.

        Empty list = valid (or chunking disabled). markdown 策略只受
        ``max_chunk_size`` 约束；``chunk_size`` / ``chunk_overlap`` 对它无意义。
        Named ``validate_issues`` (not ``validate``) to avoid clashing with
        Pydantic's own ``BaseModel.validate`` classmethod.
        """
        if not self.enabled:
            return []
        strategy = _CHUNK_STRATEGY_ALIASES.get(str(self.strategy).lower())
        if strategy is None:
            return [
                f"不支持的分块策略：{self.strategy}（可选 fixed/sentence/markdown/token）"
            ]
        issues: list[str] = []
        if strategy in ("fixed", "sentence", "token"):
            if self.chunk_size <= 0:
                issues.append("chunk_size 必须 > 0")
            if self.chunk_overlap < 0 or self.chunk_overlap >= self.chunk_size:
                issues.append("chunk_overlap 必须在 [0, chunk_size) 范围内")
        elif int(self.max_chunk_size) < 0:
            issues.append("chunk_max_size 不能为负数（0=不切分）")
        return issues


_OUTPUT_FMTS = ("md", "html", "json")


def _canonical_output_fmt(value: Any) -> Any:
    """``"HTML"`` / ``" md "`` -> ``"html"`` / ``"md"``; other values as-is."""
    if isinstance(value, str) and value.strip().lower() in _OUTPUT_FMTS:
        return value.strip().lower()
    return value


class OmniDocConfig(BaseModel):
    """Root configuration for a conversion run."""

    # ── output ────────────────────────────────────────────────
    output_fmt: str = "md"           # "md" | "html" | "json"
    enhanced_md: bool = False        # route markdown through the HTML builder
    word_legacy_md: bool = False     # Word: old mammoth Markdown (tables flattened)
    # Markdown tables: what a cell covered by a merge shows. "text" repeats
    # the merged value unless it is a number (so sums are not doubled),
    # "all" always repeats it, "none" leaves the cell empty.
    merge_fill: str = "text"
    # Excel: pad numbers whose format is only zeros (000000), as Excel shows them.
    excel_zero_pad: bool = False
    output_dir: Optional[str] = None
    preview_chars: int = 5000
    preview_lines: int = 150

    # ── routing / degradation ─────────────────────────────────
    deep_first: bool = True          # prefer Deep Engine for Word/Excel
    allow_fallback: bool = True      # Deep -> MarkItDown fallback on failure

    # ── features ──────────────────────────────────────────────
    offline_mode: bool = False       # skip LLM enrichment, still emit markdown
    llm: LlmSettings = Field(default_factory=LlmSettings)
    cleaning: CleaningSettings = Field(default_factory=CleaningSettings)
    chunking: ChunkingSettings = Field(default_factory=ChunkingSettings)
    markitdown: MarkItDownSettings = Field(default_factory=MarkItDownSettings)

    # ── escape hatch for UI / CLI specific knobs ──────────────
    extra: dict[str, Any] = Field(default_factory=dict)

    # Like the CLI ``-f`` flag, accept any case of a supported format both on
    # construction and on assignment; the engines only know the lower-case
    # names. Unsupported values pass through unchanged.
    @field_validator("output_fmt", mode="before")
    @classmethod
    def _canonicalize_output_fmt(cls, value: Any) -> Any:
        return _canonical_output_fmt(value)

    @field_validator("merge_fill", mode="before")
    @classmethod
    def _check_merge_fill(cls, value: Any) -> Any:
        mode = str(value).strip().lower() if value is not None else "text"
        if mode not in ("text", "all", "none"):
            raise ValueError("merge_fill 只能是 text / all / none")
        return mode

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "output_fmt":
            value = _canonical_output_fmt(value)
        super().__setattr__(name, value)

    def to_engine_kwargs(self) -> dict[str, Any]:
        """Flatten into the dict form consumed by :meth:`EngineInterface.convert`."""
        return {
            "output_fmt": self.output_fmt,
            "enhanced_md": self.enhanced_md,
            "word_legacy_md": self.word_legacy_md,
            "merge_fill": self.merge_fill,
            "excel_zero_pad": self.excel_zero_pad,
            "output_dir": self.output_dir,
            "offline_mode": self.offline_mode,
            "deep_first": self.deep_first,
            "allow_fallback": self.allow_fallback,
            "llm": self.llm.model_dump(),
            "cleaning_rules": self.cleaning.as_rules(),
            "cleaning_enabled": self.cleaning.enabled,
            "chunking": self.chunking.model_dump(),
            "markitdown": self.markitdown.model_dump(),
            "extra": self.extra,
        }

    @classmethod
    def default(cls) -> OmniDocConfig:
        return cls()
