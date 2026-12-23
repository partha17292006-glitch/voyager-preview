import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_dark_theme as theme  # noqa: E402


class DarkTheme(unittest.TestCase):
    def test_generated_file_is_current(self):
        self.assertEqual(theme.OUTPUT.read_text(encoding="utf-8"), theme.build(),
                         "A stylesheet changed. Run: python scripts/build_dark_theme.py")

    def lightness(self, colour):
        r, g, b, _ = theme.parse(colour)
        return theme.oklab(r, g, b)[0]

    def test_colours_reverse_and_photos_keep_theirs(self):
        self.assertLess(self.lightness(theme.dark("#fff", "background", False)), 0.25)  # page goes dark
        self.assertGreater(self.lightness(theme.dark("#162e2a", "color", False)), 0.9)  # ink goes light
        self.assertEqual(theme.dark("white", "color", True), "white")  # text on a photo
        self.assertEqual(theme.dark("#0a2b25ed", "background", False), "#0a2b25ed")  # scrim over a photo
        self.assertTrue(theme.dark("#0c4f4012", "box-shadow", False).startswith("#000000"))  # shadows stay dark
        self.assertEqual(theme.dark("var(--x)", "color", False), "var(--x)")

    def test_rules_keep_their_order_and_media(self):
        css = ".a{color:#000;padding:2px}@media(max-width:800px){.b,.c{background:#fff}}@keyframes k{to{color:red}}"
        out = theme.convert(css)
        self.assertIn('html[data-theme="dark"] .a{color:', out)
        self.assertNotIn("padding", out)
        self.assertIn('@media(max-width:800px){html[data-theme="dark"] .b,html[data-theme="dark"] .c{background:', out)
        self.assertNotIn("keyframes", out)
        self.assertEqual(theme.scope(":root"), 'html[data-theme="dark"]')


if __name__ == "__main__":
    unittest.main()
