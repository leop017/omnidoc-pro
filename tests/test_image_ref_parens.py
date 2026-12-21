"""Image destinations holding balanced parentheses (``a_(1).png``) keep their full URL."""

import unittest

from omnidoc.ai.llm_service import (
    _apply_descriptions,
    _describeable_image_refs,
    extract_image_refs,
)


class ImageRefParensTests(unittest.TestCase):
    def test_balanced_parens_in_url(self):
        md = "![](https://x.com/a_(1).png)"
        self.assertEqual(extract_image_refs(md), [md])
        self.assertEqual(_describeable_image_refs(md), [(md, "https://x.com/a_(1).png")])

    def test_parens_inside_title(self):
        md = '![](a.png "see (fig)")'
        self.assertEqual(_describeable_image_refs(md), [(md, "a.png")])

    def test_text_after_ref_not_swallowed(self):
        md = "![](a.png) and (note)"
        self.assertEqual(extract_image_refs(md), ["![](a.png)"])

    def test_unbalanced_keeps_old_behaviour(self):
        md = "![](a(b.png)"
        self.assertEqual(extract_image_refs(md), [md])

    def test_caption_goes_after_the_line(self):
        md = "![](https://x.com/a_(1).png)\n"
        out = _apply_descriptions(md, ["cap"])
        self.assertIn("> 🖼️ 图片描述：cap", out)
        self.assertTrue(out.startswith("![](https://x.com/a_(1).png)\n"))


if __name__ == "__main__":
    unittest.main()
