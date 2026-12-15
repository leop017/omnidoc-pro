"""MarkItDown >= 0.1.10 resource limits (PDF / archive) wired through OmniDoc."""

from __future__ import annotations

import zipfile

import pytest

markitdown = pytest.importorskip("markitdown")
if not hasattr(markitdown, "PdfLimits"):  # pragma: no cover - older MarkItDown
    pytest.skip("MarkItDown < 0.1.10", allow_module_level=True)

from omnidoc import get_controller  # noqa: E402
from omnidoc.core.config import MarkItDownSettings, OmniDocConfig  # noqa: E402
from omnidoc.engines.markitdown_engine import _build_limit_kwargs  # noqa: E402


def _bomb(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", "A" * (5 * 1024 * 1024))  # ratio far above 100
    return str(path)


def _cfg(**limits) -> OmniDocConfig:
    cfg = OmniDocConfig()
    cfg.markitdown = MarkItDownSettings(**limits)
    return cfg


def test_defaults_pass_no_limit_kwargs():
    assert _build_limit_kwargs({}) == {}
    assert _build_limit_kwargs(OmniDocConfig().to_engine_kwargs()["markitdown"]) == {}


def test_overrides_build_limit_objects():
    kw = _build_limit_kwargs({"pdf_limits": {"max_input_bytes": 10}, "archive_limits": {"max_entries": 5}})
    assert kw["pdf_limits"].max_input_bytes == 10
    assert kw["pdf_limits"].max_total_chars == markitdown.PdfLimits().max_total_chars
    assert kw["archive_limits"].max_entries == 5


def test_archive_bomb_is_a_readable_error_without_fallback(tmp_path):
    res = get_controller().convert(_bomb(tmp_path / "bomb.zip"), OmniDocConfig())
    assert res.status.value == "error" and not res.fallback_used
    assert res.errors and "超出 MarkItDown 资源上限" in res.errors[0]
    assert "markitdown.archive_limits" in res.errors[0]


def test_archive_limit_can_be_raised(tmp_path):
    res = get_controller().convert(
        _bomb(tmp_path / "bomb.zip"), _cfg(archive_limits={"max_compression_ratio": 10000})
    )
    assert res.status.value == "ok"


def test_ordinary_zip_still_converts(tmp_path):
    p = tmp_path / "ok.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("note.txt", "hello limits")
    res = get_controller().convert(str(p), OmniDocConfig())
    assert res.status.value == "ok" and "hello limits" in res.markdown


def test_pdf_input_limit(tmp_path):
    pytest.importorskip("pypdfium2")
    from tests.test_pdf_vision import _build_pdf

    path = _build_pdf(tmp_path / "t.pdf", [("text", "Some real text layer content.")])
    ok = get_controller().convert(path, OmniDocConfig())
    assert ok.status.value == "ok"
    res = get_controller().convert(path, _cfg(pdf_limits={"max_input_bytes": 100}))
    assert res.status.value == "error"
    assert "PDF input byte limit exceeded" in res.errors[0]


def test_invalid_limits_reported():
    assert _cfg(pdf_limits={"max_input_bytes": -1}).markitdown.validate_issues()
    assert _cfg(archive_limits={"nope": 1}).markitdown.validate_issues()
    assert MarkItDownSettings().validate_issues() == []


def test_invalid_limits_fail_the_conversion_softly(tmp_path):
    p = tmp_path / "ok.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("n.txt", "x")
    res = get_controller().convert(str(p), _cfg(pdf_limits={"max_input_bytes": 0}))
    assert res.status.value == "error" and "max_input_bytes" in res.errors[0]


class _FakeStreamResp:
    def __init__(self, chunks, headers=None):
        self._chunks, self.headers = chunks, headers or {}
        self.status, self.released = 200, False

    def stream(self, amt, decode_content=True):
        yield from self._chunks

    def release_conn(self):
        self.released = True


class TestFetchBodyCap:
    def test_small_body_is_returned(self):
        from omnidoc.engines.markitdown_engine import _read_capped

        assert _read_capped(_FakeStreamResp([b"<html>", b"ok</html>"]), limit=100) == b"<html>ok</html>"

    def test_streamed_body_over_limit_is_refused(self):
        from omnidoc.engines.markitdown_engine import _read_capped

        with pytest.raises(ValueError, match="上限"):
            _read_capped(_FakeStreamResp([b"x" * 60, b"x" * 60]), limit=100)

    def test_declared_length_over_limit_is_refused_before_reading(self):
        from omnidoc.engines.markitdown_engine import _read_capped

        resp = _FakeStreamResp([], headers={"Content-Length": "101"})
        with pytest.raises(ValueError, match="上限"):
            _read_capped(resp, limit=100)

    def test_gzip_bomb_is_capped_after_decoding(self, monkeypatch):
        import gzip
        import io

        import urllib3

        from omnidoc.engines import markitdown_engine as me

        raw = gzip.compress(b"A" * (3 * 1024 * 1024))
        monkeypatch.setattr(me, "_MAX_FETCH_BYTES", 1024 * 1024)
        resp = urllib3.HTTPResponse(
            body=io.BytesIO(raw), headers={"Content-Encoding": "gzip"}, status=200, preload_content=False
        )
        assert len(raw) < 1024 * 1024
        with pytest.raises(ValueError, match="1 MB 上限"):
            me._read_capped(resp)

    def test_fetch_via_ip_returns_status_headers_data(self, monkeypatch):
        import io

        import urllib3

        from omnidoc.engines import markitdown_engine as me

        def fake_urlopen(self, method, url, **kw):
            assert kw["preload_content"] is False
            return urllib3.HTTPResponse(
                body=io.BytesIO(b"<p>hi</p>"), headers={"Content-Type": "text/html"}, status=200,
                preload_content=False,
            )

        monkeypatch.setattr(urllib3.HTTPConnectionPool, "urlopen", fake_urlopen)
        resp = me._fetch_via_ip("http://example.com/x", "93.184.216.34", 5)
        assert resp.status == 200 and resp.data == b"<p>hi</p>"
        assert resp.headers.get("Content-Type") == "text/html"
