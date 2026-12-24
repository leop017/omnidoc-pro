"""Vision-model transcription for PDF pages that have no text layer.

Scanned or photographed PDF pages carry no extractable text, so MarkItDown
returns nothing for them: a fully scanned PDF comes back empty (and is marked
ERROR), and a mixed PDF silently loses its scanned pages. This module finds
those pages, renders them to PNG with pypdfium2, and asks the configured
OpenAI-compatible vision model to transcribe them verbatim.

It is opt-in (``llm.pdf_vision``) and only runs when the LLM is usable and
``offline_mode`` is off. When disabled, nothing here is called and the
engine's output is unchanged. See ``docs/design/pdf-vision-transcription.md``.
"""

from __future__ import annotations

import base64
import io
import re
from typing import Any, Optional

from omnidoc.ai.llm_service import _api_key_ok, _choices, _content_text, _run_bounded, build_client

DEFAULT_PROMPT = (
    "逐字转写这一页中的全部文字，输出 Markdown。保留标题层级、列表和表格结构。"
    "不要添加原文没有的内容，不要总结，不要解释。无法辨认的字用 □ 代替。"
)
DEFAULT_DPI = 150
DEFAULT_MIN_CHARS = 16
DEFAULT_MAX_PAGES = 50
MAX_LONG_SIDE_PX = 2000
INSTALL_HINT = '未安装 pypdfium2，已跳过 PDF 视觉转写：pip install "omnidoc-pro[vision]"'

_FENCE_RE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*?)\n\s*```\s*$", re.DOTALL)


def is_enabled(source: str, config: dict[str, Any]) -> bool:
    """True when PDF vision should run for ``source`` under ``config``."""
    llm = config.get("llm") or {}
    if not llm.get("pdf_vision") or config.get("offline_mode"):
        return False
    if "://" in source or not source.lower().endswith(".pdf"):
        return False
    return bool(llm.get("enabled") and llm.get("base_url") and llm.get("model") and _api_key_ok(llm))


def _page_char_counts(pdf: Any) -> list[int]:
    counts: list[int] = []
    for i in range(len(pdf)):
        page = pdf[i]
        textpage = page.get_textpage()
        try:
            counts.append(len(textpage.get_text_range().strip()))
        finally:
            textpage.close()
            page.close()
    return counts


def _render_data_uri(pdf: Any, index: int, dpi: int) -> str:
    page = pdf[index]
    try:
        width, height = page.get_size()
        scale = dpi / 72.0
        long_side = max(width, height) * scale
        if long_side > MAX_LONG_SIDE_PX:
            scale *= MAX_LONG_SIDE_PX / long_side
        image = page.render(scale=scale).to_pil()
    finally:
        page.close()
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")


def _strip_fence(text: str) -> str:
    """Strip ONE fence wrapping the whole answer (```` ```markdown ... ``` ````).

    The opener's closer is found with CommonMark pairing: inner fences
    (indented up to 3 spaces, ````` ``` ````` or ``~~~``) open and close in
    pairs, and a closer uses the same character, is at least as long as its
    opener and has no info string. Only when the wrapper's closer is the
    last line is it stripped; two independent blocks at the start and end
    (the first block's bare ````` ``` ````` closes the "wrapper" early) stay intact.

    CRLF answers are paired on their lines without the ``\r`` (the returned
    body keeps its line endings), and the final closer may be indented as the
    old regex allowed (``\t```` ``), as long as no inner fence is still open.
    """
    text = (text or "").strip()
    if not _FENCE_RE.match(text):
        return text
    lines = text.split("\n")
    probe = [ln[:-1] if ln.endswith("\r") else ln for ln in lines]
    last = len(lines) - 1
    outer = re.match(r"`+", probe[0]).group(0)
    inner: Optional[str] = None
    for i in range(1, len(lines)):
        line = probe[i]
        if inner is not None:
            if re.match(rf"^ {{0,3}}{re.escape(inner[0])}{{{len(inner)},}}[ \t]*$", line):
                inner = None
            continue
        if re.match(rf"^ {{0,3}}`{{{len(outer)},}}[ \t]*$", line) or (
            i == last and re.match(rf"^\s*`{{{len(outer)},}}\s*$", line)
        ):
            if i != last:
                return text
            return "\n".join(lines[1:i]).strip()
        m = _OPEN_FENCE_RE.match(line)
        if m:
            inner = m.group(1)
    return text


class _Truncated(str):
    """A transcript the model did not finish."""


def _close_open_fence(text: str) -> str:
    """Close a fence left open by a cut-off answer, so it cannot swallow later pages."""
    opener = ""
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if not opener:
            m = _OPEN_FENCE_RE.match(line)
            opener = m.group(1) if m else ""
        elif re.match(rf"^ {{0,3}}{opener[0]}{{{len(opener)},}}[ \t]*$", line):
            opener = ""
    return f"{text}\n{opener}" if opener else text


def _transcribe_one(client: Any, llm: dict[str, Any], data_uri: str) -> str:
    """Blocking transcription of one rendered page (runs in a worker thread)."""
    prompt = llm.get("pdf_vision_prompt") or DEFAULT_PROMPT
    resp = client.chat.completions.create(
        model=llm["model"],
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ],
        timeout=float(llm.get("timeout", 30.0)),
    )
    choices = _choices(resp)
    choice = choices[0] if choices else None
    if not choice:
        return ""
    text = _strip_fence(_content_text(choice.message.content))
    if text and getattr(choice, "finish_reason", None) in ("length", "content_filter"):
        return _Truncated(_close_open_fence(text))
    return text


def _page_segments(markdown: str, page_count: int) -> Optional[list[str]]:
    """Split MarkItDown's pdfminer output on form feeds, one segment per page.

    Returns ``None`` when the segment count does not match the page count
    (e.g. MarkItDown took its pdfplumber form path, which has no ``\\f``).
    """
    segments = markdown.split("\f")
    if len(segments) == page_count + 1 and not segments[-1].strip():
        segments = segments[:-1]
    if len(segments) == page_count:
        return segments
    if page_count and not markdown.strip():
        return [""] * page_count
    return None


def _plumber_segments(source: str) -> Optional[list[str]]:
    try:
        import pdfplumber
    except ImportError:
        return None
    with pdfplumber.open(source) as pdf:
        return [(page.extract_text() or "") for page in pdf.pages]


def _assemble(segments: list[str], transcripts: dict[int, str]) -> str:
    parts: list[str] = []
    for i, segment in enumerate(segments):
        text = transcripts.get(i, "")
        if text:
            parts.append(f"<!-- omnidoc:vision page={i + 1} -->\n\n{text}")
        elif segment.strip():
            parts.append(segment.strip())
    return "\n\n".join(parts)


def apply_pdf_vision(
    source: str,
    markdown: str,
    config: dict[str, Any],
    *,
    client: Any = None,
) -> tuple[str, list[str], Optional[dict[str, Any]]]:
    """Transcribe text-less pages of ``source`` and splice them into ``markdown``.

    Returns ``(markdown, warnings, metadata)``. ``markdown`` is returned
    unchanged when no page lacks a text layer, when pypdfium2 is missing, or
    when every transcription failed. ``metadata`` is the ``pdf_vision`` dict
    for ``DocumentResult.metadata`` (``None`` when nothing was attempted).
    """
    llm = config.get("llm") or {}
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return markdown, [INSTALL_HINT], None

    warnings: list[str] = []
    min_chars = max(0, int(llm.get("pdf_vision_min_chars", DEFAULT_MIN_CHARS)))
    max_pages = max(1, int(llm.get("pdf_vision_max_pages", DEFAULT_MAX_PAGES)))
    dpi = max(36, int(llm.get("pdf_vision_dpi", DEFAULT_DPI)))

    pdf = pdfium.PdfDocument(source)
    try:
        counts = _page_char_counts(pdf)
        blank = [i for i, n in enumerate(counts) if n < min_chars]
        if not blank:
            return markdown, warnings, None
        todo, skipped = blank[:max_pages], blank[max_pages:]
        if skipped:
            warnings.append(
                f"PDF 视觉转写：缺文字页超过上限 {max_pages}，已跳过第 "
                + "、".join(str(i + 1) for i in skipped)
                + " 页"
            )
        # Render on this thread: PDFium is not thread-safe.
        images = [(f"page {i + 1}", _render_data_uri(pdf, i, dpi)) for i in todo]
    finally:
        pdf.close()

    metadata: dict[str, Any] = {
        "pages_total": len(counts),
        "pages_transcribed": [],
        "pages_failed": [],
        "pages_skipped": [i + 1 for i in skipped],
        "model": llm.get("model", ""),
    }

    client = client if client is not None else build_client(llm)
    if client is None:
        warnings.append("PDF 视觉转写已跳过（openai 未安装或初始化失败）")
        metadata["pages_failed"] = [i + 1 for i in todo]
        return markdown, warnings, metadata

    texts, failures = _run_bounded(client, llm, images, worker=_transcribe_one)
    transcripts = {i: t for i, t in zip(todo, texts) if t}
    metadata["pages_transcribed"] = [i + 1 for i in todo if i in transcripts]
    metadata["pages_failed"] = [i + 1 for i in todo if i not in transcripts]
    cut = [str(i + 1) for i, t in zip(todo, texts) if isinstance(t, _Truncated)]
    if cut:
        warnings.append("PDF 视觉转写不完整（模型提前停止），请核对原文：第 " + "、".join(cut) + " 页")
    if failures:
        warnings.append("PDF 视觉转写失败：" + "；".join(failures[:3]))
    elif metadata["pages_failed"]:
        warnings.append(
            "PDF 视觉转写返回为空：第 " + "、".join(map(str, metadata["pages_failed"])) + " 页"
        )
    if not transcripts:
        return markdown, warnings, metadata

    segments = _page_segments(markdown, len(counts))
    if segments is None:
        segments = _plumber_segments(source)
        if segments is None or len(segments) != len(counts):
            warnings.append("PDF 视觉转写：无法按页对齐原文，转写结果追加在文末")
            tail = _assemble([""] * len(counts), transcripts)
            return (markdown.rstrip() + "\n\n" + tail).strip(), warnings, metadata
        warnings.append("该 PDF 已按页重新抽取，表格格式可能与 MarkItDown 不同")
    return _assemble(segments, transcripts), warnings, metadata
