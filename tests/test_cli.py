import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT, cli_json_events, fixture, run_cli

EX1 = str(ROOT / "05-示例" / "01-可验证的账户操作.sig")
EX6 = str(ROOT / "05-示例" / "06-MVP-可运行程序.sig")


class CliTests(unittest.TestCase):
    def test_check_ok_human(self):
        p = run_cli("check", EX1)
        self.assertEqual(p.returncode, 0, msg=p.stderr + p.stdout)
        self.assertIn("0 error", p.stdout)

    def test_check_json_stream(self):
        p = run_cli("check", EX1, "--json")
        self.assertEqual(p.returncode, 0)
        events = cli_json_events(p.stdout)
        self.assertTrue(events)
        self.assertEqual(events[-1]["kind"], "check_done")
        self.assertEqual(events[-1]["status"], "ok")
        self.assertEqual(events[-1]["exit_code"], 0)
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, list(range(len(seqs))))

    def test_check_error_exit2_and_diag_event(self):
        p = run_cli("check", fixture("bad_type.sig"), "--json")
        self.assertEqual(p.returncode, 2)
        events = cli_json_events(p.stdout)
        diags = [e["payload"] for e in events if e["kind"] == "diag"]
        self.assertTrue(any(d["code"] == "E-TYP-0401" for d in diags))
        self.assertEqual(events[-1]["kind"], "check_done")
        self.assertEqual(events[-1]["status"], "error")

    def test_test_command(self):
        p = run_cli("test", EX1, "--json", "--cases", "10")
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        events = cli_json_events(p.stdout)
        cases = [e["payload"] for e in events if e["kind"] == "test_case"]
        self.assertEqual(len(cases), 5)
        self.assertTrue(all(c["status"] == "pass" for c in cases))
        self.assertEqual(events[-1]["kind"], "test_done")
        self.assertEqual(events[-1]["exit_code"], 0)

    def test_test_failure_exit10(self):
        p = run_cli("test", fixture("runtime_contract.sig"), "--json")
        self.assertEqual(p.returncode, 10)
        events = cli_json_events(p.stdout)
        case = next(e["payload"] for e in events if e["kind"] == "test_case")
        self.assertEqual(case["status"], "fail")
        self.assertEqual(case["code"], "E-RUN-1603")

    def test_run_example(self):
        p = run_cli("run", EX6)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        self.assertIn("=> 12", p.stdout)

    def test_run_json(self):
        p = run_cli("run", EX6, "--json")
        self.assertEqual(p.returncode, 0)
        events = cli_json_events(p.stdout)
        done = events[-1]
        self.assertEqual(done["kind"], "run_done")
        self.assertEqual(done["payload"]["result"], "12")

    def test_run_contract_failure_exit6(self):
        p = run_cli("run", fixture("run_contract_fail.sig"), "--json")
        self.assertEqual(p.returncode, 6)
        events = cli_json_events(p.stdout)
        err = next(e["payload"] for e in events if e["kind"] == "runtime_error")
        self.assertEqual(err["code"], "E-RUN-1603")

    def test_build_is_deterministic(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td) / "a"
            b = Path(td) / "b"
            p1 = run_cli("build", EX1, "--out", str(a))
            p2 = run_cli("build", EX1, "--out", str(b))
            self.assertEqual(p1.returncode, 0, msg=p1.stdout + p1.stderr)
            self.assertEqual(p2.returncode, 0, msg=p2.stdout + p2.stderr)
            fa = list(a.glob("*.json"))
            fb = list(b.glob("*.json"))
            self.assertEqual(len(fa), 1)
            self.assertEqual(len(fb), 1)
            self.assertEqual(fa[0].name, fb[0].name)
            self.assertEqual(fa[0].read_bytes(), fb[0].read_bytes())
            artifact = json.loads(fa[0].read_text(encoding="utf-8"))
            self.assertEqual(artifact["schema"], "sigil.build/1")
            self.assertTrue(artifact["project_hash"].startswith("b3:"))
            self.assertEqual(len(artifact["modules"]), 1)

    def test_build_error_exit2(self):
        p = run_cli("build", fixture("bad_type.sig"), "--json")
        self.assertEqual(p.returncode, 2)
        events = cli_json_events(p.stdout)
        self.assertEqual(events[-1]["kind"], "build_done")
        self.assertEqual(events[-1]["exit_code"], 2)

    def test_missing_path_exit7(self):
        p = run_cli("check", "does/not/exist.sig")
        self.assertEqual(p.returncode, 7)

    def test_fix_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bad_effect.sig"
            src.write_text(Path(fixture("bad_effect.sig")).read_text(encoding="utf-8"), encoding="utf-8")
            before = src.read_bytes()
            p = run_cli("fix", str(src), "--json")
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            self.assertEqual(src.read_bytes(), before)
            events = cli_json_events(p.stdout)
            self.assertTrue(any(e["kind"] == "fix_preview" for e in events))

    def test_fix_apply_and_recheck(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bad_effect.sig"
            src.write_text(Path(fixture("bad_effect.sig")).read_text(encoding="utf-8"), encoding="utf-8")
            p = run_cli("fix", str(src), "--apply", "--json")
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            events = cli_json_events(p.stdout)
            applied = next(e["payload"] for e in events if e["kind"] == "fix_applied")
            self.assertEqual(applied["status"], "applied")
            self.assertGreaterEqual(len(applied["delta"]["resolved"]), 1)
            text = src.read_text(encoding="utf-8")
            self.assertIn("effects", text)
            self.assertIn("tick", text)
            p2 = run_cli("check", str(src))
            self.assertEqual(p2.returncode, 0, msg=p2.stdout + p2.stderr)

    def test_all_examples_check_together(self):
        p = run_cli("check", str(ROOT / "05-示例"))
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        self.assertIn("5 module", p.stdout.replace("modules", "module"))

    def test_all_examples_test_together(self):
        p = run_cli("test", str(ROOT / "05-示例"), "--json", "--cases", "10")
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        events = cli_json_events(p.stdout)
        cases = [e["payload"] for e in events if e["kind"] == "test_case"]
        self.assertEqual(len(cases), 9)
        self.assertTrue(all(c["status"] == "pass" for c in cases))
        self.assertEqual(events[-1]["kind"], "test_done")

    def test_build_all_examples_deterministic(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td) / "a"
            b = Path(td) / "b"
            p1 = run_cli("build", str(ROOT / "05-示例"), "--out", str(a))
            p2 = run_cli("build", str(ROOT / "05-示例"), "--out", str(b))
            self.assertEqual(p1.returncode, 0, msg=p1.stdout + p1.stderr)
            self.assertEqual(p2.returncode, 0, msg=p2.stdout + p2.stderr)
            fa = list(a.glob("*.json"))
            fb = list(b.glob("*.json"))
            self.assertEqual(len(fa), 1)
            self.assertEqual(fa[0].read_bytes(), fb[0].read_bytes())
            artifact = json.loads(fa[0].read_text(encoding="utf-8"))
            self.assertEqual(len(artifact["modules"]), 5)

    def test_version_and_explain(self):
        p = run_cli("version", "--json")
        self.assertEqual(p.returncode, 0)
        v = json.loads(p.stdout)
        self.assertEqual(v["schema"], "sigil.version/1")
        p2 = run_cli("explain", "E-EFF-0501", "--json")
        self.assertEqual(p2.returncode, 0)
        ex = json.loads(p2.stdout)
        self.assertEqual(ex["code"], "E-EFF-0501")
        self.assertIn("title", ex)


if __name__ == "__main__":
    unittest.main()
