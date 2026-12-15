"""Built-in standard library surface for the Sigil MVP.

Only the names needed by the supported subset and by the effect/capability
diagnostics are registered. Method calls, handlers and session runtime are
out of scope (see IMPLEMENTATION-NOTES.md).
"""

from __future__ import annotations

from .typesys import (
    CtorInfo,
    EffectInfo,
    EffectOpInfo,
    FnInfo,
    GlobalEnv,
    ParamInfo,
    TCap,
    TCon,
    TPrim,
    TypeInfo,
    UNKNOWN,
    Usage,
)

STD_MODULES = {
    "prelude", "result", "test", "fs", "net", "llm", "log", "time", "rand",
    "env", "agent", "cap", "codec", "secret", "proc", "ffi",
}

BUILTIN_ARITY = {
    "Result": 2,
    "Option": 1,
    "List": 1,
    "Secret": 1,
    "Chan": 1,
    "Task": 1,
    "Ptr": 1,
    "Budget": 0,
}


def _prim(name: str):
    return TPrim(name)


def _con(name: str, *args):
    return TCon(name, tuple(args))


def _variant(g: GlobalEnv, name: str, module: str, ctors: list[tuple[str, list[tuple[str, object]], list[tuple[str, object]] | None]]):
    info = TypeInfo(name=name, module=module, params=[], kind="variant")
    for cname, targs, rfields in ctors:
        payload_types = []
        payload_fields = {}
        if rfields is not None:
            payload_kind = "record"
            payload_fields = dict(rfields)
        elif targs:
            payload_kind = "tuple"
            payload_types = [t for _, t in targs]
        else:
            payload_kind = "none"
        ci = CtorInfo(cname, name, f"{name}::{cname}", payload_kind, payload_types, payload_fields, std=True)
        info.ctors[cname] = ci
        g.ctors[f"{name}::{cname}"] = ci
        # bare name for convenience (std constructors are globally visible in the MVP)
        g.ctors.setdefault(cname, ci)
    g.types[name] = info


def _record(g: GlobalEnv, name: str, module: str, fields: dict[str, object]):
    info = TypeInfo(name=name, module=module, params=[], kind="record", fields=dict(fields))
    g.types[name] = info
    for key, ft in fields.items():
        pass


def _effect(g: GlobalEnv, name: str, module: str, caps: list[str], ops: list[tuple[str, list[tuple[str, object]], object]], replayable=True, audited=True):
    info = EffectInfo(name=name, module=module, requires_caps=caps, replayable=replayable, audited=audited)
    for opname, params, ret in ops:
        info.ops[opname] = EffectOpInfo(
            opname, [ParamInfo(pn, pt, None) for pn, pt in params], ret  # type: ignore[arg-type]
        )
    g.effects[name] = info


def build_stdlib() -> GlobalEnv:
    g = GlobalEnv()

    # -- capability kinds -------------------------------------------------
    for name in ["Fs", "Net", "EnvVars", "Log", "Llm", "Rpc", "Proc", "Ffi", "Orchestrator", "Declassify"]:
        from .typesys import CapInfo
        g.caps[name] = CapInfo(name, "core")

    # -- basic standard types --------------------------------------------
    _variant(g, "FsErr", "core::fs", [("Denied", [], None), ("Io", [], None), ("NotFound", [], None)])
    _variant(g, "NetErr", "core::net", [("Timeout", [], None), ("Denied", [], None), ("Tls", [], None)])
    _variant(g, "LlmErr", "core::llm", [("Timeout", [], None), ("Denied", [], None), ("BadSchema", [], None)])
    _variant(g, "LogLevel", "core::log", [("Debug", [], None), ("Info", [], None), ("Warn", [], None), ("Error", [], None)])
    _variant(g, "FsMode", "core::fs", [("ReadOnly", [], None), ("ReadWrite", [], None)])
    _record(g, "Fs", "core::fs", {"roots": _con("List", _prim("Str")), "mode": _con("FsMode")})
    _variant(g, "DecodeErr", "core::codec", [("Bad", [], None), ("Schema", [], None)])
    _record(g, "HttpReq", "core::net", {"method": _prim("Str"), "url": _prim("Str"), "body": _prim("Bytes")})
    _record(g, "HttpResp", "core::net", {"status": _prim("U16"), "body": _prim("Bytes")})
    _record(g, "LlmReq", "core::llm", {
        "model": _prim("Str"), "prompt": _prim("Str"), "schema_hash": _prim("Str")
    })
    _record(g, "LlmReply", "core::llm", {"text": _prim("Str"), "structured": _prim("Dyn")})
    _record(g, "Instant", "core::time", {})
    g.types["File"] = TypeInfo("File", "core::fs", [], "linear_resource", usage=Usage.LINEAR)
    g.types["Budget"] = TypeInfo("Budget", "core::agent", [], "resource", usage=Usage.AFFINE)

    # Result/Option constructors (payloads are inferred from expected type)
    res = TypeInfo("Result", "core", ["T", "E"], "variant")
    ok = CtorInfo("Ok", "Result", "Result::Ok", "tuple", [UNKNOWN], {}, std=True)
    err = CtorInfo("Err", "Result", "Result::Err", "tuple", [UNKNOWN], {}, std=True)
    res.ctors = {"Ok": ok, "Err": err}
    g.types["Result"] = res
    g.ctors["Ok"] = ok
    g.ctors["Err"] = err
    g.ctors["Result::Ok"] = ok
    g.ctors["Result::Err"] = err
    opt = TypeInfo("Option", "core", ["T"], "variant")
    some = CtorInfo("Some", "Option", "Option::Some", "tuple", [UNKNOWN], {}, std=True)
    none = CtorInfo("None", "Option", "Option::None", "none", [], {}, std=True)
    opt.ctors = {"Some": some, "None": none}
    g.types["Option"] = opt
    g.ctors["Some"] = some
    g.ctors["None"] = none
    g.ctors["Option::Some"] = some
    g.ctors["Option::None"] = none
    g.types["List"] = TypeInfo("List", "core", ["T"], "builtin")

    # -- effects ----------------------------------------------------------
    bytes_t = _prim("Bytes")
    unit = _prim("Unit")
    result_bytes_fs = _con("Result", bytes_t, _con("FsErr"))
    result_unit_fs = _con("Result", unit, _con("FsErr"))
    _effect(g, "fs", "core::fs", ["Fs"], [
        ("read", [("path", _prim("Str"))], result_bytes_fs),
        ("write", [("path", _prim("Str")), ("data", bytes_t)], result_unit_fs),
        ("list", [("path", _prim("Str"))], _con("Result", _con("List", _prim("Str")), _con("FsErr"))),
    ])
    _effect(g, "net", "core::net", ["Net"], [
        ("request", [("req", _con("HttpReq"))], _con("Result", _con("HttpResp"), _con("NetErr"))),
    ])
    _effect(g, "llm", "core::llm", ["Llm"], [
        ("complete", [("req", _con("LlmReq"))], _con("Result", _con("LlmReply"), _con("LlmErr"))),
    ], replayable=True, audited=True)
    _effect(g, "log", "core::log", ["Log"], [
        ("emit", [("level", _con("LogLevel")), ("msg", _prim("Str"))], unit),
        ("emit_fields", [("level", _con("LogLevel")), ("msg", _prim("Str")), ("fields", _con("List", _prim("Str")))], unit),
    ])
    _effect(g, "time", "core::time", [], [
        ("now", [], _con("Instant")),
        ("sleep", [("ms", _prim("I64"))], unit),
        ("format_date", [("t", _con("Instant"))], _prim("Str")),
    ], audited=False)
    _effect(g, "rand", "core::rand", [], [("u64", [], _prim("U64"))], audited=False)
    _effect(g, "sysenv", "core::env", ["EnvVars"], [
        ("get", [("key", _prim("Str"))], _con("Option", _prim("Str"))),
    ])
    _effect(g, "rpc", "core::agent", ["Rpc"], [], replayable=True, audited=True)
    _effect(g, "agent", "core::agent", ["Orchestrator"], [], replayable=True, audited=True)
    _effect(g, "proc", "core::proc", ["Proc"], [], replayable=False, audited=True)
    _effect(g, "ffi", "core::ffi", ["Ffi"], [], replayable=False, audited=True)
    _effect(g, "abort", "core::abort", [], [("raise", [("msg", _prim("Str"))], unit)], audited=False)

    # -- builtin functions (special-cased by checker/interpreter) ---------
    g.fns["assert_eq"] = FnInfo("assert_eq", "core::test", [ParamInfo("a", UNKNOWN, None), ParamInfo("b", UNKNOWN, None)], unit, set(), [], [], None, True, True)  # type: ignore[arg-type]
    g.fns["assert"] = FnInfo("assert", "core::test", [ParamInfo("cond", _prim("Bool"), None)], unit, set(), [], [], None, True, True)  # type: ignore[arg-type]
    g.fns["len"] = FnInfo("len", "core::prelude", [ParamInfo("x", UNKNOWN, None)], _prim("U64"), set(), [], [], None, True, True)  # type: ignore[arg-type]
    for bname, arity in [("encode", 1), ("decode", 1), ("decode_dyn", 1), ("schema_hash", 0), ("restrict", 2), ("test_env", 0)]:
        g.fns[bname] = FnInfo(bname, "core::prelude", [ParamInfo(f"arg{i}", UNKNOWN, None) for i in range(arity)], UNKNOWN, set(), [], [], None, True, True)  # type: ignore[arg-type]
    return g
