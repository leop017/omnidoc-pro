"""Guard the README "输出示例" against drifting from real CLI output.

The README shows the output of ``omnidoc convert sales_2025.xlsx -f md`` and
``... --chunk --chunk-strategy markdown --json``. This test rebuilds that
workbook, runs the same commands and checks that:

* the documented Markdown equals the real ``markdown`` (trailing spaces aside);
* the documented JSON has the same keys, at every level, as the real JSON;
* each documented chunk's ``start_index`` / ``end_index`` slice its ``text``
  out of the documented ``markdown``.

Volatile values (``elapsed``) are not compared.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

pytest.importorskip("typer")
from openpyxl import Workbook  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from omnidoc.ui import cli  # noqa: E402

README = Path(__file__).resolve().parent.parent / "README.md"


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index("### 输出示例")
    end = text.index("\n## ", start)
    return text[start:end]


def _block(section: str, lang: str) -> str:
    m = re.search(rf"^(`{{3,}}){lang}\n(.*?)\n\1$", section, re.MULTILINE | re.DOTALL)
    assert m, f"README 输出示例缺少 {lang} 代码块"
    return m.group(2)


def _shape(value):
    """Key structure of a JSON value: dicts -> sorted key tree, lists -> shape of items."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        shapes = []
        for item in value:
            s = _shape(item)
            if s not in shapes:
                shapes.append(s)
        return shapes
    return type(value).__name__ if value is not None else None


def _norm(md: str) -> str:
    return "\n".join(line.rstrip() for line in md.strip().splitlines())


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    d = tmp_path_factory.mktemp("readme")
    path = d / "sales_2025.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "销售汇总"
    for row in (("部门", "金额", "状态"), ("华东", 1234, "已审核"), ("华南", 5678, "待审批"), ("华北", 3210, "已审核")):
        ws.append(row)
    ws2 = wb.create_sheet("明细")
    for row in (("客户", "订单号", "金额", "备注"), ("张三", "ORD-2025-001", 200, "首单"), ("李四", "ORD-2025-002", 450, "VIP")):
        ws2.append(row)
    wb.save(path)
    runner = CliRunner()
    cwd = os.getcwd()
    os.chdir(d)  # the README runs the command next to the file (source: sales_2025.xlsx)
    try:
        res = runner.invoke(cli.app, ["convert", "sales_2025.xlsx", "--chunk", "--chunk-strategy", "markdown", "--json"])
        md_res = runner.invoke(cli.app, ["convert", "sales_2025.xlsx", "-f", "md"])
    finally:
        os.chdir(cwd)
    assert res.exit_code == 0, res.output
    assert md_res.exit_code == 0, md_res.output
    return json.loads(res.stdout), md_res.stdout


def test_markdown_sample_matches_real_output(real):
    data, md_stdout = real
    documented = _block(_section(), "markdown")
    assert _norm(documented) == _norm(data[0]["markdown"])
    assert _norm(documented) in _norm(md_stdout)


def test_json_sample_has_real_structure(real):
    data, _ = real
    documented = json.loads(_block(_section(), "json"))
    assert _shape(documented) == _shape(data)
    for key in ("source", "source_format", "engine", "status", "markdown"):
        assert documented[0][key] == data[0][key], key


def test_json_sample_chunk_offsets_consistent():
    documented = json.loads(_block(_section(), "json"))
    for item in documented:
        assert item["chunk_count"] == len(item["chunks"])
        for c in item["chunks"]:
            assert item["markdown"][c["start_index"] : c["end_index"]] == c["text"]
            assert c["metadata"]["chunk_count"] == len(item["chunks"])
