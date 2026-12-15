"""AST node definitions for the Sigil MVP.

Spans are byte-offset-based (see diagnostics.Span).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .diagnostics import SourceFile, Span


# ---------------------------------------------------------------- attributes


@dataclass
class AttrArg:
    label: Optional[str]
    expr: "Expr"


@dataclass
class Attr:
    name: str
    args: list[AttrArg]
    span: Span


# ---------------------------------------------------------------- types


@dataclass
class TypeExpr:
    span: Span


@dataclass
class TyName(TypeExpr):
    path: list[str]
    args: list["TypeExpr"] = field(default_factory=list)


@dataclass
class TyRef(TypeExpr):
    mutable: bool
    inner: TypeExpr


@dataclass
class TyRefine(TypeExpr):
    binder: str
    base: TypeExpr
    pred: "Expr"


@dataclass
class TyHole(TypeExpr):
    name: Optional[str] = None


@dataclass
class TyFn(TypeExpr):
    params: list[TypeExpr]
    ret: Optional[TypeExpr]
    effects: Optional["EffectsClause"]


@dataclass
class TyTuple(TypeExpr):
    items: list[TypeExpr]


@dataclass
class SessionBranch:
    label: str
    payload: list[TypeExpr]
    steps: list["SessionStep"]
    span: Span


@dataclass
class SessionStep:
    kind: str  # send | recv | choose | offer | end | ref
    ty: Optional[TypeExpr]
    path: Optional[list[str]]
    branches: Optional[list[SessionBranch]]
    span: Span


@dataclass
class TySession(TypeExpr):
    steps: list[SessionStep]


@dataclass
class TyDual(TypeExpr):
    path: list[str]


# ---------------------------------------------------------------- expressions


@dataclass
class Expr:
    span: Span


@dataclass
class ELit(Expr):
    value: Any
    lit_kind: str  # int | float | str | bytes | char | bool | unit
    suffix: Optional[str] = None


@dataclass
class EVar(Expr):
    path: list[str]


@dataclass
class ECall(Expr):
    callee: Expr
    args: list[Expr]


@dataclass
class EField(Expr):
    base: Expr
    name: str


@dataclass
class EBin(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass
class EUn(Expr):
    op: str
    expr: Expr


@dataclass
class EIs(Expr):
    expr: Expr
    pattern: "Pattern"


@dataclass
class EIf(Expr):
    cond: Expr
    then_block: "Block"
    else_expr: Optional[Expr]


@dataclass
class MatchArm:
    pattern: "Pattern"
    guard: Optional[Expr]
    body: Expr


@dataclass
class EMatch(Expr):
    scrut: Expr
    arms: list[MatchArm]


@dataclass
class EBlockExpr(Expr):
    block: "Block"


@dataclass
class ERecord(Expr):
    path: list[str]
    fields: list[tuple[str, Expr]]


@dataclass
class EList(Expr):
    items: list[Expr]


@dataclass
class ETuple(Expr):
    items: list[Expr]


@dataclass
class EBorrow(Expr):
    mutable: bool
    expr: Expr


@dataclass
class EHole(Expr):
    name: Optional[str] = None


@dataclass
class ESpawn(Expr):
    expr: Expr


@dataclass
class EAwait(Expr):
    expr: Expr


@dataclass
class ECancel(Expr):
    expr: Expr


@dataclass
class EScope(Expr):
    block: "Block"


@dataclass
class HandleClause:
    path: list[str]
    params: list[str]
    body: Expr
    span: Span


@dataclass
class EHandle(Expr):
    body: Expr
    return_name: str
    return_body: Expr
    clauses: list[HandleClause]


@dataclass
class EUnsupported(Expr):
    feature: str


# ---------------------------------------------------------------- patterns


@dataclass
class Pattern:
    span: Span
    # ``resolved_ctor`` is set dynamically by the checker (not a field).


@dataclass
class PWild(Pattern):
    pass


@dataclass
class PVar(Pattern):
    name: str
    mutable: bool = False


@dataclass
class PLit(Pattern):
    value: Any
    lit_kind: str


@dataclass
class PName(Pattern):
    path: list[str]


@dataclass
class PCtor(Pattern):
    path: list[str]
    args: Optional[list[Pattern]] = None
    fields: Optional[list[tuple[str, Pattern]]] = None


@dataclass
class PTuple(Pattern):
    items: list[Pattern]


# ---------------------------------------------------------------- statements


@dataclass
class Stmt:
    span: Span


@dataclass
class SLet(Stmt):
    pattern: Pattern
    type_ann: Optional[TypeExpr]
    value: Expr
    mutable: bool


@dataclass
class SAssign(Stmt):
    place: Expr
    value: Expr


@dataclass
class SExpr(Stmt):
    expr: Expr


@dataclass
class SWhile(Stmt):
    cond: Expr
    invariant: Optional[Expr]
    body: "Block"


@dataclass
class SFor(Stmt):
    pattern: Pattern
    iterable: Expr
    body: "Block"


@dataclass
class SReturn(Stmt):
    value: Optional[Expr]


@dataclass
class Block:
    statements: list[Stmt]
    final_expr: Optional[Expr]
    span: Span


# ---------------------------------------------------------------- declarations


@dataclass
class Field:
    name: str
    type: TypeExpr
    span: Span


@dataclass
class RecordBody:
    fields: list[Field]
    span: Span


@dataclass
class Ctor:
    name: str
    payload: Any  # None | list[TypeExpr] | RecordBody
    span: Span


@dataclass
class VariantBody:
    ctors: list[Ctor]
    span: Span


@dataclass
class UseDecl:
    path: list[str]
    names: Optional[list[str]]
    alias: Optional[str]
    span: Span
    file: SourceFile


@dataclass
class Decl:
    span: Span
    attrs: list[Attr] = field(default_factory=list)


@dataclass
class TypeDecl(Decl):
    name: str = ""
    params: list[str] = field(default_factory=list)
    vis: bool = False
    body: Any = None  # RecordBody | VariantBody | TypeExpr


@dataclass
class ResourceDecl(TypeDecl):
    linear: bool = False


@dataclass
class CapabilityDecl(Decl):
    name: str = ""
    fields: list[Field] = field(default_factory=list)


@dataclass
class EffectOp:
    name: str
    type_params: list[str]
    params: list["Param"]
    ret: Optional[TypeExpr]
    span: Span


@dataclass
class EffectDecl(Decl):
    name: str = ""
    requires: list[TypeExpr] = field(default_factory=list)
    replayable: bool = False
    audited: bool = False
    ops: list[EffectOp] = field(default_factory=list)


@dataclass
class Param:
    name: str
    type: TypeExpr
    span: Span


@dataclass
class EffectsClause:
    effects: list[list[str]]
    rowvar: Optional[str]
    span: Span


@dataclass
class FnDecl(Decl):
    name: str = ""
    generics: list[str] = field(default_factory=list)
    params: list[Param] = field(default_factory=list)
    ret: Optional[TypeExpr] = None
    requires: list[Expr] = field(default_factory=list)
    ensures: list[Expr] = field(default_factory=list)
    effects: Optional[EffectsClause] = None
    body: Optional[Block] = None
    vis: bool = False
    sig_insert: int = 0  # byte offset where ` effects {…}` can be inserted
    effects_close: Optional[int] = None  # byte offset of `}` in effects clause
    params_end: int = 0  # byte offset after `)` params list


@dataclass
class TestDecl(Decl):
    name: str = ""
    body: Optional[Block] = None


@dataclass
class PropertyDecl(Decl):
    name: str = ""
    params: list[Param] = field(default_factory=list)
    body: Optional[Block] = None


@dataclass
class ConstDecl(Decl):
    name: str = ""
    type: Optional[TypeExpr] = None
    value: Optional[Expr] = None
    vis: bool = False


@dataclass
class UnsupportedDecl(Decl):
    keyword: str = ""
    reason: str = ""


@dataclass
class Module:
    path: str
    name: str
    uses: list[UseDecl]
    decls: list[Decl]
    file: SourceFile
    attrs: list[Attr] = field(default_factory=list)
