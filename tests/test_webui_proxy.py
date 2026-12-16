"""Tests for :func:`omnidoc.ui.webui._prepare_local_proxy_env`.

On Windows the system (registry) proxy must be exported before ``NO_PROXY``
is set, otherwise ``urllib.request.getproxies()`` stops reading the registry
and LLM calls lose the proxy. User-set variables always win.
"""

from __future__ import annotations

import os
import urllib.request

import pytest

pytest.importorskip("gradio")
from omnidoc.ui import webui  # noqa: E402

LOCAL = ["localhost", "127.0.0.1", "::1"]


def _run(monkeypatch, env: dict, *, os_name: str, system: dict | None = None, share: bool = False) -> dict:
    calls = []

    def fake_getproxies():
        calls.append(dict(env))  # snapshot: env must be untouched when read
        return dict(system or {})

    with monkeypatch.context() as m:
        m.setattr(urllib.request, "getproxies", fake_getproxies)
        m.setattr(webui.os, "name", os_name)
        webui._prepare_local_proxy_env(env, share=share)
    env["_getproxies_snapshots"] = calls
    return env


def test_windows_registry_proxy_exported_and_no_proxy_merged(monkeypatch):
    system = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    env = _run(monkeypatch, {}, os_name="nt", system=system)
    assert env["_getproxies_snapshots"] == [{}]  # read before anything was set
    assert env["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert "ALL_PROXY" not in env and "FTP_PROXY" not in env
    assert env["NO_PROXY"].split(",") == LOCAL
    assert env["no_proxy"].split(",") == LOCAL


def test_windows_all_and_ftp_exported_when_present(monkeypatch):
    system = {"http": "http://p:1", "all": "socks5://p:2", "ftp": "http://p:3", "no": "x"}
    env = _run(monkeypatch, {}, os_name="nt", system=system)
    assert env["ALL_PROXY"] == "socks5://p:2" and env["FTP_PROXY"] == "http://p:3"
    assert "HTTPS_PROXY" not in env and "NO_PROXY" in env


def test_windows_existing_env_proxies_untouched(monkeypatch):
    system = {"http": "http://registry:1", "https": "http://registry:1"}
    env = _run(
        monkeypatch,
        {"http_proxy": "http://user:8080", "HTTPS_PROXY": "http://user:8443"},
        os_name="nt",
        system=system,
    )
    assert env["http_proxy"] == "http://user:8080"
    assert "HTTP_PROXY" not in env  # lower-case variant already set by the user
    assert env["HTTPS_PROXY"] == "http://user:8443"


def test_existing_no_proxy_entries_preserved(monkeypatch):
    env = _run(
        monkeypatch,
        {"NO_PROXY": "corp.local, 127.0.0.1", "no_proxy": "*.internal"},
        os_name="nt",
        system={"http": "http://p:1"},
    )
    assert env["NO_PROXY"].split(",") == ["corp.local", "127.0.0.1", "localhost", "::1"]
    assert env["no_proxy"].split(",") == ["*.internal", *LOCAL]


def test_idempotent(monkeypatch):
    env = _run(monkeypatch, {}, os_name="nt", system={"http": "http://p:1"})
    env.pop("_getproxies_snapshots")
    first = dict(env)
    env = _run(monkeypatch, env, os_name="nt", system={"http": "http://p:1"})
    env.pop("_getproxies_snapshots")
    assert env == first


def test_windows_no_system_proxy_exports_nothing(monkeypatch):
    env = _run(monkeypatch, {}, os_name="nt", system={})
    assert not any(k.endswith("_PROXY") and k != "NO_PROXY" for k in env)


def test_non_windows_without_proxy_is_noop(monkeypatch):
    env = _run(monkeypatch, {"PATH": "/bin"}, os_name="posix", system={"http": "http://p:1"})
    env.pop("_getproxies_snapshots")
    assert env == {"PATH": "/bin"}


def test_non_windows_with_env_proxy_merges_local_hosts(monkeypatch):
    env = _run(monkeypatch, {"https_proxy": "http://p:1"}, os_name="posix")
    assert env["_getproxies_snapshots"] == []  # registry is a Windows-only source
    assert env["https_proxy"] == "http://p:1" and "HTTPS_PROXY" not in env
    assert env["NO_PROXY"].split(",") == LOCAL and env["no_proxy"].split(",") == LOCAL


def test_launch_app_prepares_env_before_launch(monkeypatch):
    for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://p:1")
    monkeypatch.setenv("NO_PROXY", "corp.local")
    monkeypatch.setenv("no_proxy", "corp.local")
    seen = {}

    class _Blocks:
        def launch(self, **kw):
            seen["NO_PROXY"] = os.environ["NO_PROXY"]

    monkeypatch.setattr(webui.os, "name", "posix")
    webui.launch_app(_Blocks(), server_name="127.0.0.1", server_port=7860, inbrowser=False)
    assert seen["NO_PROXY"].split(",") == ["corp.local", *LOCAL]


@pytest.mark.parametrize("value", ["*", " * ", "corp.local,*"])
def test_wildcard_no_proxy_left_unchanged(monkeypatch, value):
    env = _run(monkeypatch, {"NO_PROXY": value, "https_proxy": "http://p:1"}, os_name="posix")
    assert env["NO_PROXY"] == value
    assert "no_proxy" not in env  # "*" already bypasses everything
    env = _run(monkeypatch, {"no_proxy": "*", "NO_PROXY": "a.b"}, os_name="nt", system={"http": "http://p:1"})
    assert env["no_proxy"] == "*"
    assert env["NO_PROXY"].split(",") == ["a.b", *LOCAL]


# ── --share: the frpc tunnel inherits the environment ────────────


def test_windows_share_does_not_export_registry_proxy(monkeypatch):
    """frpc dials through http_proxy (case-insensitive on Windows): keep env as baseline."""
    system = {"http": "socks4://127.0.0.1:1080", "https": "socks4://127.0.0.1:1080"}
    env = _run(monkeypatch, {"PATH": "C:\\x"}, os_name="nt", system=system, share=True)
    assert env.pop("_getproxies_snapshots") == []  # registry not even read
    assert env == {"PATH": "C:\\x"}


def test_windows_share_with_user_env_proxy_only_merges_no_proxy(monkeypatch):
    env = _run(
        monkeypatch, {"HTTPS_PROXY": "http://user:8443"}, os_name="nt",
        system={"http": "http://registry:1"}, share=True,
    )
    assert env["_getproxies_snapshots"] == []
    assert "HTTP_PROXY" not in env and env["HTTPS_PROXY"] == "http://user:8443"
    assert env["NO_PROXY"].split(",") == LOCAL


def test_posix_share_behaves_as_without_share(monkeypatch):
    for start in ({"PATH": "/bin"}, {"https_proxy": "http://p:1"}):
        a = _run(monkeypatch, dict(start), os_name="posix", share=True)
        b = _run(monkeypatch, dict(start), os_name="posix", share=False)
        assert a == b


@pytest.mark.parametrize("share, exported", [(False, True), (True, False)])
def test_launch_app_passes_share(monkeypatch, share, exported):
    for k in list(os.environ):
        if k.lower().endswith("_proxy"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://registry:1"})
    monkeypatch.setattr(webui.os, "name", "nt")
    seen = {}

    class _Blocks:
        def launch(self, **kw):
            seen["share"] = kw["share"]
            seen["HTTP_PROXY"] = os.environ.get("HTTP_PROXY")

    try:
        webui.launch_app(_Blocks(), server_name="127.0.0.1", server_port=7860, inbrowser=False, share=share)
    finally:
        for k in ("HTTP_PROXY", "NO_PROXY", "no_proxy"):
            os.environ.pop(k, None)
    assert seen["share"] is share
    assert (seen["HTTP_PROXY"] == "http://registry:1") is exported
