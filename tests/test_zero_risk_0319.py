"""Regression tests: number escapes, text/plain URLs, non-ASCII redirects, IDN hosts."""
from __future__ import annotations

import http.server
import socketserver
import threading
from unittest import mock

import pytest

import omnidoc.engines.markitdown_engine as me
from omnidoc.engines.deep._utils import unescape_redundant_md


@pytest.mark.parametrize(
    "src, expected",
    [
        (r"5\.00", "5.00"),
        (r"3\.2 条款", "3.2 条款"),
        (r"v1\.2", "v1.2"),
        (r"2026\. x", r"2026\. x"),
        (r"1\) x", r"1\) x"),
        (r"1\.", r"1\."),
        ("12\\.\tx", "12\\.\tx"),
    ],
)
def test_number_escaped_dot(src, expected):
    assert unescape_redundant_md(src) == expected


MD_BODY = "# Title\n\n    code_indent\nliteral <T> tag\nunderscore_var *star*\n"
HTML_DOC = "<!-- badge -->\n<!doctype html><html><body><p>HTML OK</p></body></html>"


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, body=b"", ctype=None, headers=()):
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path
        if p == "/plain":
            self._send(200, MD_BODY.encode(), "text/plain; charset=utf-8")
        elif p == "/markdown":
            self._send(200, MD_BODY.encode(), "text/markdown")
        elif p == "/plainhtml":
            self._send(200, HTML_DOC.encode(), "text/plain")
        elif p == "/html":
            self._send(200, b"<html><body><p>a_b</p></body></html>", "text/html")
        elif p == "/raw-utf8":
            self._send(302, headers=[("Location", "/中".encode().decode("latin-1"))])
        elif p == "/encoded":
            self._send(302, headers=[("Location", "/%E4%B8%AD")])
        elif p == "/ascii":
            self._send(302, headers=[("Location", "/target?q=x")])
        elif p == "/%E4%B8%AD":
            self._send(200, b"<html><body><p>ZH OK</p></body></html>", "text/html")
        elif p == "/target?q=x":
            self._send(200, b"<html><body><p>ASCII OK</p></body></html>", "text/html")
        elif p == "/private":
            self._send(302, headers=[("Location", "http://169.254.169.254/")])
        else:
            self._send(404)


@pytest.fixture(scope="module")
def base():
    srv = socketserver.TCPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()



@pytest.fixture
def loopback_ok():
    real = me._is_private_ip
    with mock.patch.object(me, "_is_private_ip", side_effect=lambda ip: str(ip) != "127.0.0.1" and real(ip)):
        yield


def test_looks_like_html():
    assert me._looks_like_html("<!doctype html><html></html>")
    assert me._looks_like_html("<!-- badge -->\n<!doctype html>x")
    assert me._looks_like_html('<?xml version="1.0"?>\n<html>')
    assert not me._looks_like_html("<h1>x</h1>")
    assert not me._looks_like_html(MD_BODY)


@pytest.mark.parametrize("path", ["/plain", "/markdown"])
def test_plain_text_url_kept_verbatim(base, loopback_ok, path):
    body = me._fetch_safe_html(base + path)
    assert isinstance(body, me._PlainText)
    out = me.MarkItDownEngine()._convert(base + path, {"offline_mode": True})
    assert out == MD_BODY


def test_plain_label_with_html_document_uses_html_path(base, loopback_ok):
    body = me._fetch_safe_html(base + "/plainhtml")
    assert not isinstance(body, me._PlainText)
    assert "HTML OK" in me.MarkItDownEngine()._convert(base + "/plainhtml", {"offline_mode": True})


def test_html_label_unchanged(base, loopback_ok):
    body = me._fetch_safe_html(base + "/html")
    assert not isinstance(body, me._PlainText)


@pytest.mark.parametrize(
    "path, text", [("/raw-utf8", "ZH OK"), ("/encoded", "ZH OK"), ("/ascii", "ASCII OK")]
)
def test_redirect_location(base, loopback_ok, path, text):
    assert text in me._fetch_safe_html(base + path)


def test_redirect_to_private_still_blocked(base, loopback_ok):
    with pytest.raises(PermissionError):
        me._fetch_safe_html(base + "/private")


class _Pool:
    calls: list = []

    def __init__(self, host, port, **kw):
        _Pool.calls.append(("init", host, port, kw.get("server_hostname")))

    def urlopen(self, method, target, headers=None, **kw):
        _Pool.calls.append(("open", target, headers["Host"]))
        raise RuntimeError("stop")

    def close(self):
        pass


@pytest.mark.parametrize(
    "url, host, sni",
    [
        ("http://例子.测试:8080/", "xn--fsqu00a.xn--0zwm56d:8080", None),
        ("https://例子.测试/", "xn--fsqu00a.xn--0zwm56d", "xn--fsqu00a.xn--0zwm56d"),
        ("http://example.com/", "example.com", None),
        ("http://example.com:8080/", "example.com:8080", None),
        ("http://user:pass@example.com/", "example.com", None),
        ("https://Example.com/", "Example.com", "example.com"),
    ],
)
def test_idn_host_header_and_sni(url, host, sni):
    import urllib3

    _Pool.calls = []
    with mock.patch.object(urllib3, "HTTPConnectionPool", _Pool), \
            mock.patch.object(urllib3, "HTTPSConnectionPool", _Pool):
        with pytest.raises(RuntimeError):
            me._fetch_via_ip(url, "127.0.0.1", 5)
    init = _Pool.calls[0]
    assert init[3] == sni
    assert _Pool.calls[1][2] == host
