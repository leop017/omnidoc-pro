from omnidoc.processors.cleaners.word_md import WordMdCleaner

RULES = {"cleaning_rules": {
    "remove_page_numbers": True, "remove_duplicate_headers": True,
    "remove_empty_lines": True, "normalize_spaces": True,
}}


def _clean(s):
    return WordMdCleaner().clean(s, RULES)


def test_whitespace_blanks_between_fenced_blocks_collapse_like_empty_ones():
    ws = _clean("```\nx\n```\n    \n    \n```\ny\n```")
    assert ws == _clean("```\nx\n```\n\n\n```\ny\n```") == "```\nx\n```\n\n```\ny\n```"
    assert _clean(ws) == ws


def test_whitespace_blanks_at_fence_boundary_collapse():
    assert _clean("    a\n    \n    \n```\nb\n```") == "    a\n\n```\nb\n```"
    assert _clean("```\nb\n```\n    \n    \n    a") == "```\nb\n```\n\n    a"
    assert _clean("```\nb\n```\n    \n    ") == "```\nb\n```\n"


def test_blank_lines_inside_fences_still_kept():
    assert _clean("```\n    \n    \nx\n    \n    \n```") == "```\n    \n    \nx\n    \n    \n```".replace("    ", "")
    assert _clean("Text\n\n```\na\n    \n    \n").startswith("Text\n\n```\na\n\n\n")
