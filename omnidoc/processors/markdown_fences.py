"""Fenced code-block helpers shared by the cleaner and the Markdown chunker."""

from __future__ import annotations


def is_fence_opener(fence: str, info: str) -> bool:
    """True when a fence run followed by ``info`` can open a code block.

    ``fence`` is the run of three or more backticks or tildes at the start of
    the line and ``info`` the rest of that line. Per CommonMark, the info
    string of a *backtick* fence may not contain a backtick: a line such as
    ````` ```x``` is inline ````` is a paragraph with inline code, not a
    fence. Tilde fences have no such restriction.
    """
    return not (fence.startswith("`") and "`" in info)
