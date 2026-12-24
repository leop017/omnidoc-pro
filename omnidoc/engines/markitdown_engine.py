"""MarkItDown Engine facade (breadth formats + URL).

Ported from the ``mdgui`` asset. Handles the 15+ breadth formats (PDF, PPTX,
images, audio, HTML, CSV, ...) and http/https URLs. The two red lines it
enforces:

* **SSRF protection** — URLs that resolve to private / loopback / link-local
  / reserved / multicast / CGNAT IPs are rejected, redirects are followed
  manually with re-validation at every hop, and the connection is pinned to
  the validated IP (SNI preserved), so neither a redirect nor DNS rebinding
  can route the request to a private address.
* **Graceful degradation / offline_mode** — when the LLM is not usable or
  ``offline_mode`` is set, image description is skipped but plain Markdown is
  still returned (never a hard failure that aborts the batch).
"""

from __future__ import annotations

import io
import ipaddress
import re
import socket
import time
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit

from omnidoc.ai import pdf_vision
from omnidoc.ai.llm_service import _api_key_ok, _placeholder_api_key, mask_api_key
from omnidoc.core.document import Document, DocumentResult, redact_url_userinfo
from omnidoc.core.interfaces import EngineInterface

# The legacy .doc binary format is the only extension MarkItDown cannot
# parse. Depth formats (.docx/.xls/.xlsx) are handled natively by MarkItDown
# and stay claimable here so the router builds a genuine Deep -> MarkItDown
# fallback chain (System Rule #3) and ``deep_first=False`` really routes
# them to this engine.
_UNPARSEABLE_EXTS = {".doc"}
_MAX_REDIRECTS = 10
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_FETCH_TIMEOUT = 30.0
# Upper bound on a fetched page's body *after* content decoding (gzip/deflate
# are decoded by urllib3), so neither a huge page nor a compression bomb can
# exhaust memory.
_MAX_FETCH_BYTES = 100 * 1024 * 1024
_FETCH_CHUNK = 64 * 1024
# Max distinct validated addresses tried when the first cannot connect.
_MAX_IP_ATTEMPTS = 3
# Networks the stdlib ``ipaddress`` flags miss but that must never be
# reachable through a fetched URL.
_EXTRA_PRIVATE_NETS = (
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT (carrier NAT, Tailscale...)
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
)
# Binary formats whose MarkItDown "plain-text fallback" output is always
# garbage: when every real converter fails, MarkItDown 0.1.x echoes the raw
# file bytes decoded as text instead of raising.
_BINARY_ECHO_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".pdf"}
# Local text formats an explicit ``markitdown.charset`` applies to. Other
# files never get it: MarkItDown's plain-text converter accepts *any* stream
# that carries a charset, so a PDF/Office file whose real converter fails
# would otherwise be decoded as text instead of failing.
_TEXT_EXTS = {
    ".csv", ".tsv", ".txt", ".text", ".log", ".md", ".markdown", ".rst",
    ".json", ".jsonl", ".xml", ".html", ".htm",
}


def _is_plain_text_echo(source: str, markdown: str) -> bool:
    """True when MarkItDown's built-in plain-text fallback echoed raw bytes.

    When every real converter fails, MarkItDown 0.1.x returns the file's raw
    bytes decoded as text. For binary formats that is garbage output dressed
    up as a conversion success — detect and reject it so the controller
    records a real failure instead of a DEGRADED ``success=True``. Text
    formats (.txt/.csv/...) convert through that same converter legitimately,
    so they are excluded.

    Semantics: the file decoded as UTF-8 (``errors="replace"``) equals
    ``markdown`` after both have CRLF / CR normalised to LF and surrounding
    whitespace stripped. The file is never loaded whole: a length bound
    rejects most real conversions after reading at most 8 KiB, and otherwise
    the file is compared in 1 MiB pieces, stopping at the first difference.
    """
    if _ext(source) not in _BINARY_ECHO_EXTS:
        return False
    target = _norm_newlines(markdown).strip()
    try:
        if _echo_length_rules_out(source, len(target)):
            return False
        return _stream_equals_normalized(source, target)
    except Exception:  # noqa: BLE001 - unreadable source: let the caller decide
        return False


_ECHO_CHUNK = 1024 * 1024
_ECHO_EDGE = 4096
# Bytes that ``str.isspace`` treats as whitespace when decoded on their own
# (\t \n \v \f \r, the \x1c-\x1f separators and space).
_ASCII_SPACE_BYTES = frozenset(b"\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f ")


def _norm_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _echo_length_rules_out(source: str, target_len: int) -> bool:
    """True when the file is provably too long to normalise to ``target_len`` chars.

    UTF-8 decoding (with replacement) turns at most 4 bytes into one
    character and newline normalisation at most 2 into one, so a file whose
    non-whitespace core spans ``n`` bytes normalises to at least ``n / 4``
    characters. Only ASCII whitespace at either end is trimmed from the core;
    a non-ASCII byte next to it might start or end a Unicode space, so the
    bound is not used then (the full comparison decides instead).
    """
    import os

    size = os.path.getsize(source)
    if target_len * 4 >= size:
        return False
    with open(source, "rb") as f:
        head = f.read(_ECHO_EDGE)
        f.seek(max(0, size - _ECHO_EDGE))
        tail = f.read()
    lead = 0
    while lead < len(head) and head[lead] in _ASCII_SPACE_BYTES:
        lead += 1
    trail = 0
    while trail < len(tail) and tail[-1 - trail] in _ASCII_SPACE_BYTES:
        trail += 1
    if lead == len(head) or trail == len(tail):
        return False  # whitespace run longer than the window: compare fully
    if head[lead] >= 0x80 or tail[-1 - trail] >= 0x80:
        return False  # might be a Unicode space that strip() would remove
    return target_len * 4 < size - lead - trail


def _iter_normalized_text(source: str):
    """Yield the file decoded as UTF-8 (replace) with CRLF / CR -> LF, piece by piece.

    Identical, once joined, to ``_norm_newlines(read_bytes().decode("utf-8",
    errors="replace"))``; a CR at the end of a piece is held back so a CRLF
    split across two pieces still becomes one LF.
    """
    import codecs

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    carry = ""
    with open(source, "rb") as f:
        while True:
            data = f.read(_ECHO_CHUNK)
            final = not data
            text = carry + decoder.decode(data, final=final)
            carry = ""
            if not final and text.endswith("\r"):
                text, carry = text[:-1], "\r"
            yield _norm_newlines(text)
            if final:
                return


def _stream_equals_normalized(source: str, target: str) -> bool:
    """``_norm_newlines(decoded file).strip() == target``, without loading the file."""
    pos = 0
    started = False
    for piece in _iter_normalized_text(source):
        if not started:
            piece = piece.lstrip()
            if not piece:
                continue
            started = True
        if pos < len(target):
            n = min(len(piece), len(target) - pos)
            if piece[:n] != target[pos : pos + n]:
                return False
            pos += n
            piece = piece[n:]
        # Past the end of ``target`` only (trailing) whitespace may remain.
        if piece and not piece.isspace():
            return False
    return pos == len(target)


def _convert_text_with_charset(md, source: str, charset: str) -> str:
    """Convert a local text file decoded with the user-specified ``charset``.

    The file is decoded here (strictly) and handed to MarkItDown as UTF-8.
    Passing the charset to MarkItDown instead is not authoritative: when it
    disagrees with MarkItDown's own guess, a failed decode silently falls
    through to the guessed (possibly wrong) charset and yields garbled text.
    """
    import codecs
    import os
    from pathlib import Path

    from markitdown import StreamInfo

    # A UTF-8 BOM would otherwise end up as a stray U+FEFF in the first cell.
    codec = "utf-8-sig" if codecs.lookup(charset).name == "utf-8" else charset
    raw = Path(source).read_bytes()
    try:
        text = raw.decode(codec)
    except UnicodeDecodeError as e:
        raise ValueError(
            f"按指定编码 {charset} 无法解码该文件（第 {e.start} 字节起），请确认文件的实际编码"
        ) from None
    result = md.convert_stream(
        io.BytesIO(text.encode("utf-8")),
        stream_info=StreamInfo(
            extension=_ext(source),
            charset="utf-8",
            filename=os.path.basename(source),
            local_path=source,
        ),
    )
    return result.markdown if result else ""


def _ext(source: str) -> str:
    import os

    return os.path.splitext(source)[1].lower()


def _source_format(source: str) -> str:
    """Format label for a source. For a URL only the path's extension counts:
    ``os.path.splitext("https://example.com")`` would report the TLD
    (``"com"``) as the format."""
    if "://" in source:
        return _ext(urlparse(source).path).lstrip(".") or "url"
    return _ext(source).lstrip(".")


def _resolve_ip(url: str):
    """Resolve hostname to IP.  Returns list of ipaddress objects or None on failure.

    Checks *all* DNS records, not just the first, so multi-record responses
    (one public + one private A) cannot bypass the SSRF guard.
    """
    try:
        host = urlparse(url).hostname
        if not host:
            return None
        try:
            return [ipaddress.ip_address(host)]
        except ValueError:
            pass
        try:
            infos = socket.getaddrinfo(host, None)
            ips = [ipaddress.ip_address(i[4][0]) for i in infos]
            return ips if ips else None
        except Exception:
            return None
    except Exception:
        return None


def _is_private_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # IPv4-mapped IPv6 reaches the IPv4 host, so that address must pass too.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None and _is_private_ip(mapped):
        return True
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_multicast
    ):
        return True
    return any(ip in net for net in _EXTRA_PRIVATE_NETS)


def _is_safe_url(url: str) -> bool:
    """Reject URLs that resolve to private / loopback / link-local / reserved IPs.

    Only http:// and https:// schemes are allowed.
    All DNS records are checked; if *any* resolves to a private IP the URL is
    rejected (prevents multi-A-record DNS-rebinding bypass). Unresolvable
    hostnames pass here and fail with a clear error at fetch time — the
    authoritative check lives in :func:`_fetch_safe_html`, which re-resolves
    and re-validates every hop before connecting.
    """
    scheme = (urlparse(url).scheme or "").lower()
    if scheme not in ("http", "https"):
        return False
    ips = _resolve_ip(url)
    if ips is None:
        return True  # unresolvable -> let the fetch itself fail with a clear error
    return not any(_is_private_ip(ip) for ip in ips)


def _charset_from_ctype(content_type: str) -> str:
    """Extract charset from a Content-Type header value; default to UTF-8.

    urllib3's ``HTTPHeaderDict`` exposes the raw header string but has no
    ``get_content_charset()`` (that's a ``requests`` API).  We parse the
    ``charset=`` parameter ourselves and fall back to UTF-8, which covers
    the overwhelming majority of web pages.
    """
    # RFC 2616 §4.1.2 allows the charset-value as a quoted-string, so
    # ``charset="gbk"`` / ``charset='utf-8'`` must be honoured too; only
    # the bare form was parsed before, which silently fell back to UTF-8
    # and produced garbled text for e.g. GBK pages whose server quoted
    # the value.  The regex now tolerates arbitrary whitespace after
    # ``=`` and an optional single/double quote on either side.
    return _ctype_charset_label(content_type) or "utf-8"


# RFC 2616 §4.1.2 charset-value, bare or quoted (see ``_charset_from_ctype``).
_CTYPE_CHARSET_RE = re.compile(r'charset=\s*["\']?([\w-]+)["\']?', re.IGNORECASE)


def _ctype_charset_label(content_type: str) -> str:
    """The ``charset=`` label of a Content-Type value, or ``""`` if absent/empty."""
    m = _CTYPE_CHARSET_RE.search(content_type)
    return m.group(1) if m else ""


def _fetch_via_ip(url: str, ip: str, timeout: float):
    """GET ``url`` while connecting to the pre-validated ``ip``.

    TLS keeps verifying the original hostname (``server_hostname`` is used
    for SNI *and* certificate matching), so the pin never downgrades
    certificate checks. Redirects are never followed automatically — the
    caller re-validates each hop before following it.
    """
    import urllib3

    # ``urlsplit``, not ``urlparse``: ``urlparse`` splits ``;params`` off the
    # last path segment (``/page;jsessionid=1``), but they are part of the
    # request path.
    parsed = urlsplit(url)
    is_https = parsed.scheme == "https"
    port = parsed.port or (443 if is_https else 80)
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    # ``netloc`` carries any ``user:pass@`` userinfo; it must not go into the
    # Host header (malformed host, credentials sent in clear text).
    host_header = parsed.netloc.rpartition("@")[2]
    server_name = parsed.hostname
    if not host_header.isascii():
        # IDN host (e.g. 例子.测试): Host header and SNI need the punycode form.
        server_name = parsed.hostname.encode("idna").decode("ascii")
        host_header = server_name + (f":{parsed.port}" if parsed.port else "")
    headers = {"Host": host_header, "User-Agent": "omnidoc/0.2", "Accept": "*/*"}
    pool_kwargs: dict[str, Any] = {
        "timeout": urllib3.Timeout(connect=timeout, read=timeout),
        "retries": False,
    }
    # HTTPSConnectionPool subclasses HTTPConnectionPool, so the wider type
    # covers both branches.
    pool: urllib3.HTTPConnectionPool
    if is_https:
        pool = urllib3.HTTPSConnectionPool(
            ip, port, server_hostname=server_name, **pool_kwargs
        )
    else:
        pool = urllib3.HTTPConnectionPool(ip, port, **pool_kwargs)
    try:
        resp = pool.urlopen("GET", target, headers=headers, redirect=False, preload_content=False)
        try:
            body = _read_capped(resp)
        finally:
            resp.release_conn()
        return _FetchedResponse(resp.status, resp.headers, body)
    finally:
        pool.close()


class _FetchedResponse:
    """The parts of a urllib3 response the caller uses, with the body read."""

    __slots__ = ("status", "headers", "data")

    def __init__(self, status: int, headers, data: bytes):
        self.status = status
        self.headers = headers
        self.data = data


def _read_capped(resp, limit: int | None = None) -> bytes:
    """Read the decoded body, refusing more than ``limit`` bytes (default ``_MAX_FETCH_BYTES``)."""
    limit = _MAX_FETCH_BYTES if limit is None else limit
    too_big = f"网页内容超过 {limit // (1024 * 1024)} MB 上限，已停止抓取"
    length = resp.headers.get("Content-Length", "")
    if length.isdigit() and int(length) > limit:
        raise ValueError(too_big)
    buf = bytearray()
    for chunk in resp.stream(_FETCH_CHUNK, decode_content=True):
        buf += chunk
        if len(buf) > limit:
            raise ValueError(too_big)
    return bytes(buf)


def _fetch_first_reachable(url: str, ips, timeout: float):
    """Try the validated IPs in DNS order until one accepts the connection.

    A host often resolves to both IPv6 and IPv4; on a machine without IPv6
    the first (IPv6) address cannot connect at all. Only connection-level
    failures move on to the next address (at most ``_MAX_IP_ATTEMPTS``);
    any other error, and any HTTP response, is returned/raised as before.
    Every address tried was already validated by the caller.
    """
    from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, NewConnectionError

    unique: list[str] = []
    for ip in ips:
        if str(ip) not in unique:
            unique.append(str(ip))
    last_exc: Exception | None = None
    for ip in unique[:_MAX_IP_ATTEMPTS]:
        try:
            return _fetch_via_ip(url, ip, timeout)
        except (NewConnectionError, ConnectTimeoutError, MaxRetryError) as e:
            last_exc = e
    assert last_exc is not None
    raise last_exc


# MIME types (besides ``text/*``) a fetched URL may carry and still be fed to
# the HTML converter. A missing Content-Type header is accepted as before.
_HTML_MIMES = frozenset({"application/xhtml+xml", "application/xml"})
# ``<meta charset="gbk">`` or ``<meta http-equiv=... content="...; charset=gbk">``
_META_CHARSET_RE = re.compile(
    rb"""<meta\b[^>]*?\bcharset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE
)
_META_SNIFF_BYTES = 4096


def _sniff_meta_label(data: bytes) -> str:
    """Raw charset label of the first HTML ``<meta>`` in the first 4KB, or ``""``."""
    m = _META_CHARSET_RE.search(data[:_META_SNIFF_BYTES])
    if not m:
        return ""
    try:
        return m.group(1).decode("ascii")
    except UnicodeDecodeError:
        return ""


def _sniff_meta_charset(data: bytes) -> str:
    """Charset declared by an HTML ``<meta>`` tag in the first 4KB, or ``""``.

    Used only when the Content-Type header carries no charset. A declared
    name is accepted only if Python knows it as a *text* encoding, so a bogus
    or binary codec (``base64``, ``zlib``...) degrades to the UTF-8 default.
    """
    import codecs

    name = _sniff_meta_label(data)
    if not name:
        return ""
    try:
        info = codecs.lookup(name)
    except LookupError:
        return ""
    if not getattr(info, "_is_text_encoding", True):
        return ""
    return name


# Legacy labels decoded the way browsers do (WHATWG Encoding Standard): the
# GB2312/GBK family is decoded as GB18030 (a strict superset, so GBK-only
# characters such as 镕 埇 喆 on a page labelled gb2312 are not lost), EUC-KR
# as windows-949 (cp949), Shift_JIS as windows-31J (cp932) and ISO-8859-1 /
# ASCII as windows-1252. Keys are raw labels Python does not know plus the
# canonical Python codec names of the known ones (``codecs.lookup(...).name``),
# so every Python alias of them is covered.
_WEB_CHARSET_ALIASES = {
    # labels Python's codec registry does not know
    "x-gbk": "gb18030",
    "gb_2312": "gb18030",
    "gb_2312-80": "gb18030",
    "csgb2312": "gb18030",
    "iso-ir-58": "gb18030",
    "csiso58gb231280": "gb18030",
    "windows-949": "cp949",
    "csksc56011987": "cp949",
    "iso-ir-149": "cp949",
    "ksc_5601": "cp949",
    "ks_c_5601-1989": "cp949",
    "windows-31j": "cp932",
    "x-sjis": "cp932",
    # canonical Python names (gb2312, chinese, euc-cn, gbk, cp936, ...)
    "gb2312": "gb18030",
    "gbk": "gb18030",
    # canonical Python names (euc-kr, euc_kr, ks_c_5601-1987, korean, ...)
    "euc_kr": "cp949",
    # canonical Python names (shift_jis, shift-jis, sjis, csshiftjis, ...)
    "shift_jis": "cp932",
    # canonical Python names (iso-8859-1, latin1, l1, us-ascii, ascii, ...)
    "iso8859-1": "cp1252",
    "ascii": "cp1252",
}
_UTF16_CODECS = frozenset({"utf-16", "utf-16-le", "utf-16-be"})
_UTF32_CODECS = frozenset({"utf-32", "utf-32-le", "utf-32-be"})
# Text codecs Python knows that are not page encodings: ``undefined`` always
# raises and ``idna`` / ``punycode`` raise with ``errors="replace"``. Such a
# label counts as unknown, like one ``codecs.lookup`` rejects.
_WEB_INVALID_CODECS = frozenset({"undefined", "idna", "punycode"})
# WHATWG windows-1252: the five bytes cp1252 leaves undefined (0x81 0x8D 0x8F
# 0x90 0x9D) map to the same-numbered C1 code points, exactly as ISO-8859-1
# decoded them, instead of becoming U+FFFD.
_WINDOWS_1252_TABLE = "".join(
    bytes([i]).decode("cp1252", errors="ignore") or chr(i) for i in range(256)
)


def _web_charset(label: str, *, from_meta: bool) -> str:
    """Python codec to decode a page declared as ``label``, or ``""``.

    ``""`` means the label is empty, unknown, or not a text encoding, so the
    caller falls through to the next source (meta sniff, then UTF-8). A
    ``<meta>``-declared UTF-16 / UTF-32 label means UTF-8 (WHATWG: the page
    could not have been parsed as ASCII to find that tag if it really were
    UTF-16 / UTF-32); such a label from the HTTP header is honoured.
    """
    import codecs

    label = label.strip().lower()
    if not label:
        return ""
    if label in _WEB_CHARSET_ALIASES:
        return _WEB_CHARSET_ALIASES[label]
    try:
        info = codecs.lookup(label)
    except LookupError:
        return ""
    if not getattr(info, "_is_text_encoding", True):
        return ""
    name = info.name
    if name in _WEB_INVALID_CODECS:
        return ""
    if from_meta and (name in _UTF16_CODECS or name in _UTF32_CODECS):
        return "utf-8"
    return _WEB_CHARSET_ALIASES.get(name, name)


def _decode_web(data: bytes, ctype: str) -> str:
    """Decode a fetched page: BOM, then header charset, then ``<meta>``, then UTF-8.

    A UTF-8 / UTF-16 / UTF-32 byte-order mark wins over any declared charset
    and is stripped (WHATWG BOM sniffing, plus UTF-32 as 0.3.15 decoded it).
    Undecodable bytes become U+FFFD.
    """
    import codecs

    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", errors="replace")
    # UTF-32 LE's BOM (FF FE 00 00) starts with UTF-16 LE's, so check it first.
    if data.startswith(codecs.BOM_UTF32_LE):
        return data[4:].decode("utf-32-le", errors="replace")
    if data.startswith(codecs.BOM_UTF32_BE):
        return data[4:].decode("utf-32-be", errors="replace")
    if data.startswith(codecs.BOM_UTF16_LE):
        return data[2:].decode("utf-16-le", errors="replace")
    if data.startswith(codecs.BOM_UTF16_BE):
        return data[2:].decode("utf-16-be", errors="replace")
    # header charset wins over <meta>; an empty / unknown / non-text header
    # charset counts as absent so the <meta> sniff still runs.
    charset = _web_charset(_ctype_charset_label(ctype), from_meta=False)
    if not charset:
        charset = _web_charset(_sniff_meta_label(data), from_meta=True) or "utf-8"
    if charset == "cp1252":
        return codecs.charmap_decode(data, "replace", _WINDOWS_1252_TABLE)[0]
    # Every name returned by ``_web_charset`` passed ``codecs.lookup``; the
    # guard only keeps the old "never abort on a codec name" contract, also
    # for a codec that rejects ``errors="replace"`` (UnicodeError).
    try:
        return data.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        return data.decode("utf-8", errors="replace")


class _PlainText(str):
    """A fetched body that is not HTML and must not go through the HTML converter."""


def _looks_like_html(text: str) -> bool:
    """True for a whole HTML document served with a text/plain label.

    Skips leading whitespace, ``<!-- comments -->`` and ``<?xml ...?>``, then
    checks for ``<!doctype html`` or ``<html``. A bare fragment returns False.
    """
    head = re.sub(r"\A(?:\s|<!--.*?-->|<\?xml.*?\?>)+", "", text, flags=re.DOTALL)
    return head[:200].lower().startswith(("<!doctype html", "<html"))


def _fetch_safe_html(url: str, timeout: float = _FETCH_TIMEOUT) -> str:
    """Fetch a URL's content with full SSRF protection; return the raw HTML.

    Every hop is resolved, validated against the private-IP guard and pinned
    to the validated IP *before* connecting (closing the DNS-rebinding
    TOCTOU window); redirects are followed manually with re-validation at
    every hop.  The scheme is re-checked per hop as well: only ``http``/``https``
    are allowed, so a redirect to e.g. ``ftp://`` is rejected (the engine can
    only feed http/https HTML to the converter anyway).  Raises
    ``PermissionError`` when a hop resolves to a private IP, ``ValueError`` on
    an unresolvable hostname, a non-http(s) scheme, or too many redirects.
    """
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        if urlparse(current).scheme not in ("http", "https"):
            raise ValueError(f"仅允许 http/https： {urlparse(current).scheme or current}")
        ips = _resolve_ip(current)
        if not ips:
            raise ValueError(f"无法解析主机名： {urlparse(current).hostname or current}")
        bad = [ip for ip in ips if _is_private_ip(ip)]
        if bad:
            raise PermissionError("已阻止：重定向目标解析为内网 / 保留 IP（SSRF 防护）")
        resp = _fetch_first_reachable(current, ips, timeout)
        # urllib3's HTTPResponse has no ``is_redirect`` / ``raise_for_status``
        # (those are ``requests`` APIs); read the numeric status instead.
        if resp.status in _REDIRECT_STATUSES:
            location = resp.headers.get("Location", "")
            if not location:
                raise ValueError("重定向缺少 Location 头")
            # Header bytes arrive decoded as latin-1; servers that send a raw
            # non-ASCII path almost always mean UTF-8, so re-decode it.
            try:
                location = location.encode("latin-1").decode("utf-8")
            except UnicodeError:
                pass  # not UTF-8: keep the latin-1 reading
            current = urljoin(current, location)
            continue
        if resp.status >= 400:
            raise ValueError(f"HTTP {resp.status}： {current}")
        ctype = resp.headers.get("Content-Type", "") or ""
        data = resp.data
        mime = ctype.split(";", 1)[0].strip().lower()
        if mime and not (mime.startswith("text/") or mime in _HTML_MIMES):
            raise ValueError(f"URL 返回的不是网页（Content-Type: {mime}），请下载后按本地文件转换")
        # BOM > header charset > <meta charset> > UTF-8, with browser
        # (WHATWG) label handling; a misspelled / unknown / binary codec
        # name never aborts the conversion (see ``_decode_web``).
        text = _decode_web(data, ctype)
        # Plain text / Markdown is returned as-is: the HTML converter would drop
        # indentation, swallow ``<T>`` and escape ``_`` / ``*``.
        if mime in ("text/plain", "text/markdown") and not _looks_like_html(text):
            return _PlainText(text)
        return text
    raise ValueError(f"重定向次数超过 {_MAX_REDIRECTS}")


def _build_llm_kwargs(llm: dict[str, Any], offline_mode: bool) -> dict[str, Any]:
    """Translate the ``llm`` config dict into MarkItDown constructor kwargs.

    Port of ``mdgui.llm._build_llm_kwargs``. No-op when the LLM is not usable
    or ``offline_mode`` is set (graceful degradation: we still convert, just
    without LLM image description).
    """
    kwargs: dict[str, Any] = {}
    if not llm or offline_mode:
        return kwargs
    if llm.get("enabled") and llm.get("base_url") and llm.get("model") and _api_key_ok(llm):
        try:
            import openai

            kwargs["llm_client"] = openai.OpenAI(
                base_url=llm["base_url"],
                api_key=_placeholder_api_key(llm),
                timeout=float(llm.get("timeout", 30.0)),
            )
            kwargs["llm_model"] = llm["model"]
            if llm.get("prompt"):
                kwargs["llm_prompt"] = llm["prompt"]
        except Exception:
            kwargs = {}
    return kwargs


def _build_limit_kwargs(settings: dict[str, Any]) -> dict[str, Any]:
    """``pdf_limits`` / ``archive_limits`` kwargs for ``MarkItDown()``.

    Only overrides that were configured are passed, so MarkItDown's own
    defaults apply otherwise. Invalid values raise ``ValueError`` /
    ``TypeError`` here, which the engine reports as a conversion error.
    """
    settings = settings or {}
    kwargs: dict[str, Any] = {}
    pdf, archive = settings.get("pdf_limits") or {}, settings.get("archive_limits") or {}
    if pdf:
        from markitdown import PdfLimits

        kwargs["pdf_limits"] = PdfLimits(**pdf)
    if archive:
        from markitdown import ArchiveLimits

        kwargs["archive_limits"] = ArchiveLimits(**archive)
    return kwargs


def _limit_message(exc: BaseException) -> str | None:
    """Readable message for MarkItDown's ``ResourceLimitExceeded`` (else None)."""
    try:
        from markitdown import ResourceLimitExceeded
    except ImportError:
        return None
    if not isinstance(exc, ResourceLimitExceeded):
        return None
    return (
        f"超出 MarkItDown 资源上限（{exc}），已停止转换。"
        "确认文件可信后，可通过配置 markitdown.pdf_limits / markitdown.archive_limits 调高上限。"
    )


class MarkItDownEngine(EngineInterface):
    name = "markitdown"

    def __init__(self, **_):
        self._md_class = None

    def _ensure(self):
        if self._md_class is None:
            from markitdown import MarkItDown  # noqa: F401

            self._md_class = MarkItDown
        return self._md_class

    def supports(self, source: str) -> bool:
        # Breadth catch-all: URLs and any file MarkItDown can parse. Only the
        # legacy .doc binary format is excluded, so depth formats
        # (.docx/.xls/.xlsx) keep a genuine Deep -> MarkItDown fallback chain
        # and ``deep_first=False`` really hands them to this engine.
        if "://" in source:
            return True
        return _ext(source) not in _UNPARSEABLE_EXTS

    def available(self) -> bool:
        import importlib.util

        return importlib.util.find_spec("markitdown") is not None

    def _convert(self, source: str, config: dict[str, Any]) -> str:
        MarkItDown = self._ensure()
        llm_kwargs = _build_llm_kwargs(config.get("llm", {}), config.get("offline_mode", False))
        enable_plugins = bool(config.get("enable_plugins", False))
        md = MarkItDown(
            enable_plugins=enable_plugins, **llm_kwargs, **_build_limit_kwargs(config.get("markitdown", {}))
        )
        if "://" in source:
            html = _fetch_safe_html(source)
            if isinstance(html, _PlainText):
                return str(html)
            result = md.convert_stream(
                io.BytesIO(html.encode("utf-8")), file_extension=".html", url=source
            )
            return result.markdown if result else ""
        charset = str((config.get("markitdown") or {}).get("charset") or "").strip()
        if charset and _ext(source) in _TEXT_EXTS:
            return _convert_text_with_charset(md, source, charset)
        result = md.convert(source)
        return result.markdown if result else ""

    def convert(self, source: str, config: dict[str, Any]) -> str:
        scheme = (urlparse(source).scheme or "").lower() if "://" in source else ""
        if scheme and scheme not in ("http", "https"):
            # Still refused (same exception type), but with the real reason
            # rather than a private-IP (SSRF) message, as convert_document does.
            raise PermissionError(f"仅支持 http:// 或 https:// 网址，不支持 {scheme}://")
        if "://" in source and not _is_safe_url(source):
            raise PermissionError("已阻止：该地址解析为内网 / 保留 IP（SSRF 防护）")
        return self._convert(source, config)

    def convert_document(self, source: str, config: dict[str, Any]) -> DocumentResult:
        from omnidoc.core.document import ConversionStatus

        # ``source`` (credentials included) is still what gets fetched; only
        # what is shown or exported drops ``user:pass@``.
        shown = redact_url_userinfo(source)
        result = DocumentResult(source=shown, source_format=_source_format(source), engine=self.name)
        t0 = time.perf_counter()
        vision_meta = None
        try:
            scheme = source.split("://", 1)[0].strip().lower() if "://" in source else ""
            if scheme and scheme not in ("http", "https"):
                # ftp://, file://... were reported as a private-IP (SSRF)
                # block, which sends the user looking for the wrong problem.
                msg = f"仅支持 http:// 或 https:// 网址，不支持 {scheme}://"
                result.status = ConversionStatus.ERROR
                result.add_error(msg)
                result.markdown = f"## ⚠️ {shown}\n\n_{msg}_\n"
            elif "://" in source and not _is_safe_url(source):
                result.status = ConversionStatus.ERROR
                result.add_warning("已阻止：该地址解析为内网 / 保留 IP（SSRF 防护）")
                result.markdown = f"## ⚠️ {shown}\n\n_已阻止：该地址解析为内网 / 保留 IP（SSRF 防护）_\n"
            else:
                result.markdown = self._convert(source, config)
                if pdf_vision.is_enabled(source, config):
                    try:
                        result.markdown, vision_warnings, vision_meta = pdf_vision.apply_pdf_vision(
                            source, result.markdown, config
                        )
                        for w in vision_warnings:
                            result.add_warning(w)
                    except Exception as e:  # noqa: BLE001 - keep the text MarkItDown already extracted
                        result.add_warning(
                            mask_api_key(f"PDF 视觉转写失败，保留原文本：{type(e).__name__}: {e}", config.get("llm"))
                        )
                # MarkItDown swallows per-file conversion failures (empty
                # payload) or falls back to echoing the raw binary bytes —
                # both must count as conversion failures, otherwise the
                # controller's fallback logic would treat them as a success
                # and report ``success=True`` (exit 0) for a broken file.
                if result.markdown and not _is_plain_text_echo(source, result.markdown):
                    result.status = ConversionStatus.OK
                    fmt = str(config.get("output_fmt") or "md").lower()
                    if fmt in ("html", "json"):
                        # Only the Deep Engine (Word/Excel) builds html/json;
                        # MarkItDown always returns Markdown. Say so instead
                        # of silently ignoring ``-f``.
                        result.add_warning(
                            f"输出格式 {fmt} 仅对 Word/Excel（深度引擎）生效；"
                            "本文件由 MarkItDown 转换，已按 Markdown 输出"
                        )
                else:
                    result.status = ConversionStatus.ERROR
                    result.add_error(
                        "转换结果为空：引擎未能解析该文件"
                        if not result.markdown
                        else "转换结果为原始文件回显：所有转换器均失败（文件可能已损坏）"
                    )
            # Result-level, like the Deep Engine's metadata: ``to_dict`` exports
            # it, and chunks do not copy it (their metadata stays flat).
            if vision_meta:
                result.metadata["pdf_vision"] = vision_meta
            result.document = Document(text=result.markdown)
        except Exception as e:  # noqa: BLE001 - breadth engine already degrades softly
            result.status = ConversionStatus.ERROR
            msg = _limit_message(e) or f"{type(e).__name__}: {e}"
            if shown != source:
                msg = msg.replace(source, shown)
                userinfo = source.partition("://")[2][: len(source) - len(shown)]
                if userinfo.endswith("@") and len(userinfo) > 1:
                    msg = msg.replace(userinfo, "")
            msg = mask_api_key(msg, config.get("llm"))
            result.add_error(msg)
            result.markdown = f"## ⚠️ {shown}\n\n_{msg}_\n"
        result.elapsed = time.perf_counter() - t0
        return result
