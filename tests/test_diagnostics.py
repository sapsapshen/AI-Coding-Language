import json
import re
import unittest
from pathlib import Path

from sigilc.checker import check_modules
from sigilc.diagnostics import DiagBag, SourceFile
from sigilc.hashing import digest_text
from sigilc.parser import parse_file

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"


def run_diags(path: Path):
    text = path.read_text(encoding="utf-8")
    f = SourceFile(path.name, text)
    d = DiagBag()
    res = parse_file(f, d)
    if res.module is not None:
        check_modules([res.module], d)
    return d, f


REQUIRED = {"schema", "id", "code", "severity", "phase", "message", "primary", "docs", "provenance"}
CODE_RE = re.compile(r"^[EW]-[A-Z]{3}-[0-9]{4}$")
ID_RE = re.compile(r"^D-[0-9a-f]{12}$")
HASH_RE = re.compile(r"^b3:[0-9a-f]+$")
PHASES = {"lex", "parse", "resolve", "check", "refine", "build", "patch", "policy", "runtime"}


class DiagnosticTests(unittest.TestCase):
    def test_envelope_shape(self):
        d, _ = run_diags(FIX / "bad_move.sig")
        self.assertTrue(d.diags)
        for diag in d.diags:
            obj = diag.to_json()
            self.assertTrue(REQUIRED.issubset(obj.keys()))
            self.assertEqual(obj["schema"], "sigil.diag/1")
            self.assertRegex(obj["id"], ID_RE)
            self.assertRegex(obj["code"], CODE_RE)
            self.assertIn(obj["phase"], PHASES)
            self.assertIn(obj["severity"], ("error", "warning", "note"))
            p = obj["primary"]
            for k in ("file", "file_hash", "range", "snippet_hash"):
                self.assertIn(k, p)
            self.assertRegex(p["file_hash"], HASH_RE)
            self.assertRegex(p["snippet_hash"], HASH_RE)
            self.assertIsInstance(p["range"]["start"], int)
            self.assertIsInstance(p["range"]["end"], int)
            self.assertLessEqual(p["range"]["start"], p["range"]["end"])
            self.assertIn("url", obj["docs"])
            self.assertIn("rule", obj["provenance"])

    def test_ids_are_deterministic(self):
        d1, _ = run_diags(FIX / "bad_move.sig")
        d2, _ = run_diags(FIX / "bad_move.sig")
        ids1 = [x.diag_id for x in d1.sorted()]
        ids2 = [x.diag_id for x in d2.sorted()]
        self.assertEqual(ids1, ids2)

    def test_ordering_by_position(self):
        d, _ = run_diags(FIX / "bad_move.sig")
        ds = d.sorted()
        self.assertGreaterEqual(len(ds), 2)
        keys = [(x.span.file.path, x.span.start, x.span.end) for x in ds]
        self.assertEqual(keys, sorted(keys))

    def test_snippet_and_hash_are_byte_accurate(self):
        d, f = run_diags(FIX / "bad_lex.sig")
        diag = next(x for x in d.diags if x.code == "E-LEX-0101")
        obj = diag.to_json()
        self.assertIn("unterminated", obj["primary"]["snippet"])
        raw = f.slice_bytes(diag.span.start, diag.span.end)
        self.assertEqual(obj["primary"]["snippet_hash"], digest_text(raw))
        line, col = f.line_col(diag.span.start)
        self.assertEqual(line, 6)

    def test_text_fix_preconditions(self):
        d, f = run_diags(FIX / "bad_effect.sig")
        diag = next(x for x in d.diags if x.code == "E-EFF-0501")
        self.assertTrue(diag.fixes)
        fix = diag.fixes[0].to_json()
        self.assertEqual(fix["kind"], "text")
        self.assertIn(fix["confidence"], ("high", "medium", "low"))
        self.assertIn(fix["safety"], ("exact", "type-directed", "intent-dependent", "unsafe"))
        self.assertTrue(fix["requires"])
        self.assertEqual(fix["requires"][0]["file_hash"], f.file_hash)
        self.assertTrue(fix["edits"])
        e = fix["edits"][0]
        self.assertIn("expect_snippet_hash", e)
        self.assertRegex(e["expect_snippet_hash"], HASH_RE)

    def test_unknown_name_fix_has_suggestion_when_close(self):
        text = """module t
use core::prelude
public fn f() -> I64 {
  let value = 1;
  valu
}
"""
        f = SourceFile("t.sig", text)
        d = DiagBag()
        res = parse_file(f, d)
        check_modules([res.module], d)
        diag = next(x for x in d.diags if x.code == "E-NAM-0301")
        self.assertTrue(diag.fixes)
        fix = diag.fixes[0].to_json()
        self.assertIn("value", fix["title"])
        self.assertEqual(fix["edits"][0]["new_text"], "value")

    def test_official_json_schema_conformance(self):
        try:
            import jsonschema
        except Exception:
            self.skipTest("jsonschema not installed")
        schema_path = ROOT / "06-工具链与协议" / "schemas" / "diag.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        for name in ("bad_move.sig", "bad_effect.sig", "bad_cap.sig", "bad_lex.sig", "bad_type.sig"):
            d, _ = run_diags(FIX / name)
            for diag in d.diags:
                jsonschema.validate(diag.to_json(), schema)

    def test_warning_severity_prefix(self):
        from sigilc.diagnostics import Diagnostic, Span
        f = SourceFile("x.sig", "x")
        diag = Diagnostic("W-NAM-0351", "unused", Span(f, 0, 1))
        self.assertEqual(diag.severity, "warning")
        self.assertEqual(diag.to_json()["severity"], "warning")


if __name__ == "__main__":
    unittest.main()
