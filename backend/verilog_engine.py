"""Pure-Python Verilog-2001 Parser, Hardware Elaborator, and Event-Driven Simulator.

Provides zero-dependency Verilog simulation (with waveform capture & $display output)
and RTL hardware netlist elaboration for interactive schematic visualization.
Optionally delegates to Icarus Verilog (`iverilog` + `vvp`) if installed on PATH.
"""

from __future__ import annotations

import heapq
import math
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

TOKEN_SPEC = [
    ("COMMENT_LINE", r"//[^\n]*"),
    ("COMMENT_BLOCK", r"/\*[\s\S]*?\*/"),
    ("DIRECTIVE", r"`[a-zA-Z_][a-zA-Z0-9_]*[^\n]*"),
    ("STRING", r'"(?:\\.|[^"\\])*"'),
    ("SIZED_NUM", r"\d*'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]+"),
    ("REAL", r"\d+\.\d+"),
    ("INT", r"\d+"),
    ("SYS_ID", r"\$[a-zA-Z_][a-zA-Z0-9_]*"),
    ("ID", r"[a-zA-Z_][a-zA-Z0-9_$]*"),
    ("OP3", r"===|!==|<<<|>>>"),
    ("OP2", r"<=|>=|==|!=|&&|\|\||<<|>>|\*\*|\+:|-:"),
    ("OP1", r"[+\-*/%&|^~!<>?:=@#.,;(){}\[\]]"),
    ("WS", r"[ \t\r\n]+"),
    ("MISMATCH", r"."),
]

TOKEN_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in TOKEN_SPEC))

KEYWORDS = {
    "module", "endmodule", "input", "output", "inout", "wire", "reg", "logic",
    "integer", "parameter", "localparam", "assign", "always", "always_ff",
    "always_comb", "initial", "begin", "end", "if", "else", "case", "casex",
    "casez", "default", "endcase", "for", "while", "posedge", "negedge", "or",
    "and", "not", "xor", "nand", "nor", "xnor", "genvar", "generate", "endgenerate",
}


@dataclass
class Token:
    kind: str
    value: str
    line: int
    file: str = ""


class VerilogSyntaxError(Exception):
    def __init__(self, message: str, file: str = "", line: int = 0) -> None:
        loc = f"{file}:{line}: " if file else (f"line {line}: " if line else "")
        super().__init__(f"{loc}{message}")
        self.file = file
        self.line = line


def tokenize(source: str, filename: str = "") -> list[Token]:
    tokens: list[Token] = []
    line = 1
    for m in TOKEN_RE.finditer(source):
        kind = m.lastgroup
        val = m.group()
        if kind in ("WS", "COMMENT_LINE", "COMMENT_BLOCK", "DIRECTIVE"):
            line += val.count("\n")
            continue
        if kind == "MISMATCH":
            raise VerilogSyntaxError(f"Unexpected character {val!r}", filename, line)
        if kind == "ID" and val in KEYWORDS:
            kind = "KW"
        tokens.append(Token(kind=kind, value=val, line=line, file=filename))
        line += val.count("\n")
    tokens.append(Token(kind="EOF", value="", line=line, file=filename))
    return tokens


def parse_verilog_number(raw: str) -> tuple[int, int]:
    """Return (value, bit_width) from a Verilog literal."""
    s = raw.replace("_", "").lower()
    if "'" not in s:
        return int(s, 10), 32
    width_part, base_part = s.split("'", 1)
    width = int(width_part) if width_part else 32
    if base_part.startswith("s"):
        base_part = base_part[1:]
    base_char = base_part[0]
    digits = base_part[1:].replace("x", "0").replace("z", "0").replace("?", "0")
    if not digits:
        digits = "0"
    base_map = {"b": 2, "o": 8, "d": 10, "h": 16}
    val = int(digits, base_map[base_char])
    mask = (1 << width) - 1
    return val & mask, width


# ---------------------------------------------------------------------------
# AST Nodes
# ---------------------------------------------------------------------------

@dataclass
class PortDecl:
    name: str
    direction: str  # input, output, inout
    kind: str       # wire, reg
    msb: Any = None
    lsb: Any = None


@dataclass
class VarDecl:
    name: str
    kind: str       # wire, reg, integer, parameter, localparam
    msb: Any = None
    lsb: Any = None
    init_expr: Any = None


@dataclass
class ModuleInst:
    module_name: str
    inst_name: str
    param_overrides: dict[str, Any] = field(default_factory=dict)
    port_conns: dict[str, Any] = field(default_factory=dict)
    positional_conns: list[Any] = field(default_factory=list)
    line: int = 0


@dataclass
class ModuleAST:
    name: str
    file: str
    line: int
    params: dict[str, Any] = field(default_factory=dict)
    ports: list[PortDecl] = field(default_factory=list)
    decls: list[VarDecl] = field(default_factory=list)
    assigns: list[tuple[Any, Any, int]] = field(default_factory=list)  # (lhs, rhs, line)
    always_blocks: list[dict[str, Any]] = field(default_factory=list)
    initial_blocks: list[list[Any]] = field(default_factory=list)
    instances: list[ModuleInst] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        if idx >= len(self.tokens):
            return self.tokens[-1]
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.peek()
        self.pos += 1
        return tok

    def match(self, value: str) -> bool:
        if self.peek().value == value:
            self.advance()
            return True
        return False

    def expect(self, value: str) -> Token:
        tok = self.peek()
        if tok.value != value:
            raise VerilogSyntaxError(
                f"Expected {value!r}, got {tok.value!r}", tok.file, tok.line
            )
        self.advance()
        return tok

    def parse_all_modules(self) -> list[ModuleAST]:
        modules: list[ModuleAST] = []
        while self.peek().kind != "EOF":
            if self.peek().value == "module":
                modules.append(self.parse_module())
            else:
                self.advance()
        return modules

    def parse_range(self) -> tuple[Any, Any] | tuple[None, None]:
        if not self.match("["):
            return None, None
        msb = self.parse_expr()
        if self.match(":"):
            lsb = self.parse_expr()
        else:
            lsb = msb
        self.expect("]")
        return msb, lsb

    def parse_module(self) -> ModuleAST:
        mod_tok = self.expect("module")
        name_tok = self.advance()
        mod = ModuleAST(name=name_tok.value, file=mod_tok.file, line=mod_tok.line)

        # Optional #( parameter ... )
        if self.match("#"):
            self.expect("(")
            while self.peek().value != ")" and self.peek().kind != "EOF":
                if self.match("parameter") or self.match("localparam"):
                    pass
                # skip optional type/range
                if self.peek().value in ("integer", "reg", "wire"):
                    self.advance()
                if self.peek().value == "[":
                    self.parse_range()
                pname = self.advance().value
                self.expect("=")
                pval = self.parse_expr()
                mod.params[pname] = pval
                self.match(",")
            self.expect(")")

        # Optional port list ( ... )
        port_names_non_ansi: list[str] = []
        if self.match("("):
            while self.peek().value != ")" and self.peek().kind != "EOF":
                if self.peek().value in ("input", "output", "inout"):
                    direction = self.advance().value
                    kind = "wire"
                    if self.peek().value in ("wire", "reg", "logic"):
                        kind = "reg" if self.advance().value == "reg" else "wire"
                    msb, lsb = self.parse_range()
                    pname = self.advance().value
                    mod.ports.append(PortDecl(pname, direction, kind, msb, lsb))
                    # Handle comma-separated ports sharing direction/width: input a, b
                    while self.peek().value == "," and self.peek(1).value not in (
                        "input", "output", "inout", ")"
                    ):
                        self.advance()
                        extra_name = self.advance().value
                        mod.ports.append(PortDecl(extra_name, direction, kind, msb, lsb))
                else:
                    port_names_non_ansi.append(self.advance().value)
                self.match(",")
            self.expect(")")
        self.expect(";")

        non_ansi_ports: dict[str, PortDecl] = {}

        # Module body
        while self.peek().value != "endmodule" and self.peek().kind != "EOF":
            tok = self.peek()
            if tok.value in ("parameter", "localparam"):
                kind = self.advance().value
                if self.peek().value in ("integer", "reg", "wire"):
                    self.advance()
                if self.peek().value == "[":
                    self.parse_range()
                while True:
                    pname = self.advance().value
                    self.expect("=")
                    pval = self.parse_expr()
                    mod.params[pname] = pval
                    if not self.match(","):
                        break
                self.expect(";")
            elif tok.value in ("input", "output", "inout"):
                direction = self.advance().value
                kind = "wire"
                if self.peek().value in ("wire", "reg", "logic"):
                    kind = "reg" if self.advance().value == "reg" else "wire"
                msb, lsb = self.parse_range()
                while True:
                    pname = self.advance().value
                    p = PortDecl(pname, direction, kind, msb, lsb)
                    non_ansi_ports[pname] = p
                    if not self.match(","):
                        break
                self.expect(";")
            elif tok.value in ("wire", "reg", "logic", "integer"):
                kind = self.advance().value
                if kind == "logic":
                    kind = "reg"
                msb, lsb = self.parse_range()
                if kind == "integer" and msb is None:
                    msb, lsb = ("lit", 31, 32), ("lit", 0, 32)
                while True:
                    vname = self.advance().value
                    # Optional array dimensions [0:N-1] - skip for now if present
                    if self.peek().value == "[":
                        self.parse_range()
                    init_expr = None
                    if self.match("="):
                        init_expr = self.parse_expr()
                    if vname in non_ansi_ports:
                        non_ansi_ports[vname].kind = kind
                        if msb is not None:
                            non_ansi_ports[vname].msb = msb
                            non_ansi_ports[vname].lsb = lsb
                    else:
                        mod.decls.append(VarDecl(vname, kind, msb, lsb, init_expr))
                    if not self.match(","):
                        break
                self.expect(";")
            elif tok.value == "assign":
                self.advance()
                lhs = self.parse_lvalue()
                self.expect("=")
                rhs = self.parse_expr()
                self.expect(";")
                mod.assigns.append((lhs, rhs, tok.line))
            elif tok.value in ("always", "always_ff", "always_comb"):
                mod.always_blocks.append(self.parse_always())
            elif tok.value == "initial":
                self.advance()
                stmt = self.parse_statement()
                mod.initial_blocks.append(stmt if isinstance(stmt, list) else [stmt])
            elif tok.kind == "ID":
                mod.instances.append(self.parse_instantiation())
            else:
                # Skip unsupported constructs cleanly
                self.advance()

        self.match("endmodule")

        if port_names_non_ansi:
            for pname in port_names_non_ansi:
                if pname in non_ansi_ports:
                    mod.ports.append(non_ansi_ports[pname])
                else:
                    mod.ports.append(PortDecl(pname, "inout", "wire"))

        return mod

    def parse_always(self) -> dict[str, Any]:
        kw = self.advance().value
        sensitivity: list[tuple[str, str]] = []  # (edge, signal)
        is_comb = kw == "always_comb"
        if self.match("@"):
            if self.match("*"):
                is_comb = True
            else:
                self.expect("(")
                if self.match("*"):
                    is_comb = True
                else:
                    while self.peek().value != ")" and self.peek().kind != "EOF":
                        edge = "any"
                        if self.peek().value in ("posedge", "negedge"):
                            edge = self.advance().value
                        sig = self.advance().value
                        sensitivity.append((edge, sig))
                        if self.peek().value in (",", "or"):
                            self.advance()
                self.expect(")")
        body = self.parse_statement()
        return {
            "kind": kw,
            "is_comb": is_comb,
            "sensitivity": sensitivity,
            "body": body,
        }

    def parse_instantiation(self) -> ModuleInst:
        mod_tok = self.advance()
        inst = ModuleInst(module_name=mod_tok.value, inst_name="", line=mod_tok.line)
        if self.match("#"):
            self.expect("(")
            while self.peek().value != ")" and self.peek().kind != "EOF":
                if self.match("."):
                    pname = self.advance().value
                    self.expect("(")
                    pval = self.parse_expr()
                    self.expect(")")
                    inst.param_overrides[pname] = pval
                else:
                    self.advance()
                self.match(",")
            self.expect(")")
        inst.inst_name = self.advance().value
        self.expect("(")
        while self.peek().value != ")" and self.peek().kind != "EOF":
            if self.match("."):
                port = self.advance().value
                self.expect("(")
                expr = None if self.peek().value == ")" else self.parse_expr()
                self.expect(")")
                inst.port_conns[port] = expr
            else:
                inst.positional_conns.append(self.parse_expr())
            self.match(",")
        self.expect(")")
        self.expect(";")
        return inst

    def parse_statement(self) -> Any:
        tok = self.peek()
        if tok.value == "begin":
            self.advance()
            if self.match(":"):
                self.advance()  # optional block label
            stmts = []
            while self.peek().value != "end" and self.peek().kind != "EOF":
                stmts.append(self.parse_statement())
            self.expect("end")
            return ("block", stmts)
        if tok.value == "if":
            self.advance()
            self.expect("(")
            cond = self.parse_expr()
            self.expect(")")
            then_b = self.parse_statement()
            else_b = None
            if self.match("else"):
                else_b = self.parse_statement()
            return ("if", cond, then_b, else_b)
        if tok.value in ("case", "casex", "casez"):
            self.advance()
            self.expect("(")
            sel = self.parse_expr()
            self.expect(")")
            branches = []
            default_b = None
            while self.peek().value != "endcase" and self.peek().kind != "EOF":
                if self.match("default"):
                    self.match(":")
                    default_b = self.parse_statement()
                else:
                    patterns = [self.parse_expr()]
                    while self.match(","):
                        patterns.append(self.parse_expr())
                    self.expect(":")
                    b_stmt = self.parse_statement()
                    branches.append((patterns, b_stmt))
            self.expect("endcase")
            return ("case", sel, branches, default_b)
        if tok.value == "for":
            self.advance()
            self.expect("(")
            init = self.parse_assign_core()
            self.expect(";")
            cond = self.parse_expr()
            self.expect(";")
            step = self.parse_assign_core()
            self.expect(")")
            body = self.parse_statement()
            return ("for", init, cond, step, body)
        if tok.value == "#":
            self.advance()
            delay = self.parse_primary()
            nxt = None
            if self.peek().value != ";":
                nxt = self.parse_statement()
            else:
                self.advance()
            return ("delay", delay, nxt)
        if tok.kind == "SYS_ID":
            sys_name = self.advance().value
            args = []
            if self.match("("):
                while self.peek().value != ")" and self.peek().kind != "EOF":
                    args.append(self.parse_expr())
                    if not self.match(","):
                        break
                self.expect(")")
            self.match(";")
            return ("sys", sys_name, args, tok.line)
        if tok.value == ";":
            self.advance()
            return ("nop",)

        stmt = self.parse_assign_core()
        self.expect(";")
        return stmt

    def parse_assign_core(self) -> tuple:
        lhs = self.parse_lvalue()
        op = self.advance().value  # = or <=
        rhs = self.parse_expr()
        return ("assign", op, lhs, rhs)

    def parse_lvalue(self) -> Any:
        if self.match("{"):
            parts = [self.parse_lvalue()]
            while self.match(","):
                parts.append(self.parse_lvalue())
            self.expect("}")
            return ("concat", parts)
        name = self.advance().value
        if self.match("["):
            hi = self.parse_expr()
            if self.match(":"):
                lo = self.parse_expr()
                self.expect("]")
                return ("slice", name, hi, lo)
            self.expect("]")
            return ("bit", name, hi)
        return ("var", name)

    # Expression precedence climbing
    def parse_expr(self) -> Any:
        return self.parse_ternary()

    def parse_ternary(self) -> Any:
        cond = self.parse_logical_or()
        if self.match("?"):
            t = self.parse_expr()
            self.expect(":")
            f = self.parse_expr()
            return ("ternary", cond, t, f)
        return cond

    def parse_logical_or(self) -> Any:
        node = self.parse_logical_and()
        while self.match("||"):
            node = ("binop", "||", node, self.parse_logical_and())
        return node

    def parse_logical_and(self) -> Any:
        node = self.parse_bit_or()
        while self.match("&&"):
            node = ("binop", "&&", node, self.parse_bit_or())
        return node

    def parse_bit_or(self) -> Any:
        node = self.parse_bit_xor()
        while self.match("|"):
            node = ("binop", "|", node, self.parse_bit_xor())
        return node

    def parse_bit_xor(self) -> Any:
        node = self.parse_bit_and()
        while self.match("^"):
            node = ("binop", "^", node, self.parse_bit_and())
        return node

    def parse_bit_and(self) -> Any:
        node = self.parse_eq()
        while self.match("&"):
            node = ("binop", "&", node, self.parse_eq())
        return node

    def parse_eq(self) -> Any:
        node = self.parse_rel()
        while self.peek().value in ("==", "!=", "===", "!=="):
            op = self.advance().value
            node = ("binop", op, node, self.parse_rel())
        return node

    def parse_rel(self) -> Any:
        node = self.parse_shift()
        while self.peek().value in ("<", "<=", ">", ">="):
            op = self.advance().value
            node = ("binop", op, node, self.parse_shift())
        return node

    def parse_shift(self) -> Any:
        node = self.parse_add()
        while self.peek().value in ("<<", ">>", "<<<", ">>>"):
            op = self.advance().value
            node = ("binop", op, node, self.parse_add())
        return node

    def parse_add(self) -> Any:
        node = self.parse_mul()
        while self.peek().value in ("+", "-"):
            op = self.advance().value
            node = ("binop", op, node, self.parse_mul())
        return node

    def parse_mul(self) -> Any:
        node = self.parse_unary()
        while self.peek().value in ("*", "/", "%"):
            op = self.advance().value
            node = ("binop", op, node, self.parse_unary())
        return node

    def parse_unary(self) -> Any:
        if self.peek().value in ("~", "!", "-", "+", "&", "|", "^"):
            op = self.advance().value
            return ("unop", op, self.parse_unary())
        return self.parse_primary()

    def parse_primary(self) -> Any:
        tok = self.peek()
        if tok.kind in ("INT", "SIZED_NUM"):
            self.advance()
            val, width = parse_verilog_number(tok.value)
            return ("lit", val, width)
        if tok.kind == "STRING":
            self.advance()
            return ("str", tok.value[1:-1])
        if tok.kind == "SYS_ID":
            self.advance()
            if self.match("("):
                args = []
                while self.peek().value != ")" and self.peek().kind != "EOF":
                    args.append(self.parse_expr())
                    if not self.match(","):
                        break
                self.expect(")")
                return ("sysexpr", tok.value, args)
            return ("sysexpr", tok.value, [])
        if self.match("("):
            expr = self.parse_expr()
            self.expect(")")
            return expr
        if self.match("{"):
            # Check replication {N{expr}} vs concatenation {a, b}
            first = self.parse_expr()
            if self.match("{"):
                inner = self.parse_expr()
                self.expect("}")
                self.expect("}")
                return ("rep", first, inner)
            parts = [first]
            while self.match(","):
                parts.append(self.parse_expr())
            self.expect("}")
            return ("concat", parts)
        if tok.kind in ("ID", "KW"):
            name = self.advance().value
            if self.match("["):
                hi = self.parse_expr()
                if self.match(":"):
                    lo = self.parse_expr()
                    self.expect("]")
                    return ("slice", name, hi, lo)
                self.expect("]")
                return ("bit", name, hi)
            return ("var", name)
        raise VerilogSyntaxError(f"Unexpected token {tok.value!r} in expression", tok.file, tok.line)


# ---------------------------------------------------------------------------
# Expression Evaluator & Helpers
# ---------------------------------------------------------------------------

def eval_const_expr(expr: Any, params: dict[str, int]) -> int:
    if expr is None:
        return 0
    kind = expr[0]
    if kind == "lit":
        return expr[1]
    if kind == "var":
        return params.get(expr[1], 0)
    if kind == "unop":
        v = eval_const_expr(expr[2], params)
        op = expr[1]
        if op == "-":
            return -v
        if op == "~":
            return ~v
        if op == "!":
            return 0 if v else 1
        return v
    if kind == "binop":
        op, l, r = expr[1], eval_const_expr(expr[2], params), eval_const_expr(expr[3], params)
        ops = {
            "+": l + r, "-": l - r, "*": l * r,
            "/": l // r if r else 0, "%": l % r if r else 0,
            "&": l & r, "|": l | r, "^": l ^ r,
            "<<": l << r, ">>": l >> r,
            "==": int(l == r), "!=": int(l != r),
            "<": int(l < r), "<=": int(l <= r),
            ">": int(l > r), ">=": int(l >= r),
        }
        return ops.get(op, 0)
    if kind == "ternary":
        return eval_const_expr(expr[2], params) if eval_const_expr(expr[1], params) else eval_const_expr(expr[3], params)
    return 0


def collect_expr_vars(expr: Any, out: set[str] | None = None) -> set[str]:
    if out is None:
        out = set()
    if not isinstance(expr, tuple):
        return out
    kind = expr[0]
    if kind in ("var", "bit", "slice"):
        out.add(expr[1])
    for child in expr[1:]:
        if isinstance(child, tuple):
            collect_expr_vars(child, out)
        elif isinstance(child, list):
            for c in child:
                collect_expr_vars(c, out)
    return out


def collect_stmt_targets(stmt: Any, out: set[str] | None = None) -> set[str]:
    if out is None:
        out = set()
    if isinstance(stmt, list):
        for s in stmt:
            collect_stmt_targets(s, out)
        return out
    if not isinstance(stmt, tuple):
        return out
    kind = stmt[0]
    if kind == "assign":
        lhs = stmt[2]
        if lhs[0] in ("var", "bit", "slice"):
            out.add(lhs[1])
        elif lhs[0] == "concat":
            for p in lhs[1]:
                if p[0] in ("var", "bit", "slice"):
                    out.add(p[1])
    elif kind == "block":
        for s in stmt[1]:
            collect_stmt_targets(s, out)
    elif kind == "if":
        collect_stmt_targets(stmt[2], out)
        if stmt[3]:
            collect_stmt_targets(stmt[3], out)
    elif kind == "case":
        for _, b in stmt[2]:
            collect_stmt_targets(b, out)
        if stmt[3]:
            collect_stmt_targets(stmt[3], out)
    elif kind == "for":
        collect_stmt_targets(stmt[4], out)
    return out


def collect_stmt_sources(stmt: Any, out: set[str] | None = None) -> set[str]:
    if out is None:
        out = set()
    if isinstance(stmt, list):
        for s in stmt:
            collect_stmt_sources(s, out)
        return out
    if not isinstance(stmt, tuple):
        return out
    kind = stmt[0]
    if kind == "assign":
        collect_expr_vars(stmt[3], out)
    elif kind == "block":
        for s in stmt[1]:
            collect_stmt_sources(s, out)
    elif kind == "if":
        collect_expr_vars(stmt[1], out)
        collect_stmt_sources(stmt[2], out)
        if stmt[3]:
            collect_stmt_sources(stmt[3], out)
    elif kind == "case":
        collect_expr_vars(stmt[1], out)
        for pats, b in stmt[2]:
            for p in pats:
                collect_expr_vars(p, out)
            collect_stmt_sources(b, out)
        if stmt[3]:
            collect_stmt_sources(stmt[3], out)
    elif kind == "for":
        collect_stmt_sources(stmt[4], out)
    return out


# ---------------------------------------------------------------------------
# Hardware Elaborator (RTL Schematic / Netlist)
# ---------------------------------------------------------------------------

def _classify_expr_op(expr: Any) -> str:
    if not isinstance(expr, tuple):
        return "LOGIC"
    k = expr[0]
    if k == "ternary":
        return "MUX"
    if k == "binop":
        op_names = {
            "+": "ADD", "-": "SUB", "*": "MUL", "/": "DIV",
            "&": "AND", "|": "OR", "^": "XOR",
            "==": "EQ", "!=": "NEQ", "<": "LT", "<=": "LE", ">": "GT", ">=": "GE",
            "<<": "SHL", ">>": "SHR", "&&": "AND", "||": "OR",
        }
        return op_names.get(expr[1], "ALU")
    if k == "unop":
        return "NOT" if expr[1] in ("~", "!") else "UNARY"
    if k == "concat":
        return "CONCAT"
    if k in ("slice", "bit"):
        return "SLICE"
    return "BUF"


def elaborate_module(
    mod_name: str,
    modules_map: dict[str, ModuleAST],
    param_overrides: dict[str, int] | None = None,
    depth: int = 0,
) -> dict[str, Any]:
    """Elaborate a module into an RTL hardware representation (nodes, edges, hierarchy)."""
    mod = modules_map[mod_name]
    params: dict[str, int] = {}
    for pname, pexpr in mod.params.items():
        params[pname] = eval_const_expr(pexpr, params)
    if param_overrides:
        params.update(param_overrides)

    sig_widths: dict[str, int] = {}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    def resolve_width(msb: Any, lsb: Any) -> int:
        if msb is None:
            return 1
        m = eval_const_expr(msb, params)
        l = eval_const_expr(lsb, params)
        return abs(m - l) + 1

    # Ports
    in_ports = []
    out_ports = []
    for p in mod.ports:
        w = resolve_width(p.msb, p.lsb)
        sig_widths[p.name] = w
        node = {
            "id": f"port_{p.name}",
            "label": p.name,
            "type": f"{p.direction}_port",
            "width": w,
            "pins": [p.name],
        }
        nodes.append(node)
        if p.direction == "input":
            in_ports.append(p.name)
        else:
            out_ports.append(p.name)

    for d in mod.decls:
        sig_widths[d.name] = resolve_width(d.msb, d.lsb)

    # Track which node drives each signal
    signal_drivers: dict[str, str] = {p: f"port_{p}" for p in in_ports}
    cell_counter = 0
    dff_count = 0
    comb_count = 0

    # 1. Always blocks -> DFFs or Combinational blocks
    for blk in mod.always_blocks:
        targets = sorted(collect_stmt_targets(blk["body"]))
        sources = sorted(collect_stmt_sources(blk["body"]))
        sens_sigs = [s for _, s in blk["sensitivity"]]
        is_seq = any(edge in ("posedge", "negedge") for edge, _ in blk["sensitivity"])

        if is_seq:
            clk_sig = next((s for e, s in blk["sensitivity"] if e in ("posedge", "negedge")), "clk")
            for tgt in targets:
                cell_counter += 1
                dff_count += 1
                nid = f"dff_{tgt}_{cell_counter}"
                w = sig_widths.get(tgt, 1)
                nodes.append({
                    "id": nid,
                    "label": f"DFF ({tgt})",
                    "type": "dff",
                    "width": w,
                    "clk": clk_sig,
                    "output": tgt,
                    "inputs": [s for s in sources if s != tgt and s != clk_sig],
                })
                signal_drivers[tgt] = nid
                # Clock edge
                if clk_sig in signal_drivers:
                    edges.append({
                        "from": signal_drivers[clk_sig],
                        "to": nid,
                        "label": clk_sig,
                        "width": 1,
                        "kind": "clock",
                    })
                for src in sources:
                    if src == clk_sig or src == tgt:
                        continue
                    if src in signal_drivers:
                        edges.append({
                            "from": signal_drivers[src],
                            "to": nid,
                            "label": src,
                            "width": sig_widths.get(src, 1),
                            "kind": "data",
                        })
        else:
            # Combinational always @(*)
            for tgt in targets:
                cell_counter += 1
                comb_count += 1
                nid = f"comb_{tgt}_{cell_counter}"
                w = sig_widths.get(tgt, 1)
                # Detect if case/if -> MUX / LUT
                op_label = "MUX / COMB" if "case" in str(blk["body"]) else "COMB LOGIC"
                nodes.append({
                    "id": nid,
                    "label": f"{op_label} ({tgt})",
                    "type": "comb",
                    "op": op_label,
                    "width": w,
                    "output": tgt,
                    "inputs": [s for s in sources if s != tgt],
                })
                signal_drivers[tgt] = nid
                for src in sources:
                    if src == tgt:
                        continue
                    if src in signal_drivers:
                        edges.append({
                            "from": signal_drivers[src],
                            "to": nid,
                            "label": src,
                            "width": sig_widths.get(src, 1),
                            "kind": "data",
                        })

    # 2. Continuous assign statements
    for lhs, rhs, _ in mod.assigns:
        tgt = lhs[1] if lhs[0] in ("var", "bit", "slice") else "bus"
        sources = sorted(collect_expr_vars(rhs))
        op = _classify_expr_op(rhs)
        cell_counter += 1
        comb_count += 1
        nid = f"gate_{op.lower()}_{cell_counter}"
        w = sig_widths.get(tgt, 1)
        nodes.append({
            "id": nid,
            "label": f"{op} ({tgt})",
            "type": "gate",
            "op": op,
            "width": w,
            "output": tgt,
            "inputs": sources,
        })
        signal_drivers[tgt] = nid
        for src in sources:
            if src in signal_drivers:
                edges.append({
                    "from": signal_drivers[src],
                    "to": nid,
                    "label": src,
                    "width": sig_widths.get(src, 1),
                    "kind": "data",
                })

    # 3. Submodule instances
    submodules_tree: list[dict[str, Any]] = []
    for inst in mod.instances:
        cell_counter += 1
        nid = f"sub_{inst.inst_name}_{cell_counter}"
        sub_params = {k: eval_const_expr(v, params) for k, v in inst.param_overrides.items()}
        sub_mod = modules_map.get(inst.module_name)
        in_conns = []
        out_conns = []
        if sub_mod:
            for idx, p in enumerate(sub_mod.ports):
                expr = inst.port_conns.get(p.name)
                if expr is None and idx < len(inst.positional_conns):
                    expr = inst.positional_conns[idx]
                sig_vars = sorted(collect_expr_vars(expr)) if expr else []
                if p.direction == "input":
                    in_conns.extend(sig_vars)
                else:
                    for sv in sig_vars:
                        out_conns.append(sv)
                        signal_drivers[sv] = nid
            if depth < 3:
                sub_elab = elaborate_module(inst.module_name, modules_map, sub_params, depth + 1)
                submodules_tree.append({
                    "inst_name": inst.inst_name,
                    "module_name": inst.module_name,
                    "elaborated": sub_elab,
                })
        else:
            for pname, expr in inst.port_conns.items():
                in_conns.extend(collect_expr_vars(expr))

        nodes.append({
            "id": nid,
            "label": f"{inst.inst_name}: {inst.module_name}",
            "type": "submodule",
            "module_name": inst.module_name,
            "inst_name": inst.inst_name,
            "inputs": sorted(set(in_conns)),
            "outputs": sorted(set(out_conns)),
        })
        for src in set(in_conns):
            if src in signal_drivers and signal_drivers[src] != nid:
                edges.append({
                    "from": signal_drivers[src],
                    "to": nid,
                    "label": src,
                    "width": sig_widths.get(src, 1),
                    "kind": "data",
                })

    # Connect final drivers to output ports
    for op_name in out_ports:
        drv = signal_drivers.get(op_name)
        if drv and drv != f"port_{op_name}":
            edges.append({
                "from": drv,
                "to": f"port_{op_name}",
                "label": op_name,
                "width": sig_widths.get(op_name, 1),
                "kind": "output",
            })

    # Deduplicate edges
    seen_edges: set[tuple[str, str, str]] = set()
    unique_edges: list[dict[str, Any]] = []
    for e in edges:
        key = (e["from"], e["to"], e["label"])
        if key not in seen_edges:
            seen_edges.add(key)
            unique_edges.append(e)

    return {
        "module": mod_name,
        "parameters": params,
        "ports": [
            {
                "name": p.name,
                "direction": p.direction,
                "kind": p.kind,
                "width": sig_widths.get(p.name, 1),
            }
            for p in mod.ports
        ],
        "stats": {
            "inputs": len(in_ports),
            "outputs": len(out_ports),
            "flip_flops": dff_count,
            "comb_blocks": comb_count,
            "submodules": len(mod.instances),
        },
        "nodes": nodes,
        "edges": unique_edges,
        "hierarchy": submodules_tree,
    }


# ---------------------------------------------------------------------------
# Event-Driven Verilog Simulator
# ---------------------------------------------------------------------------

@dataclass
class SimSignal:
    path: str
    width: int
    lsb: int = 0
    msb: int = 0
    value: int = 0
    history: list[list[Any]] = field(default_factory=list)  # [[time, int_val, hex_str, bin_str]]

    @property
    def mask(self) -> int:
        return (1 << self.width) - 1

    def record(self, t: int) -> None:
        v = self.value & self.mask
        if not self.history or self.history[-1][1] != v:
            hex_digits = max(1, math.ceil(self.width / 4))
            self.history.append([t, v, f"0x{v:0{hex_digits}x}", f"{v:0{self.width}b}"])


class InstanceScope:
    def __init__(self, path: str, mod: ModuleAST, params: dict[str, int]) -> None:
        self.path = path
        self.mod = mod
        self.params = params
        self.signals: dict[str, SimSignal] = {}
        self.children: dict[str, InstanceScope] = {}
        self.port_bindings: list[tuple[str, str, InstanceScope, Any]] = []  # (dir, child_port, parent_scope, parent_expr)


class VerilogSimulator:
    def __init__(self, modules_map: dict[str, ModuleAST], top_name: str, max_time: int = 5000) -> None:
        self.modules_map = modules_map
        self.top_name = top_name
        self.max_time = max_time
        self.time = 0
        self.finished = False
        self.logs: list[str] = []
        self.all_signals: list[SimSignal] = []
        self.event_q: list[tuple[int, int, Any]] = []  # (time, seq, callback)
        self._seq = 0
        self.nba_queue: list[tuple[SimSignal, int, tuple[int, int] | None]] = []
        self.monitors: list[tuple[InstanceScope, list[Any]]] = []

        self.root = self._build_scope(top_name, top_name, {})

    def _build_scope(self, mod_name: str, path: str, param_overrides: dict[str, int]) -> InstanceScope:
        mod = self.modules_map[mod_name]
        params: dict[str, int] = {}
        for pname, pexpr in mod.params.items():
            params[pname] = eval_const_expr(pexpr, params)
        params.update(param_overrides)

        scope = InstanceScope(path, mod, params)

        def add_sig(name: str, msb_e: Any, lsb_e: Any, init_e: Any = None) -> None:
            if name in scope.signals:
                return
            msb = eval_const_expr(msb_e, params) if msb_e is not None else 0
            lsb = eval_const_expr(lsb_e, params) if lsb_e is not None else 0
            width = abs(msb - lsb) + 1
            init_val = eval_const_expr(init_e, params) if init_e is not None else 0
            sig = SimSignal(path=f"{path}.{name}", width=width, lsb=min(msb, lsb), msb=max(msb, lsb), value=init_val & ((1 << width) - 1))
            sig.record(0)
            scope.signals[name] = sig
            self.all_signals.append(sig)

        for p in mod.ports:
            add_sig(p.name, p.msb, p.lsb)
        for d in mod.decls:
            add_sig(d.name, d.msb, d.lsb, d.init_expr)

        for inst in mod.instances:
            if inst.module_name not in self.modules_map:
                continue
            sub_params = {k: eval_const_expr(v, params) for k, v in inst.param_overrides.items()}
            child = self._build_scope(inst.module_name, f"{path}.{inst.inst_name}", sub_params)
            scope.children[inst.inst_name] = child
            sub_mod = self.modules_map[inst.module_name]
            for idx, p in enumerate(sub_mod.ports):
                expr = inst.port_conns.get(p.name)
                if expr is None and idx < len(inst.positional_conns):
                    expr = inst.positional_conns[idx]
                if expr is not None:
                    scope.port_bindings.append((p.direction, p.name, child, expr))

        return scope

    def _schedule(self, t: int, fn: Any) -> None:
        self._seq += 1
        heapq.heappush(self.event_q, (t, self._seq, fn))

    def _eval_expr(self, scope: InstanceScope, expr: Any) -> int:
        if expr is None:
            return 0
        k = expr[0]
        if k == "lit":
            return expr[1]
        if k == "var":
            name = expr[1]
            if name in scope.signals:
                return scope.signals[name].value
            return scope.params.get(name, 0)
        if k == "bit":
            name = expr[1]
            idx = self._eval_expr(scope, expr[2])
            sig = scope.signals.get(name)
            if not sig:
                return 0
            shift = max(0, idx - sig.lsb)
            return (sig.value >> shift) & 1
        if k == "slice":
            name = expr[1]
            hi = self._eval_expr(scope, expr[2])
            lo = self._eval_expr(scope, expr[3])
            sig = scope.signals.get(name)
            if not sig:
                return 0
            w = abs(hi - lo) + 1
            shift = max(0, min(hi, lo) - sig.lsb)
            return (sig.value >> shift) & ((1 << w) - 1)
        if k == "concat":
            acc = 0
            for part in expr[1]:
                w = self._expr_width(scope, part)
                val = self._eval_expr(scope, part) & ((1 << w) - 1)
                acc = (acc << w) | val
            return acc
        if k == "rep":
            count = self._eval_expr(scope, expr[1])
            w = self._expr_width(scope, expr[2])
            val = self._eval_expr(scope, expr[2]) & ((1 << w) - 1)
            acc = 0
            for _ in range(count):
                acc = (acc << w) | val
            return acc
        if k == "unop":
            op = expr[1]
            v = self._eval_expr(scope, expr[2])
            w = self._expr_width(scope, expr[2])
            mask = (1 << w) - 1
            if op == "~":
                return (~v) & mask
            if op == "!":
                return 0 if v else 1
            if op == "-":
                return (-v) & mask
            if op == "+":
                return v
            if op == "&":
                return 1 if (v & mask) == mask else 0
            if op == "|":
                return 1 if (v & mask) != 0 else 0
            if op == "^":
                return bin(v & mask).count("1") & 1
            return v
        if k == "binop":
            op = expr[1]
            l = self._eval_expr(scope, expr[2])
            r = self._eval_expr(scope, expr[3])
            if op == "+":
                return l + r
            if op == "-":
                return l - r
            if op == "*":
                return l * r
            if op == "/":
                return l // r if r else 0
            if op == "%":
                return l % r if r else 0
            if op == "&":
                return l & r
            if op == "|":
                return l | r
            if op == "^":
                return l ^ r
            if op in ("<<", "<<<"):
                return l << r
            if op in (">>", ">>>"):
                return l >> r
            if op in ("==", "==="):
                return int(l == r)
            if op in ("!=", "!=="):
                return int(l != r)
            if op == "<":
                return int(l < r)
            if op == "<=":
                return int(l <= r)
            if op == ">":
                return int(l > r)
            if op == ">=":
                return int(l >= r)
            if op == "&&":
                return int(bool(l) and bool(r))
            if op == "||":
                return int(bool(l) or bool(r))
            return 0
        if k == "ternary":
            c = self._eval_expr(scope, expr[1])
            return self._eval_expr(scope, expr[2] if c else expr[3])
        if k == "sysexpr":
            if expr[1] == "$time":
                return self.time
            if expr[1] == "$urandom":
                return 0
            return 0
        return 0

    def _expr_width(self, scope: InstanceScope, expr: Any) -> int:
        if not isinstance(expr, tuple):
            return 32
        k = expr[0]
        if k == "lit":
            return expr[2]
        if k == "var":
            sig = scope.signals.get(expr[1])
            return sig.width if sig else 32
        if k == "bit":
            return 1
        if k == "slice":
            return abs(self._eval_expr(scope, expr[2]) - self._eval_expr(scope, expr[3])) + 1
        if k == "concat":
            return sum(self._expr_width(scope, p) for p in expr[1])
        if k == "rep":
            return self._eval_expr(scope, expr[1]) * self._expr_width(scope, expr[2])
        return 32

    def _assign_lhs(self, scope: InstanceScope, lhs: Any, val: int, nonblocking: bool) -> bool:
        k = lhs[0]
        if k == "var":
            sig = scope.signals.get(lhs[1])
            if not sig:
                return False
            new_v = val & sig.mask
            if nonblocking:
                self.nba_queue.append((sig, new_v, None))
                return False
            changed = sig.value != new_v
            sig.value = new_v
            sig.record(self.time)
            return changed
        if k == "bit":
            sig = scope.signals.get(lhs[1])
            if not sig:
                return False
            idx = max(0, self._eval_expr(scope, lhs[2]) - sig.lsb)
            if nonblocking:
                self.nba_queue.append((sig, val & 1, (idx, idx)))
                return False
            new_v = (sig.value & ~(1 << idx)) | ((val & 1) << idx)
            changed = sig.value != new_v
            sig.value = new_v
            sig.record(self.time)
            return changed
        if k == "slice":
            sig = scope.signals.get(lhs[1])
            if not sig:
                return False
            hi = self._eval_expr(scope, lhs[2])
            lo = self._eval_expr(scope, expr_lo := lhs[3])
            w = abs(hi - lo) + 1
            shift = max(0, min(hi, lo) - sig.lsb)
            slice_mask = ((1 << w) - 1) << shift
            new_v = (sig.value & ~slice_mask) | ((val & ((1 << w) - 1)) << shift)
            if nonblocking:
                self.nba_queue.append((sig, new_v, None))
                return False
            changed = sig.value != new_v
            sig.value = new_v
            sig.record(self.time)
            return changed
        if k == "concat":
            changed = False
            rem = val
            for part in reversed(lhs[1]):
                w = self._expr_width(scope, part)
                if self._assign_lhs(scope, part, rem & ((1 << w) - 1), nonblocking):
                    changed = True
                rem >>= w
            return changed
        return False

    def _format_display(self, scope: InstanceScope, args: list[Any]) -> str:
        if not args:
            return ""
        if args[0][0] == "str":
            fmt = args[0][1]
            vals = [self._eval_expr(scope, a) for a in args[1:]]
            widths = [self._expr_width(scope, a) for a in args[1:]]
            out = []
            i = 0
            vi = 0
            while i < len(fmt):
                if fmt[i] == "%" and i + 1 < len(fmt):
                    j = i + 1
                    while j < len(fmt) and fmt[j] in "0123456789":
                        j += 1
                    spec = fmt[j] if j < len(fmt) else ""
                    v = vals[vi] if vi < len(vals) else 0
                    w = widths[vi] if vi < len(widths) else 32
                    vi += 1
                    if spec in ("d", "t"):
                        out.append(str(v))
                    elif spec in ("h", "x"):
                        out.append(f"{v:x}")
                    elif spec == "b":
                        out.append(f"{v:0{min(w, 32)}b}")
                    elif spec == "o":
                        out.append(f"{v:o}")
                    else:
                        out.append(str(v))
                    i = j + 1
                else:
                    out.append(fmt[i])
                    i += 1
            return "".join(out)
        return " ".join(str(self._eval_expr(scope, a)) for a in args)

    def _exec_stmt_list(self, scope: InstanceScope, stmts: list[Any], idx: int = 0) -> None:
        while idx < len(stmts) and not self.finished:
            stmt = stmts[idx]
            idx += 1
            if not isinstance(stmt, tuple):
                continue
            k = stmt[0]
            if k == "nop":
                continue
            if k == "block":
                # Flatten into remaining queue so delays work inside nested blocks
                stmts = list(stmt[1]) + stmts[idx:]
                idx = 0
                continue
            if k == "delay":
                d = max(0, self._eval_expr(scope, stmt[1]))
                rem = ([stmt[2]] if stmt[2] is not None else []) + stmts[idx:]
                self._schedule(self.time + d, lambda s=scope, r=rem: self._exec_stmt_list(s, r, 0))
                return
            if k == "assign":
                _, op, lhs, rhs = stmt
                val = self._eval_expr(scope, rhs)
                self._assign_lhs(scope, lhs, val, nonblocking=(op == "<="))
            elif k == "if":
                cond = self._eval_expr(scope, stmt[1])
                branch = stmt[2] if cond else stmt[3]
                if branch is not None:
                    stmts = [branch] + stmts[idx:]
                    idx = 0
            elif k == "case":
                sel = self._eval_expr(scope, stmt[1])
                matched = False
                for pats, b_stmt in stmt[2]:
                    if any(self._eval_expr(scope, p) == sel for p in pats):
                        stmts = [b_stmt] + stmts[idx:]
                        idx = 0
                        matched = True
                        break
                if not matched and stmt[3] is not None:
                    stmts = [stmt[3]] + stmts[idx:]
                    idx = 0
            elif k == "for":
                _, init, cond, step, body = stmt
                self._exec_stmt_list(scope, [init])
                guard = 0
                while self._eval_expr(scope, cond) and guard < 1000:
                    self._exec_stmt_list(scope, [body])
                    self._exec_stmt_list(scope, [step])
                    guard += 1
            elif k == "sys":
                sys_name, args = stmt[1], stmt[2]
                if sys_name in ("$display", "$write"):
                    self.logs.append(self._format_display(scope, args))
                elif sys_name == "$monitor":
                    self.monitors.append((scope, args))
                elif sys_name in ("$finish", "$stop"):
                    self.logs.append(f"[{self.time}] {sys_name} called.")
                    self.finished = True
                    return

    def _propagate_comb_and_ports(self, scope: InstanceScope) -> bool:
        changed = False
        # Push input ports to children
        for direction, cport, child, pexpr in scope.port_bindings:
            if direction == "input":
                val = self._eval_expr(scope, pexpr)
                csig = child.signals[cport]
                new_v = val & csig.mask
                if csig.value != new_v:
                    csig.value = new_v
                    csig.record(self.time)
                    changed = True

        # Propagate children
        for child in scope.children.values():
            if self._propagate_comb_and_ports(child):
                changed = True

        # Pull output ports from children
        for direction, cport, child, pexpr in scope.port_bindings:
            if direction in ("output", "inout"):
                csig = child.signals[cport]
                if self._assign_lhs(scope, pexpr, csig.value, nonblocking=False):
                    changed = True

        # Continuous assigns
        for lhs, rhs, _ in scope.mod.assigns:
            val = self._eval_expr(scope, rhs)
            if self._assign_lhs(scope, lhs, val, nonblocking=False):
                changed = True

        # Combinational always blocks
        for blk in scope.mod.always_blocks:
            if blk["is_comb"]:
                before = {n: s.value for n, s in scope.signals.items()}
                self._exec_stmt_list(scope, [blk["body"]])
                for n, s in scope.signals.items():
                    if s.value != before[n]:
                        changed = True
        return changed

    def _commit_nba(self) -> bool:
        changed = False
        while self.nba_queue:
            sig, val, bit_range = self.nba_queue.pop(0)
            if bit_range is not None:
                idx = bit_range[0]
                new_v = (sig.value & ~(1 << idx)) | (val << idx)
            else:
                new_v = val & sig.mask
            if sig.value != new_v:
                sig.value = new_v
                sig.record(self.time)
                changed = True
        return changed

    def _snapshot_all(self, scope: InstanceScope) -> dict[str, int]:
        snap = {s.path: s.value for s in scope.signals.values()}
        for c in scope.children.values():
            snap.update(self._snapshot_all(c))
        return snap

    def _trigger_seq_blocks(self, scope: InstanceScope, prev_snap: dict[str, int]) -> None:
        for blk in scope.mod.always_blocks:
            if blk["is_comb"]:
                continue
            triggered = False
            for edge, sname in blk["sensitivity"]:
                sig = scope.signals.get(sname)
                if not sig:
                    continue
                old_v = prev_snap.get(sig.path, 0) & 1
                new_v = sig.value & 1
                if edge == "posedge" and old_v == 0 and new_v == 1:
                    triggered = True
                elif edge == "negedge" and old_v == 1 and new_v == 0:
                    triggered = True
                elif edge == "any" and old_v != new_v:
                    triggered = True
            if triggered:
                self._exec_stmt_list(scope, [blk["body"]])
        for child in scope.children.values():
            self._trigger_seq_blocks(child, prev_snap)

    def _schedule_always_delays(self, scope: InstanceScope) -> None:
        """Handle clock-generator style `always #5 clk = ~clk;` without sensitivity list."""
        for blk in scope.mod.always_blocks:
            if not blk["is_comb"] and not blk["sensitivity"]:
                def run_loop(s: InstanceScope = scope, body: Any = blk["body"]) -> None:
                    if self.finished or self.time >= self.max_time:
                        return
                    if isinstance(body, tuple) and body[0] == "delay":
                        d = max(1, self._eval_expr(s, body[1]))
                        def step() -> None:
                            if self.finished or self.time >= self.max_time:
                                return
                            if body[2] is not None:
                                self._exec_stmt_list(s, [body[2]])
                            self._schedule(self.time + d, step)
                        self._schedule(self.time + d, step)
                self._schedule(0, run_loop)
        for child in scope.children.values():
            self._schedule_always_delays(child)

    def run(self) -> dict[str, Any]:
        # Schedule initial blocks
        def schedule_initials(scope: InstanceScope) -> None:
            for init_stmts in scope.mod.initial_blocks:
                self._schedule(0, lambda s=scope, st=list(init_stmts): self._exec_stmt_list(s, st, 0))
            for c in scope.children.values():
                schedule_initials(c)

        schedule_initials(self.root)
        self._schedule_always_delays(self.root)

        # Initial combinational settle
        for _ in range(16):
            if not self._propagate_comb_and_ports(self.root):
                break

        prev_snap = self._snapshot_all(self.root)
        iterations = 0
        max_iterations = 50000

        while self.event_q and not self.finished and iterations < max_iterations:
            next_t = self.event_q[0][0]
            if next_t > self.max_time:
                break
            self.time = next_t

            # Execute all events at current timestamp
            while self.event_q and self.event_q[0][0] == self.time and not self.finished:
                _, _, fn = heapq.heappop(self.event_q)
                fn()
                iterations += 1

            # Settle delta cycles (combinational -> sequential -> NBA -> combinational)
            for _ in range(16):
                comb_changed = self._propagate_comb_and_ports(self.root)
                self._trigger_seq_blocks(self.root, prev_snap)
                nba_changed = self._commit_nba()
                prev_snap = self._snapshot_all(self.root)
                if not comb_changed and not nba_changed:
                    break

        # Ensure final timestamp is recorded on all signals
        end_time = self.time
        signals_out = []
        for sig in self.all_signals:
            signals_out.append({
                "path": sig.path,
                "width": sig.width,
                "changes": sig.history,
            })

        return {
            "success": True,
            "engine": "builtin-python",
            "top_module": self.top_name,
            "end_time": end_time,
            "logs": self.logs,
            "signals": signals_out,
        }


# ---------------------------------------------------------------------------
# Public Engine API
# ---------------------------------------------------------------------------

def parse_project(files: dict[str, str]) -> tuple[dict[str, ModuleAST], list[str]]:
    """Parse all .v / .sv files in the project. Returns (modules_map, errors)."""
    modules_map: dict[str, ModuleAST] = {}
    errors: list[str] = []
    for fname, content in sorted(files.items()):
        if not fname.endswith((".v", ".sv")):
            continue
        try:
            tokens = tokenize(content, fname)
            mods = Parser(tokens).parse_all_modules()
            for m in mods:
                modules_map[m.name] = m
        except VerilogSyntaxError as exc:
            errors.append(str(exc))
        except Exception as exc:
            errors.append(f"{fname}: {exc}")
    return modules_map, errors


def detect_top_modules(modules_map: dict[str, ModuleAST]) -> dict[str, Any]:
    """Classify modules into design modules and testbenches."""
    instantiated = set()
    for m in modules_map.values():
        for inst in m.instances:
            instantiated.add(inst.module_name)

    testbenches = []
    design_modules = []
    for name, m in modules_map.items():
        if not m.ports or name.endswith("_tb") or "tb" in name.lower():
            testbenches.append(name)
        else:
            design_modules.append(name)

    default_tb = testbenches[0] if testbenches else (next(iter(modules_map), None))
    top_design = next((n for n in design_modules if n not in instantiated), None)
    if not top_design and design_modules:
        top_design = design_modules[0]

    return {
        "all_modules": list(modules_map.keys()),
        "testbenches": testbenches,
        "design_modules": design_modules,
        "default_tb": default_tb,
        "default_design": top_design or default_tb,
    }


def _collect_assign_ops(stmt: Any, out: list[str] | None = None) -> list[str]:
    if out is None:
        out = []
    if isinstance(stmt, list):
        for s in stmt:
            _collect_assign_ops(s, out)
        return out
    if not isinstance(stmt, tuple):
        return out
    if stmt[0] == "assign":
        out.append(stmt[1])
    elif stmt[0] == "block":
        for s in stmt[1]:
            _collect_assign_ops(s, out)
    elif stmt[0] == "if":
        _collect_assign_ops(stmt[2], out)
        if stmt[3]:
            _collect_assign_ops(stmt[3], out)
    elif stmt[0] == "case":
        for _, b in stmt[2]:
            _collect_assign_ops(b, out)
        if stmt[3]:
            _collect_assign_ops(stmt[3], out)
    elif stmt[0] == "for":
        _collect_assign_ops(stmt[4], out)
    return out


def lint_project(files: dict[str, str]) -> dict[str, Any]:
    """Parse and lint all .v / .sv files, returning structured diagnostics and module locations."""
    modules_map: dict[str, ModuleAST] = {}
    diagnostics: list[dict[str, Any]] = []

    for fname, content in sorted(files.items()):
        if not fname.endswith((".v", ".sv")):
            continue
        try:
            tokens = tokenize(content, fname)
            mods = Parser(tokens).parse_all_modules()
            for m in mods:
                modules_map[m.name] = m
        except VerilogSyntaxError as exc:
            diagnostics.append({
                "file": exc.file or fname,
                "line": max(1, exc.line or 1),
                "col": 1,
                "severity": "error",
                "message": str(exc),
            })
        except Exception as exc:
            diagnostics.append({
                "file": fname,
                "line": 1,
                "col": 1,
                "severity": "error",
                "message": str(exc),
            })

    # Semantic / RTL lint warnings on parsed modules
    for mname, mod in modules_map.items():
        is_tb = (not mod.ports) or mname.endswith("_tb") or "tb" in mname.lower()
        for blk in mod.always_blocks:
            ops = _collect_assign_ops(blk["body"])
            is_seq = any(e in ("posedge", "negedge") for e, _ in blk["sensitivity"])
            if blk["is_comb"] and "<=" in ops:
                diagnostics.append({
                    "file": mod.file,
                    "line": mod.line,
                    "col": 1,
                    "severity": "warning",
                    "message": f"Module '{mname}': combinational always block uses non-blocking '<=' (prefer blocking '=').",
                })
            elif is_seq and "=" in ops:
                diagnostics.append({
                    "file": mod.file,
                    "line": mod.line,
                    "col": 1,
                    "severity": "warning",
                    "message": f"Module '{mname}': sequential always block uses blocking '=' (prefer non-blocking '<=').",
                })
        if is_tb:
            src_text = files.get(mod.file, "")
            if "$finish" not in src_text and "$stop" not in src_text:
                diagnostics.append({
                    "file": mod.file,
                    "line": mod.line,
                    "col": 1,
                    "severity": "warning",
                    "message": f"Testbench '{mname}' has no $finish or $stop call.",
                })

    info = detect_top_modules(modules_map)
    module_locations = {
        mname: {
            "file": mod.file,
            "line": mod.line,
            "is_tb": mname in info["testbenches"],
            "instances": [
                {"inst": inst.inst_name, "module": inst.module_name}
                for inst in mod.instances
            ],
        }
        for mname, mod in modules_map.items()
    }

    return {
        "diagnostics": diagnostics,
        "error_count": sum(1 for d in diagnostics if d["severity"] == "error"),
        "warning_count": sum(1 for d in diagnostics if d["severity"] == "warning"),
        "modules_info": info,
        "module_locations": module_locations,
    }


def simulate_project(
    files: dict[str, str],
    top_module: str | None = None,
    max_time: int = 2000,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    modules_map, errors = parse_project(files)
    if errors:
        return {
            "success": False,
            "errors": errors,
            "logs": errors,
            "signals": [],
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }
    if not modules_map:
        return {
            "success": False,
            "errors": ["No Verilog modules found in workspace."],
            "logs": [],
            "signals": [],
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    info = detect_top_modules(modules_map)
    target = top_module if (top_module and top_module in modules_map) else info["default_tb"]
    if not target:
        return {
            "success": False,
            "errors": ["No top module available to simulate."],
            "logs": [],
            "signals": [],
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }

    sim = VerilogSimulator(modules_map, target, max_time=max_time)
    res = sim.run()
    res["modules_info"] = info
    res["elapsed_s"] = round(time.perf_counter() - t0, 3)
    return res


def elaborate_project(files: dict[str, str], top_module: str | None = None) -> dict[str, Any]:
    modules_map, errors = parse_project(files)
    if errors:
        return {"success": False, "errors": errors}
    if not modules_map:
        return {"success": False, "errors": ["No Verilog modules found in workspace."]}

    info = detect_top_modules(modules_map)
    target = top_module if (top_module and top_module in modules_map) else info["default_design"]
    if not target:
        return {"success": False, "errors": ["No module available to elaborate."]}

    elab = elaborate_module(target, modules_map)
    elab["success"] = True
    elab["modules_info"] = info
    return elab


def has_iverilog() -> bool:
    return shutil.which("iverilog") is not None and shutil.which("vvp") is not None
