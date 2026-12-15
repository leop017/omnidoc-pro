"""Tests for opt-in PDF vision transcription (``llm.pdf_vision``).

Fixtures are generated on the fly: text pages are a minimal hand-written PDF
with a Helvetica text layer, scanned pages are PIL images saved as PDF, and
pypdfium2 merges them. The vision model is a fake OpenAI-compatible client.
"""

from __future__ import annotations

import base64
import builtins
import io
import sys
import threading

import pytest

pdfium = pytest.importorskip("pypdfium2")
pytest.importorskip("markitdown")
Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")

from omnidoc.ai import pdf_vision  # noqa: E402
from omnidoc.core.config import LlmSettings, OmniDocConfig  # noqa: E402
from omnidoc.core.document import ConversionStatus  # noqa: E402
from omnidoc.engines.markitdown_engine import MarkItDownEngine  # noqa: E402
from omnidoc.processors.chunkers import get_chunker  # noqa: E402

# ── fixture builders ────────────────────────────────────────────


def _text_pdf_bytes(text: str) -> bytes:
    stream = f"BT /F1 14 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def _scan_pdf_bytes(label: str) -> bytes:
    img = Image.new("RGB", (620, 877), "white")
    ImageDraw.Draw(img).text((60, 60), label, fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PDF")
    return buf.getvalue()


def _build_pdf(path, pages: list[tuple[str, str]]) -> str:
    """``pages`` is a list of ``("text"|"scan", label)``."""
    merged = pdfium.PdfDocument.new()
    for kind, label in pages:
        data = _text_pdf_bytes(label) if kind == "text" else _scan_pdf_bytes(label)
        src = pdfium.PdfDocument(data)
        merged.import_pages(src)
        src.close()
    merged.save(str(path))
    merged.close()
    return str(path)


@pytest.fixture
def mixed_pdf(tmp_path):
    return _build_pdf(
        tmp_path / "mixed.pdf",
        [("text", "Alpha page one has a real text layer"), ("scan", "S2"), ("text", "Gamma page three is real text too")],
    )


@pytest.fixture
def scan_pdf(tmp_path):
    return _build_pdf(tmp_path / "scan.pdf", [("scan", "S1"), ("scan", "S2"), ("scan", "S3")])


@pytest.fixture
def text_pdf(tmp_path):
    return _build_pdf(tmp_path / "text.pdf", [("text", "Only a normal text layer on this page here")])


# ── fake vision client ─────────────────────────────────────────


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)


class _Resp:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class FakeClient:
    """Answers ``TRANSCRIPT <n>`` in call order; can fail or answer empty."""

    def __init__(self, fail=False, empty=False, fenced=False):
        self.calls = []
        self.fail, self.empty, self.fenced = fail, empty, fenced
        self._lock = threading.Lock()
        self.chat = self
        self.completions = self

    def create(self, model, messages, timeout):
        url = messages[0]["content"][1]["image_url"]["url"]
        assert url.startswith("data:image/png;base64,")
        with self._lock:
            self.calls.append((model, messages[0]["content"][0]["text"], timeout))
        if self.fail:
            raise RuntimeError("model does not accept images")
        if self.empty:
            return _Resp("")
        size = len(base64.b64decode(url.split(",", 1)[1]))
        body = f"TRANSCRIPT {size}"
        return _Resp(f"```markdown\n{body}\n```" if self.fenced else body)


def _config(**llm_overrides):
    cfg = OmniDocConfig()
    fields = {
        "enabled": True, "base_url": "http://localhost:11434/v1", "api_key": "sk-test",
        "model": "vision-x", "pdf_vision": True,
    }
    fields.update(llm_overrides)
    cfg.llm = LlmSettings(**fields)
    return cfg.to_engine_kwargs()


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(pdf_vision, "build_client", lambda llm: client)
    return client


# ── config & gating ────────────────────────────────────────────


class TestGating:
    def test_defaults_are_off(self):
        s = LlmSettings()
        assert s.pdf_vision is False
        dumped = s.model_dump()
        for key in ("pdf_vision", "pdf_vision_prompt", "pdf_vision_dpi",
                    "pdf_vision_min_chars", "pdf_vision_max_pages"):
            assert key in dumped

    def test_is_enabled_matrix(self):
        on = _config()
        assert pdf_vision.is_enabled("a.pdf", on)
        assert pdf_vision.is_enabled("A.PDF", on)
        assert not pdf_vision.is_enabled("a.docx", on)
        assert not pdf_vision.is_enabled("https://x.test/a.pdf", on)
        assert not pdf_vision.is_enabled("a.pdf", {**on, "offline_mode": True})
        assert not pdf_vision.is_enabled("a.pdf", OmniDocConfig().to_engine_kwargs())
        assert not pdf_vision.is_enabled("a.pdf", _config(model=""))
        no_switch = _config()
        no_switch["llm"]["pdf_vision"] = False
        assert not pdf_vision.is_enabled("a.pdf", no_switch)

    def test_disabled_output_is_unchanged(self, mixed_pdf, fake):
        plain = MarkItDownEngine().convert_document(mixed_pdf, OmniDocConfig().to_engine_kwargs())
        off = _config()
        off["llm"]["pdf_vision"] = False
        res = MarkItDownEngine().convert_document(mixed_pdf, off)
        assert res.markdown == plain.markdown
        assert res.document.metadata == {}
        assert fake.calls == []


# ── engine integration ─────────────────────────────────────────


class TestEngine:
    def test_mixed_pdf_fills_only_the_scanned_page(self, mixed_pdf, fake):
        res = MarkItDownEngine().convert_document(mixed_pdf, _config())
        assert res.status == ConversionStatus.OK
        assert len(fake.calls) == 1
        md = res.markdown
        a = md.index("Alpha page one")
        v = md.index("<!-- omnidoc:vision page=2 -->")
        t = md.index("TRANSCRIPT")
        g = md.index("Gamma page three")
        assert a < v < t < g
        assert "\f" not in md
        meta = res.document.metadata["pdf_vision"]
        assert meta["pages_total"] == 3
        assert meta["pages_transcribed"] == [2]
        assert meta["pages_failed"] == [] and meta["pages_skipped"] == []
        assert meta["model"] == "vision-x"

    def test_pure_scan_becomes_ok(self, scan_pdf, fake):
        plain = MarkItDownEngine().convert_document(scan_pdf, OmniDocConfig().to_engine_kwargs())
        assert plain.status == ConversionStatus.ERROR  # the bug this feature fixes
        res = MarkItDownEngine().convert_document(scan_pdf, _config())
        assert res.status == ConversionStatus.OK
        assert len(fake.calls) == 3
        positions = [res.markdown.index(f"<!-- omnidoc:vision page={n} -->") for n in (1, 2, 3)]
        assert positions == sorted(positions)
        assert res.document.metadata["pdf_vision"]["pages_transcribed"] == [1, 2, 3]

    def test_custom_prompt_and_timeout_are_used(self, scan_pdf, fake):
        MarkItDownEngine().convert_document(scan_pdf, _config(pdf_vision_prompt="只要原文", timeout=90.0))
        assert all(p == "只要原文" and t == 90.0 for _, p, t in fake.calls)

    def test_default_prompt_is_transcription_not_llm_prompt(self, scan_pdf, fake):
        MarkItDownEngine().convert_document(scan_pdf, _config(prompt="描述图片"))
        assert all(p == pdf_vision.DEFAULT_PROMPT for _, p, _ in fake.calls)

    def test_all_failures_keep_error_and_report(self, scan_pdf, monkeypatch):
        client = FakeClient(fail=True)
        monkeypatch.setattr(pdf_vision, "build_client", lambda llm: client)
        res = MarkItDownEngine().convert_document(scan_pdf, _config())
        assert res.status == ConversionStatus.ERROR
        assert any("PDF 视觉转写失败" in w and "does not accept images" in w for w in res.warnings)
        assert res.document.metadata["pdf_vision"]["pages_failed"] == [1, 2, 3]

    def test_max_pages_caps_calls(self, scan_pdf, fake):
        res = MarkItDownEngine().convert_document(scan_pdf, _config(pdf_vision_max_pages=1))
        assert len(fake.calls) == 1
        assert any("已跳过第 2、3 页" in w for w in res.warnings)
        assert res.document.metadata["pdf_vision"]["pages_skipped"] == [2, 3]

    def test_text_only_pdf_is_untouched(self, text_pdf, fake):
        plain = MarkItDownEngine().convert_document(text_pdf, OmniDocConfig().to_engine_kwargs())
        res = MarkItDownEngine().convert_document(text_pdf, _config())
        assert res.markdown == plain.markdown
        assert res.document.metadata == {}
        assert fake.calls == []

    def test_offline_mode_skips(self, scan_pdf, fake):
        cfg = _config()
        cfg["offline_mode"] = True
        res = MarkItDownEngine().convert_document(scan_pdf, cfg)
        assert fake.calls == [] and res.status == ConversionStatus.ERROR

    def test_chunk_offsets_hold_after_transcription(self, mixed_pdf, fake):
        res = MarkItDownEngine().convert_document(mixed_pdf, _config())
        chunks = get_chunker("fixed").chunk(res.document, {"chunk_size": 40, "chunk_overlap": 5})
        assert chunks
        for c in chunks:
            assert res.document.text[c.start_index:c.end_index] == c.text


# ── apply_pdf_vision edge cases ────────────────────────────────


class TestApply:
    def test_fenced_answer_is_unwrapped(self, scan_pdf, monkeypatch):
        client = FakeClient(fenced=True)
        md, _, _ = pdf_vision.apply_pdf_vision(scan_pdf, "", _config(), client=client)
        assert "```" not in md and "TRANSCRIPT" in md

    def test_empty_answers_warn(self, scan_pdf):
        md, warnings, meta = pdf_vision.apply_pdf_vision(scan_pdf, "", _config(), client=FakeClient(empty=True))
        assert md == ""
        assert any("返回为空" in w for w in warnings)
        assert meta["pages_failed"] == [1, 2, 3]

    def test_no_client_warns(self, scan_pdf, monkeypatch):
        monkeypatch.setattr(pdf_vision, "build_client", lambda llm: None)
        md, warnings, meta = pdf_vision.apply_pdf_vision(scan_pdf, "", _config())
        assert md == "" and meta["pages_failed"] == [1, 2, 3]
        assert any("openai" in w for w in warnings)

    def test_unaligned_output_uses_pdfplumber(self, mixed_pdf):
        md, warnings, _ = pdf_vision.apply_pdf_vision(
            mixed_pdf, "form-path output without page breaks", _config(), client=FakeClient()
        )
        assert any("按页重新抽取" in w for w in warnings)
        assert md.index("Alpha page one") < md.index("TRANSCRIPT") < md.index("Gamma page three")

    def test_unaligned_without_pdfplumber_appends(self, mixed_pdf, monkeypatch):
        monkeypatch.setattr(pdf_vision, "_plumber_segments", lambda source: None)
        md, warnings, _ = pdf_vision.apply_pdf_vision(mixed_pdf, "original text", _config(), client=FakeClient())
        assert md.startswith("original text") and "TRANSCRIPT" in md
        assert any("追加在文末" in w for w in warnings)

    def test_plumber_segments_missing_module(self, monkeypatch, mixed_pdf):
        real_import = builtins.__import__

        def fake_import(name, *a, **k):
            if name == "pdfplumber":
                raise ImportError(name)
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        assert pdf_vision._plumber_segments(mixed_pdf) is None

    def test_missing_pypdfium2_gives_install_hint(self, scan_pdf, monkeypatch):
        monkeypatch.setitem(sys.modules, "pypdfium2", None)
        md, warnings, meta = pdf_vision.apply_pdf_vision(scan_pdf, "", _config(), client=FakeClient())
        assert md == "" and meta is None
        assert warnings == [pdf_vision.INSTALL_HINT]

    def test_render_caps_long_side(self, scan_pdf):
        pdf = pdfium.PdfDocument(scan_pdf)
        try:
            uri = pdf_vision._render_data_uri(pdf, 0, 600)
        finally:
            pdf.close()
        img = Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))
        assert max(img.size) <= pdf_vision.MAX_LONG_SIDE_PX + 1

    @pytest.mark.parametrize(
        "markdown,pages,expected",
        [
            ("a\fb\fc\f", 3, ["a", "b", "c"]),
            ("a\fb\fc", 3, ["a", "b", "c"]),
            ("", 3, ["", "", ""]),
            ("no breaks", 3, None),
        ],
    )
    def test_page_segments(self, markdown, pages, expected):
        assert pdf_vision._page_segments(markdown, pages) == expected

    def test_strip_fence(self):
        assert pdf_vision._strip_fence("```\n# T\nbody\n```") == "# T\nbody"
        assert pdf_vision._strip_fence("plain") == "plain"
        assert pdf_vision._strip_fence("") == ""


# ── CLI / WebUI switches ───────────────────────────────────────


class TestUiSwitches:
    def test_cli_build_config_passes_switch(self):
        from omnidoc.ui import cli

        cfg = cli._build_config(
            "md", False, True, True, False, "fixed", 512, 64, 0, False,
            True, "http://u", "k", "m", "", "openai", True, 7,
        )
        assert cfg.llm.pdf_vision is True and cfg.llm.pdf_vision_max_pages == 7
        default = cli._build_config("md", False, True, True, False, "fixed", 512, 64, 0, False, False, "", "", "", "")
        assert default.llm.pdf_vision is False

    def test_cli_rejects_pdf_vision_without_llm(self, tmp_path):
        typer_testing = pytest.importorskip("typer.testing")
        from omnidoc.ui import cli

        res = typer_testing.CliRunner().invoke(cli.app, ["convert", str(tmp_path / "x.pdf"), "--pdf-vision"])
        assert res.exit_code == 2
        assert "--pdf-vision" in res.output

    def test_webui_build_config_passes_switch(self):
        pytest.importorskip("gradio")
        from omnidoc.ui import webui

        cfg = webui._build_config(
            "md", False, True, True, False, "fixed", 512, 64, 0, False,
            True, "http://u", "k", "m", "", "openai", True,
        )
        assert cfg.llm.pdf_vision is True

    def test_webui_rejects_pdf_vision_without_llm(self):
        pytest.importorskip("gradio")
        from omnidoc.ui import webui

        out = webui._on_convert(
            None, "https://example.com", "md", False, True, True, False, "fixed", 512, 64, 0,
            False, False, "", "", "", "", "openai", True,
        )
        assert out[1] == "校验失败" and "扫描版 PDF" in out[0]
