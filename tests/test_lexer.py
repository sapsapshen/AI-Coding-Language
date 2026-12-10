import unittest

from sigilc.diagnostics import DiagBag, SourceFile
from sigilc.lexer import lex


def toks(text: str):
    f = SourceFile("x.sig", text)
    d = DiagBag()
    return lex(f, d), d


class LexerTests(unittest.TestCase):
    def test_keywords_and_idents(self):
        ts, d = toks('module a::b\nlet mut x = 42; "hi" b"bytes" \'c\' ?')
        kinds = [(t.kind, t.text) for t in ts if t.kind != "EOF"]
        self.assertEqual(kinds[0], ("KW", "module"))
        self.assertIn(("KW", "let"), kinds)
        self.assertIn(("KW", "mut"), kinds)
        self.assertIn(("INT", "42"), kinds)
        self.assertIn(("STR", '"hi"'), kinds)
        self.assertIn(("BYTES", 'b"bytes"'), kinds)
        self.assertIn(("CHAR", "'c'"), kinds)
        self.assertIn(("PUNCT", "?"), kinds)
        self.assertEqual(d.diags, [])

    def test_escapes(self):
        ts, d = toks(r'"a\n\u{1F600}"')
        self.assertEqual(ts[0].value, "a\n😀")
        self.assertEqual(d.diags, [])

    def test_raw_string(self):
        ts, d = toks('r#"a "quoted" b"#')
        self.assertEqual(ts[0].value, 'a "quoted" b')
        self.assertEqual(d.diags, [])

    def test_unterminated_string(self):
        ts, d = toks('"oops')
        self.assertTrue(any(x.code == "E-LEX-0101" for x in d.diags))

    def test_bad_escape(self):
        ts, d = toks(r'"a\q"')
        self.assertTrue(any(x.code == "E-LEX-0102" for x in d.diags))

    def test_numbers(self):
        ts, d = toks("0xFF 0b1010 1_000 3.5 2e3 42u8 1.0f64")
        values = [t.value for t in ts if t.kind != "EOF"]
        self.assertEqual(values[:3], [255, 10, 1000])
        self.assertEqual(values[3], 3.5)
        self.assertEqual(values[4], 2000.0)
        self.assertEqual(ts[5].suffix, "u8")
        self.assertEqual(ts[6].suffix, "f64")
        self.assertEqual(d.diags, [])


if __name__ == "__main__":
    unittest.main()
