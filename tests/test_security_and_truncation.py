"""SSRF via IPv4-mapped IPv6, WebUI local image reads, truncated PDF vision."""

from types import SimpleNamespace

import pytest


class _Client:
    def __init__(self, content="text", finish_reason="stop"):
        self.calls = 0
        self._choice = SimpleNamespace(
            finish_reason=finish_reason, message=SimpleNamespace(content=content)
        )
        self.chat = SimpleNamespace(completions=self)

    def create(self, **_):
        self.calls += 1
        return SimpleNamespace(choices=[self._choice])


_LLM = {"enabled": True, "base_url": "http://llm.invalid/v1", "model": "m", "api_key": "k"}


@pytest.mark.parametrize(
    "host",
    ["[::ffff:100.100.100.200]", "[::ffff:100.64.0.1]", "[::ffff:127.0.0.1]"],
)
def test_ipv4_mapped_private_address_is_blocked(host):
    from omnidoc.engines.markitdown_engine import _is_safe_url

    assert not _is_safe_url(f"http://{host}/")


def test_webui_does_not_send_local_files_to_llm(tmp_path, monkeypatch):
    pytest.importorskip("gradio")
    pytest.importorskip("markitdown")
    from omnidoc.ai import llm_service
    from omnidoc.ui.webui import _on_convert

    private = tmp_path / "private.png"
    private.write_bytes(b"\x89PNG\r\n\x1a\n0000")
    upload = tmp_path / "upload" / "a.md"
    upload.parent.mkdir()
    upload.write_text(f"![]({private.as_posix()})\n", encoding="utf-8")
    client = _Client()
    monkeypatch.setattr(llm_service, "build_client", lambda _: client)

    _on_convert(
        [str(upload)], "", "md", False, True, True, False, "fixed", 512, 64, 0,
        False, True, _LLM["base_url"], "k", "m", "",
    )

    assert client.calls == 0


@pytest.mark.parametrize(
    "finish_reason, warned", [("length", True), ("content_filter", True), ("stop", False)]
)
def test_truncated_transcript_is_reported(tmp_path, finish_reason, warned):
    pytest.importorskip("pypdfium2")
    image = pytest.importorskip("PIL.Image")
    from omnidoc.ai.pdf_vision import apply_pdf_vision

    scan = tmp_path / "scan.pdf"
    image.new("RGB", (50, 50), "white").save(scan)

    markdown, warnings, _ = apply_pdf_vision(
        str(scan), "", {"llm": _LLM}, client=_Client("total 1,2", finish_reason)
    )

    assert "total 1,2" in markdown
    assert any("不完整" in w for w in warnings) is warned


@pytest.mark.parametrize(
    "answer, closed",
    [
        ("```markdown\ntotal 1,2", "```markdown\ntotal 1,2\n```"),
        ("a\n~~~~\nb", "a\n~~~~\nb\n~~~~"),
        ("```\nx\n```\ny", "```\nx\n```\ny"),
    ],
)
def test_cut_off_fence_is_closed(answer, closed):
    from omnidoc.ai.pdf_vision import _transcribe_one

    client = _Client(answer, "length")

    assert _transcribe_one(client, _LLM, "data:image/png;base64,") == closed
