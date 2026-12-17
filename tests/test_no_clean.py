"""--no-clean (CLI) / 关闭默认清洗 (WebUI) keep every line of the converted content."""

from __future__ import annotations

import json

import pytest

_MD = "# 发票\n\n单价\n\n100.00\n100.00\n\n小计\n- 5 -\n[2]\n合计 200.00\n"


def _convert_json(tmp_path, *extra):
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from omnidoc.ui import cli

    src = tmp_path / "inv.md"
    src.write_text(_MD, encoding="utf-8")
    res = CliRunner().invoke(cli.app, ["convert", str(src), "--json", *extra])
    assert res.exit_code == 0, res.output
    out = res.stdout if hasattr(res, "stdout") else res.output
    data = json.loads(out[out.index("["):] if out.lstrip().startswith("[") else out[out.index("{"):])
    return (data[0] if isinstance(data, list) else data)["markdown"]


def test_default_cleaning_unchanged(tmp_path):
    md = _convert_json(tmp_path)
    assert md.count("100.00") == 1
    assert "- 5 -" not in md and "[2]" not in md


def test_cli_no_clean_keeps_every_line(tmp_path):
    md = _convert_json(tmp_path, "--no-clean")
    assert md.count("100.00") == 2
    assert "- 5 -" in md and "[2]" in md


def test_build_config_no_clean_flag():
    from omnidoc.ui import cli

    args = ("md", False, True, True, False, "fixed", 512, 64, 0, False, False, "", "", "", "")
    assert cli._build_config(*args).cleaning.enabled is True
    assert cli._build_config(*args, no_clean=True).cleaning.enabled is False


def test_webui_build_config_no_clean_flag():
    webui = pytest.importorskip("omnidoc.ui.webui")
    args = ("md", False, True, True, False, "fixed", 512, 64, 0, False, False, "", "", "", "")
    assert webui._build_config(*args).cleaning.enabled is True
    assert webui._build_config(*args, no_clean=True).cleaning.enabled is False


def test_no_clean_also_skips_deep_engine_cleaning(tmp_path):
    docx = pytest.importorskip("docx")
    from omnidoc import get_controller
    from omnidoc.core.config import OmniDocConfig

    d = docx.Document()
    for t in ("单价", "100.00", "- 5 -", "[2]"):
        d.add_paragraph(t)
    path = tmp_path / "inv.docx"
    d.save(str(path))
    cfg = OmniDocConfig()
    cfg.cleaning.enabled = False
    md = get_controller().convert(str(path), cfg).markdown
    assert "- 5 -" in md and "[2]" in md
