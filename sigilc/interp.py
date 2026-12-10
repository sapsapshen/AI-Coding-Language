"""Reference interpreter for the Sigil MVP.

Executes top-level functions, tests and properties. Effects have no host
handlers in the MVP: performing one yields a clear runtime error
(``E-EFF-0502``) instead of silently doing I/O.

Contracts and refinement predicates are enforced as runtime monitors
(verify=monitor profile). SMT discharge is P2 and not implemented.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Optional

from . import ast
from .checker import CheckReport
from .diagnostics import Span
from .hashing import digest_text
from .typesys import (
    FnInfo,
    GlobalEnv,
    INT_NAMES,
    TCap,
    TCon,
    TPrim,
    TRef,
    TRefine,
    Type,
    TUnknown,
    base_compatible,
    strip_refine,
    typ_to_str,
)


class Unit:
    def __repr__(self) -> str:
        return "()"


UNIT = Unit()


@dataclass
class RecordV:
    type_name: str
    fields: dict[str, Any]


@dataclass
class VariantV:
    type_name: str
    ctor: str
    payload: Any = None  # list | dict | None


@dataclass
class RefV:
    target: "Cell"
    mutable: bool


@dataclass
class TupleV:
    items: list[Any]


@dataclass
class Cell:
    value: Any
    mutable: bool = True


class Env:
    def __init__(self, parent: Optional["Env"] = None) -> None:
        self.scopes: list[dict[str, Cell]] = [{}]
        self.parent = parent

    def push(self) -> None:
        self.scopes.append({})

    def pop(self) -> None:
        self.scopes.pop()

    def define(self, name: str, value: Any, mutable: bool = True) -> Cell:
        cell = Cell(value, mutable)
        self.scopes[-1][name] = cell
        return cell

    def lookup(self, name: str) -> Optional[Cell]:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        if self.parent is not None:
            return self.parent.lookup(name)
        return None


class RuntimeFault(Exception):
    def __init__(self, code: str, message: str, span: Optional[Span] = None,
                 detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.span = span
        self.detail = detail or {}


class AssertionFailure(Exception):
    def __init__(self, message: str, span: Optional[Span] = None) -> None:
        super().__init__(message)
        self.message = message
        self.span = span


class ReturnSignal(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


@dataclass
class TestOutcome:
    module: str
    name: str
    kind: str  # test | property
    status: str  # pass | fail
    test_id: str
    code: Optional[str] = None
    message: Optional[str] = None
    seed: Optional[int] = None
    counterexample: Optional[dict[str, Any]] = None


def value_eq(a: Any, b: Any) -> bool:
    if a is UNIT or b is UNIT:
        return a is b
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float, str, bytes)) or isinstance(b, (int, float, str, bytes)):
        return type(a) is type(b) and a == b
    if isinstance(a, RecordV) and isinstance(b, RecordV):
        if a.type_name != b.type_name or a.fields.keys() != b.fields.keys():
            return False
        return all(value_eq(a.fields[k], b.fields[k]) for k in a.fields)
    if isinstance(a, VariantV) and isinstance(b, VariantV):
        if a.type_name != b.type_name or a.ctor != b.ctor:
            return False
        if isinstance(a.payload, list) and isinstance(b.payload, list):
            return len(a.payload) == len(b.payload) and all(value_eq(x, y) for x, y in zip(a.payload, b.payload))
        if isinstance(a.payload, dict) and isinstance(b.payload, dict):
            return a.payload.keys() == b.payload.keys() and all(
                value_eq(a.payload[k], b.payload[k]) for k in a.payload
            )
        return a.payload is None and b.payload is None
    if isinstance(a, TupleV) and isinstance(b, TupleV):
        return len(a.items) == len(b.items) and all(value_eq(x, y) for x, y in zip(a.items, b.items))
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(value_eq(x, y) for x, y in zip(a, b))
    return a == b


def deep_copy(v: Any) -> Any:
    if isinstance(v, RecordV):
        return RecordV(v.type_name, {k: deep_copy(x) for k, x in v.fields.items()})
    if isinstance(v, VariantV):
        if isinstance(v.payload, list):
            p: Any = [deep_copy(x) for x in v.payload]
        elif isinstance(v.payload, dict):
            p = {k: deep_copy(x) for k, x in v.payload.items()}
        else:
            p = None
        return VariantV(v.type_name, v.ctor, p)
    if isinstance(v, TupleV):
        return TupleV([deep_copy(x) for x in v.items])
    if isinstance(v, list):
        return [deep_copy(x) for x in v]
    if isinstance(v, RefV):
        return deep_copy(v.target.value)
    return v


def repr_value(v: Any, depth: int = 0) -> str:
    if v is UNIT:
        return "()"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return repr(v)
    if isinstance(v, bytes):
        return "b" + repr(v)
    if isinstance(v, RecordV):
        inner = ", ".join(f"{k}: {repr_value(x, depth + 1)}" for k, x in v.fields.items())
        return f"{v.type_name} {{ {inner} }}"
    if isinstance(v, VariantV):
        if v.payload is None:
            return v.ctor if "." not in v.type_name else f"{v.type_name}::{v.ctor}"
        if isinstance(v.payload, list):
            return f"{v.ctor}(" + ", ".join(repr_value(x, depth + 1) for x in v.payload) + ")"
        if isinstance(v.payload, dict):
            inner = ", ".join(f"{k}: {repr_value(x, depth + 1)}" for k, x in v.payload.items())
            return f"{v.ctor} {{ {inner} }}"
    if isinstance(v, TupleV):
        return "(" + ", ".join(repr_value(x, depth + 1) for x in v.items) + ")"
    if isinstance(v, list):
        return "[" + ", ".join(repr_value(x, depth + 1) for x in v) + "]"
    if isinstance(v, RefV):
        return f"&{'mut ' if v.mutable else ''}{repr_value(v.target.value, depth + 1)}"
    return repr(v)


class Interpreter:
    def __init__(self, report: CheckReport) -> None:
        self.report = report
        self.g = report.g
        self.old_stack: list[dict[str, Any]] = []
        self.module_by_name: dict[str, ast.Module] = {m.name: m for m in report.modules}
        self.module_of_fn: dict[str, ast.Module] = {}
        for m in report.modules:
            for d in m.decls:
                if isinstance(d, (ast.FnDecl, ast.TestDecl, ast.PropertyDecl)):
                    self.module_of_fn.setdefault(d.name if hasattr(d, "name") else "", m)

    # ------------------------------------------------------------ values

    def make_record(self, ti_name: str, fields: dict[str, Any], span: Span) -> RecordV:
        info = self.g.types.get(ti_name)
        rec = RecordV(ti_name, fields)
        if info:
            for fname, fty in info.fields.items():
                if fname in fields and isinstance(fty, TRefine):
                    self.check_refined(fields[fname], fty, Env(), span)
        return rec

    def check_refined(self, value: Any, ty: Type, env: Env, span: Optional[Span] = None) -> None:
        if isinstance(ty, TRefine):
            self.check_refined(value, ty.base, env, span)
            env.push()
            v = value.target.value if isinstance(value, RefV) else value
            env.define(ty.binder, v, mutable=False)
            ok = self.eval_expr(ty.pred, env)
            env.pop()
            if ok is not True:
                raise RuntimeFault(
                    "E-RUN-1603",
                    f"细化类型监控失败：{ty.binder} = {repr_value(v)} 不满足谓词",
                    span or ty.span,
                    {"binder": ty.binder, "value": repr_value(v)},
                )

    # ------------------------------------------------------------ entry points

    def run_test(self, module: ast.Module, test: ast.TestDecl) -> TestOutcome:
        test_id = "b3:" + digest_text(f"{module.name}::{test.name}")[3:][:16]
        try:
            env = Env()
            self.exec_block(test.body, env)
            return TestOutcome(module.name, test.name, "test", "pass", test_id)
        except AssertionFailure as exc:
            return TestOutcome(module.name, test.name, "test", "fail", test_id,
                               code="E-TST-1701", message=exc.message)
        except RuntimeFault as exc:
            return TestOutcome(module.name, test.name, "test", "fail", test_id,
                               code=exc.code, message=exc.message)

    def run_property(self, module: ast.Module, prop: ast.PropertyDecl, cases: int = 50) -> TestOutcome:
        base_id = digest_text(f"{module.name}::{prop.name}")
        test_id = "b3:" + base_id[3:][:16]
        seed = int(base_id[3:11], 16)
        for attr in prop.attrs:
            if attr.name == "seed" and attr.args and isinstance(attr.args[0].expr, ast.ELit) and attr.args[0].expr.lit_kind == "int":
                seed = int(attr.args[0].expr.value)
        rng = random.Random(seed)
        last_counter: Optional[dict[str, Any]] = None
        for _ in range(cases):
            env = Env()
            values: dict[str, Any] = {}
            try:
                for p in prop.params:
                    ty = getattr(p, "_ty", TUnknown())
                    val = self.generate(ty, rng, env)
                    values[p.name] = deep_copy(val)
                    env.define(p.name, val, mutable=False)
                self.exec_block(prop.body, env)
            except AssertionFailure as exc:
                return TestOutcome(
                    module.name, prop.name, "property", "fail", test_id,
                    code="E-TST-1702", message=exc.message, seed=seed,
                    counterexample={k: repr_value(v) for k, v in values.items()},
                )
            except RuntimeFault as exc:
                return TestOutcome(
                    module.name, prop.name, "property", "fail", test_id,
                    code=exc.code, message=exc.message, seed=seed,
                    counterexample={k: repr_value(v) for k, v in values.items()},
                )
        return TestOutcome(module.name, prop.name, "property", "pass", test_id, seed=seed)

    def run_main(self) -> Any:
        fn = self.g.fns.get("main")
        if fn is None or fn.decl is None:
            raise RuntimeFault("E-NAM-0301", "找不到入口 main()", None)
        if fn.params:
            raise RuntimeFault(
                "E-PAR-0201",
                "MVP run 仅支持无参数的 main()（入口 Env/清单注入计划于 P3）",
                fn.decl.span,
            )
        return self.call_function(fn, [], fn.decl.span)

    # ------------------------------------------------------------ generation

    def generate(self, ty: Type, rng: random.Random, env: Env) -> Any:
        if isinstance(ty, TRefine):
            base = ty.base
            for _ in range(100):
                cand = self.generate(base, rng, env)
                env.push()
                env.define(ty.binder, cand, mutable=False)
                ok = self.eval_expr(ty.pred, env)
                env.pop()
                if ok is True:
                    return cand
            return 0 if isinstance(strip_refine(base), TPrim) and strip_refine(base).name in INT_NAMES else self.generate(base, rng, env)  # type: ignore[union-attr]
        if isinstance(ty, TPrim):
            if ty.name in INT_NAMES:
                return rng.choice([0, 1, 2, 3, 5, 10, 42, 100, 1000, -1, -10])
            if ty.name in ("F32", "F64"):
                return rng.choice([0.0, 1.0, -1.5, 3.25])
            if ty.name == "Bool":
                return rng.choice([True, False])
            if ty.name == "Str":
                return rng.choice(["", "a", "hello", "示例"])
            if ty.name == "Bytes":
                return rng.choice([b"", b"a", b"bytes"])
            if ty.name == "Char":
                return rng.choice(["a", "Z", "λ"])
            return UNIT
        if isinstance(ty, TCon):
            if ty.name == "List":
                elem = ty.args[0] if ty.args else TUnknown()
                n = rng.randint(0, 3)
                return [self.generate(elem, rng, env) for _ in range(n)]
            if ty.name == "Option":
                if rng.random() < 0.2:
                    return VariantV("Option", "None", None)
                return VariantV("Option", "Some", [self.generate(ty.args[0] if ty.args else TUnknown(), rng, env)])
            if ty.name == "Result":
                if rng.random() < 0.5:
                    return VariantV("Result", "Ok", [self.generate(ty.args[0] if ty.args else TUnknown(), rng, env)])
                return VariantV("Result", "Err", [self.generate(ty.args[1] if len(ty.args) > 1 else TUnknown(), rng, env)])
            info = self.g.types.get(ty.name)
            if info and info.kind in ("record", "resource"):
                fields = {k: self.generate(v, rng, env) for k, v in info.fields.items()}
                return self.make_record(ty.name, fields, info.span) if info.span else RecordV(ty.name, fields)
            if info and info.kind == "variant":
                ctor = rng.choice(list(info.ctors.values()))
                if ctor.payload_kind == "none":
                    return VariantV(ty.name, ctor.name, None)
                if ctor.payload_kind == "tuple":
                    return VariantV(ty.name, ctor.name, [self.generate(t, rng, env) for t in ctor.payload_types])
                return VariantV(ty.name, ctor.name, {k: self.generate(v, rng, env) for k, v in ctor.payload_fields.items()})
        return 0

    # ------------------------------------------------------------ statements

    def exec_block(self, block: ast.Block, env: Env) -> Any:
        env.push()
        try:
            for stmt in block.statements:
                self.exec_stmt(stmt, env)
            if block.final_expr is not None:
                return self.eval_expr(block.final_expr, env)
            return UNIT
        finally:
            env.pop()

    def exec_stmt(self, stmt: ast.Stmt, env: Env) -> None:
        if isinstance(stmt, ast.SLet):
            value = self.eval_expr(stmt.value, env)
            if isinstance(stmt.value, ast.EBorrow):
                # keep RefV as-is
                pass
            self.bind_runtime_pattern(stmt.pattern, value, env, mutable=stmt.mutable)
            return
        if isinstance(stmt, ast.SAssign):
            self.assign(stmt, env)
            return
        if isinstance(stmt, ast.SExpr):
            self.eval_expr(stmt.expr, env)
            return
        if isinstance(stmt, ast.SReturn):
            value = UNIT if stmt.value is None else self.eval_expr(stmt.value, env)
            raise ReturnSignal(value)
        if isinstance(stmt, ast.SWhile):
            iterations = 0
            while True:
                cond = self.eval_expr(stmt.cond, env)
                if cond is not True:
                    break
                if stmt.invariant is not None:
                    inv = self.eval_expr(stmt.invariant, env)
                    if inv is not True:
                        raise RuntimeFault("E-RUN-1603", "循环不变量监控失败", stmt.invariant.span)
                self.exec_block(stmt.body, env)
                iterations += 1
                if iterations > 1_000_000:
                    raise RuntimeFault("E-RUN-1605", "燃料耗尽（循环迭代上限）", stmt.span)
            return
        if isinstance(stmt, ast.SFor):
            raise RuntimeFault("E-PAR-0201", "MVP 运行时不支持 for 循环", stmt.span)
        raise RuntimeFault("E-INT-9900", f"未实现的语句 {type(stmt).__name__}", stmt.span)

    def bind_runtime_pattern(self, pat: ast.Pattern, value: Any, env: Env, mutable: bool = False) -> None:
        if isinstance(pat, ast.PWild):
            return
        if isinstance(pat, ast.PVar):
            env.define(pat.name, value, mutable=mutable or pat.mutable)
            return
        if isinstance(pat, ast.PTuple):
            if len(pat.items) == 0:
                return
            if isinstance(value, TupleV) and len(value.items) == len(pat.items):
                for p, v in zip(pat.items, value.items):
                    self.bind_runtime_pattern(p, v, env, mutable)
                return
            raise RuntimeFault("E-INT-9900", "运行时元组模式不匹配", pat.span)
        if isinstance(pat, ast.PName) and len(pat.path) == 1 and not hasattr(pat, "resolved_ctor"):
            env.define(pat.path[0], value, mutable=mutable)
            return
        if isinstance(pat, ast.PCtor) or hasattr(pat, "resolved_ctor"):
            sub = self.match_pattern(pat, value, env)
            if sub is None:
                raise RuntimeFault("E-INT-9900", "运行时模式绑定不匹配", pat.span)
            return
        raise RuntimeFault("E-INT-9900", f"未实现的绑定模式 {type(pat).__name__}", pat.span)

    def assign(self, stmt: ast.SAssign, env: Env) -> None:
        value = self.eval_expr(stmt.value, env)
        target = self.resolve_runtime_place(stmt.place, env)
        if target is None:
            raise RuntimeFault("E-NAM-0301", "无法解析赋值目标", stmt.place.span)
        container, key, fty = target
        if isinstance(container, Cell):
            container.value = value
        elif isinstance(container, RecordV):
            container.fields[key] = value
        elif isinstance(container, dict):
            container[key] = value
        else:
            raise RuntimeFault("E-INT-9900", "赋值目标不可写", stmt.place.span)
        if isinstance(fty, TRefine):
            self.check_refined(value, fty, env, stmt.span)

    def resolve_runtime_place(self, expr: ast.Expr, env: Env):
        if isinstance(expr, ast.EVar):
            cell = env.lookup(expr.path[0]) if len(expr.path) == 1 else None
            if cell is None:
                return None
            if isinstance(cell.value, RefV):
                inner = cell.value.target.value
                return inner, None, None  # whole-ref assignment unsupported
            return cell, None, None
        if isinstance(expr, ast.EField):
            base = self.resolve_runtime_place_value(expr.base, env)
            if base is None:
                return None
            container, path_ty = base
            if isinstance(container, RecordV):
                fty = None
                info = self.g.types.get(container.type_name)
                if info:
                    fty = info.fields.get(expr.name)
                return container, expr.name, fty
            return None
        return None

    def resolve_runtime_place_value(self, expr: ast.Expr, env: Env):
        if isinstance(expr, ast.EVar):
            cell = env.lookup(expr.path[0]) if len(expr.path) == 1 else None
            if cell is None:
                return None
            v = cell.value
            if isinstance(v, RefV):
                return v.target.value, None
            return v, None
        if isinstance(expr, ast.EField):
            base = self.resolve_runtime_place_value(expr.base, env)
            if base is None:
                return None
            container = base[0]
            if isinstance(container, RecordV) and expr.name in container.fields:
                return container.fields[expr.name], None
            return None
        # general expression: evaluate, then field
        try:
            v = self.eval_expr(expr, env)
        except Exception:
            return None
        if isinstance(v, RefV):
            v = v.target.value
        return v, None

    # ------------------------------------------------------------ expressions

    def eval_expr(self, expr: ast.Expr, env: Env) -> Any:
        if isinstance(expr, ast.ELit):
            return self.eval_lit(expr)
        if isinstance(expr, ast.EVar):
            return self.eval_var(expr, env)
        if isinstance(expr, ast.EField):
            target = self.resolve_runtime_place(expr, env)
            if target is not None and isinstance(target[0], RecordV):
                rec, key, _ = target
                if key is None:
                    return rec
                if key not in rec.fields:
                    raise RuntimeFault("E-TYP-0403", f"运行时缺少字段 {key}", expr.span)
                return rec.fields[key]
            base = self.resolve_runtime_place_value(expr.base, env)
            if base is not None and isinstance(base[0], RecordV) and expr.name in base[0].fields:
                return base[0].fields[expr.name]
            raise RuntimeFault("E-NAM-0301", f"无法读取字段 {expr.name}", expr.span)
        if isinstance(expr, ast.EBorrow):
            cell = self.env_cell_of_place(expr.expr, env)
            if cell is None:
                raise RuntimeFault("E-NAM-0301", "无法借用的位置", expr.span)
            return RefV(cell, expr.mutable)
        if isinstance(expr, ast.EUn):
            v = self.eval_expr(expr.expr, env)
            if expr.op == "!":
                return not bool(v)
            if expr.op == "-":
                return -v
            raise RuntimeFault("E-INT-9900", f"未知一元运算 {expr.op}", expr.span)
        if isinstance(expr, ast.EBin):
            return self.eval_bin(expr, env)
        if isinstance(expr, ast.EIs):
            v = self.eval_expr(expr.expr, env)
            env.push()
            try:
                return bool(self.match_pattern(expr.pattern, v, env))
            finally:
                env.pop()
        if isinstance(expr, ast.EIf):
            cond = self.eval_expr(expr.cond, env)
            if cond is True:
                return self.exec_block(expr.then_block, env)
            if expr.else_expr is not None:
                return self.eval_expr(expr.else_expr, env)
            return UNIT
        if isinstance(expr, ast.EMatch):
            return self.eval_match(expr, env)
        if isinstance(expr, ast.EBlockExpr):
            return self.exec_block(expr.block, env)
        if isinstance(expr, ast.ERecord):
            return self.eval_record(expr, env)
        if isinstance(expr, ast.EList):
            return [self.eval_expr(x, env) for x in expr.items]
        if isinstance(expr, ast.ETuple):
            return TupleV([self.eval_expr(x, env) for x in expr.items])
        if isinstance(expr, ast.ECall):
            return self.eval_call(expr, env)
        if isinstance(expr, ast.EHole):
            raise RuntimeFault("E-TYP-0450", "运行时遇到未填充空洞", expr.span)
        raise RuntimeFault("E-INT-9900", f"未实现的表达式 {type(expr).__name__}", expr.span)

    def eval_lit(self, expr: ast.ELit) -> Any:
        if expr.lit_kind == "unit":
            return UNIT
        return expr.value

    def eval_var(self, expr: ast.EVar, env: Env) -> Any:
        if len(expr.path) == 1:
            name = expr.path[0]
            if name == "None":
                return VariantV("Option", "None", None)
            cell = env.lookup(name)
            if cell is not None:
                return cell.value
        qual = "::".join(expr.path)
        ci = self.g.ctors.get(qual) or (self.g.ctors.get(expr.path[-1]) if expr.path else None)
        if ci is not None:
            return VariantV(ci.owner, ci.name, None)
        raise RuntimeFault("E-NAM-0301", f"未定义的名称 {'::'.join(expr.path)}", expr.span)

    def env_cell_of_place(self, expr: ast.Expr, env: Env) -> Optional[Cell]:
        if isinstance(expr, ast.EVar) and len(expr.path) == 1:
            return env.lookup(expr.path[0])
        if isinstance(expr, ast.EField):
            base = self.resolve_runtime_place_value(expr.base, env)
            if base and isinstance(base[0], RecordV):
                rec = base[0]
                if expr.name in rec.fields:
                    return Cell(rec.fields[expr.name], mutable=False)  # field borrow is shallow
        return None

    def eval_bin(self, expr: ast.EBin, env: Env) -> Any:
        op = expr.op
        if op == "implies":
            left = self.eval_expr(expr.left, env)
            return True if left is not True else self.eval_expr(expr.right, env) is True
        if op == "&&":
            left = self.eval_expr(expr.left, env)
            return False if left is not True else self.eval_expr(expr.right, env) is True
        if op == "||":
            left = self.eval_expr(expr.left, env)
            return True if left is True else self.eval_expr(expr.right, env) is True
        if op == "|>":
            left = self.eval_expr(expr.left, env)
            if isinstance(expr.right, ast.EVar):
                fn = self.g.fns.get(expr.right.path[-1])
                if fn:
                    return self.call_function(fn, [left], expr.span)
            raise RuntimeFault("E-PAR-0201", "MVP 的 |> 仅支持单参数普通函数", expr.span)
        a = self.eval_expr(expr.left, env)
        b = self.eval_expr(expr.right, env)
        if op == "==":
            return value_eq(a, b)
        if op == "!=":
            return not value_eq(a, b)
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                raise RuntimeFault("E-RUN-1602", "除零", expr.span)
            if isinstance(a, int) and isinstance(b, int):
                return int(a / b)
            return a / b
        if op == "%":
            if b == 0:
                raise RuntimeFault("E-RUN-1602", "取模零", expr.span)
            return a % b
        raise RuntimeFault("E-INT-9900", f"未实现的运算 {op}", expr.span)

    def eval_match(self, expr: ast.EMatch, env: Env) -> Any:
        value = self.eval_expr(expr.scrut, env)
        for arm in expr.arms:
            env.push()
            try:
                if self.match_pattern(arm.pattern, value, env):
                    if arm.guard is not None and self.eval_expr(arm.guard, env) is not True:
                        continue
                    return self.eval_expr(arm.body, env)
            finally:
                env.pop()
        raise RuntimeFault("E-TYP-0405", "运行时没有匹配的 match 分支", expr.span)

    def match_pattern(self, pat: ast.Pattern, value: Any, env: Env) -> bool:
        pat = pat
        if isinstance(pat, ast.PWild):
            return True
        if isinstance(pat, ast.PVar):
            env.define(pat.name, value, mutable=pat.mutable)
            return True
        if isinstance(pat, ast.PLit):
            return value_eq(value, pat.value)
        if isinstance(pat, ast.PTuple):
            if len(pat.items) == 0:
                return value is UNIT
            if not isinstance(value, TupleV) or len(value.items) != len(pat.items):
                return False
            for p, v in zip(pat.items, value.items):
                if not self.match_pattern(p, v, env):
                    return False
            return True
        ci = getattr(pat, "resolved_ctor", None)
        if isinstance(pat, ast.PName):
            if ci is not None:
                return isinstance(value, VariantV) and value.type_name == ci.owner and value.ctor == ci.name
            if len(pat.path) == 1:
                env.define(pat.path[0], value, mutable=False)
                return True
            return False
        if isinstance(pat, ast.PCtor):
            if ci is None:
                ci = self.g.ctors.get("::".join(pat.path)) or self.g.ctors.get(pat.path[-1])
            if ci is None:
                return False
            if not isinstance(value, VariantV) or value.type_name != ci.owner or value.ctor != ci.name:
                return False
            if pat.args is not None:
                if not isinstance(value.payload, list) or len(value.payload) != len(pat.args):
                    return False
                for p, v in zip(pat.args, value.payload):
                    if not self.match_pattern(p, v, env):
                        return False
                return True
            if pat.fields is not None:
                if not isinstance(value.payload, dict):
                    return False
                for fname, p in pat.fields:
                    if fname not in value.payload or not self.match_pattern(p, value.payload[fname], env):
                        return False
                return True
            return value.payload is None or ci.payload_kind == "none"
        return False

    def eval_record(self, expr: ast.ERecord, env: Env) -> Any:
        name = expr.path[-1]
        ti = self.g.types.get(name)
        fields: dict[str, Any] = {}
        for fname, fexpr in expr.fields:
            fields[fname] = self.eval_expr(fexpr, env)
        if ti is not None and ti.kind in ("record", "resource", "linear_resource"):
            return self.make_record(name, fields, expr.span)
        ci = self.g.ctors.get("::".join(expr.path)) or self.g.ctors.get(name)
        if ci is not None and ci.payload_kind == "record":
            rec = VariantV(ci.owner, ci.name, fields)
            owner = self.g.types.get(ci.owner)
            if owner:
                for fname, fty in ci.payload_fields.items():
                    if fname in fields and isinstance(fty, TRefine):
                        self.check_refined(fields[fname], fty, env, expr.span)
            return rec
        raise RuntimeFault("E-NAM-0301", f"未知记录类型 {name}", expr.span)

    def eval_call(self, expr: ast.ECall, env: Env) -> Any:
        callee = expr.callee
        if isinstance(callee, ast.EField) and isinstance(callee.base, ast.EVar):
            eff_name = callee.base.path[-1]
            if eff_name in self.g.effects:
                raise RuntimeFault(
                    "E-EFF-0502",
                    f"MVP 没有宿主效果处理器：{eff_name}.{callee.name}（清单/宿主处理计划于 P3）",
                    callee.span,
                )
        if isinstance(callee, ast.EVar) and callee.path == ["old"]:
            if not self.old_stack:
                raise RuntimeFault("E-VER-1102", "old(...) 只能出现在 ensures 子句中", expr.span)
            if not expr.args:
                return UNIT
            old_env = Env()
            old_env.push()
            for k, v in self.old_stack[-1].items():
                old_env.define(k, v, mutable=False)
            try:
                return self.eval_expr(expr.args[0], old_env)
            finally:
                old_env.pop()
        if isinstance(callee, ast.EVar):
            path = callee.path
            if len(path) >= 2 and path[-2] in self.g.effects:
                raise RuntimeFault(
                    "E-EFF-0502",
                    f"MVP 没有宿主效果处理器：{path[-2]}.{path[-1]}（清单/宿主处理计划于 P3）",
                    callee.span,
                )
            name = path[-1]
            if name in ("Ok", "Err", "Some"):
                owner = "Result" if name in ("Ok", "Err") else "Option"
                arg = self.eval_expr(expr.args[0], env) if expr.args else UNIT
                return VariantV(owner, name, [arg])
            ci = self.g.ctors.get("::".join(path))
            if ci is not None:
                if ci.payload_kind == "tuple":
                    args = [self.eval_expr(a, env) for a in expr.args]
                    return VariantV(ci.owner, ci.name, args)
                if ci.payload_kind == "none":
                    return VariantV(ci.owner, ci.name, None)
            fn = self.g.fns.get(name)
            if fn is not None:
                if fn.is_builtin:
                    return self.call_builtin(fn.name, expr, env)
                args = [self.eval_expr(a, env) for a in expr.args]
                return self.call_function(fn, args, expr.span)
            raise RuntimeFault("E-NAM-0301", f"未定义函数 {name}", callee.span)
        raise RuntimeFault("E-NAM-0301", "不支持的调用形式", expr.span)

    def call_builtin(self, name: str, expr: ast.ECall, env: Env) -> Any:
        if name == "assert_eq":
            a = self.eval_expr(expr.args[0], env) if len(expr.args) > 0 else UNIT
            b = self.eval_expr(expr.args[1], env) if len(expr.args) > 1 else UNIT
            if not value_eq(a, b):
                raise AssertionFailure(
                    f"assert_eq 失败：{repr_value(a)} != {repr_value(b)}", expr.span
                )
            return UNIT
        if name == "assert":
            ok = self.eval_expr(expr.args[0], env) if expr.args else False
            if ok is not True:
                raise AssertionFailure("assert 失败", expr.span)
            return UNIT
        if name == "len":
            v = self.eval_expr(expr.args[0], env) if expr.args else UNIT
            if isinstance(v, (str, bytes, list)):
                return len(v)
            raise RuntimeFault("E-TYP-0401", "len 需要 Str/Bytes/List", expr.span)
        raise RuntimeFault("E-INT-9900", f"未知内建函数 {name}", expr.span)

    # ------------------------------------------------------------ functions

    def call_function(self, fn: FnInfo, args: list[Any], call_span: Span) -> Any:
        if fn.decl is None:
            raise RuntimeFault("E-INT-9900", f"函数 {fn.name} 没有可执行体", call_span)
        decl = fn.decl
        env = Env()
        env.push()
        for p, a in zip(fn.params, args):
            env.define(p.name, a, mutable=False)
            self.check_refined(a, p.type, env, call_span)
        # requires
        for req in decl.requires:
            ok = self.eval_expr(req, env)
            if ok is not True:
                raise RuntimeFault(
                    "E-RUN-1603",
                    f"前置条件失败：{fn.name}",
                    req.span,
                    {"function": fn.name},
                )
        old_values: dict[str, Any] = {}
        for p in fn.params:
            cell = env.lookup(p.name)
            val = cell.value if cell else UNIT
            if isinstance(val, RefV):
                old_values[p.name] = deep_copy(val.target.value)
            else:
                old_values[p.name] = deep_copy(val)
        try:
            result = self.exec_block(decl.body, env)
        except ReturnSignal as ret:
            result = ret.value
        # refined return
        self.check_refined(result, fn.ret, env, call_span)
        # ensures
        env.push()
        env.define("result", result, mutable=False)
        self.old_stack.append(old_values)
        try:
            for ens in decl.ensures:
                ok = self.eval_expr(ens, env)
                if ok is not True:
                    raise RuntimeFault(
                        "E-RUN-1603",
                        f"后置条件失败：{fn.name}",
                        ens.span,
                        {"function": fn.name},
                    )
        finally:
            self.old_stack.pop()
            env.pop()
            env.pop()
        return result

    def eval_spec_with_old(self, expr: ast.Expr, env: Env, old_values: dict[str, Any]) -> Any:
        """Evaluate a spec expression where ``old(e)`` sees snapshot values."""
        if isinstance(expr, ast.ECall) and isinstance(expr.callee, ast.EVar) and expr.callee.path == ["old"]:
            if not expr.args:
                return UNIT
            old_env = Env()
            old_env.push()
            for k, v in old_values.items():
                old_env.define(k, v, mutable=False)
            try:
                return self.eval_expr(expr.args[0], old_env)
            finally:
                old_env.pop()
        return self.eval_expr(expr, env)
