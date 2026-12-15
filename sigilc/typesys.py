"""Type representations and usage-category helpers for the Sigil MVP."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Optional

from .diagnostics import Span
from . import ast


class Type:
    pass


@dataclass(frozen=True)
class TPrim(Type):
    name: str


@dataclass(frozen=True)
class TCon(Type):
    name: str
    args: tuple[Type, ...] = ()


@dataclass(frozen=True)
class TRef(Type):
    mutable: bool
    inner: Type


@dataclass(frozen=True)
class TCap(Type):
    kind: str


@dataclass(frozen=True)
class TRefine(Type):
    base: Type
    binder: str
    pred: ast.Expr
    span: Span


@dataclass(frozen=True)
class TFn(Type):
    params: tuple[Type, ...]
    ret: Type
    effects: frozenset[str] = frozenset()


@dataclass(frozen=True)
class TUnknown(Type):
    pass


@dataclass(frozen=True)
class TChan(Type):
    session: Any
    key: str


@dataclass(frozen=True)
class SEnd:
    pass


@dataclass(frozen=True)
class SSend:
    payload: Type
    cont: Any


@dataclass(frozen=True)
class SRecv:
    payload: Type
    cont: Any


@dataclass(frozen=True)
class SChoice:
    branches: tuple  # ((label, (payload_types...), cont), ...)
    offer: bool


@dataclass(frozen=True)
class SRef:
    name: str


@dataclass(frozen=True)
class SDual:
    inner: Any


UNKNOWN = TUnknown()


class Usage(IntEnum):
    COPY = 0
    AFFINE = 1
    LINEAR = 2


PRIM_NAMES = {
    "Unit", "Bool", "I8", "I16", "I32", "I64", "I128",
    "U8", "U16", "U32", "U64", "U128", "F32", "F64",
    "Char", "Str", "Bytes", "Dyn",
}
INT_NAMES = {
    "I8", "I16", "I32", "I64", "I128",
    "U8", "U16", "U32", "U64", "U128",
}
FLOAT_NAMES = {"F32", "F64"}


@dataclass
class TypeInfo:
    name: str
    module: str
    params: list[str]
    kind: str  # record | variant | alias | resource | linear_resource | builtin
    fields: dict[str, Type] = field(default_factory=dict)
    ctors: dict[str, "CtorInfo"] = field(default_factory=dict)
    alias: Optional[Type] = None
    session: Any = None
    usage: Usage = Usage.COPY
    span: Optional[Span] = None


@dataclass
class CtorInfo:
    name: str
    owner: str
    qualified: str
    payload_kind: str  # none | tuple | record
    payload_types: list[Type] = field(default_factory=list)
    payload_fields: dict[str, Type] = field(default_factory=dict)
    std: bool = False
    span: Optional[Span] = None


@dataclass
class ParamInfo:
    name: str
    type: Type
    span: Span


@dataclass
class FnInfo:
    name: str
    module: str
    params: list[ParamInfo]
    ret: Type
    effects: set[str]
    requires: list[ast.Expr]
    ensures: list[ast.Expr]
    decl: Optional[ast.FnDecl]
    vis: bool = False
    is_builtin: bool = False


@dataclass
class EffectOpInfo:
    name: str
    params: list[ParamInfo]
    ret: Type
    span: Optional[Span] = None


@dataclass
class EffectInfo:
    name: str
    module: str
    requires_caps: list[str] = field(default_factory=list)
    replayable: bool = False
    audited: bool = False
    ops: dict[str, EffectOpInfo] = field(default_factory=dict)
    span: Optional[Span] = None


@dataclass
class CapInfo:
    name: str
    module: str
    fields: dict[str, Type] = field(default_factory=dict)
    span: Optional[Span] = None


@dataclass
class GlobalEnv:
    modules: dict[str, ast.Module] = field(default_factory=dict)
    types: dict[str, TypeInfo] = field(default_factory=dict)
    ctors: dict[str, CtorInfo] = field(default_factory=dict)  # qualified and std bare
    fns: dict[str, FnInfo] = field(default_factory=dict)
    effects: dict[str, EffectInfo] = field(default_factory=dict)
    caps: dict[str, CapInfo] = field(default_factory=dict)
    consts: dict[str, Any] = field(default_factory=dict)
    main_module: Optional[str] = None


# ------------------------------------------------------------------ utilities


def strip_refine(t: Type) -> Type:
    while isinstance(t, TRefine):
        t = t.base
    return t


def expand_alias(t: Type, g: GlobalEnv) -> Type:
    t = strip_refine(t)
    if isinstance(t, TCon):
        info = g.types.get(t.name)
        if info and info.kind == "alias" and info.alias is not None and not t.args:
            return expand_alias(info.alias, g)
    return t


def usage_of(t: Type, g: GlobalEnv, seen: Optional[set[str]] = None) -> Usage:
    seen = seen or set()
    t = strip_refine(t)
    if isinstance(t, TUnknown):
        return Usage.COPY
    if isinstance(t, TPrim):
        if t.name in ("Str", "Bytes", "Unit", "Bool", "Char") or t.name in INT_NAMES or t.name in FLOAT_NAMES:
            return Usage.COPY
        if t.name == "Dyn":
            return Usage.AFFINE
        return Usage.COPY
    if isinstance(t, TRef):
        return Usage.AFFINE
    if isinstance(t, TChan):
        return Usage.LINEAR
    if isinstance(t, TCap):
        return Usage.AFFINE
    if isinstance(t, TFn):
        return Usage.COPY
    if isinstance(t, TCon):
        if t.name in ("Result", "Option"):
            return Usage(max(usage_of(a, g, seen) for a in t.args)) if t.args else Usage.COPY
        if t.name == "List":
            return usage_of(t.args[0], g, seen) if t.args else Usage.COPY
        if t.name in ("Secret", "Chan"):
            return Usage.LINEAR
        if t.name in ("__task__", "Task", "Ptr", "Budget"):
            return Usage.AFFINE
        info = g.types.get(t.name)
        if info:
            if t.name in seen:
                return info.usage
            seen.add(t.name)
            if info.kind == "linear_resource":
                return Usage.LINEAR
            if info.kind == "resource":
                return Usage.AFFINE
            if info.kind == "alias" and info.alias is not None:
                return usage_of(info.alias, g, seen)
            u = Usage.COPY
            if info.kind == "record":
                for ft in info.fields.values():
                    u = max(u, usage_of(ft, g, seen))
            elif info.kind == "variant":
                for c in info.ctors.values():
                    for ft in c.payload_types:
                        u = max(u, usage_of(ft, g, seen))
                    for ft in c.payload_fields.values():
                        u = max(u, usage_of(ft, g, seen))
            return u
        return Usage.COPY
    return Usage.COPY


def typ_to_str(t: Type) -> str:
    t = strip_refine(t)
    if isinstance(t, TPrim):
        return t.name
    if isinstance(t, TUnknown):
        return "?"
    if isinstance(t, TCap):
        return f"Cap<{t.kind}>"
    if isinstance(t, TRef):
        return ("&mut " if t.mutable else "&") + typ_to_str(t.inner)
    if isinstance(t, TChan):
        return "Chan"
    if isinstance(t, TCon):
        if t.name == "__task__" and t.args:
            return f"Task<{typ_to_str(t.args[0])}>"
        if t.args:
            return f"{t.name}<" + ", ".join(typ_to_str(a) for a in t.args) + ">"
        return t.name
    if isinstance(t, TFn):
        return "fn(" + ", ".join(typ_to_str(p) for p in t.params) + ") -> " + typ_to_str(t.ret)
    if isinstance(t, TRefine):
        return typ_to_str(t.base)
    return "?"


def base_compatible(actual: Type, expected: Type, g: GlobalEnv) -> bool:
    """Structural compatibility with refinement erasure and Unknown wildcard."""
    a = expand_alias(strip_refine(actual), g)
    e = expand_alias(strip_refine(expected), g)
    if isinstance(a, TUnknown) or isinstance(e, TUnknown):
        return True
    if type(a) is not type(e):
        return False
    if isinstance(a, TPrim):
        return a.name == e.name  # type: ignore[union-attr]
    if isinstance(a, TCap):
        return a.kind == e.kind  # type: ignore[union-attr]
    if isinstance(a, TRef):
        return a.mutable == e.mutable and base_compatible(a.inner, e.inner, g)  # type: ignore[union-attr]
    if isinstance(a, TChan):
        return isinstance(e, TChan) and a.key == e.key
    if isinstance(a, TCon):
        if a.name != e.name:  # type: ignore[union-attr]
            # Unit / tuple special cases are represented via TCon("__tuple__")
            return False
        if len(a.args) != len(e.args):  # type: ignore[union-attr]
            return False
        return all(base_compatible(x, y, g) for x, y in zip(a.args, e.args))  # type: ignore[union-attr]
    if isinstance(a, TFn):
        if len(a.params) != len(e.params):  # type: ignore[union-attr]
            return False
        return all(base_compatible(x, y, g) for x, y in zip(a.params, e.params)) and base_compatible(a.ret, e.ret, g)  # type: ignore[union-attr]
    return True


def literal_int_fits(name: str) -> bool:
    return name in INT_NAMES
