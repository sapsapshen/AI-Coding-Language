"""Name resolution and static checks for the Sigil MVP.

Covers: declarations, nominal types (records/variants/aliases/resources),
basic generics (arity only; type parameters erased), bidirectional-ish
expression checking, effect rows, capability gating, affine/linear usage,
lexical borrows, refinement predicate typing, and structured fixes.

Out of scope (documented): SMT proofs, handler runtime, sessions, interfaces,
method dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from . import ast
from .diagnostics import Diagnostic, DiagBag, Fix, Span, TextEdit
from .hashing import digest_text
from .stdlib import BUILTIN_ARITY, STD_MODULES, build_stdlib
from .typesys import (
    UNKNOWN,
    CapInfo,
    CtorInfo,
    EffectInfo,
    EffectOpInfo,
    FnInfo,
    GlobalEnv,
    INT_NAMES,
    FLOAT_NAMES,
    PRIM_NAMES,
    ParamInfo,
    SChoice,
    SDual,
    SEnd,
    SRecv,
    SRef,
    SSend,
    TCap,
    TChan,
    TCon,
    TFn,
    TPrim,
    TRef,
    TRefine,
    TypeInfo,
    TUnknown,
    Type,
    Usage,
    base_compatible,
    expand_alias,
    strip_refine,
    typ_to_str,
    usage_of,
)


@dataclass
class VarInfo:
    name: str
    ty: Type
    mutable: bool
    span: Optional[Span]
    moved: bool = False
    scope: int = 0


@dataclass
class Place:
    root: VarInfo
    path: list[str]
    ty: Type
    mutable: bool

    @property
    def components(self) -> tuple[str, ...]:
        return tuple([self.root.name] + self.path)

    def overlaps(self, other: "Place") -> bool:
        a = self.components
        b = other.components
        n = min(len(a), len(b))
        return a[:n] == b[:n]


@dataclass
class Borrow:
    place: Place
    mutable: bool
    span: Span
    scope: int


@dataclass
class CheckReport:
    g: GlobalEnv
    modules: list[ast.Module]
    diags: DiagBag
    tests: list[tuple[ast.Module, ast.TestDecl]] = field(default_factory=list)
    properties: list[tuple[ast.Module, ast.PropertyDecl]] = field(default_factory=list)


class Checker:
    def __init__(self, diags: Optional[DiagBag] = None) -> None:
        self.g = build_stdlib()
        self.diags = diags or DiagBag()
        self.modules: list[ast.Module] = []
        self.scopes: list[dict[str, VarInfo]] = []
        self.borrows: list[Borrow] = []
        self.scope_level = 0
        self.current_fn: Optional[ast.FnDecl] = None
        self.current_module: Optional[ast.Module] = None
        self.fn_effects: set[str] = set()
        self.return_type: Type = TPrim("Unit")
        self.in_spec = 0
        self.spec_ensure = False
        self.handled_stack: list[set[str]] = []
        self.tests: list[tuple[ast.Module, ast.TestDecl]] = []
        self.properties: list[tuple[ast.Module, ast.PropertyDecl]] = []

    # ------------------------------------------------------------------ public

    def check(self, modules: list[ast.Module]) -> CheckReport:
        self.modules = modules
        self.register_modules(modules)
        for m in modules:
            self.register_capability_shells(m)
        for m in modules:
            self.register_type_shells(m)
        for m in modules:
            self.resolve_type_bodies(m)
        for m in modules:
            self.resolve_capability_fields(m)
            self.register_effects(m)
        for m in modules:
            self.register_function_signatures(m)
        for m in modules:
            self.check_declarations(m)
        return CheckReport(self.g, modules, self.diags, self.tests, self.properties)

    # --------------------------------------------------------------- helpers

    def diag(self, code: str, msg: str, span: Span, *, phase: str = "check",
             expected: Optional[dict[str, Any]] = None,
             actual: Optional[dict[str, Any]] = None,
             notes: Optional[list[str]] = None,
             fixes: Optional[list[Fix]] = None,
             labels: Optional[list[tuple[Span, str]]] = None,
             rule: str = "") -> None:
        self.diags.add(Diagnostic(
            code, msg, span, phase=phase,
            expected=expected, actual=actual,
            notes=notes or [], fixes=fixes or [], labels=labels or [],
            rule=rule or code,
        ))

    def file_requires(self, span: Span) -> list[dict[str, Any]]:
        return [{"file": span.file.path, "file_hash": span.file.file_hash}]

    def similar_names(self, name: str, choices: Iterable[str]) -> list[str]:
        import difflib
        return difflib.get_close_matches(name, [c for c in choices if c], n=1, cutoff=0.6)

    def visible_names(self) -> list[str]:
        names = set(self.g.fns) | set(self.g.types) | set(self.g.effects) | set(self.g.caps)
        for scope in self.scopes:
            names.update(scope)
        return sorted(names)

    # ------------------------------------------------------------ registration

    def register_modules(self, modules: list[ast.Module]) -> None:
        seen: dict[str, ast.Module] = {}
        for m in modules:
            if m.name in seen:
                self.diag(
                    "E-NAM-0304",
                    f"重复的模块 {m.name}",
                    Span(m.file, 0, 0),
                )
                continue
            seen[m.name] = m
            self.g.modules[m.name] = m
            for use in m.uses:
                joined = "::".join(use.path)
                if use.path[:1] == ["core"]:
                    if len(use.path) > 1 and use.path[1] in STD_MODULES:
                        continue
                    if joined in seen:
                        continue
                    self.diag(
                        "E-NAM-0301",
                        f"未知的标准库模块 {joined}",
                        use.span,
                        phase="resolve",
                        rule="resolve/use",
                    )
                elif joined not in seen:
                    self.diag(
                        "E-NAM-0301",
                        f"未知模块 {joined}",
                        use.span,
                        phase="resolve",
                        rule="resolve/use",
                    )

    def register_type_shells(self, m: ast.Module) -> None:
        for d in m.decls:
            if isinstance(d, ast.TypeDecl):
                if d.name in self.g.types:
                    self.diag("E-NAM-0304", f"重复类型 {d.name}", self.decl_span(d))
                    continue
                if isinstance(d, ast.ResourceDecl):
                    kind = "linear_resource" if d.linear else "resource"
                    info = TypeInfo(d.name, m.name, list(d.params), kind, span=d.span)
                else:
                    kind = ("variant" if isinstance(d.body, ast.VariantBody)
                            else "record" if isinstance(d.body, ast.RecordBody)
                            else "session" if isinstance(d.body, ast.TySession)
                            else "alias")
                    info = TypeInfo(d.name, m.name, list(d.params), kind, span=d.span)
                self.g.types[d.name] = info

    def decl_span(self, d: ast.Decl) -> Span:
        return d.span

    def resolve_type_bodies(self, m: ast.Module) -> None:
        for d in m.decls:
            if not isinstance(d, ast.TypeDecl):
                continue
            info = self.g.types.get(d.name)
            if not info or info.module != m.name:
                continue
            generics = set(d.params)
            if isinstance(d, ast.ResourceDecl) or isinstance(d.body, ast.RecordBody):
                fields: dict[str, Type] = {}
                record = d.body if isinstance(d.body, ast.RecordBody) else None
                if record is None:
                    continue
                for f in record.fields:
                    ft = self.resolve_type(f.type, m, generics, self.decl_span(d))
                    if f.name in fields:
                        self.diag("E-NAM-0304", f"重复字段 {f.name}", f.span)
                    fields[f.name] = ft
                    self.check_refinement_predicate(ft, m, generics)
                info.fields = fields
                info.kind = "linear_resource" if getattr(d, "linear", False) else ("resource" if isinstance(d, ast.ResourceDecl) else "record")
            elif isinstance(d.body, ast.TySession):
                info.session = self.build_session(d.body.steps, m, generics)
            elif isinstance(d.body, ast.VariantBody):
                ctors: dict[str, CtorInfo] = {}
                for c in d.body.ctors:
                    if c.name in ctors:
                        self.diag("E-NAM-0304", f"重复构造子 {c.name}", c.span)
                    payload_types: list[Type] = []
                    payload_fields: dict[str, Type] = {}
                    kind = "none"
                    if isinstance(c.payload, ast.RecordBody):
                        kind = "record"
                        for f in c.payload.fields:
                            payload_fields[f.name] = self.resolve_type(f.type, m, generics, c.span)
                    elif isinstance(c.payload, list):
                        kind = "tuple"
                        for te in c.payload:
                            payload_types.append(self.resolve_type(te, m, generics, c.span))
                    ci = CtorInfo(c.name, d.name, f"{d.name}::{c.name}", kind, payload_types, payload_fields, std=False, span=c.span)
                    ctors[c.name] = ci
                    self.g.ctors[f"{d.name}::{c.name}"] = ci
                info.ctors = ctors
            else:
                info.alias = self.resolve_type(d.body, m, generics, self.decl_span(d))
            info.usage = usage_of(TCon(d.name), self.g)

    def register_capability_shells(self, m: ast.Module) -> None:
        for d in m.decls:
            if not isinstance(d, ast.CapabilityDecl):
                continue
            if d.name in self.g.caps:
                self.diag("E-NAM-0304", f"重复能力种类 {d.name}", d.span)
                continue
            self.g.caps[d.name] = CapInfo(d.name, m.name, {}, d.span)

    def resolve_capability_fields(self, m: ast.Module) -> None:
        for d in m.decls:
            if not isinstance(d, ast.CapabilityDecl):
                continue
            ci = self.g.caps.get(d.name)
            if not ci or ci.module != m.name:
                continue
            ci.fields = {f.name: self.resolve_type(f.type, m, set(), f.span) for f in d.fields}

    def resolve_effect_ref(self, path: list[str], span: Span) -> Optional[str]:
        name = path[-1]
        if name in self.g.effects:
            return name
        self.diag(
            "E-NAM-0301",
            f"未知效果 {'::'.join(path)}",
            span,
            phase="resolve",
            notes=[f"已知效果：{', '.join(sorted(self.g.effects))}"],
        )
        return None

    def register_effects(self, m: ast.Module) -> None:
        for d in m.decls:
            if not isinstance(d, ast.EffectDecl):
                continue
            if d.name in self.g.effects:
                self.diag("E-NAM-0304", f"重复效果 {d.name}", d.span)
                continue
            caps: list[str] = []
            for te in d.requires:
                t = self.resolve_type(te, m, set(), d.span)
                if isinstance(t, TCap):
                    caps.append(t.kind)
                else:
                    self.diag(
                        "E-TYP-0401",
                        f"requires 子句需要 Cap<K>，实际是 {typ_to_str(t)}",
                        te.span,
                    )
            ops: dict[str, EffectOpInfo] = {}
            for op in d.ops:
                if op.type_params:
                    self.diag(
                        "E-PAR-0201",
                        "MVP 不支持泛型效果操作",
                        op.span,
                        notes=["泛型效果操作计划于 P2/P3 支持"],
                    )
                params = [ParamInfo(p.name, self.resolve_type(p.type, m, set(), p.span), p.span) for p in op.params]
                ret = self.resolve_type(op.ret, m, set(), op.span) if op.ret else TPrim("Unit")
                ops[op.name] = EffectOpInfo(op.name, params, ret, op.span)
            self.g.effects[d.name] = EffectInfo(
                d.name, m.name, caps, d.replayable, d.audited, ops, d.span
            )

    def register_function_signatures(self, m: ast.Module) -> None:
        for d in m.decls:
            if isinstance(d, ast.FnDecl):
                if d.name in self.g.fns:
                    self.diag("E-NAM-0304", f"重复函数 {d.name}", d.span)
                    continue
                if d.generics:
                    # Generic functions are accepted syntactically; type params erase to Unknown.
                    pass
                params: list[ParamInfo] = []
                generics = set(d.generics)
                for p in d.params:
                    pt = self.resolve_type(p.type, m, generics, p.span)
                    params.append(ParamInfo(p.name, pt, p.span))
                ret = self.resolve_type(d.ret, m, generics, d.span) if d.ret else TPrim("Unit")
                effects: set[str] = set()
                if d.effects:
                    if d.effects.rowvar:
                        self.diag(
                            "E-PAR-0201",
                            "MVP 不支持效果行残差变量",
                            d.effects.span,
                            notes=["开放效果行计划于后续版本支持"],
                        )
                    for path in d.effects.effects:
                        name = self.resolve_effect_ref(path, d.effects.span)
                        if name:
                            effects.add(name)
                fn = FnInfo(d.name, m.name, params, ret, effects, d.requires, d.ensures, d, d.vis)
                self.g.fns[d.name] = fn
            elif isinstance(d, ast.ConstDecl):
                if d.name in self.g.consts:
                    self.diag("E-NAM-0304", f"重复常量 {d.name}", d.span)
                    continue
                ty = self.resolve_type(d.type, m, set(), d.span) if d.type else UNKNOWN
                self.g.consts[d.name] = ty

    # --------------------------------------------------------------- types

    def resolve_type(self, te: Optional[ast.TypeExpr], m: ast.Module, generics: set[str], context: Span) -> Type:
        if te is None:
            return TPrim("Unit")
        if isinstance(te, ast.TyName):
            last = te.path[-1]
            if last in generics:
                return UNKNOWN
            if last in PRIM_NAMES:
                if te.args:
                    self.diag("E-TYP-0401", f"基础类型 {last} 不接受类型参数", te.span)
                return TPrim(last)
            if last == "Chan":
                if len(te.args) != 1:
                    self.diag("E-TYP-0401", "Chan 需要单一会话类型实参", te.span)
                    return TChan(SEnd(), "end")
                sess = self.resolve_session_type(te.args[0], m, generics)
                return TChan(sess, self.session_key(sess))
            if last == "Cap":
                if len(te.args) != 1 or not isinstance(te.args[0], ast.TyName):
                    self.diag("E-TYP-0401", "Cap 需要单一能力种类实参（Cap<K>）", te.span)
                    return TCap("?")
                kind = te.args[0].path[-1]
                if kind not in self.g.caps:
                    self.diag(
                        "E-NAM-0301",
                        f"未知能力种类 {kind}",
                        te.args[0].span,
                        notes=[f"已知种类：{', '.join(sorted(self.g.caps))}"],
                    )
                return TCap(kind)
            info = self.g.types.get(last)
            if info is not None:
                if len(te.args) != len(info.params):
                    self.diag(
                        "E-TYP-0401",
                        f"类型 {last} 需要 {len(info.params)} 个类型参数，实际 {len(te.args)}",
                        te.span,
                    )
                args = tuple(self.resolve_type(a, m, generics, te.span) for a in te.args)
                return TCon(last, args)
            if last in BUILTIN_ARITY:
                exp = BUILTIN_ARITY[last]
                if len(te.args) != exp:
                    self.diag("E-TYP-0401", f"{last} 需要 {exp} 个类型参数，实际 {len(te.args)}", te.span)
                args = tuple(self.resolve_type(a, m, generics, te.span) for a in te.args)
                return TCon(last, args)
            suggestions = self.similar_names(last, self.g.types)
            fixes = []
            if suggestions:
                fixes.append(Fix(
                    f"改为 {suggestions[0]}",
                    "text", "high", "exact",
                    self.file_requires(te.span),
                    [TextEdit(te.span.file, te.span.start, te.span.end, suggestions[0])],
                ))
            self.diag(
                "E-NAM-0301",
                f"未知类型 {last}",
                te.span,
                phase="resolve",
                fixes=fixes,
                rule="resolve/type",
            )
            return UNKNOWN
        if isinstance(te, ast.TyRef):
            return TRef(te.mutable, self.resolve_type(te.inner, m, generics, te.span))
        if isinstance(te, ast.TyRefine):
            base = self.resolve_type(te.base, m, generics, te.span)
            return TRefine(base, te.binder, te.pred, te.span)
        if isinstance(te, ast.TyHole):
            self.diag("E-TYP-0450", "未填充空洞", te.span, notes=["使用 `sigil holes` 查看补全候选"])
            return UNKNOWN
        if isinstance(te, ast.TyTuple):
            return TCon("__tuple__", tuple(self.resolve_type(x, m, generics, te.span) for x in te.items))
        if isinstance(te, ast.TyFn):
            params = tuple(self.resolve_type(x, m, generics, te.span) for x in te.params)
            ret = self.resolve_type(te.ret, m, generics, te.span) if te.ret else TPrim("Unit")
            return TFn(params, ret)
        if isinstance(te, ast.TySession):
            self.diag("E-PAR-0201", "MVP 暂不支持会话类型（P3）", te.span)
            return UNKNOWN
        return UNKNOWN

    def resolve_session_type(self, te: ast.TypeExpr, m: ast.Module, generics: set[str]):
        if isinstance(te, ast.TySession):
            return self.build_session(te.steps, m, generics)
        if isinstance(te, ast.TyDual):
            return SDual(SRef(te.path[-1]))
        if isinstance(te, ast.TyName):
            info = self.g.types.get(te.path[-1])
            if info and info.kind == "session":
                return SRef(te.path[-1])
            self.diag("E-TYP-0401", f"{te.path[-1]} 不是会话类型", te.span)
            return SEnd()
        if isinstance(te, ast.TyHole):
            self.diag("E-TYP-0450", "未填充会话类型空洞", te.span)
            return SEnd()
        self.diag("E-TYP-0401", "无效的会话类型", te.span)
        return SEnd()

    def build_session(self, steps: list[ast.SessionStep], m: ast.Module, generics: set[str]):
        cont: Any = SEnd()
        for step in reversed(steps):
            if step.kind == "end":
                cont = SEnd()
            elif step.kind == "send":
                cont = SSend(self.resolve_type(step.ty, m, generics, step.span), cont)
            elif step.kind == "recv":
                cont = SRecv(self.resolve_type(step.ty, m, generics, step.span), cont)
            elif step.kind == "ref":
                cont = SRef(step.path[-1] if step.path else "?")
            elif step.kind in ("choose", "offer"):
                branches = []
                for b in step.branches or []:
                    payload = tuple(self.resolve_type(t, m, generics, b.span) for t in b.payload)
                    branches.append((b.label, payload, self.build_session(b.steps, m, generics)))
                cont = SChoice(tuple(branches), offer=(step.kind == "offer"))
        return cont

    def session_key(self, s: Any) -> str:
        if isinstance(s, SEnd):
            return "end"
        if isinstance(s, SSend):
            return f"send({typ_to_str(s.payload)},{self.session_key(s.cont)})"
        if isinstance(s, SRecv):
            return f"recv({typ_to_str(s.payload)},{self.session_key(s.cont)})"
        if isinstance(s, SChoice):
            body = ",".join(
                f"{label}({','.join(typ_to_str(t) for t in payload)})->{self.session_key(cont)}"
                for label, payload, cont in s.branches
            )
            return f"{'offer' if s.offer else 'choose'}{{{body}}}"
        if isinstance(s, SRef):
            return f"ref({s.name})"
        if isinstance(s, SDual):
            return f"dual({self.session_key(s.inner)})"
        return "?"

    def session_view(self, s: Any) -> dict[str, Any]:
        if isinstance(s, SRef):
            info = self.g.types.get(s.name)
            if info and info.kind == "session" and info.session is not None:
                return self.session_view(info.session)
            self.diag("E-TYP-0401", f"未知或非法的会话类型 {s.name}", self.current_span())
            return {"kind": "end"}
        if isinstance(s, SDual):
            step = self.session_view(s.inner)
            kind = step["kind"]
            if kind == "send":
                return {"kind": "recv", "payload": step["payload"], "cont": SDual(step["cont"])}
            if kind == "recv":
                return {"kind": "send", "payload": step["payload"], "cont": SDual(step["cont"])}
            if kind == "choice":
                branches = tuple((label, payload, SDual(cont)) for label, payload, cont in step["branches"])
                return {"kind": "choice", "offer": not step["offer"], "branches": branches}
            return {"kind": "end"}
        if isinstance(s, SSend):
            return {"kind": "send", "payload": s.payload, "cont": s.cont}
        if isinstance(s, SRecv):
            return {"kind": "recv", "payload": s.payload, "cont": s.cont}
        if isinstance(s, SChoice):
            return {"kind": "choice", "offer": s.offer, "branches": s.branches}
        return {"kind": "end"}

    def current_span(self) -> Span:
        return self.current_fn.span if self.current_fn is not None else self.fallback_span()

    def check_refinement_predicate(self, ty: Type, m: ast.Module, generics: set[str]) -> None:
        if isinstance(ty, TRefine):
            self.check_refinement_predicate(ty.base, m, generics)
            self.enter_scope()
            self.scopes[-1][ty.binder] = VarInfo(ty.binder, ty.base, False, ty.span, scope=self.scope_level)
            old_spec = self.in_spec
            self.in_spec = 1
            try:
                self.check_expr(ty.pred, TPrim("Bool"))
            finally:
                self.in_spec = old_spec
                self.leave_scope(check_linear=False)

    # ------------------------------------------------------------- bodies

    def check_declarations(self, m: ast.Module) -> None:
        self.current_module = m
        for d in m.decls:
            if isinstance(d, ast.FnDecl):
                self.check_fn(m, d)
            elif isinstance(d, ast.TestDecl):
                self.tests.append((m, d))
                self.check_test(m, d)
            elif isinstance(d, ast.PropertyDecl):
                self.properties.append((m, d))
                self.check_property(m, d)

    def check_fn(self, m: ast.Module, d: ast.FnDecl) -> None:
        fn = self.g.fns.get(d.name)
        if not fn or fn.module != m.name or fn.decl is not d:
            return
        self.current_fn = d
        self.fn_effects = set(fn.effects)
        self.handled_stack = []
        self.return_type = fn.ret
        self.enter_scope()
        for p in fn.params:
            self.scopes[-1][p.name] = VarInfo(p.name, p.type, False, p.span, scope=self.scope_level)
            self.check_refinement_predicate(p.type, m, set(d.generics))
        # contract predicates
        for req in d.requires:
            self.check_spec(req, ensure_mode=False)
        for ens in d.ensures:
            self.check_spec(ens, ensure_mode=True)
        if d.body:
            body_ty = self.check_block(d.body, fn.ret)
            if not base_compatible(body_ty, fn.ret, self.g):
                self.diag(
                    "E-TYP-0401",
                    f"函数体类型 {typ_to_str(body_ty)} 与返回类型 {typ_to_str(fn.ret)} 不匹配",
                    d.body.span,
                    expected={"kind": "type", "type": typ_to_str(fn.ret)},
                    actual={"kind": "type", "type": typ_to_str(body_ty)},
                )
        self.leave_scope(check_linear=True)
        self.current_fn = None

    def check_test(self, m: ast.Module, d: ast.TestDecl) -> None:
        self.current_fn = None
        self.fn_effects = set(self.g.effects)
        self.handled_stack = []
        self.return_type = TPrim("Unit")
        self.enter_scope()
        if d.body:
            ty = self.check_block(d.body, TPrim("Unit"))
            if not base_compatible(ty, TPrim("Unit"), self.g):
                self.diag("E-TYP-0401", "测试体应求值为 Unit", d.body.span)
        self.leave_scope(check_linear=True)

    def check_property(self, m: ast.Module, d: ast.PropertyDecl) -> None:
        self.current_fn = None
        self.fn_effects = set(self.g.effects)
        self.handled_stack = []
        self.return_type = TPrim("Unit")
        self.enter_scope()
        for p in d.params:
            pt = self.resolve_type(p.type, m, set(), p.span)
            setattr(p, "_ty", pt)
            self.scopes[-1][p.name] = VarInfo(p.name, pt, False, p.span, scope=self.scope_level)
            self.check_refinement_predicate(pt, m, set())
        if d.body:
            ty = self.check_block(d.body, TPrim("Unit"))
            if not base_compatible(ty, TPrim("Unit"), self.g):
                self.diag("E-TYP-0401", "属性体应求值为 Unit", d.body.span)
        self.leave_scope(check_linear=True)

    # ------------------------------------------------------------- scopes

    def fallback_span(self) -> Span:
        if self.current_module is not None:
            return Span(self.current_module.file, 0, 0)
        if self.modules:
            return Span(self.modules[0].file, 0, 0)
        raise RuntimeError("no module loaded")

    def enter_scope(self) -> None:
        self.scope_level += 1
        self.scopes.append({})

    def leave_scope(self, check_linear: bool = True) -> None:
        scope_vars = self.scopes.pop()
        if check_linear:
            for v in scope_vars.values():
                if isinstance(v.ty, TUnknown):
                    continue
                if usage_of(v.ty, self.g) == Usage.LINEAR and not v.moved:
                    self.diag(
                        "E-LIN-0702",
                        f"线性值 {v.name} 未被消费",
                        v.span or self.fallback_span(),
                        notes=["线性值必须在每条路径上恰好消费一次（MVP 需要运行时消费函数）"],
                    )
        self.borrows = [b for b in self.borrows if b.scope < self.scope_level]
        self.scope_level -= 1

    def lookup_var(self, name: str) -> Optional[VarInfo]:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def authority_kinds(self) -> set[str]:
        kinds: set[str] = set()
        for scope in self.scopes:
            for v in scope.values():
                if v.moved:
                    continue
                t = strip_refine(v.ty)
                if isinstance(t, TCap):
                    kinds.add(t.kind)
        return kinds

    # ------------------------------------------------------------- blocks

    def check_block(self, block: ast.Block, expected: Optional[Type] = None) -> Type:
        self.enter_scope()
        result: Type = TPrim("Unit")
        for stmt in block.statements:
            self.check_stmt(stmt)
        if block.final_expr is not None:
            result = self.check_expr(block.final_expr, expected)
        else:
            result = TPrim("Unit")
        self.leave_scope(check_linear=True)
        return result

    def check_stmt(self, stmt: ast.Stmt) -> None:
        if isinstance(stmt, ast.SLet):
            self.check_let(stmt)
        elif isinstance(stmt, ast.SAssign):
            self.check_assign(stmt)
        elif isinstance(stmt, ast.SExpr):
            ty = self.check_expr(stmt.expr)
            if usage_of(ty, self.g) == Usage.LINEAR:
                self.diag(
                    "E-LIN-0703",
                    "线性值被丢弃",
                    stmt.expr.span,
                    notes=["将线性值绑定并显式消费，或返回给调用方"],
                )
        elif isinstance(stmt, ast.SReturn):
            if stmt.value is not None:
                ty = self.check_expr(stmt.value, self.return_type)
                if not base_compatible(ty, self.return_type, self.g):
                    self.diag(
                        "E-TYP-0401",
                        f"return 类型 {typ_to_str(ty)} 与函数返回类型 {typ_to_str(self.return_type)} 不匹配",
                        stmt.span,
                    )
            else:
                if not base_compatible(TPrim("Unit"), self.return_type, self.g):
                    self.diag("E-TYP-0401", "return 缺少值", stmt.span)
        elif isinstance(stmt, ast.SWhile):
            cond_ty = self.check_expr(stmt.cond, TPrim("Bool"))
            if not base_compatible(cond_ty, TPrim("Bool"), self.g):
                self.diag("E-TYP-0401", "while 条件应为 Bool", stmt.cond.span)
            if stmt.invariant is not None:
                inv = self.check_expr(stmt.invariant, TPrim("Bool"))
                if not base_compatible(inv, TPrim("Bool"), self.g):
                    self.diag("E-TYP-0401", "invariant 应为 Bool", stmt.invariant.span)
            self.check_block(stmt.body)
        elif isinstance(stmt, ast.SFor):
            self.diag(
                "E-PAR-0201",
                "MVP 暂不支持 for 循环（P3）",
                stmt.span,
                notes=["请使用 while 或递归；for 依赖 Iter 接口与运行时迭代器"],
            )
        else:
            self.diag("E-PAR-0201", "不支持的语句", stmt.span)

    def check_let(self, stmt: ast.SLet) -> None:
        ann = self.resolve_type(stmt.type_ann, self.current_module, set(), stmt.span) if stmt.type_ann else None
        val_ty = self.check_expr(stmt.value, ann)
        if ann is not None and not base_compatible(val_ty, ann, self.g):
            self.diag(
                "E-TYP-0401",
                f"初始化类型 {typ_to_str(val_ty)} 与注解 {typ_to_str(ann)} 不匹配",
                stmt.value.span,
                expected={"kind": "type", "type": typ_to_str(ann)},
                actual={"kind": "type", "type": typ_to_str(val_ty)},
            )
        ty = ann or val_ty
        var = self.bind_pattern(stmt.pattern, ty, stmt.mutable)
        # record borrow lifetimes for `let x = &…;`
        if isinstance(stmt.value, ast.EBorrow) and var is not None:
            place = getattr(stmt.value, "_place", None)
            if place is not None:
                self.borrows.append(Borrow(place, stmt.value.mutable, stmt.span, self.scope_level))

    def check_assign(self, stmt: ast.SAssign) -> None:
        place = self.resolve_place(stmt.place)
        if place is None:
            return
        self.check_borrow_assignment(place, stmt.span)
        if not place.mutable:
            self.diag(
                "E-REG-0802",
                f"位置 {'.'.join(place.components)} 不可变，不能赋值",
                stmt.span,
                notes=["使用 let mut 或 &mut 参数获得可变位置"],
            )
        value_ty = self.check_expr(stmt.value, place.ty)
        if not base_compatible(value_ty, place.ty, self.g):
            self.diag(
                "E-TYP-0401",
                f"赋值类型 {typ_to_str(value_ty)} 与目标类型 {typ_to_str(place.ty)} 不匹配",
                stmt.value.span,
                expected={"kind": "type", "type": typ_to_str(place.ty)},
                actual={"kind": "type", "type": typ_to_str(value_ty)},
            )

    # ------------------------------------------------------------- patterns

    def bind_pattern(self, pat: ast.Pattern, expected: Type, mutable: bool) -> Optional[VarInfo]:
        if isinstance(pat, ast.PWild):
            return None
        if isinstance(pat, ast.PVar):
            v = VarInfo(pat.name, expected, mutable, pat.span, scope=self.scope_level)
            self.scopes[-1][pat.name] = v
            return v
        if isinstance(pat, ast.PTuple):
            if len(pat.items) == 0:
                return None
            base = strip_refine(expected)
            if isinstance(base, TCon) and base.name == "__tuple__" and len(base.args) == len(pat.items):
                for sub, ty in zip(pat.items, base.args):
                    self.bind_pattern(sub, ty, mutable)
                return None
            self.diag("E-PAR-0201", "元组解构需要匹配的元组类型", pat.span)
            return None
        if isinstance(pat, ast.PName) and len(pat.path) == 1:
            v = VarInfo(pat.path[0], expected, mutable, pat.span, scope=self.scope_level)
            self.scopes[-1][pat.path[0]] = v
            return v
        self.diag("E-PAR-0201", "MVP 不支持复杂模式绑定", pat.span)
        return None

    def bind_pat_in_arm(self, pat: ast.Pattern, expected: Type) -> None:
        if isinstance(pat, ast.PWild):
            return
        if isinstance(pat, ast.PVar):
            self.scopes[-1][pat.name] = VarInfo(pat.name, expected, False, pat.span, scope=self.scope_level)
            return
        if isinstance(pat, ast.PTuple):
            if len(pat.items) != 0:
                self.diag("E-PAR-0201", "MVP 不支持元组模式", pat.span)
            else:
                if not base_compatible(TPrim("Unit"), expected, self.g):
                    self.diag("E-TYP-0401", "() 模式需要 Unit 类型", pat.span)
            return
        if isinstance(pat, ast.PName):
            info = strip_refine(expected)
            if isinstance(info, TCon):
                ti = self.g.types.get(info.name)
                if ti and pat.path[-1] in ti.ctors:
                    ci = ti.ctors[pat.path[-1]]
                    pat.resolved_ctor = ci  # type: ignore[attr-defined]
                    if ci.payload_kind != "none":
                        self.diag(
                            "E-TYP-0401",
                            f"构造子 {ci.name} 需要参数",
                            pat.span,
                        )
                    return
            if len(pat.path) != 1:
                self.diag(
                    "E-NAM-0301",
                    f"未知构造子 {'::'.join(pat.path)}",
                    pat.span,
                )
                return
            self.scopes[-1][pat.path[0]] = VarInfo(pat.path[0], expected, False, pat.span, scope=self.scope_level)
            return
        if isinstance(pat, ast.PLit):
            lit_ty = {
                "int": TPrim("I64"), "float": TPrim("F64"), "str": TPrim("Str"),
                "bytes": TPrim("Bytes"), "char": TPrim("Char"), "bool": TPrim("Bool"),
            }.get(pat.lit_kind, UNKNOWN)
            if not base_compatible(lit_ty, expected, self.g):
                self.diag("E-TYP-0401", "字面量模式类型不匹配", pat.span)
            return
        if isinstance(pat, ast.PCtor):
            self.check_ctor_pattern(pat, expected)
            return
        self.diag("E-PAR-0201", "不支持的模式", pat.span)

    def check_ctor_pattern(self, pat: ast.PCtor, expected: Type) -> None:
        base = strip_refine(expected)
        if isinstance(base, TUnknown):
            for sub in pat.args or []:
                self.bind_pat_in_arm(sub, UNKNOWN)
            for _, sub in pat.fields or []:
                self.bind_pat_in_arm(sub, UNKNOWN)
            return
        if not isinstance(base, TCon):
            self.diag("E-TYP-0401", f"在非变体类型 {typ_to_str(expected)} 上匹配构造子", pat.span)
            return
        ti = self.g.types.get(base.name)
        name = pat.path[-1]
        ci = ti.ctors.get(name) if ti else None
        if ci is None:
            self.diag(
                "E-NAM-0301",
                f"类型 {base.name} 没有构造子 {name}",
                pat.span,
                notes=[f"可用构造子：{', '.join(sorted(ti.ctors))}" if ti else ""],
            )
            return
        pat.resolved_ctor = ci  # type: ignore[attr-defined]
        if pat.args is not None:
            if ci.payload_kind != "tuple":
                self.diag("E-TYP-0401", f"构造子 {name} 不使用位置参数", pat.span)
                return
            payload_types = list(ci.payload_types)
            if base.name == "Result" and len(base.args) >= 2:
                if ci.name == "Ok":
                    payload_types = [base.args[0]]
                elif ci.name == "Err":
                    payload_types = [base.args[1]]
            elif base.name == "Option" and len(base.args) >= 1 and ci.name == "Some":
                payload_types = [base.args[0]]
            if len(pat.args) != len(payload_types):
                self.diag(
                    "E-TYP-0401",
                    f"构造子 {name} 需要 {len(payload_types)} 个参数，实际 {len(pat.args)}",
                    pat.span,
                )
            for sub, ty in zip(pat.args, payload_types):
                self.bind_pat_in_arm(sub, ty)
            return
        if pat.fields is not None:
            if ci.payload_kind != "record":
                self.diag("E-TYP-0401", f"构造子 {name} 不使用记录字段", pat.span)
                return
            seen = set()
            for fname, sub in pat.fields:
                seen.add(fname)
                if fname not in ci.payload_fields:
                    self.diag("E-TYP-0404", f"构造子 {name} 没有字段 {fname}", pat.span)
                    continue
                self.bind_pat_in_arm(sub, ci.payload_fields[fname])
            missing = set(ci.payload_fields) - seen
            if missing:
                self.diag("E-TYP-0403", f"构造子 {name} 缺少字段 {', '.join(sorted(missing))}", pat.span)
            return
        if ci.payload_kind != "none":
            self.diag("E-TYP-0401", f"构造子 {name} 需要参数", pat.span)

    # ------------------------------------------------------------- places

    def resolve_place(self, expr: ast.Expr) -> Optional[Place]:
        if isinstance(expr, ast.EVar):
            if len(expr.path) != 1:
                self.diag("E-NAM-0301", "位置表达式的根必须是局部变量", expr.span)
                return None
            name = expr.path[0]
            var = self.lookup_var(name)
            if var is None:
                self.diag("E-NAM-0301", f"未定义变量 {name}", expr.span)
                return None
            return Place(var, [], var.ty, var.mutable)
        if isinstance(expr, ast.EField):
            base = self.resolve_place(expr.base)
            if base is None:
                return None
            ty = strip_refine(base.ty)
            mutable = base.mutable
            if isinstance(ty, TRef):
                mutable = ty.mutable
                ty = strip_refine(ty.inner)
            if not isinstance(ty, TCon):
                self.diag("E-TYP-0401", f"类型 {typ_to_str(ty)} 没有字段 {expr.name}", expr.span)
                return None
            ti = self.g.types.get(ty.name)
            if not ti or expr.name not in ti.fields:
                self.diag(
                    "E-TYP-0403",
                    f"类型 {ty.name} 没有字段 {expr.name}",
                    expr.span,
                    notes=[f"可用字段：{', '.join(sorted(ti.fields))}" if ti else ""],
                )
                return None
            return Place(base.root, base.path + [expr.name], ti.fields[expr.name], mutable)
        self.diag("E-NAM-0301", "期望位置表达式（变量或字段）", expr.span)
        return None

    def check_borrow_conflict(self, place: Place, mutable: bool, span: Span) -> None:
        for b in self.borrows:
            if not place.overlaps(b.place):
                continue
            if mutable or b.mutable:
                self.diag(
                    "E-REG-0802",
                    f"借用冲突：{'.'.join(place.components)} 与 {'.'.join(b.place.components)}",
                    span,
                    labels=[(b.span, "此借用仍然有效")],
                    notes=["同一位置不能同时存在可变借用与其他借用"],
                )
                return

    def check_borrow_assignment(self, place: Place, span: Span) -> None:
        for b in self.borrows:
            if place.overlaps(b.place):
                self.diag(
                    "E-REG-0802",
                    f"不能在借用 {'.'.join(b.place.components)} 有效时修改 {'.'.join(place.components)}",
                    span,
                    labels=[(b.span, "借用在此处仍有效")],
                )
                return

    # ------------------------------------------------------------- expressions

    def read_var(self, name: str, span: Span) -> Optional[VarInfo]:
        var = self.lookup_var(name)
        if var is None:
            suggestions = self.similar_names(name, self.visible_names())
            fixes = []
            if suggestions:
                fixes.append(Fix(
                    f"改为 {suggestions[0]}",
                    "text", "medium", "type-directed",
                    self.file_requires(span),
                    [TextEdit(span.file, span.start, span.end, suggestions[0])],
                ))
            self.diag(
                "E-NAM-0301",
                f"未定义名称 {name}",
                span,
                phase="resolve",
                fixes=fixes,
                rule="resolve/name",
            )
            return None
        if var.moved:
            self.diag(
                "E-LIN-0701",
                f"变量 {name} 已被移动",
                span,
                notes=["移动后的值不可再次使用"],
            )
            return None
        if self.in_spec:
            return var
        if usage_of(var.ty, self.g) != Usage.COPY:
            var.moved = True
        return var

    def check_expr(self, expr: ast.Expr, expected: Optional[Type] = None) -> Type:
        if isinstance(expr, ast.ELit):
            return self.check_lit(expr, expected)
        if isinstance(expr, ast.EVar):
            return self.check_var(expr, expected)
        if isinstance(expr, ast.EField):
            place = self.resolve_place(expr)
            if place is None:
                return UNKNOWN
            return place.ty
        if isinstance(expr, ast.ECall):
            return self.check_call(expr, expected)
        if isinstance(expr, ast.EBorrow):
            place = self.resolve_place(expr.expr)
            if place is None:
                return UNKNOWN
            if expr.mutable and not place.mutable:
                self.diag(
                    "E-REG-0802",
                    f"不能可变借用不可变位置 {'.'.join(place.components)}",
                    expr.span,
                )
            self.check_borrow_conflict(place, expr.mutable, expr.span)
            setattr(expr, "_place", place)
            return TRef(expr.mutable, place.ty)
        if isinstance(expr, ast.EUn):
            return self.check_unary(expr, expected)
        if isinstance(expr, ast.EBin):
            return self.check_binary(expr, expected)
        if isinstance(expr, ast.EIs):
            t = self.check_expr(expr.expr)
            self.enter_scope()
            self.bind_pat_in_arm(expr.pattern, t)
            self.leave_scope(check_linear=False)
            return TPrim("Bool")
        if isinstance(expr, ast.EIf):
            return self.check_if(expr, expected)
        if isinstance(expr, ast.EMatch):
            return self.check_match(expr, expected)
        if isinstance(expr, ast.EBlockExpr):
            return self.check_block(expr.block, expected)
        if isinstance(expr, ast.ERecord):
            return self.check_record(expr)
        if isinstance(expr, ast.EList):
            elem_expected = None
            if expected is not None:
                e = strip_refine(expected)
                if isinstance(e, TCon) and e.name == "List" and e.args:
                    elem_expected = e.args[0]
            types = [self.check_expr(x, elem_expected) for x in expr.items]
            elem = elem_expected
            if elem is None:
                elem = types[0] if types else UNKNOWN
                for t in types[1:]:
                    if not base_compatible(t, elem, self.g) and not isinstance(elem, TUnknown):
                        self.diag("E-TYP-0401", "列表元素类型不一致", expr.span)
                        break
            return TCon("List", (elem,))
        if isinstance(expr, ast.ETuple):
            types = [self.check_expr(x) for x in expr.items]
            return TCon("__tuple__", tuple(types))
        if isinstance(expr, ast.EScope):
            self.check_block(expr.block, TPrim("Unit"))
            return TPrim("Unit")
        if isinstance(expr, ast.ESpawn):
            t = self.check_expr(expr.expr)
            return TCon("__task__", (t,))
        if isinstance(expr, ast.EAwait):
            t = strip_refine(self.check_expr(expr.expr))
            if isinstance(t, TCon) and t.name == "__task__" and t.args:
                return t.args[0]
            if isinstance(t, TUnknown):
                return UNKNOWN
            self.diag("E-TYP-0401", "await 需要 Task<T>", expr.span)
            return UNKNOWN
        if isinstance(expr, ast.ECancel):
            t = strip_refine(self.check_expr(expr.expr))
            if not (isinstance(t, TCon) and t.name == "__task__") and not isinstance(t, TUnknown):
                self.diag("E-TYP-0401", "cancel 需要 Task<T>", expr.span)
            return TPrim("Unit")
        if isinstance(expr, ast.EHandle):
            return self.check_handle(expr, expected)
        if isinstance(expr, ast.EHole):
            self.diag(
                "E-TYP-0450",
                "未填充空洞",
                expr.span,
                notes=[f"空洞名称：{expr.name}" if expr.name else ""],
            )
            return expected or UNKNOWN
        if isinstance(expr, ast.EUnsupported):
            self.diag("E-PAR-0201", f"MVP 暂不支持 {expr.feature}", expr.span)
            return UNKNOWN
        self.diag("E-INT-9900", f"内部错误：未处理的表达式 {type(expr).__name__}", expr.span)
        return UNKNOWN

    def check_session_call(self, name: str, expr: ast.ECall) -> Type:
        callee = expr.callee
        assert isinstance(callee, ast.EVar)
        if name == "chan_pair":
            args = getattr(callee, "_type_args", None)
            if not args:
                self.diag("E-TYP-0401", "chan_pair 需要会话类型实参", expr.span)
                return TCon("__tuple__", (UNKNOWN, UNKNOWN))
            sess = self.resolve_session_type(args[0], self.current_module, set())
            a = TChan(sess, self.session_key(sess))
            d = SDual(sess)
            b = TChan(d, self.session_key(d))
            return TCon("__tuple__", (a, b))
        if name == "connect":
            args = getattr(callee, "_type_args", None)
            if not args:
                self.diag("E-TYP-0401", "connect 需要会话类型实参", expr.span)
                return UNKNOWN
            sess = self.resolve_session_type(args[0], self.current_module, set())
            if "rpc" not in self.fn_effects and not any("rpc" in h for h in self.handled_stack):
                self.missing_effect_diag("rpc", expr.callee.span)
            if "Rpc" not in self.authority_kinds():
                self.missing_cap_diag("Rpc", expr.callee.span)
            if len(expr.args) != 1:
                self.diag("E-TYP-0401", "connect 需要 1 个 peer 参数", expr.span)
            elif expr.args:
                self.check_expr(expr.args[0], TPrim("Str"))
            return TChan(sess, self.session_key(sess))

        if not expr.args:
            self.diag("E-TYP-0401", f"{name} 需要通道参数", expr.span)
            return UNKNOWN
        chan_expr = expr.args[0]
        var = self.session_channel_var(chan_expr)
        if var is None:
            for a in expr.args[1:]:
                self.check_expr(a)
            return UNKNOWN
        ty = strip_refine(var.ty)
        if isinstance(ty, TUnknown):
            # After an offer branch merge the precise protocol state is unknown.
            if name == "recv":
                return UNKNOWN
            return UNKNOWN if name == "offer" else TPrim("Unit")
        if not isinstance(ty, TChan):
            self.diag("E-TYP-0401", f"{name} 需要 Chan<S>，实际是 {typ_to_str(ty)}", chan_expr.span)
            for a in expr.args[1:]:
                self.check_expr(a)
            return UNKNOWN
        view = self.session_view(ty.session)
        kind = view["kind"]
        if name == "send":
            if len(expr.args) != 2:
                self.diag("E-TYP-0401", "send 需要通道和值", expr.span)
                return TPrim("Unit")
            if kind != "send":
                self.diag("E-EFF-0503", f"会话状态不符：期望 {kind}，实际 send", expr.span)
                return TPrim("Unit")
            self.check_expr(expr.args[1], view["payload"])
            var.ty = TChan(view["cont"], self.session_key(view["cont"]))
            return TPrim("Unit")
        if name == "recv":
            if len(expr.args) != 1:
                self.diag("E-TYP-0401", "recv 只需要通道", expr.span)
            if kind != "recv":
                self.diag("E-EFF-0503", f"会话状态不符：期望 {kind}，实际 recv", expr.span)
                return UNKNOWN
            var.ty = TChan(view["cont"], self.session_key(view["cont"]))
            return view["payload"]
        if name == "choose":
            if len(expr.args) != 2:
                self.diag("E-TYP-0401", "choose 需要通道和分支标签", expr.span)
                return TPrim("Unit")
            if kind != "choice" or view["offer"]:
                self.diag("E-EFF-0503", "choose 与会话状态不符", expr.span)
                return TPrim("Unit")
            label, payload_exprs = self.choice_label(expr.args[1])
            branch = next((b for b in view["branches"] if b[0] == label), None)
            if branch is None:
                self.diag("E-NAM-0301", f"协议没有分支 {label}", expr.args[1].span)
                return TPrim("Unit")
            _, payload_types, cont = branch
            if len(payload_exprs) != len(payload_types):
                self.diag("E-TYP-0401", f"分支 {label} 需要 {len(payload_types)} 个载荷", expr.span)
            for arg, pt in zip(payload_exprs, payload_types):
                got = self.check_expr(arg, pt)
                if not base_compatible(got, pt, self.g):
                    self.diag("E-TYP-0401", f"分支载荷期望 {typ_to_str(pt)}，实际 {typ_to_str(got)}", arg.span)
            var.ty = TChan(cont, self.session_key(cont))
            return TPrim("Unit")
        if name == "offer":
            if len(expr.args) != 1:
                self.diag("E-TYP-0401", "offer 只需要通道", expr.span)
            if kind != "choice" or not view["offer"]:
                self.diag("E-EFF-0503", "offer 与会话状态不符", expr.span)
                return UNKNOWN
            # Branch-specific states are intentionally degraded to unknown after offer.
            var.ty = UNKNOWN
            return UNKNOWN
        if name == "close":
            if len(expr.args) != 1:
                self.diag("E-TYP-0401", "close 只需要通道", expr.span)
            if kind != "end":
                self.diag("E-EFF-0503", f"会话状态不符：期望 end，实际 {kind}", expr.span)
            var.moved = True
            return TPrim("Unit")
        return UNKNOWN

    def session_channel_var(self, expr: ast.Expr) -> Optional[VarInfo]:
        if not isinstance(expr, ast.EVar) or len(expr.path) != 1:
            self.diag("E-NAM-0301", "通道操作的目标必须是局部通道变量", expr.span)
            return None
        var = self.lookup_var(expr.path[0])
        if var is None:
            self.diag("E-NAM-0301", f"未定义通道 {expr.path[0]}", expr.span)
            return None
        if var.moved:
            self.diag("E-LIN-0701", f"通道 {expr.path[0]} 已被移动", expr.span)
            return None
        return var

    def choice_label(self, expr: ast.Expr) -> tuple[str, list[ast.Expr]]:
        if isinstance(expr, ast.EVar) and len(expr.path) == 1:
            return expr.path[0], []
        if isinstance(expr, ast.ECall) and isinstance(expr.callee, ast.EVar) and len(expr.callee.path) == 1:
            return expr.callee.path[0], list(expr.args)
        self.diag("E-PAR-0201", "choose 标签必须是 Label 或 Label(payload)", expr.span)
        return "?", []

    def check_handle(self, expr: ast.EHandle, expected: Optional[Type]) -> Type:
        handled: set[str] = set()
        op_entries: list[tuple[ast.HandleClause, str, EffectOpInfo]] = []
        for cl in expr.clauses:
            if len(cl.path) < 2:
                self.diag("E-PAR-0201", "处理器子句必须写成 effect.op(...) ", cl.span)
                continue
            eff_name = cl.path[-2]
            op_name = cl.path[-1]
            eff = self.g.effects.get(eff_name)
            if eff is None:
                self.diag("E-NAM-0301", f"未知效果 {eff_name}", cl.span, phase="resolve")
                continue
            op = eff.ops.get(op_name)
            if op is None:
                self.diag("E-NAM-0301", f"效果 {eff_name} 没有操作 {op_name}", cl.span)
                continue
            handled.add(eff_name)
            op_entries.append((cl, eff_name, op))

        self.handled_stack.append(handled)
        try:
            body_ty = self.check_expr(expr.body)
        finally:
            self.handled_stack.pop()

        # return clause determines handler result type
        self.enter_scope()
        self.scopes[-1][expr.return_name] = VarInfo(expr.return_name, body_ty, False, expr.return_body.span, scope=self.scope_level)
        try:
            result_ty = self.check_expr(expr.return_body, expected)
        finally:
            self.leave_scope(check_linear=False)

        for cl, eff_name, op in op_entries:
            self.enter_scope()
            try:
                if not cl.params or cl.params[-1] != "resume":
                    self.diag(
                        "E-EFF-0503",
                        f"处理器子句 {eff_name}.{op.name} 的最后一个参数必须名为 resume",
                        cl.span,
                    )
                op_params = cl.params[:-1] if cl.params else []
                if len(op_params) != len(op.params):
                    self.diag(
                        "E-EFF-0503",
                        f"处理器子句 {eff_name}.{op.name} 需要 {len(op.params)} 个操作参数，实际 {len(op_params)}",
                        cl.span,
                    )
                for name, pinfo in zip(op_params, op.params):
                    self.scopes[-1][name] = VarInfo(name, pinfo.type, False, cl.span, scope=self.scope_level)
                if cl.params and cl.params[-1] == "resume":
                    self.scopes[-1]["resume"] = VarInfo(
                        "resume", TFn((op.ret,), result_ty), False, cl.span, scope=self.scope_level
                    )
                cty = self.check_expr(cl.body, result_ty)
                if not base_compatible(cty, result_ty, self.g):
                    self.diag(
                        "E-TYP-0401",
                        f"处理器子句返回 {typ_to_str(cty)}，期望 {typ_to_str(result_ty)}",
                        cl.body.span,
                    )
            finally:
                self.leave_scope(check_linear=False)

        if expected is not None and not base_compatible(result_ty, expected, self.g):
            self.diag(
                "E-TYP-0401",
                f"处理器结果类型 {typ_to_str(result_ty)} 与上下文 {typ_to_str(expected)} 不匹配",
                expr.span,
            )
        return result_ty

    def check_method_call(self, expr: ast.ECall) -> Type:
        assert isinstance(expr.callee, ast.EField)
        callee = expr.callee
        base_ty = strip_refine(self.check_expr(callee.base))
        name = callee.name

        def check_arity(n: int) -> None:
            if len(expr.args) != n:
                self.diag("E-TYP-0401", f"方法 {name} 需要 {n} 个参数，实际 {len(expr.args)}", expr.span)

        if isinstance(base_ty, TCon) and base_ty.name == "List":
            elem = base_ty.args[0] if base_ty.args else UNKNOWN
            if name == "len":
                check_arity(0)
                return TPrim("U64")
            if name == "get":
                check_arity(1)
                if expr.args:
                    idx_ty = self.check_expr(expr.args[0], TPrim("U64"))
                    if not base_compatible(idx_ty, TPrim("U64"), self.g):
                        self.diag("E-TYP-0401", "List.get 的索引必须是 U64", expr.args[0].span)
                return TCon("Option", (elem,))
            self.diag("E-NAM-0301", f"List 没有方法 {name}", expr.span)
            return UNKNOWN
        if isinstance(base_ty, TPrim) and base_ty.name in ("Str", "Bytes"):
            if name == "len":
                check_arity(0)
                return TPrim("U64")
            if name == "trim" and base_ty.name == "Str":
                check_arity(0)
                return TPrim("Str")
            if name == "lower" and base_ty.name == "Str":
                check_arity(0)
                return TPrim("Str")
            self.diag("E-NAM-0301", f"{base_ty.name} 没有方法 {name}", expr.span)
            return UNKNOWN
        self.diag(
            "E-NAM-0301",
            f"类型 {typ_to_str(base_ty)} 不支持方法 {name}",
            expr.span,
            notes=["当前 MVP 支持 List.len/get、Str/Bytes.len、Str.trim/lower"],
        )
        for a in expr.args:
            self.check_expr(a)
        return UNKNOWN

    def check_lit(self, expr: ast.ELit, expected: Optional[Type]) -> Type:
        e = strip_refine(expected) if expected is not None else None
        if expr.lit_kind == "int":
            if isinstance(e, TPrim) and e.name in INT_NAMES:
                return TPrim(e.name)
            return TPrim("I64")
        if expr.lit_kind == "float":
            if isinstance(e, TPrim) and e.name in FLOAT_NAMES:
                return TPrim(e.name)
            return TPrim("F64")
        if expr.lit_kind == "str":
            return TPrim("Str")
        if expr.lit_kind == "bytes":
            return TPrim("Bytes")
        if expr.lit_kind == "char":
            return TPrim("Char")
        if expr.lit_kind == "bool":
            return TPrim("Bool")
        return TPrim("Unit")

    def check_var(self, expr: ast.EVar, expected: Optional[Type]) -> Type:
        path = expr.path
        if len(path) == 1 and path[0] == "result" and self.in_spec:
            if not self.spec_ensure:
                self.diag(
                    "E-VER-1102",
                    "result 只能用于 ensures 子句",
                    expr.span,
                )
            var = self.lookup_var("result")
            return var.ty if var else self.return_type
        if len(path) == 1 and path[0] == "None":
            return expected if expected is not None and isinstance(strip_refine(expected), TCon) else TCon("Option", (UNKNOWN,))
        if len(path) >= 2:
            qual = "::".join(path)
            ci = self.g.ctors.get(qual)
            if ci is None:
                ci = self.g.ctors.get(path[-1])
            if ci is not None:
                if ci.payload_kind != "none":
                    self.diag("E-TYP-0401", f"构造子 {ci.name} 需要参数", expr.span)
                return TCon(ci.owner)
            # qualified name may be an enum ctor accessed by short name
            last = path[-1]
            for ti in self.g.types.values():
                if last in ti.ctors:
                    ci = ti.ctors[last]
                    if ci.payload_kind != "none":
                        self.diag("E-TYP-0401", f"构造子 {ci.name} 需要参数", expr.span)
                    return TCon(ti.name)
        name = path[-1]
        if len(path) == 1:
            var = self.read_var(name, expr.span)
            if var is not None:
                return var.ty
        else:
            self.diag(
                "E-NAM-0301",
                f"未定义名称 {'::'.join(path)}",
                expr.span,
                phase="resolve",
            )
        return expected or UNKNOWN

    def check_call(self, expr: ast.ECall, expected: Optional[Type]) -> Type:
        callee = expr.callee
        # Dyn::null()
        if isinstance(callee, ast.EVar) and len(callee.path) >= 2 and callee.path[-2] == "Dyn" and callee.path[-1] == "null":
            if expr.args:
                self.diag("E-TYP-0401", "Dyn::null 不接受参数", expr.span)
            return TPrim("Dyn")
        # effect operation written as E.op(...) parses to Field(Var(E), op)
        if isinstance(callee, ast.EField) and isinstance(callee.base, ast.EVar):
            eff_name = callee.base.path[-1]
            if eff_name in self.g.effects:
                return self.check_effect_call(eff_name, callee.name, expr)
        if isinstance(callee, ast.EVar) and len(callee.path) == 1 and callee.path[0] in {
            "chan_pair", "connect", "send", "recv", "choose", "offer", "close"
        }:
            return self.check_session_call(callee.path[0], expr)
        if isinstance(callee, ast.EVar) and callee.path == ["old"]:
            if not self.in_spec or not self.spec_ensure:
                self.diag(
                    "E-VER-1102",
                    "old(...) 只能用于 ensures 子句",
                    expr.span,
                )
                for a in expr.args:
                    self.check_expr(a)
                return UNKNOWN
            if len(expr.args) != 1:
                self.diag("E-TYP-0401", "old 需要 1 个参数", expr.span)
                return UNKNOWN
            return self.check_expr(expr.args[0])
        # effect operation: E.op(...)
        if isinstance(callee, ast.EVar) and len(callee.path) >= 2 and callee.path[-2] in self.g.effects:
            eff_name = callee.path[-2]
            op_name = callee.path[-1]
            return self.check_effect_call(eff_name, op_name, expr)
        # constructors
        if isinstance(callee, ast.EVar):
            last = callee.path[-1]
            if last in ("Ok", "Err", "Some", "None") and (len(callee.path) == 1 or callee.path[-2] in ("Result", "Option")):
                return self.check_builtin_ctor(callee, expr, expected)
            qual = "::".join(callee.path)
            ci = self.g.ctors.get(qual)
            if ci is None and len(callee.path) >= 2:
                ti = self.g.types.get(callee.path[-2])
                if ti and last in ti.ctors:
                    ci = ti.ctors[last]
            if ci is not None and len(callee.path) >= 2:
                return self.check_user_ctor(ci, expr)
            name = last
            if len(callee.path) == 1:
                var = self.lookup_var(name)
                if var is not None and isinstance(strip_refine(var.ty), TFn):
                    fty = strip_refine(var.ty)
                    if len(expr.args) != len(fty.params):
                        self.diag(
                            "E-TYP-0401",
                            f"函数值 {name} 需要 {len(fty.params)} 个参数，实际 {len(expr.args)}",
                            expr.span,
                        )
                    for arg, pt in zip(expr.args, fty.params):
                        at = self.check_expr(arg, pt)
                        if not base_compatible(at, pt, self.g):
                            self.diag("E-TYP-0401", f"参数期望 {typ_to_str(pt)}，实际 {typ_to_str(at)}", arg.span)
                    return fty.ret
            fn = self.g.fns.get(name)
            if fn is not None:
                return self.check_user_fn_call(fn, expr, expected)
            if len(callee.path) >= 2:
                self.diag(
                    "E-NAM-0301",
                    f"未知函数或构造子 {'::'.join(callee.path)}",
                    callee.span,
                    phase="resolve",
                )
                return UNKNOWN
            self.diag(
                "E-NAM-0301",
                f"未定义函数 {name}",
                callee.span,
                phase="resolve",
            )
            return UNKNOWN
        if isinstance(callee, ast.EField):
            return self.check_method_call(expr)
        self.diag("E-NAM-0301", "不支持的调用形式", callee.span)
        for a in expr.args:
            self.check_expr(a)
        return UNKNOWN

    def check_user_fn_call(self, fn: FnInfo, expr: ast.ECall, expected: Optional[Type]) -> Type:
        if len(expr.args) != len(fn.params):
            self.diag(
                "E-TYP-0401",
                f"函数 {fn.name} 需要 {len(fn.params)} 个参数，实际 {len(expr.args)}",
                expr.span,
            )
        for arg, p in zip(expr.args, fn.params):
            ty = self.check_expr(arg, p.type)
            if not base_compatible(ty, p.type, self.g):
                self.diag(
                    "E-TYP-0401",
                    f"参数 {p.name} 期望 {typ_to_str(p.type)}，实际 {typ_to_str(ty)}",
                    arg.span,
                    expected={"kind": "type", "type": typ_to_str(p.type)},
                    actual={"kind": "type", "type": typ_to_str(ty)},
                )
        if fn.effects:
            handled = set().union(*self.handled_stack) if self.handled_stack else set()
            missing = sorted(set(fn.effects) - set(self.fn_effects) - handled)
            if missing:
                self.missing_effect_diag(missing[0], expr.span, source=f"调用 {fn.name} 需要效果 {', '.join(fn.effects)}")
        if fn.name in ("decode", "decode_dyn", "restrict"):
            return TCon("Result", (UNKNOWN, UNKNOWN))
        if fn.name == "encode":
            return TPrim("Bytes")
        if fn.name == "schema_hash":
            return TPrim("Str")
        return fn.ret

    def check_builtin_ctor(self, callee: ast.EVar, expr: ast.ECall, expected: Optional[Type]) -> Type:
        name = callee.path[-1]
        e = strip_refine(expected) if expected is not None else None
        if name == "None":
            if expr.args:
                self.diag("E-TYP-0401", "None 不接受参数", expr.span)
            return e if isinstance(e, TCon) and e.name == "Option" else TCon("Option", (UNKNOWN,))
        owner = "Result" if name in ("Ok", "Err") else "Option"
        args: tuple[Type, ...]
        if isinstance(e, TCon) and e.name == owner:
            args = e.args
        else:
            args = (UNKNOWN,) if owner == "Option" else (UNKNOWN, UNKNOWN)
        expected_payload = args[0] if name in ("Ok", "Some") else (args[1] if owner == "Result" else args[0])
        if len(expr.args) != 1:
            self.diag("E-TYP-0401", f"{name} 需要 1 个参数", expr.span)
        elif expr.args:
            ty = self.check_expr(expr.args[0], expected_payload)
            if expected_payload is not None and not isinstance(expected_payload, TUnknown) and not base_compatible(ty, expected_payload, self.g):
                self.diag(
                    "E-TYP-0401",
                    f"{name} 的载荷期望 {typ_to_str(expected_payload)}，实际 {typ_to_str(ty)}",
                    expr.args[0].span,
                )
        return TCon(owner, args)

    def check_user_ctor(self, ci: CtorInfo, expr: ast.ECall) -> Type:
        if ci.payload_kind == "tuple":
            if len(expr.args) != len(ci.payload_types):
                self.diag(
                    "E-TYP-0401",
                    f"构造子 {ci.name} 需要 {len(ci.payload_types)} 个参数，实际 {len(expr.args)}",
                    expr.span,
                )
            for arg, ty in zip(expr.args, ci.payload_types):
                got = self.check_expr(arg, ty)
                if not base_compatible(got, ty, self.g):
                    self.diag("E-TYP-0401", f"构造子载荷期望 {typ_to_str(ty)}，实际 {typ_to_str(got)}", arg.span)
        elif ci.payload_kind == "record":
            if len(expr.args) != 1:
                self.diag("E-TYP-0401", f"构造子 {ci.name} 需要 1 个记录参数", expr.span)
        else:
            if expr.args:
                self.diag("E-TYP-0401", f"构造子 {ci.name} 不接受参数", expr.span)
        return TCon(ci.owner)

    def check_effect_call(self, eff_name: str, op_name: str, expr: ast.ECall) -> Type:
        eff = self.g.effects[eff_name]
        op = eff.ops.get(op_name)
        if op is None:
            self.diag(
                "E-NAM-0301",
                f"效果 {eff_name} 没有操作 {op_name}",
                expr.callee.span,
                notes=[f"可用操作：{', '.join(sorted(eff.ops))}"],
            )
            for a in expr.args:
                self.check_expr(a)
            return UNKNOWN
        if self.in_spec:
            self.diag(
                "E-VER-1102",
                "规格谓词中不能执行效果",
                expr.span,
                notes=["契约/细化谓词必须纯"],
            )
        handled = any(eff_name in h for h in self.handled_stack)
        if eff_name not in self.fn_effects and not handled:
            self.missing_effect_diag(eff_name, expr.callee.span)
        for kind in eff.requires_caps:
            if kind not in self.authority_kinds():
                self.missing_cap_diag(kind, expr.callee.span)
        if len(expr.args) != len(op.params):
            self.diag(
                "E-EFF-0503",
                f"效果操作 {eff_name}.{op_name} 需要 {len(op.params)} 个参数，实际 {len(expr.args)}",
                expr.span,
            )
        for arg, p in zip(expr.args, op.params):
            ty = self.check_expr(arg, p.type)
            if not base_compatible(ty, p.type, self.g):
                self.diag(
                    "E-TYP-0401",
                    f"操作参数 {p.name} 期望 {typ_to_str(p.type)}，实际 {typ_to_str(ty)}",
                    arg.span,
                )
        return op.ret

    def missing_effect_diag(self, effect: str, span: Span, source: str = "") -> None:
        fixes: list[Fix] = []
        if self.current_fn is not None:
            d = self.current_fn
            if d.effects and d.effects.rowvar is None:
                close = d.effects.span.end - 1
                prefix = ", " if d.effects.effects else ""
                edit = TextEdit(span.file, close, close, f"{prefix}{effect}")
            else:
                edit = TextEdit(span.file, d.sig_insert, d.sig_insert, f" effects {{ {effect} }}")
            fixes.append(Fix(
                f"在函数效果行中加入 {effect}",
                "text", "high", "type-directed",
                self.file_requires(span),
                [edit],
                "让签名如实声明函数体可能执行的效果",
            ))
        msg = source if source else f"效果 {effect} 未在签名效果行中声明"
        self.diag(
            "E-EFF-0501",
            f"效果未声明：{msg}（当前 {{{', '.join(sorted(self.fn_effects))}}}）",
            span,
            expected={"kind": "effect-row", "contains": [effect]},
            actual={"kind": "effect-row", "contains": sorted(self.fn_effects)},
            fixes=fixes,
            rule="check/effects/undeclared",
        )

    def missing_cap_diag(self, kind: str, span: Span) -> None:
        fixes: list[Fix] = []
        if self.current_fn is not None:
            d = self.current_fn
            at = d.params_end - 1 if d.params_end else d.sig_insert
            prefix = ", " if d.params else ""
            edit = TextEdit(span.file, at, at, f"{prefix}cap_{kind.lower()}: Cap<{kind}>")
            fixes.append(Fix(
                f"增加能力参数 cap_{kind.lower()}: Cap<{kind}>",
                "text", "medium", "type-directed",
                self.file_requires(span),
                [edit],
                "调用点需要相应能力实参；请同步更新调用方",
            ))
        self.diag(
            "E-CAP-0601",
            f"缺少能力 Cap<{kind}>（执行该效果需要它在词法作用域内）",
            span,
            expected={"kind": "capability", "requires": kind},
            fixes=fixes,
            rule="check/caps/missing",
        )

    def check_unary(self, expr: ast.EUn, expected: Optional[Type]) -> Type:
        ty = self.check_expr(expr.expr, expected if expr.op == "-" else TPrim("Bool"))
        base = strip_refine(ty)
        if expr.op == "!":
            if not isinstance(base, TPrim) or base.name != "Bool":
                self.diag("E-TYP-0401", "! 需要 Bool 操作数", expr.span)
            return TPrim("Bool")
        if isinstance(base, TPrim) and (base.name in INT_NAMES or base.name in FLOAT_NAMES):
            return base
        if isinstance(base, TUnknown):
            return base
        self.diag("E-TYP-0401", "- 需要数值操作数", expr.span)
        return UNKNOWN

    def check_binary(self, expr: ast.EBin, expected: Optional[Type]) -> Type:
        op = expr.op
        if op == "|>":
            # a |> f  ==> f(a)
            arg_ty = self.check_expr(expr.left)
            if isinstance(expr.right, ast.EVar):
                fn = self.g.fns.get(expr.right.path[-1])
                if fn and len(fn.params) == 1:
                    if fn.effects:
                        missing = sorted(set(fn.effects) - set(self.fn_effects))
                        if missing:
                            self.missing_effect_diag(missing[0], expr.span)
                    return fn.ret
            self.diag("E-PAR-0201", "MVP 的 |> 仅支持单参数普通函数", expr.span)
            return UNKNOWN
        if op in ("&&", "||", "implies"):
            lt = self.check_expr(expr.left, TPrim("Bool"))
            rt = self.check_expr(expr.right, TPrim("Bool"))
            for t in (lt, rt):
                if not base_compatible(t, TPrim("Bool"), self.g):
                    self.diag("E-TYP-0401", f"{op} 需要 Bool 操作数", expr.span)
            return TPrim("Bool")
        lt = self.check_expr(expr.left, expected)
        rt = self.check_expr(expr.right, expected if op in ("+", "-", "*", "/", "%") else lt)
        l = strip_refine(lt)
        r = strip_refine(rt)
        if op in ("==", "!=", "<", "<=", ">", ">="):
            if not (base_compatible(lt, rt, self.g) or isinstance(l, TUnknown) or isinstance(r, TUnknown)):
                self.diag(
                    "E-TYP-0401",
                    f"比较两侧类型不一致：{typ_to_str(lt)} vs {typ_to_str(rt)}",
                    expr.span,
                )
            if op in ("<", "<=", ">", ">=") and not self.is_numeric(l, r):
                self.diag("E-TYP-0401", "有序比较需要数值类型", expr.span)
            return TPrim("Bool")
        if op in ("+", "-", "*", "/", "%"):
            if isinstance(l, TUnknown) or isinstance(r, TUnknown):
                return expected or UNKNOWN
            if not self.is_numeric(l, r):
                self.diag(
                    "E-TYP-0401",
                    f"算术运算需要数值类型，实际 {typ_to_str(lt)} 与 {typ_to_str(rt)}",
                    expr.span,
                )
                return UNKNOWN
            if not base_compatible(lt, rt, self.g):
                self.diag("E-TYP-0401", "算术两侧类型不一致", expr.span)
            return lt
        self.diag("E-PAR-0201", f"MVP 不支持的二元运算 {op}", expr.span)
        return UNKNOWN

    def is_numeric(self, a: Type, b: Type) -> bool:
        for t in (a, b):
            if isinstance(t, TUnknown):
                continue
            if not isinstance(t, TPrim) or t.name not in INT_NAMES | FLOAT_NAMES:
                return False
        return True

    def check_if(self, expr: ast.EIf, expected: Optional[Type]) -> Type:
        cond = self.check_expr(expr.cond, TPrim("Bool"))
        if not base_compatible(cond, TPrim("Bool"), self.g):
            self.diag("E-TYP-0401", "if 条件应为 Bool", expr.cond.span)
        if expected is not None:
            self.check_block(expr.then_block, expected)
            if expr.else_expr is not None:
                self.check_expr(expr.else_expr, expected)
            return expected
        then_ty = self.check_block(expr.then_block)
        if expr.else_expr is None:
            if not base_compatible(then_ty, TPrim("Unit"), self.g):
                self.diag("E-TYP-0401", "无 else 的 if 分支应为 Unit", expr.then_block.span)
            return TPrim("Unit")
        else_ty = self.check_expr(expr.else_expr, then_ty)
        if not base_compatible(then_ty, else_ty, self.g) and not isinstance(then_ty, TUnknown):
            self.diag(
                "E-TYP-0401",
                f"if/else 分支类型不一致：{typ_to_str(then_ty)} vs {typ_to_str(else_ty)}",
                expr.span,
            )
        return then_ty

    def check_match(self, expr: ast.EMatch, expected: Optional[Type]) -> Type:
        scrut_ty = self.check_expr(expr.scrut)
        result_ty: Optional[Type] = expected
        covered: dict[str, set[str]] = {}
        wildcard = False
        base = strip_refine(scrut_ty)
        ti = self.g.types.get(base.name) if isinstance(base, TCon) else None
        for arm in expr.arms:
            self.enter_scope()
            self.bind_pat_in_arm(arm.pattern, scrut_ty)
            if arm.guard is not None:
                gty = self.check_expr(arm.guard, TPrim("Bool"))
                if not base_compatible(gty, TPrim("Bool"), self.g):
                    self.diag("E-TYP-0401", "match 守卫应为 Bool", arm.guard.span)
            body_ty = self.check_expr(arm.body, result_ty)
            if result_ty is None:
                result_ty = body_ty
            self.leave_scope(check_linear=False)
            # exhaustiveness bookkeeping
            if isinstance(arm.pattern, ast.PWild):
                wildcard = True
            elif isinstance(arm.pattern, (ast.PName, ast.PCtor)):
                ci = getattr(arm.pattern, "resolved_ctor", None)
                if ci is not None:
                    outer = ci.name
                    covered.setdefault(outer, set())
                    sub = None
                    if isinstance(arm.pattern, ast.PCtor) and arm.pattern.args:
                        sub = arm.pattern.args[0]
                    if isinstance(sub, (ast.PName, ast.PCtor)):
                        sci = getattr(sub, "resolved_ctor", None)
                        if sci is not None:
                            covered[outer].add(sci.name)
                        elif isinstance(sub, ast.PWild):
                            covered[outer].add("*")
                    elif isinstance(sub, ast.PWild):
                        covered[outer].add("*")
        if ti is not None and ti.kind == "variant" and not wildcard:
            missing = [c for c in ti.ctors if c not in covered]
            if missing:
                self.diag(
                    "E-TYP-0405",
                    f"匹配非穷尽，缺少构造子：{', '.join(missing)}",
                    expr.span,
                    notes=["添加缺失分支或使用 _ 通配"],
                )
            # nested exhaustiveness for single-payload variants
            for cname, cis in covered.items():
                ci = ti.ctors.get(cname)
                if not ci or ci.payload_kind != "tuple" or len(ci.payload_types) != 1:
                    continue
                pty = strip_refine(ci.payload_types[0])
                pti = self.g.types.get(pty.name) if isinstance(pty, TCon) else None
                if pti and pti.kind == "variant" and "*" not in cis and cis:
                    miss = [c for c in pti.ctors if c not in cis]
                    if miss:
                        self.diag(
                            "E-TYP-0405",
                            f"匹配非穷尽：{cname}(…) 缺少 {', '.join(miss)}",
                            expr.span,
                        )
        return result_ty or TPrim("Unit")

    def check_record(self, expr: ast.ERecord) -> Type:
        name = expr.path[-1]
        ti = self.g.types.get(name)
        # record-style variant constructor
        if ti is None:
            ci = self.g.ctors.get("::".join(expr.path)) or self.g.ctors.get(name)
            if ci is not None and ci.payload_kind == "record":
                ti = self.g.types.get(ci.owner)
                if ti is not None:
                    given = {f: e for f, e in expr.fields}
                    missing = set(ci.payload_fields) - set(given)
                    extra = set(given) - set(ci.payload_fields)
                    if missing:
                        self.diag("E-TYP-0403", f"缺少字段 {', '.join(sorted(missing))}", expr.span)
                    if extra:
                        self.diag("E-TYP-0404", f"多余字段 {', '.join(sorted(extra))}", expr.span)
                    for fname, fexpr in expr.fields:
                        ft = ci.payload_fields.get(fname)
                        if ft is None:
                            self.check_expr(fexpr)
                            continue
                        got = self.check_expr(fexpr, ft)
                        if not base_compatible(got, ft, self.g):
                            self.diag("E-TYP-0401", f"字段 {fname} 期望 {typ_to_str(ft)}，实际 {typ_to_str(got)}", fexpr.span)
                    return TCon(ci.owner)
        if ti is None or ti.kind not in ("record", "resource", "linear_resource"):
            self.diag(
                "E-NAM-0301",
                f"未知记录类型 {name}",
                expr.span,
                phase="resolve",
            )
            for _, e in expr.fields:
                self.check_expr(e)
            return UNKNOWN
        given = {f: e for f, e in expr.fields}
        missing = set(ti.fields) - set(given)
        extra = set(given) - set(ti.fields)
        if missing:
            self.diag("E-TYP-0403", f"记录 {name} 缺少字段：{', '.join(sorted(missing))}", expr.span)
        if extra:
            self.diag("E-TYP-0404", f"记录 {name} 有多余字段：{', '.join(sorted(extra))}", expr.span)
        for fname, fexpr in expr.fields:
            ft = ti.fields.get(fname)
            if ft is None:
                self.check_expr(fexpr)
                continue
            got = self.check_expr(fexpr, ft)
            if not base_compatible(got, ft, self.g):
                self.diag(
                    "E-TYP-0401",
                    f"字段 {fname} 期望 {typ_to_str(ft)}，实际 {typ_to_str(got)}",
                    fexpr.span,
                    expected={"kind": "type", "type": typ_to_str(ft)},
                    actual={"kind": "type", "type": typ_to_str(got)},
                )
        return TCon(name)

    # ------------------------------------------------------------- specs

    def check_spec(self, expr: ast.Expr, ensure_mode: bool) -> None:
        self.enter_scope()
        self.in_spec += 1
        old_ensure = self.spec_ensure
        self.spec_ensure = ensure_mode
        if ensure_mode:
            self.scopes[-1]["result"] = VarInfo("result", self.return_type, False, None, scope=self.scope_level)
        try:
            ty = self.check_expr(expr, TPrim("Bool"))
            if not base_compatible(ty, TPrim("Bool"), self.g):
                self.diag("E-TYP-0401", "契约谓词必须求值为 Bool", expr.span)
        finally:
            self.spec_ensure = old_ensure
            self.in_spec -= 1
            self.leave_scope(check_linear=False)


def check_modules(modules: list[ast.Module], diags: Optional[DiagBag] = None) -> CheckReport:
    return Checker(diags).check(modules)
