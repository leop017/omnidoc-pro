"""LLM service layer (ported from ``mdgui.llm`` + OmniDoc System Rule #3/#4).

This module is the *only* place that talks to a third-party LLM endpoint.
It is a pure-core component (no UI imports). Two things it guarantees:

* **Graceful degradation (System Rule #3)** — when the LLM is not configured,
  not importable, ``offline_mode`` is set, or a call fails, enrichment is
  skipped and a *warning* is recorded on the :class:`DocumentResult`. The
  plain Markdown the engine already produced is always kept.
* **Concurrency bounding (System Rule #4)** — parallel image-description
  calls are gated by an ``asyncio.Semaphore`` whose size is
  ``LlmSettings.max_concurrency`` (default ``3``), so a batch of images never
  oversubscribes the endpoint.
"""

from __future__ import annotations

import asyncio
import base64
import bisect
import mimetypes
import os
import re
import time
from typing import Any, Optional

from omnidoc.core.document import Document, DocumentResult
from omnidoc.core.interfaces import EnhancerInterface

DEFAULT_MAX_CONCURRENCY = 3
# Full-form image reference, e.g. ``![alt](url)``. The destination may hold one
# level of balanced parentheses (``a_(1).png``); an unbalanced one falls back to
# "up to the first ``)``". Groupless so that
# :func:`extract_image_refs` (public) keeps returning whole-reference strings.
_IMAGE_REF_RE = re.compile(r"!\[[^\]]*\]\((?:(?:[^()]|\([^()]*\))*|[^)]*)\)")
# Same shape but with the alt text captured, so we can tell whether the
# engine already embedded a description in the alt (PPTX / image sources).
_IMAGE_ALT_RE = re.compile(r"!\[([^\]]*)\]\(((?:[^()]|\([^()]*\))*|[^)]*)\)")


def _bare_image_url(inner: str) -> str:
    """Reduce the parenthesised group of an image reference to a bare URL.

    ``_IMAGE_ALT_RE`` captures everything between ``( `` and the *first*
    ``)`` — so a CommonMark title (``![alt](url "title")``) or a URL wrapped
    in angle brackets (``![alt](<url with spaces>)``) leaks the title /
    brackets into ``inner``. Feeding that straight to a vision API yields a
    400 / unresolvable URL.

    CommonMark allows the *combination* (``![alt](<url> "title")``): the
    quoted title comes *after* the closing ``>``. Strip the trailing quoted
    title first, *then* unwrap any angle brackets — the two steps must not
    be mutually exclusive, otherwise the bracket form with a title leaks
    the ``<`` / ``>`` into the URL handed to the API.
    """
    s = inner.strip()
    if '"' in s or "'" in s:
        s = re.sub(r"\s+[\"'].*[\"']$", "", s).strip()
    if s.startswith("<") and s.endswith(">"):
        s = s[1:-1].strip()
    return s


# ── client construction ────────────────────────────────────────

def _api_key_ok(llm: dict[str, Any]) -> bool:
    """Provider-aware ``api_key`` requirement (dict mirror of
    :meth:`omnidoc.core.config.LlmSettings.is_usable`).

    Ollama's local OpenAI-compatible endpoint accepts any api_key (typically
    a placeholder like "ollama"); require it only for OpenAI-style providers.
    Raw dicts without a ``provider`` key (tests / hand-built configs) default
    to the OpenAI behaviour, keeping the historical strictness.
    """
    if llm.get("provider") == "ollama":
        return True
    return bool(llm.get("api_key"))


def _placeholder_api_key(llm: dict[str, Any]) -> str:
    """Return the api_key to send, filling the Ollama placeholder when empty."""
    return llm.get("api_key") or "ollama"


def build_client(llm: dict[str, Any]) -> Optional[Any]:
    """Return an OpenAI-compatible client, or ``None`` when unusable/missing.

    Port of ``mdgui.llm._build_llm_kwargs`` (the client-building half). Requires
    ``enabled`` + ``base_url`` + ``model`` and a working ``openai`` install; the
    ``api_key`` requirement is provider-aware (see :func:`_api_key_ok`) — an
    Ollama provider without a key gets the conventional placeholder instead of
    a hard reject. Anything else degrades to ``None``.
    """
    if not llm:
        return None
    if not (llm.get("enabled") and llm.get("base_url") and llm.get("model") and _api_key_ok(llm)):
        return None
    try:
        import openai

        return openai.OpenAI(base_url=llm["base_url"], api_key=_placeholder_api_key(llm))
    except Exception:  # noqa: BLE001 - degrades to offline
        return None


# Keys shorter than this are not masked: replacing a short common string
# (``test``, ``ollama``) everywhere would garble the message for no benefit.
_MIN_MASKED_KEY_LEN = 8


def mask_api_key(text: str, llm: Any) -> str:
    """Replace the configured LLM API key in ``text`` with ``****``.

    ``llm`` is the run's ``llm`` config dict (or the key itself). Some
    gateways echo the key in their error message, which would otherwise end
    up in result warnings (CLI, ``--json``, WebUI). Mask *before* any length
    cut, or a cut could leave a partial key that no longer matches.
    """
    key = llm.get("api_key") if isinstance(llm, dict) else llm
    if not key or not isinstance(key, str) or not isinstance(text, str):
        return text
    for k in (key, key.strip()):
        if len(k) >= _MIN_MASKED_KEY_LEN and k in text:
            text = text.replace(k, "****")
    return text


def _choices(resp: Any) -> list:
    """``resp.choices``, raising when the answer is not a chat completion.

    Some OpenAI-compatible gateways answer an error with HTTP 200 and
    ``choices: null`` (MiniMax puts the real status in ``base_resp``, e.g.
    ``1004`` authentication failed); the SDK builds a ChatCompletion from it
    anyway. Read as "no choices" that is a false success (probe) or a bare
    "empty description" with the reason lost.
    """
    choices = getattr(resp, "choices", None)
    if choices is None:
        detail = resp if isinstance(resp, str) else getattr(resp, "model_extra", None)
        raise ValueError(f"响应中没有 choices（不是 chat completion）：{str(detail or '')[:200]}")
    return choices


def _content_text(content: Any) -> str:
    """A message's ``content`` as stripped text.

    Mistral reasoning models (magistral, ``reasoning_effort``) return a list
    of chunks (``thinking`` + ``text``) instead of a string; only the
    ``text`` chunks are the answer. A string is handled as before.
    """
    if isinstance(content, list):
        content = "".join(
            str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        )
    return (content or "").strip()


# ── connectivity probe (port of ``mdgui.llm.on_test_llm``) ────

def test_llm_connection(llm: dict[str, Any]) -> str:
    """Send a minimal chat request and return a human-readable status string."""
    base_url = llm.get("base_url")
    api_key = llm.get("api_key")
    model = llm.get("model")
    if not base_url or not model or not _api_key_ok(llm):
        return "❌ 请先填写 Base URL、API Key 和模型名称"
    try:
        import openai

        client = openai.OpenAI(base_url=base_url, api_key=_placeholder_api_key(llm))
        timeout = float(llm.get("timeout", 30.0))
        request = {"model": model, "messages": [{"role": "user", "content": "hi"}], "timeout": timeout}
        t0 = time.perf_counter()
        try:
            resp = client.chat.completions.create(max_tokens=1, **request)
        except Exception as e:  # noqa: BLE001 - re-raised unless it is the case below
            # OpenAI reasoning models (o1/o3/gpt-5…) reject ``max_tokens`` with
            # a 400, although conversion (which never sends it) works with
            # them. Re-probe once without it, as the real image call does.
            bad_request = getattr(openai, "BadRequestError", None)
            if not (
                isinstance(bad_request, type)
                and isinstance(e, bad_request)
                and "max_tokens" in str(e)
            ):
                raise
            resp = client.chat.completions.create(**request)
        elapsed = time.perf_counter() - t0
        choices = _choices(resp)
        choice = choices[0] if choices else None
        return f"✅ 连接成功 · {elapsed:.1f}s · 模型: {model}" + (
            f"\n响应: {_content_text(choice.message.content)[:80]}" if choice else ""
        )
    except Exception as e:  # noqa: BLE001 - probe never raises
        msg = f"{type(e).__name__}: {e}"
        if api_key and api_key in msg:
            msg = msg.replace(api_key, "****")
        return f"❌ 连接失败 · {msg}"


# ── bounded image description (System Rule #4) ─────────────────

def _sniff_image_mime(path: str) -> Optional[str]:
    """Sniff an image MIME type from file magic bytes.

    ``mimetypes.guess_type`` returns ``None`` for unknown extensions and
    extension-less files — falling back to ``image/png`` would inline
    non-image garbage, while dropping the fallback would 400 real images
    without a recognizable extension. Reading the first bytes resolves both:
    a detected image returns its true MIME type, anything else ``None``.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _to_data_uri(url: str) -> str:
    """Return a vision-API-readable image source for ``url``.

    ``data:`` URIs and http(s) URLs pass through unchanged (the API reads
    both directly); local *image* paths are inlined as ``data:`` URIs, while
    local non-image files pass through untouched (a vision API cannot read
    them, so sending one would only 400). When the extension is unknown or
    absent, the MIME type is sniffed from the file's magic bytes (see
    :func:`_sniff_image_mime`) so real images still inline and non-images
    still pass through. The *bare* URL is required here — a full Markdown
    reference like ``![alt](url)`` is not a valid ``image_url`` value and
    the call would fail.
    """
    if url.startswith("data:"):
        # Legacy Word Markdown escapes "+" (and MIME "-" / ".") with a backslash.
        return url.replace("\\", "") if ";base64," in url else url
    if os.path.exists(url):
        mime = mimetypes.guess_type(url)[0]
        if mime is None:
            mime = _sniff_image_mime(url)
        if mime and mime.startswith("image/"):
            with open(url, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            return f"data:{mime};base64,{b64}"
    return url  # http(s) URL -> the API fetches it; unresolvable -> the call fails


def _describe_one(client: Any, llm: dict[str, Any], url: str) -> str:
    """Blocking description of a single image (runs inside a worker thread)."""
    prompt = llm.get("prompt") or "请简洁描述这张图片的内容。"
    image_url = _to_data_uri(url)
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image_url}},
            ],
        }
    ]
    resp = client.chat.completions.create(
        model=llm["model"],
        messages=messages,
        timeout=float(llm.get("timeout", 30.0)),
    )
    choices = _choices(resp)
    choice = choices[0] if choices else None
    return _content_text(choice.message.content) if choice else ""


def extract_image_refs(markdown: str) -> list[str]:
    """Return the raw Markdown image references found in ``markdown``."""
    return _IMAGE_REF_RE.findall(markdown or "")


def _describeable_image_refs(markdown: str) -> list[tuple[str, str]]:
    """Return ``(full_ref, url)`` pairs whose alt text is *empty*, in order.

    These are the only refs worth an LLM description. A non-empty alt
    usually means the producing engine already embedded a description in it
    (MarkItDown fills the alt for PPTX / image sources when it has an LLM
    client), so re-describing would duplicate the LLM call and add a second,
    redundant caption. Empty-alt refs (the common webpage case) still get
    described, preserving the single-source-of-truth behaviour.

    The *bare* url is what the vision API needs; the full Markdown
    reference (``group(0)``) is what gets replaced in the output.
    """
    return [(m.group(0), _bare_image_url(m.group(2))) for m in _empty_alt_matches(markdown or "")]


def _empty_alt_matches(markdown: str) -> list[re.Match]:
    """Empty-alt image matches, in order, outside closed fenced code blocks.

    ``![](x.png)`` inside a fenced code block is example code, not an image:
    describing it would send it to the LLM and insert a caption line *inside*
    the code block. Only blocks with a closing fence are skipped, so text
    after a stray unclosed fence keeps its captions as before. Shared by
    :func:`_describeable_image_refs` and :func:`_apply_descriptions` so the
    descriptions stay aligned with the refs.
    """
    from omnidoc.processors.chunkers.markdown import _fenced_ranges

    fenced = _fenced_ranges(markdown, closed_only=True) if "```" in markdown or "~~~" in markdown else []
    starts = [fs for fs, _ in fenced]

    def _in_fence(pos: int) -> bool:
        k = bisect.bisect_right(starts, pos) - 1
        return k >= 0 and pos < fenced[k][1]

    return [
        m
        for m in _IMAGE_ALT_RE.finditer(markdown)
        if not m.group(1).strip() and not _in_fence(m.start())
    ]


def _run_bounded(
    client: Any,
    llm: dict[str, Any],
    refs: list[tuple[str, str]],
    worker: Any = None,
) -> tuple[list[str], list[str]]:
    """Describe ``refs`` concurrently, gated by an ``asyncio.Semaphore``.

    Each blocking OpenAI call is offloaded to a thread worker
    (``asyncio.to_thread``) so the semaphore genuinely bounds the number of
    in-flight requests. Returns ``(descs, failures)``: ``descs`` is aligned
    to ``refs`` (empty string on failure) and ``failures`` collects one
    ``url → reason`` line per failed image, so per-image errors surface
    instead of being silently swallowed.

    ``worker(client, llm, url)`` performs one blocking call; it defaults to
    :func:`_describe_one` (image description). PDF vision passes its own
    page-transcription worker and reuses the same bounding.
    """
    call = worker or _describe_one
    raw = llm.get("max_concurrency") or DEFAULT_MAX_CONCURRENCY
    max_concurrency = max(1, int(raw))

    async def _main() -> list[Any]:
        sem = asyncio.Semaphore(max_concurrency)

        async def _describe(ref: tuple[str, str]) -> str:
            async with sem:
                return await asyncio.to_thread(call, client, llm, ref[1])

        return list(await asyncio.gather(*(_describe(r) for r in refs), return_exceptions=True))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        results = asyncio.run(_main())
    else:
        # Called from inside a running event loop (Jupyter, an async web
        # handler): ``asyncio.run`` would raise there, so run the batch on a
        # fresh loop in a worker thread instead.
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            results = pool.submit(asyncio.run, _main()).result()
    descs: list[str] = []
    failures: list[str] = []
    for (ref, url), r in zip(refs, results):
        if isinstance(r, str):
            descs.append(r)
        else:
            descs.append("")
            # A data: URI would fill the 200-char budget with base64 and hide
            # the actual reason; name the item by its ref instead.
            label = re.sub(r";base64,[^)]*", ";base64,…", ref) if url.startswith("data:") else url
            failures.append(mask_api_key(f"{label} → {type(r).__name__}: {r}", llm)[:200])
    return descs, failures


def _is_url_source(source: str) -> bool:
    return (source or "").lower().startswith(("http://", "https://"))


def _is_remote_or_inline(url: str) -> bool:
    return url.lower().startswith(("http://", "https://", "data:"))


def _resolve_relative_image(url: str, source: str) -> str:
    """Resolve a relative local image path against the source file's folder.

    Only for *local* sources (the caller never uses it for URL sources).
    Remote / inline / absolute refs, and relative refs with no matching file
    next to the source, are returned unchanged (the previous behaviour).

    When the literal path is not a file, the ref is retried as a URL path:
    percent-decoded, without ``?query`` / ``#fragment`` (``my%20img.png``,
    ``a.png?v=2``). That decoded path must stay inside the source file's
    folder once resolved, so ``..%2f..%2fsecret.png`` / ``%2e%2e/x.png``
    (or an encoded absolute path) cannot reach files outside it.
    """
    if not url or not source or _is_remote_or_inline(url) or os.path.isabs(url):
        return url
    from pathlib import Path
    from urllib.parse import unquote, urlsplit

    base = Path(source).parent
    candidate = base / url
    try:
        if candidate.is_file():
            return str(candidate)
    except OSError:  # e.g. a name too long for the file system: try the decoded path
        pass
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme or parts.netloc:
        return url
    decoded = unquote(parts.path)
    if not decoded or decoded == url:
        return url
    candidate = base / decoded
    try:
        if not _inside_dir(candidate, base) or not candidate.is_file():
            return url
    except OSError:  # e.g. PermissionError on an unreadable folder
        return url
    return str(candidate)


def _inside_dir(path, directory) -> bool:
    """True when ``path`` resolves (symlinks included) to a location inside ``directory``."""
    try:
        real_dir = os.path.realpath(directory)
        real = os.path.realpath(path)
        return os.path.commonpath([real_dir, real]) == real_dir and real != real_dir
    except ValueError:  # different drives on Windows
        return False


def _apply_descriptions(markdown: str, descs: list[str]) -> str:
    """Add a caption for each *empty-alt* image reference, in order.

    ``descs`` is aligned to the empty-alt refs produced by
    :func:`_describeable_image_refs`; refs that already carry alt text are
    left untouched. A caption is a block (``> 🖼️ ...``), so it goes after
    the line holding the image, never inside it: inserting it in place would
    break a link (``[![](a.png)](href)``) or a table row. For a table row it
    goes after the whole table. A blank line separates the caption from a
    following non-blank line, which would otherwise be pulled into the quote.
    """
    it = iter(descs)
    pending: dict[int, list[str]] = {}
    # Same matches, in the same order, as ``_describeable_image_refs`` (a ref
    # may span lines), each anchored on the line where it ends. The line
    # number is tracked with a running offset (matches come in order), so the
    # cost stays linear in the document size.
    line_no = 0
    pos = 0
    for m in _empty_alt_matches(markdown):
        desc = next(it, "")
        if desc:
            line_no += markdown.count("\n", pos, m.end())
            pos = m.end()
            pending.setdefault(line_no, []).append(desc)
    if not pending:
        return markdown
    lines = markdown.split("\n")

    def _is_table(line: str) -> bool:
        return line.lstrip(" >").startswith("|")

    anchor: dict[int, list[str]] = {}
    table_end = -1  # last line of the table most recently walked
    for i in sorted(pending):
        j = i
        if _is_table(lines[i]):
            if i <= table_end:
                j = table_end  # same table: walk it only once
            else:
                while j + 1 < len(lines) and _is_table(lines[j + 1]):
                    j += 1
                table_end = j
        anchor.setdefault(j, []).extend(pending[i])
    out: list[str] = []
    for i, line in enumerate(lines):
        out.append(line)
        captions = anchor.get(i)
        if not captions:
            continue
        for desc in captions:
            # Quote every line of a multi-line description: an unquoted
            # continuation (``## Key points``, ``- item``, a fence) would leave
            # the caption and become document structure (a fake heading for
            # the markdown chunker). A single-line caption is unchanged.
            first, *rest = desc.split("\n")
            out.extend(["", f"> 🖼️ 图片描述：{first}"])
            out.extend(f"> {line}" if line.strip() else ">" for line in rest)
        if i + 1 < len(lines) and lines[i + 1].strip():
            out.append("")
    return "\n".join(out)


# ── pipeline enhancer (System Rule #3: degrade, never abort) ──

class LlmEnhancer(EnhancerInterface):
    """LLM image-description enhancer wired into the post-processing pipeline.

    ``enhance`` never raises: any configuration / connectivity / per-image
    failure degrades to a warning while preserving the engine's Markdown.
    """

    name = "llm-image"

    def enhance(self, result: DocumentResult, config: dict[str, Any]) -> DocumentResult:
        llm = config.get("llm") or {}
        if bool(config.get("offline_mode", False)) or not llm.get("enabled"):
            result.add_warning("LLM 增强已跳过（offline_mode 或 LLM 未启用）")
            return result
        if not (llm.get("base_url") and llm.get("model") and _api_key_ok(llm)):
            result.add_warning("LLM 增强已跳过（Base URL / API Key / 模型 配置不完整）")
            return result

        refs = _describeable_image_refs(result.markdown)
        if not refs:
            return result  # nothing to enrich (no image refs, or all already have alt text)
        # A web page's image paths point at *this* machine's disk, never at
        # the page's own files: only remote (http/https) and inline (data:)
        # images are described for URL sources, so a page cannot make us read
        # and send a local file. Skipped refs keep their slot (empty desc) so
        # descriptions stay aligned with the refs in the Markdown.
        allowed = [True] * len(refs)
        if _is_url_source(result.source) or config.get("_remote_images_only"):
            allowed = [_is_remote_or_inline(url) for _, url in refs]
            if not any(allowed):
                return result
        else:
            # A local document's relative image paths are relative to the
            # document itself, not to the process's working directory.
            refs = [(ref, _resolve_relative_image(url, result.source)) for ref, url in refs]

        client = build_client(llm)
        if client is None:
            result.add_warning("LLM 增强已跳过（openai 未安装或初始化失败）")
            return result

        try:
            sent = [r for r, ok in zip(refs, allowed) if ok]
            got, failures = _run_bounded(client, llm, sent)
            it = iter(got)
            descs = [next(it) if ok else "" for ok in allowed]
            if failures and not any(descs):
                result.add_warning(
                    "LLM 图像描述全部失败，保留原始 Markdown：" + "；".join(failures[:3])
                )
                return result
            if failures:
                result.add_warning("部分图像描述失败：" + "；".join(failures[:3]))
            if not any(descs):
                result.add_warning("LLM 图像描述返回为空，保留原始 Markdown")
                return result
            result.markdown = _apply_descriptions(result.markdown, descs)
            # Mirror the rewrite into ``result.document`` while preserving the
            # engine's structure (elements / metadata). Dropping them here
            # would undo the pipeline's clean-stage structure preservation and
            # force the (re-)chunker onto the text-reparse fallback path.
            result.document = Document(
                text=result.markdown,
                elements=list(result.document.elements) if result.document else [],
                metadata=dict(result.document.metadata) if result.document else {},
            )
        except Exception as e:  # noqa: BLE001 - LLM is optional enrichment
            result.add_warning(mask_api_key(f"LLM 增强失败，保留原始 Markdown： {e}", llm))
        return result


__all__ = [
    "DEFAULT_MAX_CONCURRENCY",
    "LlmEnhancer",
    "build_client",
    "extract_image_refs",
    "mask_api_key",
    "test_llm_connection",
]
