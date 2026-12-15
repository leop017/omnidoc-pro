"""Regression tests for the second UI / config / release review round.

7   LLM provider normalised (``.strip().lower()``); unsupported values are
    rejected with exit 2 when the CLI actually uses the LLM.
9   version 0.3.16 everywhere + CI guard that the tag matches the version.
10  exe drag-and-drop: ``omnidoc <existing path>`` runs ``convert``; a frozen
    Windows exe pauses before closing its console.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from omnidoc.core.document import DocumentResult

ROOT = Path(__file__).resolve().parents[1]
ENV = "OMNIDOC_LLM_PROVIDER"


def _cli():
    pytest.importorskip("typer")
    from omnidoc.ui import cli

    return cli


def _runner():
    from typer.testing import CliRunner

    return CliRunner()


class _Ctl:
    def __init__(self):
        self.calls = []

    def convert_batch(self, sources, cfg):
        self.calls.append((list(sources), cfg))
        return [DocumentResult(source=s, markdown="ok") for s in sources]


# ── 7: provider normalisation ────────────────────────────────────


@pytest.mark.parametrize("env", ["ollama", "Ollama", "ollama ", " OLLAMA\t"])
def test_7_env_provider_normalised(monkeypatch, env):
    from omnidoc.ui import cli

    monkeypatch.setenv(ENV, env)
    assert cli._resolve_provider("") == "ollama"
    s = cli._resolve_llm(True, "http://x/v1", "", "m", "", False)
    assert s.provider == "ollama" and s.is_usable()


def test_7_explicit_provider_normalised_and_wins(monkeypatch):
    from omnidoc.ui import cli

    monkeypatch.setenv(ENV, "ollama")
    assert cli._resolve_provider(" OpenAI ") == "openai"
    monkeypatch.setenv(ENV, "   ")
    assert cli._resolve_provider("") == "openai"
    monkeypatch.delenv(ENV)
    assert cli._resolve_provider("") == "openai"
    # resolution never validates: a typo is returned as-is (lower-cased)
    assert cli._resolve_provider("Olama") == "olama"


def test_7_provider_issue():
    from omnidoc.ui import cli

    assert cli._provider_issue("openai") is None
    assert cli._provider_issue("ollama") is None
    msg = cli._provider_issue("olama")
    assert msg and "olama" in msg and "openai/ollama" in msg


@pytest.mark.parametrize("env,expected", [("Ollama", "ollama"), (" ollama ", "ollama"),
                                          ("OPENAI", "openai"), ("bogus", "openai"), ("", "openai")])
def test_7_webui_default_provider_normalised(monkeypatch, env, expected):
    pytest.importorskip("gradio")
    from omnidoc.ui import webui

    monkeypatch.setenv(ENV, env)
    assert webui._default_llm_provider() == expected


def test_7_webui_empty_provider_falls_back_to_normalised_env(monkeypatch):
    pytest.importorskip("gradio")
    from omnidoc.ui import webui

    seen = {}
    monkeypatch.setattr(webui, "test_llm_connection", lambda d: seen.update(d) or "✅")
    monkeypatch.setenv(ENV, "Ollama ")
    webui._on_test_llm("http://x/v1", "", "m", "")
    assert seen["provider"] == "ollama"
    # an explicit radio value is passed through untouched
    webui._on_test_llm("http://x/v1", "", "m", "openai")
    assert seen["provider"] == "openai"


def test_7_test_llm_typo_provider_exits_2(monkeypatch):
    cli = _cli()
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(cli, "test_llm_connection", lambda d: pytest.fail("must not probe"))
    res = _runner().invoke(cli.app, ["test-llm", "--provider", "olama", "--base-url", "http://x/v1"])
    assert res.exit_code == 2 and "olama" in res.output


def test_7_test_llm_bad_env_exits_2(monkeypatch):
    cli = _cli()
    monkeypatch.setenv(ENV, "bogus")
    monkeypatch.setattr(cli, "test_llm_connection", lambda d: pytest.fail("must not probe"))
    res = _runner().invoke(cli.app, ["test-llm"])
    assert res.exit_code == 2 and "bogus" in res.output and ENV in res.output


def test_7_test_llm_env_case_insensitive(monkeypatch):
    cli = _cli()
    seen = {}
    monkeypatch.setenv(ENV, "Ollama ")
    monkeypatch.setattr(cli, "test_llm_connection", lambda d: seen.update(d) or "✅ ok")
    res = _runner().invoke(cli.app, ["test-llm", "--base-url", "http://x/v1", "--model", "m"])
    assert res.exception is None and res.exit_code == 0, res.output
    assert seen["provider"] == "ollama"


@pytest.mark.parametrize(
    "args,env",
    [
        (["convert", "--llm", "--llm-provider", "olama", "a.txt"], None),
        (["convert", "--llm", "a.txt"], "bogus"),
    ],
)
def test_7_convert_llm_bad_provider_exits_2(monkeypatch, args, env):
    cli = _cli()
    if env is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, env)
    monkeypatch.setattr(cli, "get_controller", lambda: pytest.fail("must not convert"))
    res = _runner().invoke(cli.app, args)
    assert res.exit_code == 2 and ("olama" in res.output or "bogus" in res.output)


@pytest.mark.parametrize(
    "args",
    [
        ["convert", "a.txt"],                       # LLM not requested
        ["convert", "--llm", "--offline", "a.txt"],  # LLM requested but off
    ],
)
def test_7_bad_env_does_not_break_plain_convert(monkeypatch, args):
    cli = _cli()
    ctl = _Ctl()
    monkeypatch.setenv(ENV, "bogus")
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    res = _runner().invoke(cli.app, args)
    assert res.exception is None and res.exit_code == 0, res.output
    assert len(ctl.calls) == 1


def test_7_convert_llm_env_normalised(monkeypatch):
    cli = _cli()
    ctl = _Ctl()
    monkeypatch.setenv(ENV, " OLLAMA ")
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    res = _runner().invoke(cli.app, ["convert", "--llm", "a.txt"])
    assert res.exception is None and res.exit_code == 0, res.output
    assert ctl.calls[0][1].llm.provider == "ollama"


# ── 9: version + tag guard ───────────────────────────────────────


def _pyproject_version() -> str:
    # regex, not tomllib: the test suite also runs on Python 3.10
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)


def test_9_versions_in_sync():
    import omnidoc

    version = _pyproject_version()
    assert omnidoc.__version__ == version
    assert (ROOT / "RELEASE_NOTES" / f"{version}.md").is_file()
    assert f"](./{version}.md)" in (ROOT / "RELEASE_NOTES" / "README.md").read_text(encoding="utf-8")
    assert f"当前版本 **{version}**" in (ROOT / "README.md").read_text(encoding="utf-8")


def _guard_step(workflow: str) -> dict:
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = wf["jobs"]["test"]["steps"]
    names = [s.get("name") for s in steps]
    i = names.index("Check tag matches package version")
    # runs before the (slow) install / lint / test steps
    assert i < names.index("Install deps")
    return steps[i]


def _write_tree(tmp: Path, pyproject: str, init: str) -> None:
    (tmp / "omnidoc").mkdir()
    (tmp / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{pyproject}"\n')
    (tmp / "omnidoc" / "__init__.py").write_text(f'"""doc"""\n\nX = 1\n__version__ = "{init}"\n')


@pytest.mark.skipif(sys.platform == "win32", reason="bash guard script")
@pytest.mark.skipif(sys.version_info < (3, 11), reason="guard uses tomllib (CI runs it on 3.11)")
@pytest.mark.parametrize("workflow", ["release.yml", "publish-pypi.yml"])
@pytest.mark.parametrize(
    "input_ref,ref_name,pyproject,init,ok",
    [
        ("", "v0.3.16", "0.3.16", "0.3.16", True),        # tag push, match
        ("", "v0.3.16", "0.3.15", "0.3.15", False),       # tag push, not bumped
        ("", "v0.3.16", "0.3.16", "0.3.15", False),       # __init__ not bumped
        ("", "v0.3.16", "0.3.15", "0.3.16", False),       # pyproject not bumped
        ("v0.3.16", "main", "0.3.16", "0.3.16", True),    # workflow_dispatch input
        ("v0.3.17", "v0.3.16", "0.3.16", "0.3.16", False),  # input wins over ref name
        ("0.3.16", "main", "0.3.16", "0.3.16", True),     # input without leading v
    ],
)
def test_9_tag_guard_script(tmp_path, workflow, input_ref, ref_name, pyproject, init, ok):
    step = _guard_step(workflow)
    assert step["env"]["INPUT_REF"] == "${{ inputs.ref }}"
    _write_tree(tmp_path, pyproject, init)
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "python").symlink_to(sys.executable)
    env = {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ.get('PATH', '')}",
           "INPUT_REF": input_ref, "GITHUB_REF_NAME": ref_name}
    proc = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env,
                          capture_output=True, text=True)
    assert (proc.returncode == 0) is ok, proc.stdout + proc.stderr


def test_9_guard_parses_real_init():
    # the guard reads __version__ via ast; make sure the real file has a literal
    tree = ast.parse((ROOT / "omnidoc" / "__init__.py").read_text(encoding="utf-8"))
    vals = [n.value.value for n in tree.body if isinstance(n, ast.Assign)
            and any(getattr(t, "id", "") == "__version__" for t in n.targets)]
    assert vals == [_pyproject_version()]


# ── 10: exe drag-and-drop ────────────────────────────────────────


def test_10_inject_convert_for_existing_path(tmp_path):
    cli = _cli()
    f = tmp_path / "报告 1.docx"
    f.write_text("x")
    argv = ["omnidoc.exe", str(f), str(tmp_path)]
    assert cli._inject_convert(argv) is True
    assert argv == ["omnidoc.exe", "convert", str(f), str(tmp_path)]
    d = ["omnidoc.exe", str(tmp_path)]
    assert cli._inject_convert(d) is True and d[1] == "convert"


@pytest.mark.parametrize(
    "argv",
    [
        ["omnidoc"],
        ["omnidoc", "convert", "a.md"],
        ["omnidoc", "test-llm"],
        ["omnidoc", "webui"],
        ["omnidoc", "--help"],
        ["omnidoc", "-f"],
        ["omnidoc", "does-not-exist.docx"],
        ["omnidoc", "https://example.com/"],
    ],
)
def test_10_inject_convert_leaves_normal_usage(argv):
    cli = _cli()
    before = list(argv)
    assert cli._inject_convert(argv) is False
    assert argv == before


def test_10_subcommand_wins_over_same_named_file(tmp_path, monkeypatch):
    cli = _cli()
    monkeypatch.chdir(tmp_path)
    for name in ("convert", "webui", "test-llm", "--help"):
        (tmp_path / name).write_text("x")
        argv = ["omnidoc", name]
        assert cli._inject_convert(argv) is False and argv == ["omnidoc", name]


def _run_main(monkeypatch, argv):
    cli = _cli()
    monkeypatch.setattr(sys, "argv", list(argv))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    code = exc.value.code
    return 0 if code is None else code


def test_10_main_drag_and_drop_converts(tmp_path, monkeypatch, capsys):
    cli = _cli()
    f = tmp_path / "a.md"
    f.write_text("# a")
    ctl = _Ctl()
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("not frozen: never pause"))
    assert _run_main(monkeypatch, ["omnidoc", str(f)]) == 0
    assert ctl.calls[0][0] == [str(f)]


def test_10_main_normal_subcommand_unchanged(tmp_path, monkeypatch):
    cli = _cli()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "convert").write_text("x")  # same name as the subcommand
    (tmp_path / "a.md").write_text("# a")
    ctl = _Ctl()
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    assert _run_main(monkeypatch, ["omnidoc", "convert", "a.md"]) == 0
    assert ctl.calls[0][0] == ["a.md"]


@pytest.mark.parametrize(
    "frozen,platform,inserted,no_args,expected",
    [
        (True, "win32", True, False, True),
        (True, "win32", False, True, True),
        (True, "win32", False, False, False),   # `omnidoc.exe convert ...` from a shell
        (False, "win32", True, False, False),   # never when not frozen
        (False, "win32", False, True, False),
        (True, "linux", True, False, False),
    ],
)
def test_10_should_pause(monkeypatch, frozen, platform, inserted, no_args, expected):
    cli = _cli()
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    else:
        monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    assert cli._should_pause(inserted, no_args) is expected


def test_10_frozen_drag_and_drop_pauses_and_keeps_exit_code(tmp_path, monkeypatch):
    cli = _cli()
    f = tmp_path / "a.md"
    f.write_text("# a")
    ctl = _Ctl()
    prompts = []
    monkeypatch.setattr(cli, "get_controller", lambda: ctl)
    monkeypatch.setattr(cli, "_should_pause", lambda inserted, no_args: inserted or no_args)
    monkeypatch.setattr("builtins.input", lambda p="": prompts.append(p) or "")
    assert _run_main(monkeypatch, ["omnidoc", str(f)]) == 0
    assert prompts == ["按回车键退出…"]

    # failure exit code survives the pause
    class _Fail(_Ctl):
        def convert_batch(self, sources, cfg):
            from omnidoc.core.document import ConversionStatus

            return [DocumentResult(source=s, status=ConversionStatus.ERROR) for s in sources]

    monkeypatch.setattr(cli, "get_controller", lambda: _Fail())
    assert _run_main(monkeypatch, ["omnidoc", str(f)]) == 1
    assert len(prompts) == 2


def test_10_frozen_no_args_pauses_after_help(monkeypatch, capsys):
    cli = _cli()
    prompts = []
    monkeypatch.setattr(cli, "_should_pause", lambda inserted, no_args: inserted or no_args)
    monkeypatch.setattr("builtins.input", lambda p="": prompts.append(p) or "")
    _run_main(monkeypatch, ["omnidoc"])
    assert prompts == ["按回车键退出…"]
    assert "convert" in capsys.readouterr().out


@pytest.mark.parametrize("exc", [EOFError, KeyboardInterrupt, RuntimeError])
def test_10_pause_tolerates_missing_stdin(monkeypatch, exc):
    cli = _cli()

    def _boom(*a):
        raise exc()

    monkeypatch.setattr("builtins.input", _boom)
    cli._pause_before_exit()  # must not raise
