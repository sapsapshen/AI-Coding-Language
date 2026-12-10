import unittest
from pathlib import Path

from sigilc import ast
from sigilc.diagnostics import DiagBag, SourceFile
from sigilc.parser import parse_file

ROOT = Path(__file__).resolve().parents[1]


def parse_text(text: str, name="test.sig"):
    f = SourceFile(name, text)
    d = DiagBag()
    return parse_file(f, d), d


class ParserTests(unittest.TestCase):
    def test_example_bank_parses(self):
        text = (ROOT / "05-示例" / "01-可验证的账户操作.sig").read_text(encoding="utf-8")
        res, d = parse_text(text, "bank.sig")
        self.assertIsNotNone(res.module, msg=str(d.diags))
        names = [getattr(x, "name", "") for x in res.module.decls]
        self.assertIn("Account", names)
        self.assertIn("withdraw", names)
        self.assertEqual(len([x for x in res.module.decls if isinstance(x, ast.TestDecl)]), 4)
        self.assertEqual(len([x for x in res.module.decls if isinstance(x, ast.PropertyDecl)]), 1)
        # contracts and refinements survived parsing
        withdraw = next(x for x in res.module.decls if isinstance(x, ast.FnDecl) and x.name == "withdraw")
        self.assertEqual(len(withdraw.ensures), 2)
        self.assertTrue(isinstance(withdraw.params[1].type, ast.TyRefine))

    def test_optional_semicolons(self):
        text = """module m
use core::prelude
public type A = { x: I64 }
public fn f() -> I64
  ensures result == 1
{ 1 }
"""
        res, d = parse_text(text)
        self.assertIsNotNone(res.module, msg=str(d.diags))

    def test_effect_decl(self):
        text = """module m
use core::prelude
public effect tick : replayable {
  op go(x: Str) -> Unit;
}
"""
        res, d = parse_text(text)
        self.assertIsNotNone(res.module, msg=str(d.diags))
        eff = res.module.decls[0]
        self.assertIsInstance(eff, ast.EffectDecl)
        self.assertTrue(eff.replayable)
        self.assertEqual(eff.ops[0].name, "go")

    def test_record_pattern_and_variant_pipe(self):
        text = """module m
use core::prelude
public type C = | A(I64) | B { x: Str }
public fn f(c: C) -> I64 {
  match c {
    A(n) => n,
    B { x } => 0,
  }
}
"""
        res, d = parse_text(text)
        self.assertIsNotNone(res.module, msg=str(d.diags))

    def test_parse_error_reports(self):
        res, d = parse_text("module m\npublic fn f( {")
        self.assertIsNone(res.module)
        self.assertTrue(any(x.code == "E-PAR-0201" for x in d.diags))


if __name__ == "__main__":
    unittest.main()
