"""Command-line interface for the Sigil MVP compiler.

Commands: check, build, run, test, explain, version.
All commands support ``--json`` and emit a ``sigil.event/1`` JSONL stream
with a final ``*_done`` event carrying status/exit_code.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import EDITION, TOOL, __version__
from .checker import CheckReport, check_modules
from .diagnostics import Diagnostic, DiagBag, SourceFile, Span
from .hashing import HASH_ALGO, canon_json, digest_json, digest_text
from .interp import Interpreter, RuntimeFault, AssertionFailure, repr_value
from .parser import parse_file
from . import ast

EXPLAIN_DB: dict[str, dict[str, Any]] = {
    "E-TYP-0401": {
        "title": "类型不匹配",
        "summary": "表达式/初始化/返回值的类型与期望类型不一致。",
        "fix_patterns": ["调整表达式类型", "添加显式转换函数", "修正类型注解"],
    },
    "E-EFF-0501": {
        "title": "效果未声明",
        "summary": "函数体执行了某效果操作，但签名效果行中没有该效果。",
        "fix_patterns": ["在 effects 子句中声明效果", "用语言内处理器吸收效果（P2）"],
    },
    "E-CAP-0601": {
        "title": "缺少能力",
        "summary": "执行效果需要的能力 Cap<K> 不在词法作用域内。",
        "fix_patterns": ["增加能力参数", "由调用方传入已衰减能力"],
    },
    "E-LIN-0701": {
        "title": "使用已移动的值",
        "summary": "仿射/线性值已被移动，不能再次使用。",
        "fix_patterns": ["重新获取资源", "调整所有权传递顺序"],
    },
    "E-LIN-0702": {
        "title": "线性值未被消费",
        "summary": "线性值必须在每条控制流路径上恰好消费一次。",
        "fix_patterns": ["调用消费函数", "返回给调用方"],
    },
    "E-REG-0802": {
        "title": "借用冲突",
        "summary": "同一位置上的可变/共享借用重叠，或修改了被借用位置。",
        "fix_patterns": ["缩小借用作用域", "拆分字段借用", "改为传值"],
    },
    "E-TYP-0405": {
        "title": "匹配非穷尽",
        "summary": "match 未覆盖所有构造子。",
        "fix_patterns": ["增加缺失分支", "使用 _ 通配（谨慎）"],
    },
    "E-TST-1701": {"title": "测试断言失败", "summary": "assert/assert_eq 失败。", "fix_patterns": ["修正实现或期望值"]},
    "E-TST-1702": {"title": "属性测试反例", "summary": "属性测试发现反例（含种子与最小输入）。", "fix_patterns": ["修复实现", "收窄属性前提"]},
    "E-RUN-1603": {"title": "契约运行时监控失败", "summary": "requires/ensures 或细化类型谓词在运行时为假。", "fix_patterns": ["修正实现或契约"]},
    "E-EFF-0502": {"title": "效果未被处理", "summary": "效果操作没有被 handle 子句或宿主处理器接住。", "fix_patterns": ["用 handle 提供 mock/恢复", "等待 P3 宿主效果"]},
    "E-PAR-0201": {"title": "语法/特性不支持", "summary": "解析失败或该构造不在 MVP 范围内。", "fix_patterns": ["检查语法", "查看 IMPLEMENTATION-NOTES.md 的支持矩阵"]},
    "E-NAM-0301": {"title": "名称未解析", "summary": "引用了未定义的名称/类型/模块。", "fix_patterns": ["修正拼写", "导入定义"]},
    "E-LIN-0703": {"title": "丢弃线性值", "summary": "线性值不能作为临时值被丢弃。", "fix_patterns": ["显式消费或返回"]},
}


class EventStream:
    def __init__(self, json_mode: bool) -> None:
        self.json_mode = json_mode
        self.seq = 0

    def emit(self, kind: str, payload: Optional[dict[str, Any]] = None,
             status: Optional[str] = None, exit_code: Optional[int] = None) -> None:
        if not self.json_mode:
            return
        ev: dict[str, Any] = {
            "schema": "sigil.event/1",
            "seq": self.seq,
            "kind": kind,
            "payload": payload or {},
        }
        self.seq += 1
        if status is not None:
            ev["status"] = status
        if exit_code is not None:
            ev["exit_code"] = exit_code
        sys.stdout.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
        sys.stdout.flush()


@dataclass
class Loaded:
    modules: list[ast.Module]
    diags: DiagBag
    files: list[SourceFile]


def display_path(path: Path) -> str:
    try:
        rel = os.path.relpath(str(path), os.getcwd())
        if not rel.startswith(".."):
            return rel.replace("\\", "/")
    except ValueError:
        pass
    return str(path).replace("\\", "/")


def collect_sig_files(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        path = Path(p)
        if path.is_dir():
            out.extend(sorted(path.rglob("*.sig"), key=lambda x: str(x).lower()))
        elif path.is_file():
            if path.suffix != ".sig":
                continue
            out.append(path)
        else:
            raise FileNotFoundError(str(path))
    # deterministic unique order
    seen = set()
    unique: list[Path] = []
    for p in out:
        key = str(p.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)
    return unique


def load_and_check(paths: list[str]) -> tuple[Loaded, CheckReport]:
    diags = DiagBag()
    files: list[SourceFile] = []
    modules: list[ast.Module] = []
    for path in collect_sig_files(paths):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            src = SourceFile(display_path(path), "")
            diags.add(Diagnostic(
                "E-LEX-0103", f"无法按 UTF-8 读取源文件：{exc}",
                Span(src, 0, 0),
                phase="lex",
            ))
            continue
        src = SourceFile(display_path(path), text)
        files.append(src)
        res = parse_file(src, diags)
        if res.module is not None:
            modules.append(res.module)
    report = check_modules(modules, diags)
    return Loaded(modules, diags, files), report


def print_diag_human(d: Diagnostic) -> None:
    line, col = d.span.file.line_col(d.span.start)
    print(f"{d.span.file.path}:{line}:{col}: {d.severity}[{d.code}]: {d.message}")
    snip = d.span.snippet()
    if snip:
        print(f"    {snip}")
    for sp, msg in d.labels:
        l2, c2 = sp.file.line_col(sp.start)
        print(f"    note {sp.file.path}:{l2}:{c2}: {msg}")
    if d.fixes:
        for f in d.fixes:
            print(f"    fix: {f.title} ({f.confidence}/{f.safety})")


def emit_diags(events: EventStream, diags: list[Diagnostic], max_diags: Optional[int]) -> list[Diagnostic]:
    shown = diags if max_diags is None or max_diags <= 0 else diags[:max_diags]
    for d in shown:
        events.emit("diag", d.to_json())
    return shown


def build_artifact(loaded: Loaded, report: CheckReport) -> dict[str, Any]:
    modules_json: list[dict[str, Any]] = []
    for m in loaded.modules:
        decls: list[dict[str, Any]] = []
        for d in m.decls:
            if isinstance(d, ast.FnDecl):
                params = ", ".join(f"{p.name}: {typestr(p.type)}" for p in d.params)
                effects = ""
                if d.effects:
                    effects = " effects { " + ", ".join("::".join(p) for p in d.effects.effects) + " }"
                sig = f"fn {d.name}({params}){effects}"
                contracts = {"requires": len(d.requires), "ensures": len(d.ensures)}
                snippet = m.file.text[d.span.start:d.span.end]
                decls.append({
                    "kind": "fn",
                    "name": d.name,
                    "signature": sig,
                    "contracts": contracts,
                    "def_hash": digest_text("sigil.def/1\n" + snippet),
                    "iface_hash": digest_text("sigil.iface/1\n" + sig + json.dumps(contracts, sort_keys=True)),
                })
            elif isinstance(d, ast.TypeDecl):
                snippet = m.file.text[d.span.start:d.span.end]
                shape = type_shape(d)
                decls.append({
                    "kind": "linear_resource" if isinstance(d, ast.ResourceDecl) and d.linear
                            else "resource" if isinstance(d, ast.ResourceDecl)
                            else "type",
                    "name": d.name,
                    "shape": shape,
                    "def_hash": digest_text("sigil.def/1\n" + snippet),
                    "iface_hash": digest_text("sigil.iface/1\n" + d.name + shape),
                })
            elif isinstance(d, ast.EffectDecl):
                ops = ",".join(sorted(o.name for o in d.ops))
                req = ", ".join(typestr(x) for x in d.requires)
                attrs = ",".join(x for x, on in (("replayable", d.replayable), ("audited", d.audited)) if on)
                esig = f"effect {d.name}" + (f" requires {req}" if req else "") + (f" {attrs}" if attrs else "") + f" {{ {ops} }}"
                decls.append({
                    "kind": "effect",
                    "name": d.name,
                    "signature": esig,
                    "def_hash": digest_text("sigil.def/1\n" + m.file.text[d.span.start:d.span.end]),
                    "iface_hash": digest_text("sigil.iface/1\n" + esig),
                })
        decls.sort(key=lambda x: (x["kind"], x["name"], x["def_hash"]))
        module_hash = digest_json({"name": m.name, "decls": decls})
        modules_json.append({
            "name": m.name,
            "source_hash": m.file.file_hash,
            "module_hash": module_hash,
            "decls": decls,
        })
    modules_json.sort(key=lambda x: x["name"])
    project_hash = digest_json([m["module_hash"] for m in modules_json])
    return {
        "schema": "sigil.build/1",
        "tool": TOOL,
        "edition": EDITION,
        "hash_algo": HASH_ALGO,
        "project_hash": project_hash,
        "modules": modules_json,
        "entry": "main" in report.g.fns,
        "diagnostics": {
            "errors": len(loaded.diags.errors()),
            "warnings": len(loaded.diags.warnings()),
        },
    }


def type_shape(d: ast.TypeDecl) -> str:
    if isinstance(d.body, ast.RecordBody):
        return "{ " + ", ".join(f.name + ": " + typestr(f.type) for f in d.body.fields) + " }"
    if isinstance(d.body, ast.VariantBody):
        parts = []
        for c in d.body.ctors:
            if isinstance(c.payload, ast.RecordBody):
                parts.append(c.name + " { " + ", ".join(f.name + ": " + typestr(f.type) for f in c.payload.fields) + " }")
            elif isinstance(c.payload, list):
                parts.append(c.name + "(" + ", ".join(typestr(t) for t in c.payload) + ")")
            else:
                parts.append(c.name)
        return " | ".join(parts)
    return typestr(d.body)


def typestr(te: Optional[ast.TypeExpr]) -> str:
    if te is None:
        return "Unit"
    if isinstance(te, ast.TyName):
        base = "::".join(te.path)
        if te.args:
            return base + "<" + ", ".join(typestr(a) for a in te.args) + ">"
        return base
    if isinstance(te, ast.TyRef):
        return ("&mut " if te.mutable else "&") + typestr(te.inner)
    if isinstance(te, ast.TyRefine):
        return typestr(te.base)
    if isinstance(te, ast.TyTuple):
        return "(" + ", ".join(typestr(x) for x in te.items) + ")"
    if isinstance(te, ast.TySession):
        return "session"
    if isinstance(te, ast.TyDual):
        return "dual " + "::".join(te.path)
    return "?"


# ------------------------------------------------------------------ commands


def cmd_check(args: argparse.Namespace) -> int:
    events = EventStream(args.json)
    try:
        loaded, report = load_and_check(args.paths)
    except FileNotFoundError as exc:
        print(f"sigil: 路径不存在: {exc}", file=sys.stderr)
        events.emit("check_done", {"error": "path not found"}, "error", 7)
        return 7
    diags = loaded.diags.sorted()
    shown = emit_diags(events, diags, args.max_diags)
    if not args.json:
        for d in shown:
            print_diag_human(d)
        errs = len(loaded.diags.errors())
        warns = len(loaded.diags.warnings())
        print(f"{'error' if errs else 'ok'}: {errs} error(s), {warns} warning(s), "
              f"{len(loaded.modules)} module(s)")
    exit_code = 2 if loaded.diags.has_errors() else 0
    events.emit("check_done", {
        "errors": len(loaded.diags.errors()),
        "warnings": len(loaded.diags.warnings()),
        "modules": [m.name for m in loaded.modules],
        "truncated": len(shown) < len(diags),
    }, "error" if exit_code else "ok", exit_code)
    return exit_code


def cmd_build(args: argparse.Namespace) -> int:
    events = EventStream(args.json)
    try:
        loaded, report = load_and_check(args.paths)
    except FileNotFoundError as exc:
        print(f"sigil: 路径不存在: {exc}", file=sys.stderr)
        events.emit("build_done", {"error": "path not found"}, "error", 7)
        return 7
    diags = loaded.diags.sorted()
    if not args.json:
        for d in diags:
            print_diag_human(d)
    else:
        for d in diags:
            events.emit("diag", d.to_json())
    if loaded.diags.has_errors():
        if not args.json:
            print(f"build failed: {len(loaded.diags.errors())} error(s)")
        events.emit("build_done", {"errors": len(loaded.diags.errors())}, "error", 2)
        return 2
    artifact = build_artifact(loaded, report)
    out_dir = Path(args.out or ".sigil/build")
    out_dir.mkdir(parents=True, exist_ok=True)
    name = artifact["project_hash"].replace("b3:", "") + ".json"
    out_path = out_dir / name
    data = canon_json(artifact) + "\n"
    out_path.write_text(data, encoding="utf-8")
    if not args.json:
        print(f"artifact: {display_path(out_path)}")
        print(f"project:  {artifact['project_hash']}")
        print(f"modules:  {len(artifact['modules'])}; algorithm: {HASH_ALGO}")
    events.emit("artifact", {
        "path": display_path(out_path),
        "project_hash": artifact["project_hash"],
        "modules": len(artifact["modules"]),
    })
    events.emit("build_done", {
        "artifact": display_path(out_path),
        "project_hash": artifact["project_hash"],
    }, "ok", 0)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    events = EventStream(args.json)
    try:
        loaded, report = load_and_check(args.paths)
    except FileNotFoundError as exc:
        print(f"sigil: 路径不存在: {exc}", file=sys.stderr)
        events.emit("run_done", {"error": "path not found"}, "error", 7)
        return 7
    diags = loaded.diags.sorted()
    if args.json:
        for d in diags:
            events.emit("diag", d.to_json())
    else:
        for d in diags:
            print_diag_human(d)
    if loaded.diags.has_errors():
        events.emit("run_done", {"errors": len(loaded.diags.errors())}, "error", 2)
        return 2
    it = Interpreter(report)
    events.emit("run_start", {"modules": [m.name for m in loaded.modules]})
    try:
        value = it.run_main()
    except RuntimeFault as exc:
        payload = {
            "schema": "sigil.error/1",
            "code": exc.code,
            "message": exc.message,
            "detail": exc.detail,
        }
        if exc.span is not None:
            payload["span"] = {
                "file": exc.span.file.path,
                "file_hash": exc.span.file.file_hash,
                "range": {"start": exc.span.start, "end": exc.span.end},
            }
        if args.json:
            events.emit("runtime_error", payload)
        else:
            print(f"runtime error[{exc.code}]: {exc.message}")
        events.emit("run_done", {"error": exc.code}, "error", 6)
        return 6
    if args.json:
        events.emit("run_done", {"result": repr_value(value)}, "ok", 0)
    else:
        print(f"=> {repr_value(value)}")
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    events = EventStream(args.json)
    try:
        loaded, report = load_and_check(args.paths)
    except FileNotFoundError as exc:
        print(f"sigil: 路径不存在: {exc}", file=sys.stderr)
        events.emit("test_done", {"error": "path not found"}, "error", 7)
        return 7
    diags = loaded.diags.sorted()
    if args.json:
        for d in diags:
            events.emit("diag", d.to_json())
    else:
        for d in diags:
            print_diag_human(d)
    if loaded.diags.has_errors():
        events.emit("test_done", {"errors": len(loaded.diags.errors())}, "error", 2)
        return 2
    it = Interpreter(report)
    outcomes = []
    total = 0
    for module, test in report.tests:
        if args.filter and args.filter not in test.name:
            continue
        total += 1
        out = it.run_test(module, test)
        outcomes.append(out)
        events.emit("test_case", {
            "test_id": out.test_id,
            "name": out.name,
            "kind": out.kind,
            "status": out.status,
            "code": out.code,
            "message": out.message,
        })
        if not args.json:
            suffix = f" [{out.code}] {out.message}" if out.status == "fail" else ""
            print(f"{out.status}: {out.name}{suffix}")
    for module, prop in report.properties:
        if args.filter and args.filter not in prop.name:
            continue
        total += 1
        out = it.run_property(module, prop, cases=args.cases)
        outcomes.append(out)
        payload = {
            "test_id": out.test_id,
            "name": out.name,
            "kind": out.kind,
            "status": out.status,
            "code": out.code,
            "message": out.message,
            "seed": out.seed,
        }
        if out.counterexample is not None:
            payload["counterexample"] = out.counterexample
        events.emit("test_case", payload)
        if not args.json:
            suffix = f" [{out.code}] {out.message}" if out.status == "fail" else ""
            print(f"{out.status}: {out.name} (property){suffix}")
    failed = [o for o in outcomes if o.status != "pass"]
    exit_code = 10 if failed else 0
    events.emit("test_done", {
        "total": total,
        "passed": total - len(failed),
        "failed": len(failed),
    }, "error" if failed else "ok", exit_code)
    if not args.json:
        print(f"tests: {total - len(failed)} passed, {len(failed)} failed")
    return exit_code


def cmd_fix(args: argparse.Namespace) -> int:
    events = EventStream(args.json)
    try:
        loaded, report = load_and_check(args.paths)
    except FileNotFoundError as exc:
        print(f"sigil: 路径不存在: {exc}", file=sys.stderr)
        events.emit("fix_done", {"error": "path not found"}, "error", 7)
        return 7
    diags = loaded.diags.sorted()
    candidates = [d for d in diags if d.fixes]
    if args.diag:
        candidates = [d for d in candidates if d.diag_id == args.diag]
    if not candidates:
        if not args.json:
            print("fix: 没有可用的修复（或指定的诊断 ID 不存在）")
        events.emit("fix_done", {"reason": "no fix available"}, "error", 5)
        return 5
    diag = candidates[0]
    fix = diag.fixes[0]
    if args.fix:
        chosen = [f for f in diag.fixes if f.fix_id == args.fix]
        if not chosen:
            events.emit("fix_done", {"reason": f"fix id {args.fix} not found"}, "error", 5)
            return 5
        fix = chosen[0]
    preview = {
        "diag": diag.to_json(),
        "fix": fix.to_json(),
    }
    if not args.apply:
        if args.json:
            events.emit("fix_preview", preview)
        else:
            print(f"diag {diag.diag_id} [{diag.code}]: {diag.message}")
            print(f"fix: {fix.title} ({fix.confidence}/{fix.safety})")
            for e in fix.edits:
                i = e.file.char_index(e.start)
                j = e.file.char_index(e.end)
                old = e.file.text[i:j]
                print(f"  {e.file.path}: replace {old!r} with {e.new_text!r}")
            print("(dry-run; add --apply to write changes)")
        events.emit("fix_done", {"status": "preview"}, "ok", 0)
        return 0
    if fix.kind != "text":
        events.emit("fix_done", {"reason": f"fix kind {fix.kind} not implemented"}, "error", 5)
        if not args.json:
            print(f"fix: 暂不支持 {fix.kind} 修复")
        return 5
    # locate disk files
    disk_map = {display_path(p): p for p in collect_sig_files(args.paths)}
    grouped: dict[str, list] = {}
    for e in fix.edits:
        grouped.setdefault(e.file.path, []).append(e)
    new_texts: dict[str, str] = {}
    new_hashes: dict[str, str] = {}
    for fpath, edits in grouped.items():
        disk = disk_map.get(fpath)
        if disk is None:
            events.emit("fix_rejected", {
                "code": "E-SPC-1301",
                "message": f"找不到修复目标文件 {fpath}",
            })
            events.emit("fix_done", {"status": "rejected"}, "error", 5)
            return 5
        current = disk.read_text(encoding="utf-8")
        if digest_text(current) != edits[0].file.file_hash:
            events.emit("fix_rejected", {
                "code": "E-SPC-1301",
                "message": f"文件哈希已变化，拒绝应用修复: {fpath}",
            })
            if not args.json:
                print(f"fix rejected[E-SPC-1301]: {fpath} 已在检查后发生变化")
            events.emit("fix_done", {"status": "rejected"}, "error", 5)
            return 5
        # verify preconditions (snippet hashes) against current text
        cur_sf = SourceFile(fpath, current)
        sorted_edits = sorted(edits, key=lambda x: x.start)
        prev_end = -1
        for e in sorted_edits:
            if e.start < prev_end:
                events.emit("fix_rejected", {"code": "E-SPC-1302", "message": "修复编辑区间重叠"})
                events.emit("fix_done", {"status": "rejected"}, "error", 5)
                return 5
            prev_end = e.end
            actual = cur_sf.slice_bytes(e.start, e.end)
            if digest_text(actual) != e.to_json()["expect_snippet_hash"]:
                events.emit("fix_rejected", {
                    "code": "E-SPC-1301",
                    "message": f"片段哈希不匹配: {fpath}@{e.start}:{e.end}",
                })
                events.emit("fix_done", {"status": "rejected"}, "error", 5)
                return 5
        out = current
        for e in sorted(edits, key=lambda x: x.start, reverse=True):
            i = cur_sf.char_index(e.start)
            j = cur_sf.char_index(e.end)
            out = out[:i] + e.new_text + out[j:]
        new_texts[fpath] = out
    # backup + atomic writes
    backup_dir = Path(".sigil/fix-backup")
    backup_dir.mkdir(parents=True, exist_ok=True)
    for fpath, out in new_texts.items():
        disk = disk_map[fpath]
        current = disk.read_text(encoding="utf-8")
        (backup_dir / (digest_text(current)[3:][:16] + "-" + disk.name + ".bak")).write_text(current, encoding="utf-8")
        tmp = disk.with_name(disk.name + ".sigil-tmp")
        tmp.write_text(out, encoding="utf-8")
        os.replace(tmp, disk)
        new_hashes[fpath] = digest_text(out)
    # re-check
    loaded2, report2 = load_and_check(args.paths)
    before_ids = {d.diag_id for d in diags if d.severity == "error"}
    after_ids = {d.diag_id for d in loaded2.diags.sorted() if d.severity == "error"}
    introduced = sorted(after_ids - before_ids)
    resolved = sorted(before_ids - after_ids)
    status = "applied"
    exit_code = 0
    if introduced:
        status = "postcheck-failed"
        exit_code = 5
    payload = {
        "diag": diag.diag_id,
        "fix": fix.fix_id,
        "files": new_hashes,
        "delta": {"resolved": resolved, "introduced": introduced},
        "status": status,
    }
    if args.json:
        events.emit("fix_applied", payload)
    else:
        print(f"fix applied: {fix.title}")
        print(f"resolved: {len(resolved)}; introduced: {len(introduced)}")
        for fpath, h in new_hashes.items():
            print(f"  {fpath} -> {h}")
    events.emit("fix_done", payload, "ok" if exit_code == 0 else "error", exit_code)
    return exit_code


def cmd_explain(args: argparse.Namespace) -> int:
    info = EXPLAIN_DB.get(args.code)
    payload: dict[str, Any] = {
        "schema": "sigil.explain/1",
        "code": args.code,
    }
    if info:
        payload.update(info)
        payload["docs_anchor"] = f"sigil-doc://codes/{args.code}"
    else:
        payload.update({
            "title": "未知错误码",
            "summary": "该错误码不在 MVP 解释库中；请查阅错误码注册表。",
        })
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{args.code}: {payload.get('title')}")
        print(payload.get("summary", ""))
        for p in payload.get("fix_patterns", []) or []:
            print(f"- {p}")
    return 0 if info else 2


def cmd_version(args: argparse.Namespace) -> int:
    payload = {
        "schema": "sigil.version/1",
        "tool": TOOL,
        "version": __version__,
        "edition": EDITION,
        "hash_algo": HASH_ALGO,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "protocols": ["sigil.diag/1", "sigil.patch/1(partial)", "sigil.event/1", "sigil.manifest/1(stub)"],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{TOOL} (edition {EDITION})")
        print(f"hash: {HASH_ALGO}; python {payload['python']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sigil", description="Sigil compiler MVP (subset)")
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", help="emit sigil.event/1 JSONL")
        sp.add_argument("--max-diags", type=int, default=None)
        sp.add_argument("paths", nargs="+", help=".sig files or directories")

    pc = sub.add_parser("check", help="parse, resolve and type-check")
    add_common(pc)
    pc.set_defaults(func=cmd_check)

    pb = sub.add_parser("build", help="check and emit a deterministic build artifact")
    add_common(pb)
    pb.add_argument("--out", default=None, help="artifact directory (default .sigil/build)")
    pb.set_defaults(func=cmd_build)

    pr = sub.add_parser("run", help="run main() in the given module(s)")
    add_common(pr)
    pr.set_defaults(func=cmd_run)

    pt = sub.add_parser("test", help="run unit tests and properties")
    add_common(pt)
    pt.add_argument("--filter", default=None)
    pt.add_argument("--cases", type=int, default=50)
    pt.set_defaults(func=cmd_test)

    pf = sub.add_parser("fix", help="apply a structured diagnostic fix (dry-run by default)")
    add_common(pf)
    pf.add_argument("--diag", default=None)
    pf.add_argument("--fix", default=None)
    pf.add_argument("--apply", action="store_true")
    pf.set_defaults(func=cmd_fix)

    pe = sub.add_parser("explain", help="explain an error code")
    pe.add_argument("code")
    pe.add_argument("--json", action="store_true")
    pe.set_defaults(func=cmd_explain)

    pv = sub.add_parser("version", help="toolchain/protocol information")
    pv.add_argument("--json", action="store_true")
    pv.set_defaults(func=cmd_version)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SystemExit:
        raise
    except Exception as exc:  # internal error
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps({
                "schema": "sigil.event/1",
                "seq": 0,
                "kind": "internal_error",
                "status": "error",
                "exit_code": 8,
                "payload": {"code": "E-INT-9900", "message": f"{type(exc).__name__}: {exc}"},
            }, ensure_ascii=False, sort_keys=True) + "\n")
        else:
            print(f"sigil: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        if os.environ.get("SIGIL_TRACEBACK") == "1":
            raise
        return 8


if __name__ == "__main__":
    raise SystemExit(main())
