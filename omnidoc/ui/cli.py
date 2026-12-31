"""Typer CLI — a thin shell that ONLY calls the controller (System Rule #2).

Command-line counterpart of the Gradio WebUI: every command folds its flags
into an :class:`OmniDocConfig` and hands it to :func:`omnidoc.get_controller`,
which returns fully-degraded :class:`DocumentResult`s. No engine / processor
logic lives here; the LLM probe delegates to :func:`omnidoc.ai.test_llm_connection`.
Requires the ``cli`` extra (``pip install 'omnidoc-pro[cli]'``).
"""

from __future__ import annotations

import json
import os
import sys

from omnidoc import get_controller
from omnidoc.ai import test_llm_connection
from omnidoc.core.config import LlmSettings, OmniDocConfig

try:
    import typer
except ImportError:  # typer is optional (the "cli" extra)
    typer = None  # type: ignore[assignment]
_API_KEY_ENV = "OMNIDOC_LLM_API_KEY"
_BASE_URL_ENV = "OMNIDOC_LLM_BASE_URL"
_MODEL_ENV = "OMNIDOC_LLM_MODEL"
_PROVIDER_ENV = "OMNIDOC_LLM_PROVIDER"


# ── shared helpers (importable without typer) ────────────────────

_LLM_PROVIDERS = ("openai", "ollama")


def _resolve_provider(provider: str = "") -> str:
    """Explicit provider, else env ``OMNIDOC_LLM_PROVIDER``, else ``"openai"``.

    Both sources are normalised with ``.strip().lower()`` so ``Ollama`` /
    ``"ollama "`` mean ``ollama``; the value is not validated here (see
    :func:`_provider_issue`).
    """
    return (
        (provider or "").strip().lower()
        or os.environ.get(_PROVIDER_ENV, "").strip().lower()
        or "openai"
    )


def _provider_issue(resolved: str) -> str | None:
    """Error message when a resolved provider is unsupported, else None."""
    if resolved in _LLM_PROVIDERS:
        return None
    return (
        f"不支持的 LLM 提供商：{resolved}（可选 {'/'.join(_LLM_PROVIDERS)}；"
        f"来自 --llm-provider/--provider 或 env {_PROVIDER_ENV}）"
    )


def _llm_value(flag: str, env_name: str) -> str:
    """CLI flag, else env var, without surrounding whitespace.

    A pasted key / URL / model often carries a stray space or newline (on
    Windows ``set OMNIDOC_LLM_API_KEY=sk-... && omnidoc ...`` keeps the space
    before ``&&``). httpx refuses such a key as an illegal header value, which
    surfaces only as a misleading ``APIConnectionError: Connection error.``.
    """
    return (flag or "").strip() or os.environ.get(env_name, "").strip()


def _resolve_llm(
    enabled: bool,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    offline: bool,
    provider: str = "",
    pdf_vision: bool = False,
    pdf_vision_max_pages: int = 50,
) -> LlmSettings:
    """Merge CLI flags with env-var fallbacks into :class:`LlmSettings`."""
    return LlmSettings(
        enabled=enabled and not offline,
        provider=_resolve_provider(provider),
        base_url=_llm_value(base_url, _BASE_URL_ENV),
        api_key=_llm_value(api_key, _API_KEY_ENV),
        model=_llm_value(model, _MODEL_ENV),
        prompt=prompt,
        pdf_vision=pdf_vision,
        pdf_vision_max_pages=pdf_vision_max_pages,
    )


def _build_config(
    output_fmt: str,
    enhanced_md: bool,
    deep_first: bool,
    allow_fallback: bool,
    chunking: bool,
    chunk_strategy: str,
    chunk_size: int,
    chunk_overlap: int,
    chunk_max_size: int,
    offline: bool,
    llm_enabled: bool,
    llm_base_url: str,
    llm_api_key: str,
    llm_model: str,
    llm_prompt: str,
    llm_provider: str = "",
    pdf_vision: bool = False,
    pdf_vision_max_pages: int = 50,
    encoding: str = "",
    no_clean: bool = False,
    word_legacy_md: bool = False,
    merge_fill: str = "text",
    excel_zero_pad: bool = False,
) -> OmniDocConfig:
    cfg = OmniDocConfig(
        output_fmt=output_fmt,
        enhanced_md=enhanced_md,
        word_legacy_md=word_legacy_md,
        merge_fill=merge_fill,
        excel_zero_pad=excel_zero_pad,
        deep_first=deep_first,
        allow_fallback=allow_fallback,
        offline_mode=offline,
    )
    cfg.chunking.enabled = chunking
    cfg.chunking.strategy = chunk_strategy
    cfg.chunking.chunk_size = chunk_size
    cfg.chunking.chunk_overlap = chunk_overlap
    cfg.chunking.max_chunk_size = chunk_max_size
    cfg.llm = _resolve_llm(
        llm_enabled, llm_base_url, llm_api_key, llm_model, llm_prompt, offline, llm_provider,
        pdf_vision, pdf_vision_max_pages,
    )
    cfg.markitdown.charset = (encoding or "").strip()
    cfg.cleaning.enabled = not no_clean
    return cfg


_OUTPUT_FMTS = ("md", "html", "json")


def _normalize_output_fmt(value: str) -> str | None:
    """Case-insensitive ``-f`` value, or None when it is not supported."""
    fmt = (value or "").strip().lower()
    return fmt if fmt in _OUTPUT_FMTS else None


def _unique_cli_name(stem: str, ext: str, used: set[str]) -> str:
    """Return ``f"{stem}.{ext}"`` unique within the batch.

    The numeric suffix lands on the stem (``report_1.chunks.jsonl``), since
    ``ext`` (e.g. ``chunks.jsonl``) may itself contain dots and must stay
    intact. ``used`` holds :func:`output_name_key` keys, so names that differ
    only by case (or Unicode normalisation) count as a collision.
    """
    from omnidoc.core.document import output_name_key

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


def _folder_result(source: str):
    """ERROR result for a source that is a folder (folders are not supported)."""
    from omnidoc.core.document import ConversionStatus, DocumentResult

    result = DocumentResult(source=source, status=ConversionStatus.ERROR)
    result.add_error(f"{source} 是文件夹，暂不支持，请拖入文件")
    return result


def _render(result, show_chunks: bool) -> str:
    """Human-readable rendering of a single :class:`DocumentResult`."""
    title = f"━━━ {result.source} "
    lines = [title + "━" * max(2, 44 - len(title))]
    status = result.status.value
    if result.fallback_used:
        status += "（已降级）"
    chunk_info = f" · 分块={len(result.chunks)}" if result.chunks else ""
    lines.append(f"引擎={result.engine} · 状态={status}{chunk_info} · 耗时={result.elapsed:.2f}s")
    for w in result.warnings:
        lines.append(f"⚠️ {w}")
    for e in result.errors:
        lines.append(f"❌ {e}")
    lines.append("")
    lines.append(result.markdown or "（无内容）")
    if show_chunks and result.chunks:
        lines.append("")
        lines.append(f"── 分块（{len(result.chunks)}）──")
        for i, c in enumerate(result.chunks, 1):
            preview = c.text[:200].replace("\n", " ")
            lines.append(f"[{i}] {preview}")
    return "\n".join(lines)


# ── app assembly (only when typer is available) ──────────────────

if typer is not None:
    app = typer.Typer(
        name="omnidoc",
        help="OmniDoc Pro — 本地文档预处理工作台（RAG 友好的 Markdown / 分块）",
        no_args_is_help=True,
        # typer < 0.12 defaults to True and would print every local (the API
        # key included) on an uncaught exception.
        pretty_exceptions_show_locals=False,
    )

    def cmd_convert(
        sources: list[str] = typer.Argument(..., help="文档路径或 URL（可传多个）"),
        output_fmt: str = typer.Option("md", "-f", "--output-fmt", help="输出格式 md/html/json（html/json 仅对 Word/Excel 生效，其他格式按 Markdown 输出）"),
        enhanced_md: bool = typer.Option(
            False, "--enhanced-md",
            help="Markdown 经 HTML 构建器增强（Excel 合并单元格填值、.doc 包代码块；Word 默认已走此路径）",
        ),
        merge_fill: str = typer.Option(
            "text", "--merge-fill",
            help="Markdown 表格中被合并覆盖的单元格：text 填入文本、数字只留在首格（默认）；all 全部填入；none 留空；Excel 需同时加 --enhanced-md",
        ),
        excel_zero_pad: bool = typer.Option(
            False, "--excel-zero-pad",
            help="Excel：纯零数字格式（如 000000）按显示值补零，保留款号/物料号的前导零",
        ),
        word_legacy_md: bool = typer.Option(
            False, "--word-legacy-md",
            help="Word 使用旧版 Markdown（表格拆成逐格段落）；与 --enhanced-md 同用时以 --enhanced-md 为准",
        ),
        no_deep_first: bool = typer.Option(False, "--no-deep-first", help="关闭 Word/Excel 深度优先"),
        no_fallback: bool = typer.Option(False, "--no-fallback", help="关闭深度引擎失败时降级到 MarkItDown"),
        chunk: bool = typer.Option(False, "--chunk", help="启用 RAG 分块"),
        chunk_strategy: str = typer.Option("fixed", "--chunk-strategy", help="fixed/sentence/markdown/token"),
        chunk_size: int = typer.Option(512, "--chunk-size", help="分块大小（fixed/sentence 为字符，token 为 token 数）"),
        chunk_overlap: int = typer.Option(64, "--chunk-overlap", help="分块重叠（fixed/sentence 为字符，token 为 token 数）"),
        chunk_max_size: int = typer.Option(0, "--chunk-max-size", help="markdown 策略下单子树最大字符数，0=不切分"),
        offline: bool = typer.Option(False, "--offline", help="离线模式：跳过 LLM 增强（网页抓取与音频转写仍会联网）"),
        llm: bool = typer.Option(False, "--llm", help="启用 LLM 图像描述"),
        llm_base_url: str = typer.Option("", "--llm-base-url", help="LLM Base URL（或 env OMNIDOC_LLM_BASE_URL）"),
        llm_provider: str = typer.Option(
            "", "--llm-provider",
            help="LLM 提供商 openai/ollama（或 env OMNIDOC_LLM_PROVIDER；都未设置时为 openai）",
        ),
        llm_api_key: str = typer.Option("", "--llm-api-key", help="LLM API Key（或 env OMNIDOC_LLM_API_KEY）"),
        llm_model: str = typer.Option("", "--llm-model", help="LLM 模型名（或 env OMNIDOC_LLM_MODEL）"),
        llm_prompt: str = typer.Option("", "--llm-prompt", help="自定义图像描述 Prompt"),
        pdf_vision: bool = typer.Option(
            False, "--pdf-vision",
            help="用视觉模型转写 PDF 中没有文字层的页（扫描件）；需同时启用 --llm，并安装 vision 可选依赖",
        ),
        pdf_vision_max_pages: int = typer.Option(50, "--pdf-vision-max-pages", help="单个 PDF 最多转写的页数（小于 1 按 1 处理）"),
        encoding: str = typer.Option(
            "", "--encoding",
            help="文本文件（.csv/.txt/.md/.html 等）的编码，如 gbk；留空则自动识别（很短的非 UTF-8 文件可能识别错）",
        ),
        no_clean: bool = typer.Option(
            False, "--no-clean",
            help="关闭默认清洗（去页码、去连续重复行、合并空行、规整空格），原样保留内容；适合发票、对账单等",
        ),
        output_dir: str = typer.Option("", "--output-dir", help="结果文件落地目录（深度引擎写盘）"),
        export_chunks: bool = typer.Option(False, "--export-chunks", help="把分块结果导出为 JSONL 文件"),
        json_out: bool = typer.Option(False, "--json", help="以 JSON 输出全部结果"),
        show_chunks: bool = typer.Option(False, "--show-chunks", help="同时打印分块内容"),
        strict: bool = typer.Option(
            False, "--strict", help="批量时只要有来源失败就以退出码 3 结束（默认仅全部失败才返回 1）"
        ),
    ) -> None:
        """把一组文档 / URL 转成 RAG 友好的 Markdown（可选分块 + LLM 图像增强）。

        退出码：0 至少一个成功；1 全部失败；2 参数错误；3 部分失败（仅 --strict）。
        """
        fmt = _normalize_output_fmt(output_fmt)
        if fmt is None:
            typer.echo(f"❌ 不支持的输出格式：{output_fmt}（可选 {'/'.join(_OUTPUT_FMTS)}）")
            raise typer.Exit(code=2)
        if merge_fill.strip().lower() not in ("text", "all", "none"):
            typer.echo(f"❌ --merge-fill 只能是 text / all / none：{merge_fill}")
            raise typer.Exit(code=2)
        cfg = _build_config(
            fmt, enhanced_md, not no_deep_first, not no_fallback,
            chunk, chunk_strategy, chunk_size, chunk_overlap, chunk_max_size,
            offline, llm, llm_base_url, llm_api_key, llm_model, llm_prompt, llm_provider,
            pdf_vision, pdf_vision_max_pages, encoding, no_clean,
            word_legacy_md, merge_fill.strip().lower(),
            excel_zero_pad,
        )
        if pdf_vision and not llm and not offline:
            typer.echo("❌ --pdf-vision 需要同时启用 --llm 并配置模型")
            raise typer.Exit(code=2)
        # Only validate the provider when LLM enrichment is actually on, so a
        # stray OMNIDOC_LLM_PROVIDER never breaks a plain convert.
        provider_issue = _provider_issue(cfg.llm.provider) if cfg.llm.enabled else None
        if provider_issue:
            typer.echo(f"❌ {provider_issue}")
            raise typer.Exit(code=2)
        issues = cfg.chunking.validate_issues()
        if issues:
            typer.echo(f"❌ 分块参数校验失败：{'；'.join(issues)}")
            raise typer.Exit(code=2)
        encoding_issue = cfg.markitdown.charset_issue()
        if encoding_issue:
            typer.echo(f"❌ {encoding_issue}（--encoding）")
            raise typer.Exit(code=2)
        if output_dir:
            cfg.output_dir = output_dir
            try:
                os.makedirs(output_dir, exist_ok=True)
            except OSError as e:
                typer.echo(f"❌ 无法创建输出目录 {output_dir}：{e}（--output-dir）")
                raise typer.Exit(code=2)
        # A folder (e.g. dropped on the exe) is not converted: it gets its own
        # error result, like a missing file, and counts as failed. Order kept.
        dirs = [os.path.isdir(s) for s in sources]
        converted = iter(
            get_controller().convert_batch([s for s, d in zip(sources, dirs) if not d], cfg)
        )
        results = [_folder_result(s) if d else next(converted) for s, d in zip(sources, dirs)]
        if export_chunks and not chunk:
            typer.echo("⚠️ --export-chunks 需要同时启用 --chunk，未导出分块", err=True)
        if export_chunks:
            from omnidoc.core.document import export_chunks_jsonl, output_name_key, safe_download_stem

            used: set[str] = set()
            export_failed = False
            for r in results:
                if not r.chunks:
                    continue
                for p in r.output_paths:
                    used.add(output_name_key(os.path.basename(p)))
                path = os.path.join(
                    output_dir or ".",
                    _unique_cli_name(safe_download_stem(r.source), "chunks.jsonl", used),
                )
                try:
                    export_chunks_jsonl(r, path)
                except OSError as e:
                    export_failed = True
                    typer.echo(f"❌ 分块导出失败 {path}：{e}", err=True)
                    continue
                # Route the human-facing progress note to stderr so that, when
                # --json is also requested, stdout stays a pure JSON stream that
                # downstream `json.loads(sys.stdin)` can consume.
                typer.echo(f"已导出分块：{path}", err=True)
        if json_out:
            typer.echo(json.dumps([r.to_dict() for r in results], ensure_ascii=False, indent=2))
        else:
            for i, r in enumerate(results):
                if i:
                    typer.echo("")
                typer.echo(_render(r, show_chunks))
        if export_chunks and export_failed:
            raise typer.Exit(code=1)
        failed = sum(1 for r in results if not r.success)
        if failed == len(results):
            raise typer.Exit(code=1)
        if failed and strict:
            # Opt-in: by default one success keeps the exit code 0 (see the
            # 0.3.16 notes). stderr keeps --json stdout a pure JSON stream.
            typer.echo(f"⚠️ {failed}/{len(results)} 个来源转换失败（--strict，退出码 3）", err=True)
            raise typer.Exit(code=3)

    def cmd_test_llm(
        base_url: str = typer.Option("", "--base-url", help="LLM Base URL（或 env OMNIDOC_LLM_BASE_URL）"),
        provider: str = typer.Option(
            "", "--provider",
            help="LLM 提供商 openai/ollama（或 env OMNIDOC_LLM_PROVIDER；都未设置时为 openai）",
        ),
        api_key: str = typer.Option("", "--api-key", help="LLM API Key（或 env OMNIDOC_LLM_API_KEY）"),
        model: str = typer.Option("", "--model", help="LLM 模型名（或 env OMNIDOC_LLM_MODEL）"),
        timeout: float = typer.Option(30.0, "--timeout", help="单次请求超时（秒）；失败会自动重试最多 2 次，总耗时可能约为 3 倍"),
    ) -> None:
        """探测 LLM 端点连通性（最小 chat 请求），打印结果。"""
        resolved_provider = _resolve_provider(provider)
        provider_issue = _provider_issue(resolved_provider)
        if provider_issue:
            typer.echo(f"❌ {provider_issue}")
            raise typer.Exit(code=2)
        status = test_llm_connection(
            {
                "enabled": True,
                "provider": resolved_provider,
                "base_url": _llm_value(base_url, _BASE_URL_ENV),
                "api_key": _llm_value(api_key, _API_KEY_ENV),
                "model": _llm_value(model, _MODEL_ENV),
                "timeout": timeout,
            }
        )
        typer.echo(status)
        if not status.startswith("✅"):
            raise typer.Exit(code=1)

    def cmd_webui(
        port: int = typer.Option(7860, "--port", help="WebUI 端口"),
        share: bool = typer.Option(False, "--share", help="创建 gradio 公开隧道"),
    ) -> None:
        """启动 Gradio WebUI（薄壳，仅调用 build_app / controller）。"""
        try:
            from omnidoc.ui.webui import build_app, launch_app
        except ImportError:
            typer.echo("未检测到 Gradio。请安装 GUI 依赖：pip install 'omnidoc-pro[gui]'")
            raise typer.Exit(code=1)
        try:
            from omnidoc.ui.webui import _cleanup_stale_tempdirs
            _cleanup_stale_tempdirs()
        except Exception:
            pass
        blocks = build_app()
        typer.echo(f"启动 OmniDoc Pro WebUI：http://127.0.0.1:{port}/")
        launch_app(blocks, server_name="127.0.0.1", server_port=port, share=share)

    app.command("convert")(cmd_convert)
    app.command("test-llm")(cmd_test_llm)
    app.command("webui")(cmd_webui)
else:
    app = None  # type: ignore[assignment]


_SUBCOMMANDS = ("convert", "test-llm", "webui")


def _inject_convert(argv: list[str]) -> bool:
    """Drag-and-drop support: ``omnidoc <existing path> ...`` → ``omnidoc convert ...``.

    ``argv`` is ``sys.argv`` and is edited in place. A known subcommand or an
    option (``-...``) is never rewritten, even when a file of that name exists;
    only an existing path as the first argument is. Only files are converted:
    ``convert`` reports a folder as an unsupported, failed item. Returns True
    when ``convert`` was inserted.
    """
    if len(argv) < 2:
        return False
    first = argv[1]
    if first in _SUBCOMMANDS or first.startswith("-"):
        return False
    if not os.path.exists(first):
        return False
    argv.insert(1, "convert")
    return True


def _should_pause(inserted: bool, no_args: bool) -> bool:
    """Keep the console open for a frozen Windows exe started by double-click
    (no args) or by dropping files on it — never for a normal Python install."""
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32" and (inserted or no_args)


def _pause_before_exit() -> None:
    try:
        input("按回车键退出…")
    except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
        pass


def main() -> None:
    """Console-script entry point (``omnidoc`` → ``omnidoc.ui.cli:main``)."""
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    if app is None:
        print("未检测到 Typer。请安装 CLI 依赖：pip install 'omnidoc-pro[cli]'")
        raise SystemExit(1)
    no_args = len(sys.argv) < 2
    inserted = _inject_convert(sys.argv)
    pause = _should_pause(inserted, no_args)
    try:
        app()
    finally:
        if pause:
            _pause_before_exit()


if __name__ == "__main__":
    main()
