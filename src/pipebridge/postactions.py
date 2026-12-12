"""Review-only inventory for directly encountered Declarative post sections.

No command text or executable steps survives inspection. Invalid sections
are atomic, and this inventory never clears PB-POST.
"""
from __future__ import annotations

from dataclasses import dataclass

from .groovystrings import decode_string
from .lexer import IDENT, LBRACE, LPAREN, NEWLINE, RBRACE, RPAREN, SEMI, STRING_SQ, STRING_DQ, STRING_TS, STRING_TD
from .model import Span

ORDER = ("always", "failure", "success", "cleanup")
MAX_STEPS = 32
MAX_COMMAND_BYTES = 16384


@dataclass(frozen=True)
class PostStep:
    kind: str
    span: Span


@dataclass(frozen=True)
class PostCondition:
    kind: str
    span: Span
    steps: tuple[PostStep, ...]


@dataclass(frozen=True)
class PostSection:
    span: Span
    owner: Span | None
    conditions: tuple[PostCondition, ...] = ()
    issue: str | None = None


class _Invalid(ValueError):
    pass


def inventory_section(tokens, span: Span, owner: Span | None = None) -> PostSection:
    """Strict bounded literal shape, source order retained; never retain text."""
    i = 0
    count = 0
    conditions = []
    seen = set()

    def skip():
        nonlocal i
        while i < len(tokens) and tokens[i].kind in (NEWLINE, SEMI):
            i += 1

    def skip_lines():
        nonlocal i
        while i < len(tokens) and tokens[i].kind == NEWLINE:
            i += 1

    def take(kind):
        nonlocal i
        if i >= len(tokens) or tokens[i].kind != kind:
            raise _Invalid("malformed post section")
        tok = tokens[i]
        i += 1
        return tok

    def peek():
        return tokens[i].kind if i < len(tokens) else None

    try:
        skip_lines()
        take(LBRACE)
        skip()
        while peek() != RBRACE:
            cond = take(IDENT)
            if cond.value not in ORDER or cond.value in seen:
                raise _Invalid("unsupported or repeated post condition")
            seen.add(cond.value)
            skip_lines()
            take(LBRACE)
            skip()
            steps = []
            while peek() != RBRACE:
                step = take(IDENT)
                if step.value not in ("echo", "sh"):
                    raise _Invalid("unsupported post step")
                paren = peek() == LPAREN
                if paren:
                    take(LPAREN)
                if peek() not in (STRING_SQ, STRING_DQ, STRING_TS, STRING_TD):
                    raise _Invalid("post step requires a literal string")
                literal = take(peek())
                decoded = decode_string(literal.value, literal.kind, literal.line, literal.col)
                if (decoded.value is None or decoded.has_interpolation or
                        "${{" in decoded.value or "\x00" in decoded.value or
                        len(decoded.value.encode("utf-8")) > MAX_COMMAND_BYTES):
                    raise _Invalid("unsupported post step literal")
                if paren:
                    take(RPAREN)
                if peek() not in (NEWLINE, SEMI, RBRACE):
                    raise _Invalid("post step requires a statement boundary")
                count += 1
                if count > MAX_STEPS:
                    raise _Invalid("post step count exceeds static bound")
                steps.append(PostStep(step.value, Span(step.line, step.col)))
                skip()
            take(RBRACE)
            if not steps:
                raise _Invalid("empty post condition")
            conditions.append(PostCondition(cond.value, Span(cond.line, cond.col), tuple(steps)))
            skip()
        take(RBRACE)
        skip()
        if i != len(tokens) or not conditions:
            raise _Invalid("empty or malformed post section")
        return PostSection(span, owner, tuple(conditions))
    except (ValueError, UnicodeError) as exc:
        return PostSection(span, owner, issue=str(exc) if isinstance(exc, _Invalid) else "unsupported post literal")
