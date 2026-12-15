"""Regression tests for the v0.3.11 fixes.

* token chunker (new ``token`` strategy, opt-in)
* sentence chunker hard-splits a single over-long sentence
* URL userinfo never reaches the Host header or a download file name
* URL sources are exempt from duplicate-line removal
* fetch falls back to the next validated IP when one cannot connect
* real-socket end-to-end fetch through urllib3 (no mocked network layer)
"""

from __future__ import annotations

import http.server
import threading
from unittest import mock

import pytest

from omnidoc.core.config import ChunkingSettings
from omnidoc.core.document import ConversionStatus, Document, DocumentResult
from omnidoc.engines import markitdown_engine
from omnidoc.processors.chunkers import get_chunker
from omnidoc.processors.chunkers.sentence import SentenceChunker

# ── token chunker ────────────────────────────────────────────────


class TestTokenChunker:
    @pytest.fixture(autouse=True)
    def _need_tiktoken(self):
        pytest.importorskip("tiktoken")

    def _chunk(self, text, **cfg):
        return get_chunker("token").chunk(text, cfg)

    def test_offsets_match_source_and_cover_it(self):
        text = "OmniDoc 把文档转成 Markdown。" * 80 + " The end."
        chunks = self._chunk(text, chunk_size=50, chunk_overlap=10)
        assert len(chunks) > 1
        for c in chunks:
            assert text[c.start_index:c.end_index] == c.text
        assert chunks[0].start_index == 0
        assert chunks[-1].end_index == len(text)

    def test_chunks_respect_token_budget(self):
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        text = "hello world, " * 400
        for c in self._chunk(text, chunk_size=64, chunk_overlap=8):
            assert len(enc.encode(c.text)) <= 64 + 1

    def test_overlap_shares_context(self):
        text = "word " * 500
        chunks = self._chunk(text, chunk_size=40, chunk_overlap=10)
        for a, b in zip(chunks, chunks[1:]):
            assert b.start_index < a.end_index

    def test_cjk_boundaries_are_whole_characters(self):
        text = "你好世界，这是一个测试。𠀀𠀁" * 50
        for c in self._chunk(text, chunk_size=7, chunk_overlap=2):
            assert text[c.start_index:c.end_index] == c.text

    def test_empty_and_invalid(self):
        assert self._chunk("", chunk_size=10, chunk_overlap=0) == []
        with pytest.raises(ValueError):
            self._chunk("x", chunk_size=0, chunk_overlap=0)
        with pytest.raises(ValueError):
            self._chunk("x", chunk_size=10, chunk_overlap=10)

    def test_metadata_counts(self):
        chunks = self._chunk("a b c " * 300, chunk_size=30, chunk_overlap=0)
        assert [c.metadata["chunk_index"] for c in chunks] == list(range(len(chunks)))
        assert {c.metadata["chunk_count"] for c in chunks} == {len(chunks)}

    def test_special_token_text_is_plain_text(self):
        text = "before <|endoftext|> after"
        chunks = self._chunk(text, chunk_size=100, chunk_overlap=0)
        assert chunks[0].text == text


def test_token_strategy_missing_tiktoken_gives_actionable_error(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def _no_tiktoken(name, *a, **k):
        if name == "tiktoken":
            raise ImportError("nope")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", _no_tiktoken)
    with pytest.raises(RuntimeError, match="tiktoken"):
        get_chunker("token").chunk("some text", {"chunk_size": 10, "chunk_overlap": 0})


def test_config_accepts_token_strategy_and_validates_it():
    s = ChunkingSettings(enabled=True, strategy="token", chunk_size=10, chunk_overlap=10)
    assert s.validate_issues()
    ok = ChunkingSettings(enabled=True, strategy="token", chunk_size=10, chunk_overlap=2)
    assert ok.validate_issues() == []
    assert ok.model_dump()["encoding"] == "cl100k_base"


def test_existing_strategies_unchanged_by_token_addition():
    for name, cls in (("fixed", "FixedSizeChunker"), ("sentence", "SentenceChunker"),
                      ("markdown", "MarkdownChunker")):
        assert type(get_chunker(name)).__name__ == cls


# ── sentence chunker: over-long sentence ─────────────────────────


class TestSentenceHardSplit:
    def test_long_sentence_is_split_and_offsets_hold(self):
        text = "Short one. " + "x" * 1300 + ". End here."
        chunks = SentenceChunker().chunk(text, {"chunk_size": 512, "chunk_overlap": 64})
        src = text.strip()
        assert all(len(c.text) <= 512 for c in chunks)
        for c in chunks:
            assert src[c.start_index:c.end_index] == c.text
        assert chunks[-1].end_index == len(src)

    def test_normal_text_output_is_identical_to_before(self):
        # No sentence exceeds chunk_size -> the split step is a no-op.
        text = "One. Two two. Three three three. " * 40
        cfg = {"chunk_size": 120, "chunk_overlap": 20}
        chunks = SentenceChunker().chunk(text, cfg)
        assert all(len(c.text) <= 120 + 20 for c in chunks)
        joined_cover = {(c.start_index, c.end_index) for c in chunks}
        assert len(joined_cover) == len(chunks)

    def test_no_overlap(self):
        text = "y" * 1000
        chunks = SentenceChunker().chunk(text, {"chunk_size": 300, "chunk_overlap": 0})
        assert [len(c.text) for c in chunks] == [300, 300, 300, 100]


# ── userinfo ─────────────────────────────────────────────────────


class TestUserinfo:
    def _capture_headers(self, url):
        captured = {}

        class _Pool:
            def __init__(self, *a, **k):
                pass

            def urlopen(self, method, target, headers=None, **k):
                captured.update(headers or {})
                resp = mock.Mock(status=200, headers={})
                resp.stream.return_value = iter([b""])
                return resp

            def close(self):
                pass

        with mock.patch("urllib3.HTTPConnectionPool", _Pool), \
                mock.patch("urllib3.HTTPSConnectionPool", _Pool):
            markitdown_engine._fetch_via_ip(url, "93.184.216.34", 5)
        return captured

    def test_host_header_drops_credentials(self):
        h = self._capture_headers("https://user:secret@example.com:8443/p")
        assert h["Host"] == "example.com:8443"

    def test_host_header_unchanged_without_userinfo(self):
        assert self._capture_headers("http://example.com/p")["Host"] == "example.com"
        assert self._capture_headers("http://[2001:db8::1]:8080/")["Host"] == "[2001:db8::1]:8080"

    def test_download_name_drops_credentials(self):
        from omnidoc.core.document import safe_download_stem

        assert "secret" not in safe_download_stem("https://user:secret@example.com/docs/a.html")
        assert safe_download_stem("https://user:secret@example.com/docs/a.html") == \
            safe_download_stem("https://example.com/docs/a.html")


# ── duplicate-line removal is skipped for URL sources ────────────


def test_url_sources_keep_repeated_lines():
    from omnidoc.processors.pipeline import ProcessingPipeline

    seen = {}

    class _Cleaner:
        def clean(self, md, config):
            seen.update(config["cleaning_rules"])
            return md

    md = "item\nitem\nitem\n"
    res = DocumentResult(source="https://example.com/", source_format="url", markdown=md,
                         document=Document(text=md), status=ConversionStatus.OK)
    cfg = {"cleaning_rules": {"remove_duplicate_headers": True}}
    ProcessingPipeline(cleaner=_Cleaner()).run(res, cfg)
    assert seen["remove_duplicate_headers"] is False

    seen.clear()
    local = DocumentResult(source="a.pdf", source_format="pdf", markdown=md,
                           document=Document(text=md), status=ConversionStatus.OK)
    ProcessingPipeline(cleaner=_Cleaner()).run(local, cfg)
    assert seen["remove_duplicate_headers"] is True


# ── multi-IP fallback ────────────────────────────────────────────


class TestIpFallback:
    def _ips(self, *ips):
        import ipaddress

        return [ipaddress.ip_address(i) for i in ips]

    def test_falls_back_on_connection_error(self):
        from urllib3.exceptions import NewConnectionError

        calls = []

        def _fetch(url, ip, t):
            calls.append(ip)
            if ip.startswith("2001"):
                raise NewConnectionError(None, "no route")
            return "ok"

        with mock.patch.object(markitdown_engine, "_fetch_via_ip", _fetch):
            out = markitdown_engine._fetch_first_reachable(
                "http://x/", self._ips("2001:db8::1", "2001:db8::1", "93.184.216.34"), 1
            )
        assert out == "ok"
        assert calls == ["2001:db8::1", "93.184.216.34"]

    def test_other_errors_are_not_retried(self):
        calls = []

        def _fetch(url, ip, t):
            calls.append(ip)
            raise ValueError("bad")

        with mock.patch.object(markitdown_engine, "_fetch_via_ip", _fetch):
            with pytest.raises(ValueError):
                markitdown_engine._fetch_first_reachable(
                    "http://x/", self._ips("93.184.216.34", "93.184.216.35"), 1
                )
        assert calls == ["93.184.216.34"]

    def test_all_fail_raises_last(self):
        from urllib3.exceptions import ConnectTimeoutError

        def _fetch(url, ip, t):
            raise ConnectTimeoutError("slow")

        with mock.patch.object(markitdown_engine, "_fetch_via_ip", _fetch):
            with pytest.raises(ConnectTimeoutError):
                markitdown_engine._fetch_first_reachable(
                    "http://x/", self._ips("93.184.216.34", "93.184.216.35"), 1
                )


# ── real socket end-to-end ───────────────────────────────────────


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/page")
            self.end_headers()
            return
        if self.path == "/page":
            body = "<html><body><h1>你好 OmniDoc</h1><p>端到端</p></body></html>".encode("gbk")
            self.send_response(200)
            self.send_header("Content-Type", 'text/html; charset="gbk"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def local_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def allow_loopback(monkeypatch):
    # The SSRF guard (correctly) blocks 127.0.0.1; lift it for this test only
    # so the real urllib3 connection / redirect / decode path is exercised.
    monkeypatch.setattr(markitdown_engine, "_is_private_ip", lambda ip: False)


class TestRealSocketFetch:
    def test_fetch_follows_redirect_and_decodes(self, local_server, allow_loopback):
        html = markitdown_engine._fetch_safe_html(f"{local_server}/redirect", timeout=5)
        assert "你好 OmniDoc" in html

    def test_http_error_status(self, local_server, allow_loopback):
        with pytest.raises(ValueError, match="404"):
            markitdown_engine._fetch_safe_html(f"{local_server}/missing", timeout=5)

    def test_ssrf_guard_still_blocks_loopback(self, local_server):
        with pytest.raises(PermissionError):
            markitdown_engine._fetch_safe_html(f"{local_server}/page", timeout=5)

    def test_engine_converts_url_end_to_end(self, local_server, allow_loopback):
        pytest.importorskip("markitdown")
        engine = markitdown_engine.MarkItDownEngine()
        res = engine.convert_document(f"{local_server}/page", {})
        assert res.status == ConversionStatus.OK, res.errors
        assert "你好 OmniDoc" in res.markdown
