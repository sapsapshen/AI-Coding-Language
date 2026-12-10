import unittest
from pathlib import Path

from sigilc.checker import check_modules
from sigilc.diagnostics import DiagBag, SourceFile
from sigilc.interp import Interpreter, RuntimeFault, repr_value
from sigilc.parser import parse_file

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"


def checked(path: Path):
    text = path.read_text(encoding="utf-8")
    f = SourceFile(path.name, text)
    d = DiagBag()
    res = parse_file(f, d)
    report = check_modules([res.module], d) if res.module else None
    return d, report


class InterpreterTests(unittest.TestCase):
    def test_example_bank_tests_pass(self):
        d, report = checked(ROOT / "05-示例" / "01-可验证的账户操作.sig")
        self.assertFalse(d.has_errors())
        it = Interpreter(report)
        for module, t in report.tests:
            out = it.run_test(module, t)
            self.assertEqual(out.status, "pass", msg=(out.code, out.message, t.name))
        for module, p in report.properties:
            out = it.run_property(module, p, cases=30)
            self.assertEqual(out.status, "pass", msg=(out.code, out.message, out.counterexample))

    def test_example_mvp_main(self):
        d, report = checked(ROOT / "05-示例" / "06-MVP-可运行程序.sig")
        self.assertFalse(d.has_errors())
        value = Interpreter(report).run_main()
        self.assertEqual(value, 12)

    def test_contract_failure_is_runtime_trap(self):
        d, report = checked(FIX / "runtime_contract.sig")
        self.assertFalse(d.has_errors())
        it = Interpreter(report)
        module, t = report.tests[0]
        out = it.run_test(module, t)
        self.assertEqual(out.status, "fail")
        self.assertEqual(out.code, "E-RUN-1603")

    def test_refinement_param_failure(self):
        d, report = checked(FIX / "runtime_refine.sig")
        self.assertFalse(d.has_errors())
        it = Interpreter(report)
        module, t = report.tests[0]
        out = it.run_test(module, t)
        self.assertEqual(out.status, "fail")
        self.assertEqual(out.code, "E-RUN-1603")

    def test_refinement_assignment_failure(self):
        d, report = checked(FIX / "runtime_assign_refine.sig")
        self.assertFalse(d.has_errors())
        it = Interpreter(report)
        module, t = report.tests[0]
        out = it.run_test(module, t)
        self.assertEqual(out.status, "fail")
        self.assertEqual(out.code, "E-RUN-1603")

    def test_run_main_contract_failure(self):
        d, report = checked(FIX / "run_contract_fail.sig")
        self.assertFalse(d.has_errors())
        with self.assertRaises(RuntimeFault) as cm:
            Interpreter(report).run_main()
        self.assertEqual(cm.exception.code, "E-RUN-1603")

    def test_no_main(self):
        d, report = checked(FIX / "ok_minimal.sig")
        self.assertFalse(d.has_errors())
        with self.assertRaises(RuntimeFault) as cm:
            Interpreter(report).run_main()
        self.assertEqual(cm.exception.code, "E-NAM-0301")


if __name__ == "__main__":
    unittest.main()
