"""Regression tests for the v0.3.13 fixes.

1. URL sources: the LLM enhancer never reads local files a web page points at.
2. WebUI: the status line shows ``r.errors`` (the reason a conversion failed).
3. PDF vision metadata lives on ``DocumentResult.metadata``: exported by
   ``to_dict`` and not copied into every chunk.
"""

from __future__ import annotations

import pytest

from omnidoc.ai import llm_service
from omnidoc.core.document import ConversionStatus, Document, DocumentResult

LLM = {"enabled": True, "base_url": "http://llm", "api_key": "k", "model": "m"}


def _run(source: str, markdown: str, monkeypatch) -> tuple[DocumentResult, list[str]]:
    seen: list[str] = []

    def fake_describe(client, llm, url):
        seen.append(url)
        return f"desc of {url}"

    monkeypatch.setattr(llm_service, "build_client", lambda llm: object())
    monkeypatch.setattr(llm_service, "_describe_one", fake_describe)
    res = DocumentResult(source=source, markdown=markdown, document=Document(text=markdown))
    return llm_service.LlmEnhancer().enhance(res, {"llm": LLM}), seen


class TestUrlSourceLocalImages:
    def test_url_source_skips_local_paths(self, tmp_path, monkeypatch):
        secret = tmp_path / "secret.png"
        secret.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
        md = f"![]({secret}) ![](https://cdn.example.com/a.png) ![](data:image/png;base64,AAAA)"
        res, seen = _run("https://example.com/page", md, monkeypatch)
        assert str(secret) not in seen
        assert seen == ["https://cdn.example.com/a.png", "data:image/png;base64,AAAA"]
        # descriptions stay aligned: the local ref gets none, the others theirs
        assert f"![]({secret})\n\n>" not in res.markdown
        assert "desc of https://cdn.example.com/a.png" in res.markdown
        assert "desc of data:image/png;base64,AAAA" in res.markdown

    def test_url_source_only_local_refs_is_noop(self, tmp_path, monkeypatch):
        md = f"![]({tmp_path / 'x.png'})"
        res, seen = _run("http://example.com/", md, monkeypatch)
        assert seen == [] and res.markdown == md and not res.warnings

    def test_local_source_still_inlines_local_images(self, tmp_path, monkeypatch):
        img = tmp_path / "pic.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
        res, seen = _run(str(tmp_path / "doc.md"), f"![]({img})", monkeypatch)
        assert seen == [str(img)]
        assert f"desc of {img}" in res.markdown


class TestWebuiShowsErrors:
    def test_status_line_includes_errors(self, monkeypatch):
        webui = pytest.importorskip("omnidoc.ui.webui")
        failed = DocumentResult(source="scan.pdf", engine="markitdown", status=ConversionStatus.ERROR)
        failed.add_error("转换结果为空：引擎未能解析该文件")

        class _Ctl:
            def convert_batch(self, sources, cfg):
                return [failed]

        import omnidoc

        monkeypatch.setattr(omnidoc, "get_controller", lambda: _Ctl())
        _, status, _, _ = webui._on_convert(
            ["scan.pdf"], "", "md", False, True, True, False, "fixed", 512, 64, 0,
            False, False, "", "", "", "",
        )
        assert "状态=error" in status and "❌ 转换结果为空：引擎未能解析该文件" in status


class TestPdfVisionMetadataPlacement:
    def test_metadata_on_result_not_chunks(self, tmp_path, monkeypatch):
        pytest.importorskip("pypdfium2")
        pytest.importorskip("markitdown")
        from omnidoc import get_controller
        from omnidoc.ai import pdf_vision
        from omnidoc.core.config import OmniDocConfig
        from tests.test_pdf_vision import _build_pdf

        path = _build_pdf(tmp_path / "m.pdf", [("text", "Real text layer page one here."), ("scan", "S")])
        monkeypatch.setattr(pdf_vision, "_transcribe_one", lambda c, llm, u: "Transcribed page two text, long enough.")
        monkeypatch.setattr(pdf_vision, "build_client", lambda llm: object())
        cfg = OmniDocConfig()
        cfg.llm.enabled = cfg.llm.pdf_vision = True
        cfg.llm.base_url, cfg.llm.api_key, cfg.llm.model = "http://x", "k", "m"
        cfg.chunking.enabled = True
        cfg.chunking.chunk_size, cfg.chunking.chunk_overlap = 40, 0
        res = get_controller().convert(path, cfg)
        payload = res.to_dict()
        assert payload["metadata"]["pdf_vision"]["pages_transcribed"] == [2]
        assert res.chunks
        for c in payload["chunks"]:
            assert "pdf_vision" not in c["metadata"]
            assert all(not isinstance(v, (dict, list)) for v in c["metadata"].values())
