"""Gradio WebUI — a thin shell that ONLY calls the controller (System Rule #2).

No engine / processor logic lives here; the form fields are folded into an
:class:`OmniDocConfig` and handed to :func:`omnidoc.get_controller`, which
returns fully-degraded :class:`DocumentResult`s. This module requires the
``gui`` extra (``pip install 'omnidoc-pro[gui]'``).
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

import gradio as gr

from omnidoc import __version__
from omnidoc.ai import test_llm_connection
from omnidoc.core.config import ChunkingSettings, MarkItDownSettings, OmniDocConfig
from omnidoc.core.document import ConversionStatus, output_name_key, safe_download_stem


def _theme_kwargs() -> dict[str, Any]:
    if int(gr.__version__.partition(".")[0]) >= 6:
        return {"theme": gr.themes.Soft()}
    return {}


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
_PROXY_SCHEMES = ("http", "https", "all", "ftp")


def _prepare_local_proxy_env(environ: Any = None, *, share: bool = False) -> None:
    """Keep Gradio's requests to 127.0.0.1 off the proxy without losing the proxy.

    On Windows a system proxy (set in Internet Options, read from the
    registry) also catches Gradio's startup request to ``127.0.0.1``, which
    then fails with 502. Setting only ``NO_PROXY`` is not enough: once any
    ``*_proxy`` variable exists, ``urllib.request.getproxies()`` (used by
    httpx / openai with ``trust_env``) stops reading the registry, so LLM
    calls would lose the system proxy. So on Windows the registry proxies are
    read first and exported as ``HTTP_PROXY`` / ``HTTPS_PROXY`` (and
    ``ALL_PROXY`` / ``FTP_PROXY`` when present), then the local addresses are
    added to ``NO_PROXY`` / ``no_proxy``. Elsewhere proxies only come from the
    environment, so the local addresses are added only when a proxy variable
    is set. A variable the user already set (either case) is never replaced;
    existing ``NO_PROXY`` entries are kept.

    With ``share=True`` the Windows registry proxy is never exported.
    Gradio starts the share tunnel (``frpc``) as a child process that
    inherits this environment, and frpc dials its server through
    ``http_proxy`` (Windows env names are case-insensitive, so
    ``HTTP_PROXY`` counts) while ignoring ``NO_PROXY``; it rejects
    ``socks4://`` / ``https://`` proxies outright, and a proxy that only
    allows CONNECT to 443 blocks its port. Without the export frpc connects
    directly, as before this helper existed. Nothing is lost: Gradio only
    raises on an unreachable 127.0.0.1 (the 502) when ``share`` is off, and
    with no ``*_proxy`` variable set, LLM calls still read the registry
    proxy. Only proxies the user set in the environment (which frpc would
    see anyway) get the local addresses added to ``NO_PROXY``.
    """
    env = os.environ if environ is None else environ
    if os.name == "nt" and not share:
        import urllib.request

        try:
            system = urllib.request.getproxies()  # read before touching env
        except Exception:  # noqa: BLE001 - registry unreadable: export nothing
            system = {}
        for scheme in _PROXY_SCHEMES:
            url = system.get(scheme)
            upper, lower = f"{scheme.upper()}_PROXY", f"{scheme}_proxy"
            if url and upper not in env and lower not in env:
                env[upper] = url
    elif not any(env.get(f"{s.upper()}_PROXY") or env.get(f"{s}_proxy") for s in _PROXY_SCHEMES):
        return
    for name in ("NO_PROXY", "no_proxy"):
        current = env.get(name) or env.get("no_proxy" if name == "NO_PROXY" else "NO_PROXY") or ""
        entries = [e.strip() for e in current.split(",") if e.strip()]
        if "*" in entries:
            # "*" already bypasses everything, and urllib / requests only honour
            # it when it is the whole value: leave the variable as it is.
            continue
        entries += [h for h in _LOCAL_HOSTS if h not in entries]
        env[name] = ",".join(entries)


def launch_app(
    blocks: gr.Blocks,
    *,
    server_name: str,
    server_port: int,
    inbrowser: bool = True,
    share: bool = False,
) -> None:
    kwargs: dict[str, Any] = {
        "server_name": server_name,
        "server_port": server_port,
        "inbrowser": inbrowser,
        "share": share,
    }
    kwargs.update(_theme_kwargs())
    _prepare_local_proxy_env(share=share)
    blocks.launch(**kwargs)


def _cleanup_stale_tempdirs(max_age_hours: int = 24) -> int:
    """Remove ``omnidoc_webui_*`` temp dirs left over from previous sessions.

    Downloads must survive while the app is running (gradio serves them from
    the temp dir), so only directories older than ``max_age_hours`` are
    removed — enough to stop unbounded accumulation across sessions.
    """
    import shutil
    import time as _time

    base = tempfile.gettempdir()
    cutoff = _time.time() - max_age_hours * 3600
    removed = 0
    try:
        entries = [e for e in os.listdir(base) if e.startswith("omnidoc_webui_")]
    except OSError:
        return 0
    for name in entries:
        path = os.path.join(base, name)
        try:
            if os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


_LLM_PROVIDERS = ("openai", "ollama")


def _default_llm_provider() -> str:
    """Initial Provider radio value: env ``OMNIDOC_LLM_PROVIDER`` when it is
    one of the radio choices (after ``.strip().lower()``), else ``"openai"``
    (same default as the CLI)."""
    env = os.environ.get("OMNIDOC_LLM_PROVIDER", "").strip().lower()
    return env if env in _LLM_PROVIDERS else "openai"


def _on_test_llm(base_url: str, api_key: str, model: str, provider: str = "") -> str:
    return test_llm_connection(
        {
            "enabled": True,
            "provider": provider or _default_llm_provider(),
            # Pasted values often carry a stray space / newline; httpx rejects
            # such a key as an illegal header ("Connection error.").
            "base_url": (base_url or "").strip(),
            "api_key": (api_key or "").strip(),
            "model": (model or "").strip(),
            "timeout": 30.0,
        }
    )


def _url_rejected_markdown(rejected: list[str]) -> str:
    """Markdown shown when the URL box only contains non-http(s) entries.

    The URL box is for web pages; local paths and other schemes are rejected
    so they cannot be routed to the Deep Engine and read the server's local
    filesystem. Use the 文档上传 field for local files instead.
    """
    from omnidoc.core.document import redact_url_userinfo

    items = "\n".join(f"- `{redact_url_userinfo(u)}`" for u in rejected)
    return (
        "❌ URL 输入框只接受 `http://` 或 `https://` 网页地址。\n\n"
        f"以下条目已被拒绝（请改用左侧「文档」上传框处理本地文件）：\n\n{items}"
    )


def _validate_chunking(
    chunking_enabled: bool,
    chunk_strategy: str,
    chunk_size,
    chunk_overlap,
    chunk_max_size,
) -> str | None:
    """Pre-flight check on chunking params.

    The shared rules live on :meth:`ChunkingSettings.validate` (mirrors the
    chunker-side ValueErrors); this wrapper handles raw UI values (gradio may
    hand ``None`` for cleared Number inputs). Returns a human-readable error
    message, or None when the params are valid (or chunking is disabled).
    """
    settings = ChunkingSettings(
        enabled=bool(chunking_enabled),
        strategy=chunk_strategy or "fixed",
        chunk_size=int(chunk_size or 0),
        chunk_overlap=int(chunk_overlap or 0),
        max_chunk_size=int(chunk_max_size or 0),
    )
    issues = settings.validate_issues()
    return "；".join(issues) if issues else None


def _build_config(
    output_fmt: str,
    enhanced_md: bool,
    deep_first: bool,
    allow_fallback: bool,
    chunking_enabled: bool,
    chunk_strategy: str,
    chunk_size: int,
    chunk_overlap: int,
    chunk_max_size: int,
    offline_mode: bool,
    llm_enabled: bool,
    llm_base_url: str,
    llm_api_key: str,
    llm_model: str,
    llm_prompt: str,
    llm_provider: str = "",
    pdf_vision: bool = False,
    encoding: str = "",
    no_clean: bool = False,
    excel_zero_pad: bool = False,
    word_legacy_md: bool = False,
    merge_fill: str = "text",
) -> OmniDocConfig:
    cfg = OmniDocConfig(
        output_fmt=output_fmt,
        enhanced_md=bool(enhanced_md),
        deep_first=bool(deep_first),
        allow_fallback=bool(allow_fallback),
        offline_mode=bool(offline_mode),
        excel_zero_pad=bool(excel_zero_pad),
        word_legacy_md=bool(word_legacy_md),
        # Same normalisation as the CLI (invalid/cleared value falls back to text).
        merge_fill=(merge_fill or "text").strip().lower(),
    )
    cfg.chunking.enabled = bool(chunking_enabled)
    # Same default as _validate_chunking, so a cleared radio (None) is
    # converted with the strategy that was validated.
    cfg.chunking.strategy = chunk_strategy or "fixed"
    cfg.chunking.chunk_size = int(chunk_size or 0)
    cfg.chunking.chunk_overlap = int(chunk_overlap or 0)
    cfg.chunking.max_chunk_size = int(chunk_max_size or 0)
    cfg.llm.enabled = bool(llm_enabled) and not bool(offline_mode)
    # Same trimming as the 测试连接 button (see _on_test_llm).
    cfg.llm.base_url = (llm_base_url or "").strip()
    cfg.llm.api_key = (llm_api_key or "").strip()
    cfg.llm.model = (llm_model or "").strip()
    cfg.llm.prompt = llm_prompt or ""
    cfg.llm.provider = llm_provider or _default_llm_provider()
    cfg.llm.pdf_vision = bool(pdf_vision)
    cfg.markitdown.charset = (encoding or "").strip()
    cfg.cleaning.enabled = not bool(no_clean)
    return cfg


def _unique_download_name(source: str, ext: str, used: set[str]) -> str:
    """Return a download filename that is unique within the batch.

    Same-stem sources (e.g. ``a/report.docx`` + ``b/report.docx``) would
    otherwise write the same download file, silently losing the first
    result's content. The numeric suffix lands on the source stem
    (``report_1.chunks.jsonl``), since ``ext`` (e.g. ``chunks.jsonl``) may
    itself contain dots and must stay intact. ``used`` holds
    :func:`output_name_key` keys, so names differing only by case collide.
    """
    stem = safe_download_stem(source)
    base = f"{stem}.{ext}"
    if output_name_key(base) not in used:
        used.add(output_name_key(base))
        return base
    n = 1
    while output_name_key(f"{stem}_{n}.{ext}") in used:
        n += 1
    unique = f"{stem}_{n}.{ext}"
    used.add(output_name_key(unique))
    return unique


def _write_downloads(results, out_dir: str, used: set[str]) -> list[str]:
    """Collect download paths: engine-written files are reused as-is; results
    without them (MarkItDown / URL fetch) get one UTF-8 Markdown file each.
    Engine-written names are registered in ``used`` so later writers avoid
    colliding with them.

    ERROR results are not offered for download: their ``markdown`` is the
    failed engine's placeholder (or raw input echo), not converted content.
    DEGRADED results — including ``rag_failed`` ones, whose Markdown is still
    valid — keep their downloads."""
    paths: list[str] = []
    for r in results:
        if r.status == ConversionStatus.ERROR:
            for p in r.output_paths:
                used.add(output_name_key(os.path.basename(p)))
            continue
        if r.output_paths:
            for p in r.output_paths:
                used.add(output_name_key(os.path.basename(p)))
            paths.extend(r.output_paths)
        elif r.markdown:
            target = os.path.join(out_dir, _unique_download_name(r.source, "md", used))
            with open(target, "w", encoding="utf-8") as f:
                f.write(r.markdown)
            paths.append(target)
    return paths


def _write_chunks(results, out_dir: str, used: set[str]) -> list[str]:
    """Write one JSONL chunk file per result that carries RAG chunks.

    Each line is one chunk: source / engine / offsets / metadata / text —
    ready to feed straight into an embedding pipeline. Names share the same
    ``used`` registry as the Markdown downloads.
    """
    from omnidoc.core.document import export_chunks_jsonl

    paths: list[str] = []
    for r in results:
        # The pipeline never chunks ERROR results; guard anyway so a failed
        # result can never surface as a download.
        if not r.chunks or r.status == ConversionStatus.ERROR:
            continue
        target = os.path.join(out_dir, _unique_download_name(r.source, "chunks.jsonl", used))
        export_chunks_jsonl(r, target)
        paths.append(target)
    return paths


def _on_convert(
    files,
    urls,
    output_fmt,
    enhanced_md,
    deep_first,
    allow_fallback,
    chunking_enabled,
    chunk_strategy,
    chunk_size,
    chunk_overlap,
    chunk_max_size,
    offline_mode,
    llm_enabled,
    llm_base_url,
    llm_api_key,
    llm_model,
    llm_prompt,
    llm_provider="",
    pdf_vision=False,
    encoding="",
    no_clean=False,
    excel_zero_pad=False,
    word_legacy_md=False,
    merge_fill="text",
):
    """Convert every uploaded file / URL via the controller (batch-safe)."""
    # gr.File(type="filepath") hands the callback plain path *strings*;
    # type="file" hands FileData objects (use .path / .name). Handle both.
    sources: list[str] = []
    rejected_urls: list[str] = []
    for f in (files or []):
        path = f if isinstance(f, str) else (getattr(f, "path", None) or getattr(f, "name", None))
        if path:
            sources.append(path)
    # The URL box is for web pages only. Reject anything that is not an
    # http(s) URL so a local path pasted here cannot be routed to the Deep
    # Engine (which would read the server's local filesystem).
    for u in (urls or "").splitlines():
        u = u.strip()
        if not u:
            continue
        scheme = u.split("://", 1)[0].lower() if "://" in u else ""
        if scheme not in ("http", "https"):
            rejected_urls.append(u)
            continue
        sources.append(u)
    if not sources:
        if rejected_urls:
            return _url_rejected_markdown(rejected_urls), "URL 校验失败", "—", None
        return "等待上传文档或输入网页 URL…", "就绪", "—", None

    issue = _validate_chunking(
        chunking_enabled, chunk_strategy, chunk_size, chunk_overlap, chunk_max_size
    )
    if issue:
        return f"❌ 分块参数校验失败：{issue}", "校验失败", "—", None
    if pdf_vision and not llm_enabled and not offline_mode:
        return "❌ 扫描版 PDF 转写需要先勾选“使用 LLM 描述图片”并配置模型", "校验失败", "—", None
    encoding_issue = MarkItDownSettings(charset=(encoding or "").strip()).charset_issue()
    if encoding_issue:
        return f"❌ {encoding_issue}", "校验失败", "—", None

    from omnidoc import get_controller

    cfg = _build_config(
        output_fmt, enhanced_md, deep_first, allow_fallback,
        chunking_enabled, chunk_strategy, chunk_size, chunk_overlap, chunk_max_size,
        offline_mode, llm_enabled, llm_base_url, llm_api_key, llm_model, llm_prompt, llm_provider,
        pdf_vision, encoding, no_clean, excel_zero_pad, word_legacy_md, merge_fill,
    )
    out_dir = tempfile.mkdtemp(prefix="omnidoc_webui_")
    cfg.output_dir = out_dir
    # Pass the flattened dict form with a batch-scoped name registry. The
    # set object is shared by reference through the controller's config copy,
    # so engine-written output names and the download writers below all
    # claim from the same registry (no same-name overwrites).
    cfg_dict = cfg.to_engine_kwargs()
    used_names: set[str] = set()
    cfg_dict["_used_output_names"] = used_names
    # An upload must not make the server read other files on this machine.
    cfg_dict["_remote_images_only"] = True
    results = get_controller().convert_batch(sources, cfg_dict)

    md_parts, status_lines = [], []
    total_chunks = 0
    for r in results:
        md_parts.append(f"## {r.source}\n\n{r.markdown}")
        line = f"{r.source} · 引擎={r.engine} · 状态={r.status.value}"
        if r.fallback_used:
            line += "（已降级）"
        if r.rag_failed:
            line += " · ⚠️ 分块失败（无 RAG chunks，已生成 Markdown 但未产出分块文件）"
        if r.chunks:
            total_chunks += len(r.chunks)
            line += f" · 分块={len(r.chunks)}"
        if r.errors:
            line += " · ❌ " + " | ".join(r.errors)
        if r.warnings:
            line += " · ⚠️ " + " | ".join(r.warnings)
        status_lines.append(line)
    if rejected_urls:
        # Valid sources were converted, but the rejected URL lines must not
        # disappear without a word.
        md_parts.insert(0, _url_rejected_markdown(rejected_urls))
        status_lines.append(f"⚠️ 已忽略 {len(rejected_urls)} 个非 http(s) 的 URL 条目")
    md = "\n\n---\n\n".join(md_parts)
    downloads = _write_downloads(results, out_dir, used_names) + _write_chunks(
        results, out_dir, used_names
    )
    count = f"{len(results)} 个源" + (f" · {total_chunks} 个分块" if total_chunks else "")
    return md, "\n".join(status_lines), count, (downloads or None)


REPO_URL = "https://github.com/leop017/omnidoc-pro"
AUTHOR_URL = "https://leopold.loc.cc"


def _signature_markdown() -> str:
    """WebUI 底部署名。"""
    return (
        f"<div style=\"text-align:center;opacity:0.7;font-size:0.9em\">"
        f"Made by <a href=\"{AUTHOR_URL}\" target=\"_blank\">Leopold</a>"
        f" · <a href=\"{REPO_URL}\" target=\"_blank\">GitHub</a>"
        f" · v{__version__}</div>"
    )


def build_app() -> gr.Blocks:
    with gr.Blocks(title="OmniDoc Pro") as app:
        gr.Markdown(
            "## 📄 OmniDoc Pro\n"
            "本地文档预处理工作台：Word/Excel 深度解析 + MarkItDown 广度解析"
            "（PDF/PPT/图片/音频/HTML/CSV…）+ 网页抓取 + 可选 LLM 图像描述，"
            "输出 RAG 友好的 Markdown / 分块。"
        )
        with gr.Row():
            with gr.Column(scale=1):
                files = gr.File(label="文档（支持多文件）", file_count="multiple", type="filepath")
                urls = gr.Textbox(
                    label="网页 URL（每行一个，可选）",
                    placeholder="https://example.com",
                    lines=2,
                )
                with gr.Accordion("⚙️ 转换选项", open=True):
                    output_fmt = gr.Radio(
                        ["md", "html", "json"],
                        value="md",
                        label="输出格式（html/json 仅对 Word/Excel 生效）",
                    )
                    enhanced_md = gr.Checkbox(False, label="增强 Markdown（经 HTML 构建器）")
                    word_legacy_md = gr.Checkbox(
                        False,
                        label="Word 使用旧版 Markdown（表格拆成逐格段落）",
                        info="与「增强 Markdown」同用时以后者为准",
                    )
                    deep_first = gr.Checkbox(True, label="Word/Excel 优先走深度引擎")
                    allow_fallback = gr.Checkbox(True, label="失败时降级到 MarkItDown")
                    no_clean = gr.Checkbox(
                        False, label="关闭默认清洗（保留页码、重复行等原始内容，适合发票、对账单）"
                    )
                    excel_zero_pad = gr.Checkbox(
                        False,
                        label="Excel：保留款号/物料号前导零",
                        info="纯零数字格式（如 000000）按 Excel 显示值补零，避免编号丢前导零",
                    )
                    merge_fill = gr.Radio(
                        ["text", "all", "none"],
                        value="text",
                        label="合并单元格填充（Markdown 表格）",
                        info="text 填入文本、数字只留在首格；all 全部填入；none 留空。Excel 需勾选「增强 Markdown」才生效",
                    )
                    offline_mode = gr.Checkbox(False, label="离线模式（跳过 LLM 增强；网页抓取与音频转写仍会联网）")
                    chunking_enabled = gr.Checkbox(False, label="启用 RAG 分块")
                    chunk_strategy = gr.Radio(["fixed", "sentence", "markdown", "token"], value="fixed", label="分块策略")
                    chunk_size = gr.Number(512, label="chunk_size（fixed/sentence 为字符，token 为 token 数）", precision=0)
                    chunk_overlap = gr.Number(64, label="chunk_overlap（相邻块重叠，字符或 token）", precision=0)
                    chunk_max_size = gr.Number(0, label="chunk_max_size（markdown 策略上限，0=不切分）", precision=0)
                    encoding = gr.Textbox(
                        "",
                        label="文本文件编码（可选，如 gbk）",
                        placeholder="留空自动识别",
                        info="只对 .csv/.txt/.md/.html 等文本文件生效；很短的非 UTF-8 文件自动识别可能出错",
                    )
                with gr.Accordion("🔗 LLM 图像描述（可选）", open=False):
                    llm_enabled = gr.Checkbox(False, label="使用 LLM 描述图片")
                    llm_base_url = gr.Textbox(placeholder="https://api.openai.com/v1", label="Base URL")
                    llm_api_key = gr.Textbox(placeholder="sk-...", label="API Key", type="password")
                    llm_model = gr.Textbox(placeholder="gpt-4o", label="模型")
                    llm_prompt = gr.Textbox(placeholder="请描述这张图片", label="自定义 Prompt（可选）")
                    # LLM provider selector (openai/ollama). Defaults to env
                    # OMNIDOC_LLM_PROVIDER (else openai), resolved when the app
                    # is built; mirror of CLI `--llm-provider`. Lets the
                    # test-ahead probe apply the same provider-aware api_key
                    # gating as CLI.
                    llm_provider = gr.Radio(
                        list(_LLM_PROVIDERS), value=_default_llm_provider(), label="Provider"
                    )
                    pdf_vision = gr.Checkbox(
                        False,
                        label="扫描版 PDF：用视觉模型转写没有文字层的页",
                        info="会把这些页渲染成图片发送给上面配置的模型；需 pip install \"omnidoc-pro[vision]\"",
                    )
                    with gr.Row():
                        test_btn = gr.Button("测试连接", size="sm", variant="secondary")
                        llm_status = gr.Textbox(interactive=False, label=None)
                    test_btn.click(
                        _on_test_llm,
                        inputs=[llm_base_url, llm_api_key, llm_model, llm_provider],
                        outputs=[llm_status],
                    )
                convert_btn = gr.Button("⚡ 开始转换", variant="primary")
            with gr.Column(scale=2):
                md_out = gr.Markdown("等待上传文档或输入网页 URL…")
                status_box = gr.Textbox(interactive=False, label="状态", lines=3)
                count_box = gr.Textbox(interactive=False, label="计数")
                file_out = gr.File(label="📥 下载转换结果", file_count="multiple")

        gr.Markdown(_signature_markdown())

        convert_btn.click(
        _on_convert,
        inputs=[files, urls, output_fmt, enhanced_md, deep_first, allow_fallback,
                chunking_enabled, chunk_strategy, chunk_size, chunk_overlap,
                chunk_max_size,
                offline_mode, llm_enabled, llm_base_url, llm_api_key, llm_model, llm_prompt,
                llm_provider, pdf_vision, encoding, no_clean, excel_zero_pad,
                word_legacy_md, merge_fill],
        outputs=[md_out, status_box, count_box, file_out],
    )
    return app


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--share", action="store_true")
    args = parser.parse_args()
    _cleanup_stale_tempdirs()
    launch_app(build_app(), server_name="127.0.0.1", server_port=args.port, share=args.share)


if __name__ == "__main__":
    main()
