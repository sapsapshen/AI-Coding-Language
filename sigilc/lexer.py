"""Lexer for the Sigil MVP profile.

Follows 03-语言规范/01-词法与记号.md for the supported subset. Comments are
skipped (doc comments included). All offsets are byte offsets in the UTF-8
encoded source; we compute them from Python string indices converted through
a byte-prefix table so multi-byte characters keep the documented semantics.
"""

from __future__ import annotations

from dataclasses import dataclass

from .diagnostics import DiagBag, Diagnostic, SourceFile, Span

KEYWORDS = {
    "module", "use", "as", "public", "type", "resource", "linear", "capability",
    "effect", "requires", "ensures", "effects", "fn", "interface", "impl",
    "test", "property", "const", "foreign", "comptime", "session", "end",
    "send", "recv", "choose", "offer", "match", "if", "else", "while", "for",
    "in", "let", "mut", "return", "scope", "spawn", "await", "cancel",
    "handle", "with", "true", "false", "is", "implies", "invariant", "dual",
    "replayable", "audited", "row", "region", "op",
}

MULTI_PUNCT = ["::", "->", "=>", "|>", "==", "!=", "<=", ">=", "&&", "||"]
SINGLE_PUNCT = set("(){}[],;:.=<>+-*/%!&|@?_")


@dataclass
class Token:
    kind: str  # IDENT | KW | INT | FLOAT | STR | BYTES | CHAR | PUNCT | EOF
    text: str
    start: int
    end: int
    value: object = None
    suffix: str | None = None

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Token({self.kind},{self.text!r},{self.start}:{self.end})"


class Lexer:
    def __init__(self, file: SourceFile, diags: DiagBag) -> None:
        self.file = file
        self.text = file.text
        self.n = len(self.text)
        self.i = 0
        self.diags = diags
        # Python indices -> byte offsets
        self._byte = [0] * (self.n + 1)
        b = 0
        for idx, ch in enumerate(self.text):
            self._byte[idx] = b
            b += len(ch.encode("utf-8"))
        self._byte[self.n] = b

    def bpos(self, idx: int) -> int:
        return self._byte[max(0, min(idx, self.n))]

    def span(self, start: int, end: int) -> Span:
        return Span(self.file, self.bpos(start), self.bpos(end))

    def error(self, code: str, msg: str, start: int, end: int) -> None:
        self.diags.add(
            Diagnostic(code, msg, self.span(start, end), phase="lex", rule="lex/" + code)
        )

    def peek(self, k: int = 0) -> str:
        j = self.i + k
        return self.text[j] if j < self.n else ""

    def advance(self) -> str:
        ch = self.text[self.i]
        self.i += 1
        return ch

    def tokenize(self) -> list[Token]:
        toks: list[Token] = []
        while self.i < self.n:
            ch = self.text[self.i]
            if ch in " \t\r\n":
                self.i += 1
                continue
            if ch == "/" and self.peek(1) == "/":
                while self.i < self.n and self.text[self.i] != "\n":
                    self.i += 1
                continue
            start = self.i
            # raw strings: r"..." / r#"..."#; bytes raw: br"..."
            if ch in "rb" and self._looks_like_string_prefix():
                toks.append(self._scan_string_prefixed())
                continue
            if ch.isdigit():
                toks.append(self._scan_number())
                continue
            if ch == '"':
                toks.append(self._scan_string(start, raw=False, as_bytes=False))
                continue
            if ch == "'":
                toks.append(self._scan_char())
                continue
            if ch == "_" or ch.isalpha() or ch == "r" and self.peek(1) == "#":
                toks.append(self._scan_ident())
                continue
            matched = None
            for p in MULTI_PUNCT:
                if self.text.startswith(p, self.i):
                    matched = p
                    break
            if matched:
                self.i += len(matched)
                toks.append(Token("PUNCT", matched, self.bpos(start), self.bpos(self.i)))
                continue
            if ch in SINGLE_PUNCT:
                self.i += 1
                toks.append(Token("PUNCT", ch, self.bpos(start), self.bpos(self.i)))
                continue
            self.i += 1
            self.error(
                "E-LEX-0103",
                f"非法字符 {ch!r}",
                start,
                self.i,
            )
        eof = Token("EOF", "", self.bpos(self.n), self.bpos(self.n))
        toks.append(eof)
        return toks

    # ------------------------------------------------------------------ helpers

    def _looks_like_string_prefix(self) -> bool:
        j = self.i
        if self.text[j] == "r" and j + 1 < self.n and self.text[j + 1] == "#":
            k = j + 1
            while k < self.n and self.text[k] == "#":
                k += 1
            return k < self.n and self.text[k] == '"'
        if self.text[j] == "b":
            k = j + 1
            if k < self.n and self.text[k] == '"':
                return True
            if k < self.n and self.text[k] == "r":
                k += 1
                while k < self.n and self.text[k] == "#":
                    k += 1
                return k < self.n and self.text[k] == '"'
        return False

    def _scan_ident(self) -> Token:
        start = self.i
        if self.text.startswith("r#", self.i):
            self.i += 2
            while self.i < self.n and (self.text[self.i].isalnum() or self.text[self.i] == "_"):
                self.i += 1
            text = self.text[start:self.i]
            return Token("IDENT", text, self.bpos(start), self.bpos(self.i), value=text[2:])
        while self.i < self.n and (self.text[self.i].isalnum() or self.text[self.i] == "_"):
            self.i += 1
        text = self.text[start:self.i]
        kind = "KW" if text in KEYWORDS else "IDENT"
        return Token(kind, text, self.bpos(start), self.bpos(self.i), value=text)

    def _scan_number(self) -> Token:
        start = self.i
        base = 10
        if self.text.startswith(("0x", "0X"), self.i):
            base = 16
            self.i += 2
            while self.i < self.n and (self.text[self.i] in "0123456789abcdefABCDEF_"):
                self.i += 1
        elif self.text.startswith(("0o", "0O"), self.i):
            base = 8
            self.i += 2
            while self.i < self.n and self.text[self.i] in "01234567_":
                self.i += 1
        elif self.text.startswith(("0b", "0B"), self.i):
            base = 2
            self.i += 2
            while self.i < self.n and self.text[self.i] in "01_":
                self.i += 1
        else:
            while self.i < self.n and (self.text[self.i].isdigit() or self.text[self.i] == "_"):
                self.i += 1
        is_float = False
        if base == 10 and self.i < self.n and self.text[self.i] == "." and (self.i + 1 < self.n and self.text[self.i + 1].isdigit()):
            is_float = True
            self.i += 1
            while self.i < self.n and (self.text[self.i].isdigit() or self.text[self.i] == "_"):
                self.i += 1
        if base == 10 and self.i < self.n and self.text[self.i] in "eE":
            is_float = True
            self.i += 1
            if self.i < self.n and self.text[self.i] in "+-":
                self.i += 1
            while self.i < self.n and self.text[self.i].isdigit():
                self.i += 1
        suffix = None
        m = self.i
        if self.i < self.n and self.text[self.i] in "iuf":
            while self.i < self.n and self.text[self.i].isalnum():
                self.i += 1
            suffix = self.text[m:self.i]
        raw = self.text[start:self.i]
        num_text = raw
        if suffix:
            num_text = raw[: -len(suffix)]
        cleaned = num_text.replace("_", "")
        try:
            if is_float:
                value: object = float(cleaned)
                kind = "FLOAT"
            else:
                value = int(cleaned, base)
                kind = "INT"
        except ValueError:
            self.error("E-LEX-0103", f"非法数值字面量 {raw!r}", start, self.i)
            value = 0
            kind = "INT"
        return Token(kind, raw, self.bpos(start), self.bpos(self.i), value=value, suffix=suffix)

    def _scan_string_prefixed(self) -> Token:
        start = self.i
        as_bytes = False
        raw = False
        if self.text[self.i] == "b":
            as_bytes = True
            self.i += 1
        if self.i < self.n and self.text[self.i] == "r":
            raw = True
            self.i += 1
        hashes = 0
        while self.i < self.n and self.text[self.i] == "#":
            hashes += 1
            self.i += 1
        if self.i >= self.n or self.text[self.i] != '"':
            self.error("E-LEX-0101", "字符串未闭合", start, self.i)
            return Token("BYTES" if as_bytes else "STR", self.text[start:self.i], self.bpos(start), self.bpos(self.i), value=b"" if as_bytes else "")
        tok = self._scan_string(start, raw=raw, as_bytes=as_bytes, hashes=hashes)
        return tok

    def _scan_string(self, start: int, raw: bool, as_bytes: bool, hashes: int = 0) -> Token:
        assert self.text[self.i] == '"'
        self.i += 1
        out = bytearray() if as_bytes else []
        ok = True
        while True:
            if self.i >= self.n:
                ok = False
                break
            ch = self.text[self.i]
            if ch == "\n" and not raw:
                ok = False
                break
            if ch == '"':
                if raw and hashes:
                    if not self.text.startswith("#" * hashes, self.i + 1):
                        if as_bytes:
                            out.extend(ch.encode())
                        else:
                            out.append(ch)
                        self.i += 1
                        continue
                    self.i += 1 + hashes
                else:
                    self.i += 1
                break
            if ch == "\\" and not raw:
                self.i += 1
                if self.i >= self.n:
                    ok = False
                    break
                esc = self.text[self.i]
                mapping = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "'": "'", "\\": "\\", "0": "\0"}
                if esc in mapping:
                    val = mapping[esc]
                    self.i += 1
                elif esc == "u" and self.peek(1) == "{":
                    j = self.i + 2
                    k = j
                    while k < self.n and self.text[k] != "}":
                        k += 1
                    if k >= self.n:
                        ok = False
                        break
                    h = self.text[j:k]
                    try:
                        val = chr(int(h, 16))
                    except ValueError:
                        self.error("E-LEX-0102", f"非法 Unicode 转义 \\u{{{h}}}", self.i - 1, k + 1)
                        val = "\ufffd"
                    self.i = k + 1
                else:
                    self.error("E-LEX-0102", f"非法转义 \\{esc}", self.i - 1, self.i + 1)
                    val = esc
                    self.i += 1
                if as_bytes:
                    out.extend(val.encode("utf-8"))
                else:
                    out.append(val)
                continue
            if as_bytes:
                out.extend(ch.encode("utf-8"))
            else:
                out.append(ch)
            self.i += 1
        if not ok:
            self.error("E-LEX-0101", "字符串未闭合", start, self.i)
        text = self.text[start:self.i]
        kind = "BYTES" if as_bytes else "STR"
        value: object = bytes(out) if as_bytes else "".join(out)
        return Token(kind, text, self.bpos(start), self.bpos(self.i), value=value)

    def _scan_char(self) -> Token:
        start = self.i
        self.i += 1  # opening '
        if self.i >= self.n:
            self.error("E-LEX-0101", "字符字面量未闭合", start, self.i)
            return Token("CHAR", "'", self.bpos(start), self.bpos(self.i), value="\0")
        ch = self.text[self.i]
        if ch == "\\":
            self.i += 1
            if self.i >= self.n:
                self.error("E-LEX-0102", "字符转义未完成", start, self.i)
                return Token("CHAR", self.text[start:self.i], self.bpos(start), self.bpos(self.i), value="\0")
            esc = self.text[self.i]
            mapping = {"n": "\n", "t": "\t", "r": "\r", "'": "'", '"': '"', "\\": "\\", "0": "\0"}
            if esc == "u" and self.peek(1) == "{":
                j = self.i + 2
                k = j
                while k < self.n and self.text[k] != "}":
                    k += 1
                try:
                    val = chr(int(self.text[j:k], 16))
                except ValueError:
                    self.error("E-LEX-0102", "非法 Unicode 转义", start, k + 1)
                    val = "\ufffd"
                self.i = k + 1
            elif esc in mapping:
                val = mapping[esc]
                self.i += 1
            else:
                self.error("E-LEX-0102", f"非法字符转义 \\{esc}", self.i - 1, self.i + 1)
                val = esc
                self.i += 1
        else:
            val = ch
            self.i += 1
        if self.i < self.n and self.text[self.i] == "'":
            self.i += 1
        else:
            self.error("E-LEX-0101", "字符字面量未闭合", start, self.i)
        return Token("CHAR", self.text[start:self.i], self.bpos(start), self.bpos(self.i), value=val)


def lex(file: SourceFile, diags: DiagBag) -> list[Token]:
    return Lexer(file, diags).tokenize()
