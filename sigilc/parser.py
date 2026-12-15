"""Recursive-descent parser for the Sigil MVP profile.

The grammar follows 03-语言规范/02-语法-EBNF.md. The MVP profile includes
effect handlers and local session/concurrency syntax; interfaces, impls, FFI,
comptime and `for` still raise a parse diagnostic with ``E-PAR-0201`` and a
roadmap note.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Optional

from . import ast
from .diagnostics import DiagBag, Diagnostic, SourceFile, Span
from .lexer import Token, lex


class ParseFailure(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic


class Parser:
    def __init__(self, file: SourceFile, diags: DiagBag) -> None:
        self.file = file
        self.diags = diags
        self.tokens = lex(file, diags)
        self.i = 0
        self.no_record_literal = 0

    # ------------------------------------------------------------- token utils

    @property
    def t(self) -> Token:
        return self.tokens[self.i]

    def peek(self, k: int = 1) -> Token:
        j = min(self.i + k, len(self.tokens) - 1)
        return self.tokens[j]

    def at(self, text: str) -> bool:
        return self.t.text == text

    def at_kind(self, kind: str) -> bool:
        return self.t.kind == kind

    def eat(self, text: Optional[str] = None) -> Optional[Token]:
        if text is not None and self.t.text != text:
            return None
        tok = self.t
        if tok.kind != "EOF":
            self.i += 1
        return tok

    def expect(self, text: str, what: Optional[str] = None) -> Token:
        if self.t.text != text:
            self.fail(
                "E-PAR-0201",
                f"期望 {what or text!r}，实际是 {self.t.text!r}",
                self.t,
            )
        return self.eat()  # type: ignore[return-value]

    def expect_ident(self, what: str = "标识符") -> Token:
        if self.t.kind != "IDENT":
            self.fail("E-PAR-0201", f"期望{what}，实际是 {self.t.text!r}", self.t)
        return self.eat()  # type: ignore[return-value]

    def fail(self, code: str, msg: str, tok: Token, notes: Optional[list[str]] = None) -> None:
        diag = Diagnostic(
            code,
            msg,
            Span(self.file, tok.start, tok.end),
            phase="parse",
            notes=notes or [],
            rule="parse/" + code,
        )
        self.diags.add(diag)
        raise ParseFailure(diag)

    def unsupported(self, feature: str, token: Token, phase: str) -> None:
        self.fail(
            "E-PAR-0201",
            f"MVP 暂不支持 {feature}（{phase} 计划）",
            token,
            notes=[f"{feature} 在实现路线图中属于 {phase}；见 IMPLEMENTATION-NOTES.md"],
        )

    def tspan(self, tok: Token) -> Span:
        return Span(self.file, tok.start, tok.end)

    def span_from(self, start: Token, end: Token) -> Span:
        return Span(self.file, start.start, end.end)

    # ---------------------------------------------------------------- program

    def parse_module(self) -> ast.Module:
        attrs = self.parse_attrs()
        mod_tok = self.expect("module", "'module'")
        path = self.parse_path()
        if self.at(";"):
            self.eat()  # MVP: module/use terminators are optional
        uses: list[ast.UseDecl] = []
        while self.at("use"):
            uses.append(self.parse_use())
        decls: list[ast.Decl] = []
        while self.t.kind != "EOF":
            attrs_d = self.parse_attrs()
            decls.append(self.parse_decl(attrs_d))
        return ast.Module(
            path=str(self.file.path),
            name="::".join(path),
            uses=uses,
            decls=decls,
            file=self.file,
            attrs=attrs,
        )

    def parse_attrs(self) -> list[ast.Attr]:
        attrs: list[ast.Attr] = []
        while self.at("@"):
            at_tok = self.eat()
            name_tok = self.expect_ident("属性名")
            args: list[ast.AttrArg] = []
            if self.at("("):
                self.eat()
                if not self.at(")"):
                    while True:
                        label = None
                        if self.t.kind == "IDENT" and self.peek().text == ":":
                            label = self.eat().text
                            self.expect(":")
                        expr = self.parse_expr()
                        args.append(ast.AttrArg(label, expr))
                        if self.at(","):
                            self.eat()
                            if self.at(")"):
                                break
                            continue
                        break
                self.expect(")")
            attrs.append(ast.Attr(name_tok.text, args, self.span_from(at_tok, self.tokens[self.i - 1])))
        return attrs

    def parse_path(self) -> list[str]:
        parts = [self.expect_ident("名称").value]
        while self.at("::") and self.peek().kind == "IDENT":
            self.eat("::")
            parts.append(self.expect_ident("名称").value)
        return parts

    def parse_use(self) -> ast.UseDecl:
        start = self.expect("use")
        path: list[str] = []
        names: Optional[list[str]] = None
        alias: Optional[str] = None
        path.append(self.expect_ident("模块名").value)
        while self.at("::"):
            self.eat("::")
            if self.at("{"):
                self.eat("{")
                names = []
                if not self.at("}"):
                    while True:
                        names.append(self.expect_ident("导入名").value)
                        if self.at(","):
                            self.eat()
                            if self.at("}"):
                                break
                            continue
                        break
                self.expect("}")
                break
            # `test` is a keyword but also a standard module name (core::test).
            if self.t.kind == "KW" and self.t.text == "test":
                path.append(self.eat().text)
            else:
                path.append(self.expect_ident("模块名").value)
        if self.at("as"):
            self.eat()
            alias = self.expect_ident("别名").value
        if self.at(";"):
            end = self.eat()
        else:
            end = self.tokens[self.i - 1]
        return ast.UseDecl(path, names, alias, self.span_from(start, end), self.file)

    # ------------------------------------------------------------------ decls

    def parse_decl(self, attrs: list[ast.Attr]) -> ast.Decl:
        vis = False
        if self.at("public"):
            self.eat()
            vis = True
        tok = self.t
        if tok.text == "type":
            return self.parse_type_decl(attrs, vis, resource=False, linear=False)
        if tok.text == "linear":
            start = self.eat()
            return self.parse_type_decl(attrs, vis, resource=True, linear=True, start_tok=start)
        if tok.text == "resource":
            return self.parse_type_decl(attrs, vis, resource=True, linear=False)
        if tok.text == "capability":
            return self.parse_capability(attrs, vis)
        if tok.text == "effect":
            return self.parse_effect(attrs, vis)
        if tok.text == "fn":
            return self.parse_fn(attrs, vis)
        if tok.text == "test":
            return self.parse_test(attrs, vis)
        if tok.text == "property":
            return self.parse_property(attrs, vis)
        if tok.text == "const":
            return self.parse_const(attrs, vis)
        if tok.text in ("interface", "impl", "foreign", "comptime"):
            self.unsupported(tok.text, tok, "P2/P3")
        self.fail("E-PAR-0201", f"不认识的顶层声明 {tok.text!r}", tok)

    def parse_type_decl(
        self,
        attrs: list[ast.Attr],
        vis: bool,
        resource: bool,
        linear: bool,
        start_tok: Optional[Token] = None,
    ) -> ast.Decl:
        kw = self.expect("resource" if resource else "type")
        start = start_tok or kw
        name = self.expect_ident("类型名")
        params = self.parse_generic_params_opt()
        self.expect("=")
        if resource:
            body = self.parse_record_body(require_open=True)
            end = self.eat(";") or self.tokens[self.i - 1]
            return ast.ResourceDecl(
                span=self.span_from(start, end),
                attrs=attrs,
                name=name.value,
                params=params,
                vis=vis,
                body=body,
                linear=linear,
            )
        body = self.parse_type_body()
        end = self.eat(";") or self.tokens[self.i - 1]
        return ast.TypeDecl(
            span=self.span_from(start, end),
            attrs=attrs,
            name=name.value,
            params=params,
            vis=vis,
            body=body,
        )

    def parse_generic_params_opt(self) -> list[str]:
        params: list[str] = []
        if not self.at("<"):
            return params
        self.eat("<")
        while True:
            name = self.expect_ident("类型参数")
            params.append(name.value)
            if self.at(":"):
                self.eat()
                # bound: type expression or row/region; parsed and ignored in MVP
                if self.t.text in ("row", "region"):
                    self.eat()
                else:
                    self.parse_type()
            if self.at(","):
                self.eat()
                if self.at(">"):
                    break
                continue
            break
        self.expect(">")
        return params

    def parse_record_body(self, require_open: bool = False) -> ast.RecordBody:
        start = self.expect("{")
        fields: list[ast.Field] = []
        if not self.at("}"):
            while True:
                name = self.expect_ident("字段名")
                self.expect(":")
                ty = self.parse_type()
                fields.append(ast.Field(name.value, ty, self.span_from(name, self.tokens[self.i - 1])))
                if self.at(","):
                    self.eat()
                    if self.at("}"):
                        break
                    continue
                break
        end = self.expect("}")
        return ast.RecordBody(fields, self.span_from(start, end))

    def parse_type_body(self):
        if self.at("|"):
            return self.parse_variant_body(leading_pipe=True)
        if self.at("{"):
            return self.parse_brace_type_body()
        if self.t.kind == "IDENT":
            save = self.i
            ident = self.eat()
            payload = self.parse_ctor_payload_opt()
            if self.at("|"):
                first = ast.Ctor(ident.value, payload, self.span_from(ident, self.tokens[self.i - 1]))
                return self.parse_variant_body(leading_pipe=False, first=first)
            if payload is not None:
                return ast.VariantBody(
                    [ast.Ctor(ident.value, payload, self.span_from(ident, self.tokens[self.i - 1]))],
                    self.span_from(ident, self.tokens[self.i - 1]),
                )
            self.i = save
            return self.parse_type()
        return self.parse_type()

    def parse_brace_type_body(self):
        start = self.expect("{")
        if self.at("}"):
            end = self.eat()
            return ast.RecordBody([], self.span_from(start, end))
        if self.t.kind == "IDENT" and self.peek().text == ":":
            binder = self.expect_ident("细化绑定名")
            self.expect(":")
            base = self.parse_type()
            if self.at("|"):
                self.eat()
                pred = self.parse_expr()
                end = self.expect("}")
                return ast.TyRefine(self.span_from(start, end), binder.value, base, pred)
            # record body with first field
            fields = [ast.Field(binder.value, base, self.span_from(binder, self.tokens[self.i - 1]))]
            while self.at(","):
                self.eat()
                if self.at("}"):
                    break
                name = self.expect_ident("字段名")
                self.expect(":")
                ty = self.parse_type()
                fields.append(ast.Field(name.value, ty, self.span_from(name, self.tokens[self.i - 1])))
            end = self.expect("}")
            return ast.RecordBody(fields, self.span_from(start, end))
        self.fail("E-PAR-0201", "记录类型必须以字段名开头", self.t)

    def parse_ctor_payload_opt(self):
        if self.at("("):
            start = self.eat()
            items: list[ast.TypeExpr] = []
            if not self.at(")"):
                while True:
                    items.append(self.parse_type())
                    if self.at(","):
                        self.eat()
                        if self.at(")"):
                            break
                        continue
                    break
            self.expect(")")
            return items
        if self.at("{"):
            return self.parse_record_body()
        return None

    def parse_variant_body(self, leading_pipe: bool, first: Optional[ast.Ctor] = None) -> ast.VariantBody:
        ctors: list[ast.Ctor] = []
        start_tok = self.t
        if leading_pipe:
            self.eat("|")
            start_tok = self.tokens[self.i - 1]
        if first is None:
            first = self.parse_ctor()
        ctors.append(first)
        while self.at("|"):
            self.eat()
            ctors.append(self.parse_ctor())
        span = Span(self.file, start_tok.start, self.tokens[self.i - 1].end)
        return ast.VariantBody(ctors, span)

    def parse_ctor(self) -> ast.Ctor:
        name = self.expect_ident("构造子")
        payload = self.parse_ctor_payload_opt()
        return ast.Ctor(name.value, payload, self.span_from(name, self.tokens[self.i - 1]))

    def parse_capability(self, attrs: list[ast.Attr], vis: bool) -> ast.CapabilityDecl:
        start = self.expect("capability")
        name = self.expect_ident("能力种类名")
        body = self.parse_record_body()
        end = self.eat(";") or self.tokens[self.i - 1]
        return ast.CapabilityDecl(self.span_from(start, end), attrs, name.value, body.fields)

    def parse_effect(self, attrs: list[ast.Attr], vis: bool) -> ast.EffectDecl:
        start = self.expect("effect")
        name = self.expect_ident("效果名")
        requires: list[ast.TypeExpr] = []
        replayable = False
        audited = False
        if self.at(":"):
            self.eat()
            while True:
                if self.at("requires"):
                    self.eat()
                    requires.append(self.parse_type())
                elif self.at("replayable"):
                    self.eat()
                    replayable = True
                elif self.at("audited"):
                    self.eat()
                    audited = True
                else:
                    self.fail("E-PAR-0201", f"未知效果属性 {self.t.text!r}", self.t)
                if self.at(","):
                    self.eat()
                    continue
                break
        self.expect("{")
        ops: list[ast.EffectOp] = []
        while not self.at("}"):
            op_start = self.expect("op")
            op_name = self.expect_ident("操作名")
            tparams: list[str] = []
            if self.at("<"):
                self.eat("<")
                while True:
                    tparams.append(self.expect_ident("操作类型参数").value)
                    if self.at(":"):
                        self.eat()
                        self.parse_type()
                    if self.at(","):
                        self.eat()
                        if self.at(">"):
                            break
                        continue
                    break
                self.expect(">")
            self.expect("(")
            params: list[ast.Param] = []
            if not self.at(")"):
                while True:
                    pn = self.expect_ident("参数名")
                    self.expect(":")
                    pt = self.parse_type()
                    params.append(ast.Param(pn.value, pt, self.span_from(pn, self.tokens[self.i - 1])))
                    if self.at(","):
                        self.eat()
                        if self.at(")"):
                            break
                        continue
                    break
            self.expect(")")
            self.expect("->")
            ret = self.parse_type()
            op_end = self.expect(";")
            ops.append(ast.EffectOp(op_name.value, tparams, params, ret, self.span_from(op_start, op_end)))
        self.expect("}")
        end = self.eat(";") or self.tokens[self.i - 1]
        return ast.EffectDecl(
            self.span_from(start, end), attrs, name.value, requires, replayable, audited, ops
        )

    def parse_params_opt(self) -> list[ast.Param]:
        self.expect("(")
        params: list[ast.Param] = []
        if not self.at(")"):
            while True:
                name = self.expect_ident("参数名")
                self.expect(":")
                ty = self.parse_type()
                params.append(ast.Param(name.value, ty, self.span_from(name, self.tokens[self.i - 1])))
                if self.at(","):
                    self.eat()
                    if self.at(")"):
                        break
                    continue
                break
        self.expect(")")
        return params

    def parse_effects_opt(self) -> Optional[ast.EffectsClause]:
        if not self.at("effects"):
            return None
        start = self.eat()
        self.expect("{")
        effects: list[list[str]] = []
        rowvar: Optional[str] = None
        if not self.at("}"):
            while True:
                if self.at("|"):
                    self.eat()
                    rowvar = self.expect_ident("行变量").value
                    break
                effects.append(self.parse_path())
                if self.at(","):
                    self.eat()
                    if self.at("}"):
                        break
                    continue
                break
        end = self.expect("}")
        return ast.EffectsClause(effects, rowvar, self.span_from(start, end))

    def parse_fn(self, attrs: list[ast.Attr], vis: bool) -> ast.FnDecl:
        start = self.expect("fn")
        name = self.expect_ident("函数名")
        generics = self.parse_generic_params_opt()
        params = self.parse_params_opt()
        params_end = self.tokens[self.i - 1].end
        ret = None
        if self.at("->"):
            self.eat()
            ret = self.parse_type()
        requires: list[ast.Expr] = []
        ensures: list[ast.Expr] = []
        seen_ensures = False
        while self.at("requires") or self.at("ensures"):
            if self.at("requires"):
                if seen_ensures:
                    self.fail("E-PAR-0201", "requires 必须位于 ensures 之前", self.t)
                self.eat()
                requires.append(self.parse_expr_no_record())
                if self.at(";"):
                    self.eat()
            else:
                self.eat()
                seen_ensures = True
                ensures.append(self.parse_expr_no_record())
                if self.at(";"):
                    self.eat()
        effects = self.parse_effects_opt()
        body_start = self.t
        body = self.parse_block()
        end_tok = self.tokens[self.i - 1]
        effects_close = effects.span.end - 1 if effects else None
        return ast.FnDecl(
            span=self.span_from(start, end_tok),
            attrs=attrs,
            name=name.value,
            generics=generics,
            params=params,
            ret=ret,
            requires=requires,
            ensures=ensures,
            effects=effects,
            body=body,
            vis=vis,
            sig_insert=body_start.start,
            effects_close=effects_close,
            params_end=params_end,
        )

    def parse_test(self, attrs: list[ast.Attr], vis: bool) -> ast.TestDecl:
        start = self.expect("test")
        name_tok = self.t
        if self.t.kind != "STR":
            self.fail("E-PAR-0201", "test 需要字符串名称", name_tok)
        self.eat()
        body = self.parse_block()
        return ast.TestDecl(self.span_from(start, self.tokens[self.i - 1]), attrs, name_tok.value, body)

    def parse_property(self, attrs: list[ast.Attr], vis: bool) -> ast.PropertyDecl:
        start = self.expect("property")
        name_tok = self.t
        if self.t.kind != "STR":
            self.fail("E-PAR-0201", "property 需要字符串名称", self.t)
        self.eat()
        params = self.parse_params_opt()
        body = self.parse_block()
        return ast.PropertyDecl(
            self.span_from(start, self.tokens[self.i - 1]), attrs, name_tok.value, params, body
        )

    def parse_const(self, attrs: list[ast.Attr], vis: bool) -> ast.ConstDecl:
        start = self.expect("const")
        name = self.expect_ident("常量名")
        self.expect(":")
        ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr()
        end = self.eat(";") or self.tokens[self.i - 1]
        return ast.ConstDecl(self.span_from(start, end), attrs, name.value, ty, value, vis)

    # ------------------------------------------------------------------ types

    def parse_type(self) -> ast.TypeExpr:
        tok = self.t
        if self.at("&"):
            start = self.eat()
            mutable = False
            if self.at("mut"):
                self.eat()
                mutable = True
            inner = self.parse_type()
            if self.at("@"):
                self.eat()
                self.expect_ident("区域名")
            return ast.TyRef(self.span_from(start, self.tokens[self.i - 1]), mutable, inner)
        if self.at("fn"):
            start = self.eat()
            self.expect("(")
            params: list[ast.TypeExpr] = []
            if not self.at(")"):
                while True:
                    params.append(self.parse_type())
                    if self.at(","):
                        self.eat()
                        if self.at(")"):
                            break
                        continue
                    break
            self.expect(")")
            ret = None
            if self.at("->"):
                self.eat()
                ret = self.parse_type()
            effects = self.parse_effects_opt()
            return ast.TyFn(self.span_from(start, self.tokens[self.i - 1]), params, ret, effects)
        if self.at("{"):
            start = self.eat()
            binder = self.expect_ident("细化绑定名")
            self.expect(":")
            base = self.parse_type()
            self.expect("|")
            pred = self.parse_expr()
            end = self.expect("}")
            return ast.TyRefine(self.span_from(start, end), binder.value, base, pred)
        if self.at("("):
            start = self.eat()
            first = self.parse_type()
            if self.at(","):
                items = [first]
                while self.at(","):
                    self.eat()
                    if self.at(")"):
                        break
                    items.append(self.parse_type())
                end = self.expect(")")
                return ast.TyTuple(self.span_from(start, end), items)
            self.expect(")")
            return first
        if self.at("?"):
            start = self.eat()
            name = None
            if self.t.kind == "IDENT":
                name = self.eat().value
            return ast.TyHole(self.span_from(start, self.tokens[self.i - 1]), name)
        if self.at("session"):
            return self.parse_session_type()
        if self.at("dual"):
            start = self.eat()
            paren = self.at("(")
            if paren:
                self.eat("(")
            path = self.parse_path()
            end = self.expect(")") if paren else self.tokens[self.i - 1]
            return ast.TyDual(self.span_from(start, end), path)
        if self.t.kind == "IDENT":
            start = self.t
            path = self.parse_path()
            args: list[ast.TypeExpr] = []
            if self.at("<"):
                self.eat("<")
                if not self.at(">"):
                    while True:
                        args.append(self.parse_type())
                        if self.at(","):
                            self.eat()
                            if self.at(">"):
                                break
                            continue
                        break
                self.expect(">")
            return ast.TyName(self.span_from(start, self.tokens[self.i - 1]), path, args)
        self.fail("E-PAR-0201", f"期望类型表达式，实际是 {tok.text!r}", tok)

    def parse_session_type(self) -> ast.TySession:
        start = self.expect("session")
        self.expect("{")
        steps = self.parse_session_steps(stop_comma=False)
        end = self.expect("}")
        return ast.TySession(self.span_from(start, end), steps)

    def parse_session_steps(self, stop_comma: bool) -> list[ast.SessionStep]:
        steps: list[ast.SessionStep] = []
        while not self.at("}") and not (stop_comma and self.at(",")):
            s = self.t
            if self.at("send") or self.at("recv"):
                kind = self.eat().text
                ty = self.parse_type()
                steps.append(ast.SessionStep(kind, ty, None, None, self.span_from(s, self.tokens[self.i - 1])))
            elif self.at("end"):
                self.eat()
                steps.append(ast.SessionStep("end", None, None, None, self.tspan(s)))
            elif self.at("choose") or self.at("offer"):
                kind = self.eat().text
                self.expect("{")
                branches: list[ast.SessionBranch] = []
                while not self.at("}"):
                    bstart = self.t
                    label = self.expect_ident("会话分支标签")
                    payload: list[ast.TypeExpr] = []
                    if self.at("("):
                        self.eat()
                        if not self.at(")"):
                            while True:
                                payload.append(self.parse_type())
                                if self.at(","):
                                    self.eat()
                                    if self.at(")"):
                                        break
                                    continue
                                break
                        self.expect(")")
                    self.expect(":")
                    bsteps = self.parse_session_steps(stop_comma=True)
                    branches.append(ast.SessionBranch(label.value, payload, bsteps, self.span_from(bstart, self.tokens[self.i - 1])))
                    if self.at(","):
                        self.eat()
                bend = self.expect("}")
                steps.append(ast.SessionStep(kind, None, None, branches, self.span_from(s, bend)))
            elif self.t.kind == "IDENT":
                path = self.parse_path()
                steps.append(ast.SessionStep("ref", None, path, None, self.span_from(s, self.tokens[self.i - 1])))
            else:
                self.fail("E-PAR-0201", f"会话步骤非法：{self.t.text!r}", self.t)
            if self.at(";"):
                self.eat()
                continue
            break
        return steps

    # ------------------------------------------------------------- statements

    def parse_block(self) -> ast.Block:
        start = self.expect("{")
        statements: list[ast.Stmt] = []
        final_expr: Optional[ast.Expr] = None
        while not self.at("}"):
            if self.t.kind == "EOF":
                self.fail("E-PAR-0202", "块未闭合", self.t)
            if self.t.text in ("let", "while", "for", "return"):
                statements.append(self.parse_statement())
                continue
            expr_start = self.t
            expr = self.parse_expr()
            if self.at("="):
                if not isinstance(expr, (ast.EVar, ast.EField)):
                    self.fail("E-PAR-0201", "赋值左侧必须是位置表达式", self.t)
                self.eat("=")
                value = self.parse_expr()
                end = self.expect(";")
                statements.append(ast.SAssign(self.span_from(expr_start, end), expr, value))
                continue
            if self.at(";"):
                end = self.eat()
                statements.append(ast.SExpr(self.span_from(expr_start, end), expr))
                continue
            if self.at("}"):
                final_expr = expr
                break
            self.fail("E-PAR-0202", "语句之间缺少 ';'", self.t)
        end = self.expect("}")
        return ast.Block(statements, final_expr, self.span_from(start, end))

    def parse_statement(self) -> ast.Stmt:
        if self.at("let"):
            start = self.eat()
            mutable = False
            if self.at("mut"):
                self.eat()
                mutable = True
            pat = self.parse_pattern()
            type_ann = None
            if self.at(":"):
                self.eat()
                type_ann = self.parse_type()
            self.expect("=")
            value = self.parse_expr()
            end = self.expect(";")
            return ast.SLet(self.span_from(start, end), pat, type_ann, value, mutable)
        if self.at("while"):
            start = self.eat()
            cond = self.parse_expr_no_record()
            invariant = None
            if self.at("invariant"):
                self.eat()
                invariant = self.parse_expr_no_record()
            body = self.parse_block()
            return ast.SWhile(self.span_from(start, self.tokens[self.i - 1]), cond, invariant, body)
        if self.at("for"):
            start = self.eat()
            pat = self.parse_pattern()
            self.expect("in")
            iterable = self.parse_expr_no_record()
            body = self.parse_block()
            return ast.SFor(self.span_from(start, self.tokens[self.i - 1]), pat, iterable, body)
        if self.at("return"):
            start = self.eat()
            if self.at(";"):
                end = self.eat()
                return ast.SReturn(self.span_from(start, end), None)
            value = self.parse_expr()
            end = self.expect(";")
            return ast.SReturn(self.span_from(start, end), value)
        self.fail("E-PAR-0201", f"不认识的语句起始 {self.t.text!r}", self.t)

    def parse_expr_no_record(self) -> ast.Expr:
        self.no_record_literal += 1
        try:
            return self.parse_expr()
        finally:
            self.no_record_literal -= 1

    # ------------------------------------------------------------ expressions

    def parse_expr(self) -> ast.Expr:
        return self.parse_implies()

    def parse_implies(self) -> ast.Expr:
        left = self.parse_pipe()
        if self.at("implies"):
            op = self.eat()
            right = self.parse_implies()
            return ast.EBin(self.span_from_node(left, right), "implies", left, right)
        return left

    def parse_pipe(self) -> ast.Expr:
        left = self.parse_or()
        while self.at("|>"):
            self.eat()
            right = self.parse_or()
            left = ast.EBin(self.span_from_node(left, right), "|>", left, right)
        return left

    def parse_or(self) -> ast.Expr:
        left = self.parse_and()
        while self.at("||"):
            self.eat()
            right = self.parse_and()
            left = ast.EBin(self.span_from_node(left, right), "||", left, right)
        return left

    def parse_and(self) -> ast.Expr:
        left = self.parse_eq()
        while self.at("&&"):
            self.eat()
            right = self.parse_eq()
            left = ast.EBin(self.span_from_node(left, right), "&&", left, right)
        return left

    def parse_eq(self) -> ast.Expr:
        left = self.parse_cmp()
        while self.at("==") or self.at("!="):
            op = self.eat().text
            right = self.parse_cmp()
            left = ast.EBin(self.span_from_node(left, right), op, left, right)
        return left

    def parse_cmp(self) -> ast.Expr:
        left = self.parse_add()
        while True:
            if self.t.text in ("<", "<=", ">", ">="):
                op = self.eat().text
                right = self.parse_add()
                left = ast.EBin(self.span_from_node(left, right), op, left, right)
                continue
            if self.at("is"):
                self.eat()
                pat = self.parse_pattern()
                left = ast.EIs(self.span_from_node_node(left, pat), left, pat)
                continue
            break
        return left

    def parse_add(self) -> ast.Expr:
        left = self.parse_mul()
        while self.at("+") or self.at("-"):
            op = self.eat().text
            right = self.parse_mul()
            left = ast.EBin(self.span_from_node(left, right), op, left, right)
        return left

    def parse_mul(self) -> ast.Expr:
        left = self.parse_unary()
        while self.t.text in ("*", "/", "%"):
            op = self.eat().text
            right = self.parse_unary()
            left = ast.EBin(self.span_from_node(left, right), op, left, right)
        return left

    def parse_unary(self) -> ast.Expr:
        if self.t.text in ("!", "-"):
            op = self.eat()
            expr = self.parse_unary()
            return ast.EUn(self.span_from(op, self.tokens[self.i - 1]), op.text, expr)
        if self.at("&"):
            start = self.eat()
            mutable = False
            if self.at("mut"):
                self.eat()
                mutable = True
            expr = self.parse_unary()
            return ast.EBorrow(self.span_from(start, self.tokens[self.i - 1]), mutable, expr)
        return self.parse_postfix()

    def parse_postfix(self) -> ast.Expr:
        expr = self.parse_primary()
        while True:
            if self.at("."):
                self.eat()
                name = self.expect_ident("字段/操作名")
                expr = ast.EField(self.span_from_node(expr, name), expr, name.value)
                continue
            if self.at("::") and self.peek().text == "<":
                self.eat("::")
                self.eat("<")
                type_args: list[ast.TypeExpr] = []
                if not self.at(">"):
                    while True:
                        type_args.append(self.parse_type())
                        if self.at(","):
                            self.eat()
                            if self.at(">"):
                                break
                            continue
                        break
                self.expect(">")
                setattr(expr, "_type_args", type_args)
                continue
            if self.at("("):
                start_tok = self.t
                self.eat()
                args: list[ast.Expr] = []
                saved_no_record = self.no_record_literal
                self.no_record_literal = 0
                try:
                    if not self.at(")"):
                        while True:
                            args.append(self.parse_expr())
                            if self.at(","):
                                self.eat()
                                if self.at(")"):
                                    break
                                continue
                            break
                finally:
                    self.no_record_literal = saved_no_record
                end = self.expect(")")
                expr = ast.ECall(self.span_from_node(expr, end), expr, args)
                continue
            break
        return expr

    def parse_primary(self) -> ast.Expr:
        tok = self.t
        if tok.kind in ("INT", "FLOAT", "STR", "BYTES", "CHAR"):
            self.eat()
            kind = {"INT": "int", "FLOAT": "float", "STR": "str", "BYTES": "bytes", "CHAR": "char"}[tok.kind]
            return ast.ELit(self.tspan(tok), tok.value, kind, tok.suffix)
        if tok.text == "true" or tok.text == "false":
            self.eat()
            return ast.ELit(self.tspan(tok), tok.text == "true", "bool")
        if self.at("?"):
            start = self.eat()
            name = None
            if self.t.kind == "IDENT":
                name = self.eat().value
            return ast.EHole(self.span_from(start, self.tokens[self.i - 1]), name)
        if self.at("("):
            start = self.eat()
            if self.at(")"):
                end = self.eat()
                return ast.ELit(self.span_from(start, end), None, "unit")
            saved_no_record = self.no_record_literal
            self.no_record_literal = 0
            try:
                first = self.parse_expr()
            finally:
                self.no_record_literal = saved_no_record
            if self.at(","):
                items = [first]
                while self.at(","):
                    self.eat()
                    if self.at(")"):
                        break
                    items.append(self.parse_expr())
                end = self.expect(")")
                return ast.ETuple(self.span_from(start, end), items)
            self.expect(")")
            return first
        if self.at("["):
            start = self.eat()
            items: list[ast.Expr] = []
            if not self.at("]"):
                while True:
                    items.append(self.parse_expr())
                    if self.at(","):
                        self.eat()
                        if self.at("]"):
                            break
                        continue
                    break
            end = self.expect("]")
            return ast.EList(self.span_from(start, end), items)
        if self.at("{"):
            block = self.parse_block()
            return ast.EBlockExpr(block.span, block)
        if self.at("if"):
            return self.parse_if()
        if self.at("match"):
            return self.parse_match()
        if self.at("handle"):
            return self.parse_handle()
        if self.at("scope"):
            start = self.eat()
            block = self.parse_block()
            return ast.EScope(self.span_from(start, self.tokens[self.i - 1]), block)
        if self.at("spawn"):
            start = self.eat()
            body = self.parse_expr()
            return ast.ESpawn(self.span_from(start, self.tokens[self.i - 1]), body)
        if self.at("await") or self.at("cancel"):
            start = self.eat()
            self.expect("(")
            inner = self.parse_expr()
            end = self.expect(")")
            cls = ast.EAwait if start.text == "await" else ast.ECancel
            return cls(self.span_from(start, end), inner)
        if tok.kind == "KW" and tok.text in ("send", "recv", "choose", "offer") and self.peek().text == "(":
            self.eat()
            return ast.EVar(self.tspan(tok), [tok.text])
        if tok.kind == "IDENT":
            start = tok
            path = self.parse_path()
            if self.at("{") and not self.no_record_literal:
                return self.parse_record_literal(start, path)
            return ast.EVar(self.span_from(start, self.tokens[self.i - 1]), path)
        self.fail("E-PAR-0201", f"期望表达式，实际是 {tok.text!r}", tok)

    def parse_handle(self) -> ast.Expr:
        start = self.expect("handle")
        body = self.parse_expr_no_record()
        self.expect("with")
        self.expect("{")
        self.expect("return")
        ret_name = self.expect_ident("处理器返回绑定名")
        self.expect("=>")
        ret_body = self.parse_expr()
        if self.at(","):
            self.eat()
        clauses: list[ast.HandleClause] = []
        while not self.at("}"):
            c_start = self.t
            path = self.parse_path()
            self.expect(".")
            op = self.expect_ident("效果操作名")
            path = path + [op.value]
            self.expect("(")
            params: list[str] = []
            if not self.at(")"):
                while True:
                    params.append(self.expect_ident("操作参数").value)
                    if self.at(","):
                        self.eat()
                        if self.at(")"):
                            break
                        continue
                    break
            self.expect(")")
            self.expect("=>")
            c_body = self.parse_expr()
            if self.at(","):
                self.eat()
            clauses.append(ast.HandleClause(path, params, c_body, self.span_from(c_start, self.tokens[self.i - 1])))
        end = self.expect("}")
        return ast.EHandle(self.span_from(start, end), body, ret_name.value, ret_body, clauses)

    def parse_record_literal(self, start: Token, path: list[str]) -> ast.ERecord:
        self.expect("{")
        fields: list[tuple[str, ast.Expr]] = []
        if not self.at("}"):
            while True:
                name = self.expect_ident("字段名")
                if self.at(":"):
                    self.eat()
                    value = self.parse_expr()
                else:
                    value = ast.EVar(self.tspan(name), [name.value])
                fields.append((name.value, value))
                if self.at(","):
                    self.eat()
                    if self.at("}"):
                        break
                    continue
                break
        end = self.expect("}")
        return ast.ERecord(self.span_from(start, end), path, fields)

    def parse_if(self) -> ast.Expr:
        start = self.expect("if")
        cond = self.parse_expr_no_record()
        then_block = self.parse_block()
        else_expr = None
        if self.at("else"):
            self.eat()
            if self.at("if"):
                else_expr = self.parse_if()
            else:
                else_expr = ast.EBlockExpr(self.tspan(self.t), self.parse_block())
        return ast.EIf(self.span_from(start, self.tokens[self.i - 1]), cond, then_block, else_expr)

    def parse_match(self) -> ast.Expr:
        start = self.expect("match")
        scrut = self.parse_expr_no_record()
        self.expect("{")
        arms: list[ast.MatchArm] = []
        while not self.at("}"):
            pat = self.parse_pattern()
            guard = None
            if self.at("if"):
                self.eat()
                guard = self.parse_expr()
            self.expect("=>")
            body = self.parse_expr()
            if self.at(","):
                self.eat()
            arms.append(ast.MatchArm(pat, guard, body))
        end = self.expect("}")
        return ast.EMatch(self.span_from(start, end), scrut, arms)

    # ------------------------------------------------------------- patterns

    def parse_pattern(self) -> ast.Pattern:
        tok = self.t
        if tok.text == "_":
            self.eat()
            return ast.PWild(self.tspan(tok))
        if tok.text == "mut":
            start = self.eat()
            name = self.expect_ident("绑定名")
            return ast.PVar(self.span_from(start, name), name.value, True)
        if tok.kind in ("INT", "FLOAT", "STR", "BYTES", "CHAR"):
            self.eat()
            kind = {"INT": "int", "FLOAT": "float", "STR": "str", "BYTES": "bytes", "CHAR": "char"}[tok.kind]
            return ast.PLit(self.tspan(tok), tok.value, kind)
        if tok.text in ("true", "false"):
            self.eat()
            return ast.PLit(self.tspan(tok), tok.text == "true", "bool")
        if self.at("("):
            start = self.eat()
            items: list[ast.Pattern] = []
            if not self.at(")"):
                while True:
                    items.append(self.parse_pattern())
                    if self.at(","):
                        self.eat()
                        if self.at(")"):
                            break
                        continue
                    break
            end = self.expect(")")
            return ast.PTuple(self.span_from(start, end), items)
        if tok.kind == "IDENT":
            start = tok
            path = self.parse_path()
            if self.at("("):
                self.eat()
                args: list[ast.Pattern] = []
                if not self.at(")"):
                    while True:
                        args.append(self.parse_pattern())
                        if self.at(","):
                            self.eat()
                            if self.at(")"):
                                break
                            continue
                        break
                end = self.expect(")")
                return ast.PCtor(self.span_from(start, end), path, args=args)
            if self.at("{"):
                self.expect("{")
                fields: list[tuple[str, ast.Pattern]] = []
                if not self.at("}"):
                    while True:
                        name = self.expect_ident("字段名")
                        if self.at(":"):
                            self.eat()
                            sub = self.parse_pattern()
                        else:
                            sub = ast.PName(self.tspan(name), [name.value])
                        fields.append((name.value, sub))
                        if self.at(","):
                            self.eat()
                            if self.at("}"):
                                break
                            continue
                        break
                end = self.expect("}")
                return ast.PCtor(self.span_from(start, end), path, fields=fields)
            return ast.PName(self.span_from(start, self.tokens[self.i - 1]), path)
        self.fail("E-PAR-0201", f"期望模式，实际是 {tok.text!r}", tok)

    # ---------------------------------------------------------------- helpers

    def span_from_node(self, left: ast.Expr, right) -> Span:
        end = right.end if isinstance(right, Token) else right.span.end
        return Span(self.file, left.span.start, end)

    def span_from_node_node(self, left: ast.Expr, right: ast.Pattern) -> Span:
        return Span(self.file, left.span.start, right.span.end)


class ParseResult:
    def __init__(self, module: Optional[ast.Module], failure: Optional[ParseFailure]) -> None:
        self.module = module
        self.failure = failure


def parse_file(file: SourceFile, diags: DiagBag) -> ParseResult:
    parser = Parser(file, diags)
    try:
        module = parser.parse_module()
        return ParseResult(module, None)
    except ParseFailure as exc:
        return ParseResult(None, exc)
