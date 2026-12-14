"""v0.3.10 regressions: real urllib3 responses, fenced headings, running loop, URL format."""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

import pytest

urllib3 = pytest.importorskip("urllib3")

from omnidoc.ai import llm_service  # noqa: E402
from omnidoc.engines import markitdown_engine  # noqa: E402
from omnidoc.processors.chunkers import MarkdownChunker  # noqa: E402


def _real_resp(status, headers=None, body=b""):
    """A genuine urllib3 HTTPResponse (no requests-style helpers)."""
    return urllib3.response.HTTPResponse(
        body=body, headers=headers or {}, status=status, preload_content=True
    )


class TestFetchWithRealUrllib3Response(unittest.TestCase):
    def _patch_public_ip(self):
        return mock.patch.object(
            markitdown_engine,
            "_resolve_ip",
            lambda _url: [markitdown_engine.ipaddress.ip_address("93.184.216.34")],
        )

    def test_200_is_returned(self):
        with self._patch_public_ip(), mock.patch.object(
            markitdown_engine,
            "_fetch_via_ip",
            lambda url, ip, t: _real_resp(200, {"Content-Type": "text/html"}, b"<p>ok</p>"),
        ):
            self.assertEqual(markitdown_engine._fetch_safe_html("http://93.184.216.34/"), "<p>ok</p>")

    def test_redirect_is_followed(self):
        def _fetch(url, ip, t):
            if url.endswith("/a"):
                return _real_resp(301, {"Location": "/b"})
            return _real_resp(200, {"Content-Type": "text/html"}, b"final")

        with self._patch_public_ip(), mock.patch.object(markitdown_engine, "_fetch_via_ip", _fetch):
            self.assertEqual(markitdown_engine._fetch_safe_html("http://93.184.216.34/a"), "final")

    def test_http_error_raises_valueerror(self):
        with self._patch_public_ip(), mock.patch.object(
            markitdown_engine, "_fetch_via_ip", lambda url, ip, t: _real_resp(404)
        ):
            with self.assertRaises(ValueError):
                markitdown_engine._fetch_safe_html("http://93.184.216.34/missing")


class TestMarkdownChunkerIgnoresFencedHashes(unittest.TestCase):
    def test_comment_in_code_block_is_not_a_heading(self):
        md = "# Title\n\nIntro.\n\n```bash\n# install deps\npip install x\n```\n\n## Next\nbody"
        chunks = MarkdownChunker().chunk(md, {})
        self.assertEqual([c.metadata["header"] for c in chunks], ["Title", "Next"])
        self.assertIn("```bash\n# install deps\npip install x\n```", chunks[0].text)
        for c in chunks:
            self.assertEqual(md[c.start_index : c.end_index], c.text)

    def test_unclosed_fence_runs_to_end(self):
        md = "# A\n\n~~~\n# not a heading\n"
        chunks = MarkdownChunker().chunk(md, {})
        self.assertEqual([c.metadata["header"] for c in chunks], ["A"])


class TestRunBoundedInsideRunningLoop(unittest.TestCase):
    def test_works_inside_event_loop(self):
        async def _inside():
            with mock.patch.object(llm_service, "_describe_one", lambda _c, _llm, _u: "desc"):
                return llm_service._run_bounded(object(), {}, [("![](a.png)", "a.png")])

        descs, failures = asyncio.run(_inside())
        self.assertEqual((descs, failures), (["desc"], []))


class TestUrlSourceFormat(unittest.TestCase):
    def test_tld_is_not_a_format(self):
        f = markitdown_engine._source_format
        self.assertEqual(f("https://example.com"), "url")
        self.assertEqual(f("https://example.com/"), "url")
        self.assertEqual(f("https://example.com/page.html"), "html")
        self.assertEqual(f("https://example.com/a.pdf?x=1"), "pdf")
        self.assertEqual(f("report.docx"), "docx")


if __name__ == "__main__":
    unittest.main()
