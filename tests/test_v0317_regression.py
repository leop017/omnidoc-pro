"""Regression tests for three behaviour fixes.

* docx -> Markdown (default path): mammoth's redundant backslash escapes
  (``PO\\-2026\\-0115``) are removed, while escapes that matter are kept.
* sentence chunker: CJK terminators split even without trailing whitespace.
* CLI: opt-in ``--strict`` makes a partially failed batch exit 3.
"""

from __future__ import annotations

import io
import json
import random
import re

import pytest

from omnidoc.core.document import Document
from omnidoc.engines.deep._utils import unescape_redundant_md as unesc
from omnidoc.processors.chunkers import sentence as sentence_mod
from omnidoc.processors.chunkers.sentence import SentenceChunker, _split_with_offsets

# ── docx default Markdown: redundant escapes ─────────────────────


class TestUnescapeRedundantMd:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            (r"PO\-2026\-0115", "PO-2026-0115"),
            (r"1,234,567\.89 \(附件\)", "1,234,567.89 (附件)"),
            (r"R\&D Supply Co\., Ltd\.", "R&D Supply Co., Ltd."),
            (r"buyer\_team@example\.com", "buyer_team@example.com"),
            (r"见 \[1\] 与 \[备注\]", "见 [1] 与 [备注]"),
            (r"a \{b\} \<3 \> c", "a {b} <3 > c"),
            ("无反斜杠的文本", "无反斜杠的文本"),
        ],
    )
    def test_redundant_escapes_removed(self, raw, expected):
        assert unesc(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            r"1\. 看起来像有序列表的正文",
            r"\- 看起来像无序列表的正文",
            r"\# 看起来像标题的正文",
            r"\> 看起来像引用的正文",
            r"- \- 列表项里的破折号开头",
            r"1. 1\. 列表项里的编号开头",
            r"标题 \#",                       # 行尾 # 会被当作标题的闭合序列
            r"\*强调\*  \`代码\`  a\\b",     # * ` \ 一律保留
            r"\&amp; \&#35; \&lt;",           # 会被解释成实体的 & 必须保留
            r"\[x\] 任务", r"\[ \] 任务",      # 任务列表样式保留
            r"\[a\]: http://x",               # 引用定义样式保留
            r"\_\_init\_\_",                  # 非词内下划线保留
            r"\- \| \-",                      # 像表格分隔行的内容保留
        ],
    )
    def test_needed_escapes_kept(self, raw):
        assert unesc(raw) == raw

    @pytest.mark.parametrize(
        "raw, expected",
        [
            # 只保留“会改变渲染”的那个转义，其余去掉
            (r"\<b\>x\</b\>", r"\<b>x\</b>"),   # < 保留 -> 不会变成 HTML 标签
            (r"\[a\]\(b\)", r"[a]\(b)"),          # ( 保留 -> 不会变成链接
            (r"\! \[x\]", r"! \[x\]"),             # [x] 任务列表样式保留
        ],
    )
    def test_only_the_load_bearing_escape_is_kept(self, raw, expected):
        assert unesc(raw) == expected

    def test_link_destination_untouched(self):
        raw = r"[链接 a\-b](http://x.com/a\_b\(1\)\-c)"
        assert unesc(raw) == r"[链接 a-b](http://x.com/a\_b\(1\)\-c)"

    @pytest.mark.parametrize("esc", ["\\-", "\\#", "\\.", "\\[", "\\&", "\\_"])
    def test_one_huge_line_stays_linear(self, esc):
        # A single paragraph can be hundreds of KB. The first version sliced
        # the line per escape (quadratic: ~30 s for this input); now ~20 ms.
        import time

        raw = "a" + esc * 50_000
        t0 = time.perf_counter()
        unesc(raw)
        assert time.perf_counter() - t0 < 5.0

    def test_idempotent(self):
        raw = r"PO\-1 \(x\) \[1\] \*y\* 1\. a\_b\_c \# \&amp;"
        assert unesc(unesc(raw)) == unesc(raw)

    def test_multiline_and_list_context(self):
        raw = "# T\\-1\n\n- a\\-b\n- \\- c\n\n1. x\\.y\n2. 2\\. z\n"
        assert unesc(raw) == "# T-1\n\n- a-b\n- \\- c\n\n1. x.y\n2. 2\\. z\n"


def _render_fuzz_corpus(n: int, seed: int):
    """Random documents written by mammoth's own Markdown writer."""
    mw = pytest.importorskip("mammoth.writers.markdown")
    alphabet = (
        list("\\`*_{}[]()#+-.!<>&|:;/= \t")
        + list("ab19xX")
        + ["好", "。", "amp", "35", "lt", "http", "www", "  "]
    )

    def text(r, lo=0, hi=8):
        return "".join(r.choice(alphabet) for _ in range(r.randint(lo, hi)))

    def inline(w, r, depth=0):
        for _ in range(r.randint(1, 4)):
            k = r.random()
            if k < 0.55 or depth > 1:
                w.text(text(r))
            elif k < 0.68:
                w.start("strong")
                inline(w, r, depth + 1)
                w.end("strong")
            elif k < 0.78:
                w.start("em")
                inline(w, r, depth + 1)
                w.end("em")
            elif k < 0.88:
                w.start("a", {"href": "http://e.com/" + text(r, 0, 5)})
                inline(w, r, depth + 1)
                w.end("a")
            elif k < 0.93:
                w.self_closing("img", {"src": "i" + text(r, 0, 4) + ".png", "alt": text(r, 0, 4)})
            else:
                w.self_closing("br")

    def block(w, r):
        k = r.random()
        if k < 0.6:
            w.start("p")
            inline(w, r)
            w.end("p")
        elif k < 0.75:
            lv = r.randint(1, 3)
            w.start(f"h{lv}")
            inline(w, r)
            w.end(f"h{lv}")
        else:
            tag = r.choice(["ul", "ol"])
            w.start(tag)
            for _ in range(r.randint(1, 3)):
                w.start("li")
                inline(w, r)
                w.end("li")
            w.end(tag)

    for i in range(n):
        r = random.Random(seed + i)
        w = mw.MarkdownWriter()
        for _ in range(r.randint(1, 4)):
            block(w, r)
        yield w.as_string()


class TestUnescapeRenderingEquivalence:
    """Property: removing the escapes never changes how CommonMark renders.

    Image ``alt`` text and indented code blocks are excluded: markdown-it
    drops escaped characters from ``alt`` and shows backslashes literally in
    code, so those two spots are not a meaningful oracle.
    """

    @staticmethod
    def _norm(html: str) -> str:
        html = re.sub(r' alt="[^"]*"', ' alt=""', html)
        return re.sub(r"<pre><code>.*?</code></pre>", "<CODE/>", html, flags=re.S)

    def test_rendering_unchanged_and_idempotent(self):
        MarkdownIt = pytest.importorskip("markdown_it").MarkdownIt
        md = MarkdownIt("commonmark").enable("table")
        changed = 0
        for raw in _render_fuzz_corpus(3000, seed=1_000_000):
            out = unesc(raw)
            changed += out != raw
            assert self._norm(md.render(raw)) == self._norm(md.render(out)), (raw, out)
            assert unesc(out) == out, raw
        assert changed > 2000  # the corpus really exercises the rewrite


class TestWordDefaultMarkdown:
    def _docx(self):
        from docx import Document as Docx

        d = Docx()
        d.add_paragraph("合同编号 PO-2026-0115，日期 2026-01-15，金额 1,234,567.89 元，R&D。")
        buf = io.BytesIO()
        d.save(buf)
        buf.seek(0)
        return buf

    def test_default_markdown_has_no_redundant_escapes(self):
        pytest.importorskip("mammoth")
        from omnidoc.engines.deep._word import WordBuilder

        md = WordBuilder()._to_md(self._docx(), "c.docx", 1, enhanced_md=False)
        for needle in ("PO-2026-0115", "2026-01-15", "1,234,567.89", "R&D"):
            assert needle in md
        assert "\\-" not in md and "\\." not in md

    def test_cleaner_still_drops_page_numbers_after_unescape(self):
        from omnidoc.processors.cleaners.word_md import WordMdCleaner

        raw = unesc("正文\n\n\\- 12 \\-\n\n\\[3\\]\n\nP\\. 7\n\n尾")
        rules = {
            "remove_page_numbers": True,
            "remove_duplicate_headers": True,
            "remove_empty_lines": True,
            "normalize_spaces": True,
        }
        out = WordMdCleaner().clean(raw, {"cleaning_rules": rules})
        # identical to what the cleaner produced on the raw mammoth escapes
        raw_escaped = "正文\n\n\\- 12 \\-\n\n\\[3\\]\n\nP\\. 7\n\n尾"
        assert out == WordMdCleaner().clean(raw_escaped, {"cleaning_rules": rules})
        assert "12" not in out and "[3]" not in out and "P. 7" not in out
        assert "正文" in out and "尾" in out


# ── sentence chunker: CJK terminators without whitespace ─────────


class TestSentenceCjkNoWhitespace:
    def test_splits_after_cjk_terminators_without_spaces(self):
        got = [s.text for s in _split_with_offsets("第一句。第二句！第三句？第四句。")]
        assert got == ["第一句。", "第二句！", "第三句？", "第四句。"]

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("他说：“走吧。”我走了。", ["他说：“走吧。”我走了。"]),  # 右引号不被甩到下一句
            ("好。。。再见？！结束", ["好。。。", "再见？！", "结束"]),    # 连续标点不拆
            ("第3.2条价格12.50元。v1.2 不拆。", ["第3.2条价格12.50元。", "v1.2 不拆。"]),
            ("价格（含税。）备注。", ["价格（含税。）备注。"]),
            ("Hello. World! 完了。继续", ["Hello.", "World!", "完了。", "继续"]),
        ],
    )
    def test_boundary_cases(self, text, expected):
        assert [s.text for s in _split_with_offsets(text)] == expected

    def test_offsets_are_exact_slices(self):
        text = "第一句。第二句！ 第三句？\n第四句。"
        for s in _split_with_offsets(text):
            assert text[s.start:s.start + len(s.text)] == s.text

    def test_chunks_end_on_sentence_boundaries(self):
        zh = "".join(f"这是第{i}句话，用来测试中文分句是否正常。" for i in range(1, 41))
        chunks = SentenceChunker().chunk(Document(text=zh), {"chunk_size": 100, "chunk_overlap": 0})
        assert len(chunks) > 5
        assert all(c.text.endswith("。") for c in chunks)
        assert all(zh[c.start_index:c.end_index] == c.text for c in chunks)
        assert "".join(c.text for c in chunks) == zh  # nothing lost, nothing duplicated

    def test_no_character_lost_with_overlap(self):
        zh = "".join(f"第{i}条：甲方应当按期付款。" for i in range(1, 60))
        chunks = SentenceChunker().chunk(Document(text=zh), {"chunk_size": 80, "chunk_overlap": 10})
        covered = set()
        for c in chunks:
            assert zh[c.start_index:c.end_index] == c.text
            covered.update(range(c.start_index, c.end_index))
        assert covered == set(range(len(zh)))

    def test_unchanged_when_no_unspaced_cjk_boundary(self):
        """Differential: identical to the old whitespace-only regex whenever
        the new zero-width branch never fires."""
        old = re.compile(r"(?<=[.!?。！？])\s+")
        new = sentence_mod._BOUNDARY_RE
        r = random.Random(5)
        words = ["Hello", "3.14", "v1.2", "e.g.", "第一句话", "价格12.50元", '"q"', "(a)", "甲方"]
        terms = [".", "!", "?", "。", "！", "？", "。”", "。）", "?!", ""]
        seps = [" ", "  ", "\n", "\n\n", "", "”", "3", "x"]
        compared = 0
        for _ in range(3000):
            text = "".join(
                r.choice(words) + r.choice(terms) + r.choice(seps) for _ in range(r.randint(1, 25))
            )
            if any(m.start() == m.end() for m in new.finditer(text.strip())):
                continue
            size, ov = r.choice([20, 60, 200]), r.choice([0, 5])
            results = []
            for rx in (old, new):
                sentence_mod._BOUNDARY_RE = rx
                try:
                    cs = SentenceChunker().chunk(Document(text=text), {"chunk_size": size, "chunk_overlap": ov})
                finally:
                    sentence_mod._BOUNDARY_RE = new
                results.append([(c.text, c.start_index, c.end_index) for c in cs])
            assert results[0] == results[1], text
            compared += 1
        assert compared > 300


# ── CLI exit codes ───────────────────────────────────────────────


class TestCliBatchExitCodes:
    @pytest.fixture
    def files(self, tmp_path):
        ok = tmp_path / "ok.txt"
        ok.write_text("hello world", encoding="utf-8")
        bad = tmp_path / "bad.docx"
        bad.write_text("not a real docx", encoding="utf-8")
        bad2 = tmp_path / "bad.pdf"
        bad2.write_text("not a real pdf", encoding="utf-8")
        return str(ok), str(bad), str(bad2)

    @staticmethod
    def _run(args):
        from typer.testing import CliRunner

        from omnidoc.ui import cli

        return CliRunner().invoke(cli.app, ["convert", *args])

    def test_all_succeed_exit_0(self, files):
        assert self._run([files[0]]).exit_code == 0

    def test_default_contract_unchanged_one_success_exits_0(self, files):
        # 0.3.16 release notes: only "all failed" returns 1.
        assert self._run([files[0], files[1], files[2]]).exit_code == 0

    def test_all_fail_exit_1(self, files):
        assert self._run([files[1], files[2]]).exit_code == 1
        assert self._run([files[1], files[2], "--strict"]).exit_code == 1

    def test_strict_partial_failure_exit_3(self, files):
        res = self._run([files[0], files[1], files[2], "--strict"])
        assert res.exit_code == 3
        assert "2/3" in res.output

    def test_strict_all_succeed_exit_0(self, files):
        assert self._run([files[0], "--strict"]).exit_code == 0

    def test_strict_keeps_stdout_pure_json(self, files):
        res = self._run([files[0], files[1], "--json", "--strict"])
        assert res.exit_code == 3
        assert len(json.loads(res.stdout)) == 2  # the warning went to stderr

    def test_strict_folder_source_counts_as_failure(self, files, tmp_path):
        assert self._run([files[0], str(tmp_path), "--strict"]).exit_code == 3
