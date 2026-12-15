import unittest
from pathlib import Path

from sigilc.checker import check_modules
from sigilc.diagnostics import DiagBag, SourceFile
from sigilc.parser import parse_file

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"


def check_file(path: Path):
    text = path.read_text(encoding="utf-8")
    f = SourceFile(path.name, text)
    d = DiagBag()
    res = parse_file(f, d)
    if res.module is not None:
        report = check_modules([res.module], d)
    else:
        report = None
    return d, report, f, text


def codes(path: Path) -> list[str]:
    d, _, _, _ = check_file(path)
    return [x.code for x in d.diags]


def apply_first_fix(diags: DiagBag, text: str, file: SourceFile) -> str:
    diag = next(x for x in diags.sorted() if x.fixes)
    fix = diag.fixes[0]
    assert fix.edits
    out = text
    for e in sorted(fix.edits, key=lambda x: x.start, reverse=True):
        i = file.char_index(e.start)
        j = file.char_index(e.end)
        out = out[:i] + e.new_text + out[j:]
    return out


def check_text(text: str, name="t.sig"):
    f = SourceFile(name, text)
    d = DiagBag()
    res = parse_file(f, d)
    report = check_modules([res.module], d) if res.module else None
    return d, report, f


class CheckerTests(unittest.TestCase):
    def test_example_bank_clean(self):
        d, report, _, _ = check_file(ROOT / "05-示例" / "01-可验证的账户操作.sig")
        self.assertFalse(d.has_errors(), msg=[(x.code, x.message) for x in d.diags])
        self.assertEqual(len(report.tests), 4)
        self.assertEqual(len(report.properties), 1)

    def test_example_mvp_clean(self):
        d, _, _, _ = check_file(ROOT / "05-示例" / "06-MVP-可运行程序.sig")
        self.assertFalse(d.has_errors(), msg=[(x.code, x.message) for x in d.diags])

    def test_positive_fixtures(self):
        for name in ("ok_minimal.sig", "ok_caps.sig", "runtime_contract.sig", "runtime_refine.sig"):
            d, _, _, _ = check_file(FIX / name)
            self.assertFalse(d.has_errors(), msg=(name, [(x.code, x.message) for x in d.diags]))

    def test_type_mismatch(self):
        self.assertIn("E-TYP-0401", codes(FIX / "bad_type.sig"))

    def test_unknown_name(self):
        self.assertIn("E-NAM-0301", codes(FIX / "bad_unknown.sig"))

    def test_missing_effect_and_fix(self):
        d, _, f, text = check_file(FIX / "bad_effect.sig")
        self.assertIn("E-EFF-0501", [x.code for x in d.diags])
        fixed = apply_first_fix(d, text, f)
        d2, _, _ = check_text(fixed, "fixed.sig")
        self.assertFalse(d2.has_errors(), msg=[(x.code, x.message) for x in d2.diags])

    def test_missing_cap_and_fix(self):
        d, _, f, text = check_file(FIX / "bad_cap.sig")
        self.assertIn("E-CAP-0601", [x.code for x in d.diags])
        fixed = apply_first_fix(d, text, f)
        d2, _, _ = check_text(fixed, "fixed.sig")
        self.assertFalse(d2.has_errors(), msg=[(x.code, x.message) for x in d2.diags])

    def test_linear_unconsumed(self):
        self.assertIn("E-LIN-0702", codes(FIX / "bad_linear.sig"))

    def test_use_after_move(self):
        self.assertIn("E-LIN-0701", codes(FIX / "bad_move.sig"))

    def test_cap_use_after_move(self):
        self.assertIn("E-LIN-0701", codes(FIX / "bad_cap_copy.sig"))

    def test_borrow_conflict(self):
        self.assertIn("E-REG-0802", codes(FIX / "bad_borrow.sig"))

    def test_nonexhaustive(self):
        self.assertIn("E-TYP-0405", codes(FIX / "bad_nonexhaustive.sig"))

    def test_lex_error_fixture(self):
        self.assertIn("E-LEX-0101", codes(FIX / "bad_lex.sig"))

    def test_missing_effect_on_call(self):
        self.assertIn("E-EFF-0501", codes(FIX / "bad_effect_call.sig"))

    def test_moved_capability_no_longer_authorizes(self):
        self.assertIn("E-CAP-0601", codes(FIX / "bad_authority_moved.sig"))

    def test_examples_02_04_check_clean(self):
        for rel in ("05-示例/02-能力沙箱工具调用.sig", "05-示例/04-可回放的数据管道.sig"):
            d, _, _, _ = check_file(ROOT / rel)
            self.assertFalse(d.has_errors(), msg=(rel, [(x.code, x.message) for x in d.diags]))

    def test_handler_fixtures_check_clean(self):
        for name in ("handler_resume.sig", "handler_abort.sig", "methods.sig"):
            d, _, _, _ = check_file(FIX / name)
            self.assertFalse(d.has_errors(), msg=(name, [(x.code, x.message) for x in d.diags]))

    def test_session_protocol_wrong_order(self):
        self.assertIn("E-EFF-0503", codes(FIX / "session_wrong_order.sig"))

    def test_effect_requires_are_checked(self):
        text = """module t
use core::prelude
public effect e : requires I64 { op go() -> Unit; }
"""
        d, _, _ = check_text(text)
        self.assertIn("E-TYP-0401", [x.code for x in d.diags])

    def test_hole_reports_typed_diagnostic(self):
        text = """module t
use core::prelude
public fn f() -> I64 { ? }
"""
        d, _, _ = check_text(text)
        self.assertIn("E-TYP-0450", [x.code for x in d.diags])


if __name__ == "__main__":
    unittest.main()
