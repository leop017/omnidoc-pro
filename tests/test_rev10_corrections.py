import time

from omnidoc.core.document import Document, DocumentResult
from omnidoc.processors.chunkers.markdown import _CLOSING_HASHES_RE
from omnidoc.processors.pipeline import ProcessingPipeline


def test_closing_hashes_regex_linear_on_long_space_run():
    s = "a" + " " * 50000 + "b"
    t = time.perf_counter()
    assert _CLOSING_HASHES_RE.sub("", s) == s
    assert time.perf_counter() - t < 1.0
    assert _CLOSING_HASHES_RE.sub("", "foo  ##") == "foo"
    assert _CLOSING_HASHES_RE.sub("", "C#") == "C#"


def test_enhancer_returning_none_is_ignored_when_chunking_off():
    class NoneEnhancer:
        def enhance(self, result, config):
            return None

    r = DocumentResult(source="a.md", source_format="md", engine="markitdown")
    r.markdown = "# T\n\nbody"
    r.document = Document(text=r.markdown)
    out = ProcessingPipeline(enhancer=NoneEnhancer()).run(r, {"llm": {"enabled": True}})
    assert out is r


def test_fetch_via_ip_keeps_trailing_semicolon(monkeypatch):
    import urllib3

    from omnidoc.engines import markitdown_engine as me

    seen = {}

    class FakePool:
        def __init__(self, *a, **k):
            pass

        def urlopen(self, method, target, **k):
            seen["target"] = target
            raise RuntimeError("stop")

        def close(self):
            pass

    monkeypatch.setattr(urllib3, "HTTPConnectionPool", FakePool)
    for url, want in [("http://h/p;", "/p;"), ("http://h/p;s=1?q", "/p;s=1?q"), ("http://h", "/")]:
        try:
            me._fetch_via_ip(url, "1.2.3.4", 1)
        except RuntimeError:
            pass
        assert seen["target"] == want
