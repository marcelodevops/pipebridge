"""Review-only inventory of directly parsed Declarative stage approvals."""

from dataclasses import dataclass
from itertools import dropwhile

from .groovystrings import decode_string
from .lexer import IDENT, LBRACE, NEWLINE, RBRACE, SEMI, STRING_DQ, STRING_SQ
from .model import Span, Stage


@dataclass(frozen=True)
class InputApproval:
    stage_name: str
    owner: Span
    span: Span
    issue: str | None


def inspect_approval(tokens, stage: Stage, span: Span) -> InputApproval:
    """Recognize a literal directive without retaining argument values."""
    return InputApproval(stage.name, stage.span, span, _approval_issue(tokens))


def _approval_issue(tokens) -> str | None:
    tokens = list(dropwhile(lambda token: token.kind == NEWLINE, tokens))
    if len(tokens) < 2 or tokens[0].kind != LBRACE or tokens[-1].kind != RBRACE:
        return "expected a literal input block"

    fields = set()
    statement = []
    for token in tokens[1:]:
        if token.kind not in (NEWLINE, SEMI, RBRACE):
            statement.append(token)
            continue
        if not statement:
            continue
        if len(statement) != 2:
            return "unsupported input directive"
        field, literal = statement
        if field.kind != IDENT or field.value not in {"message", "id", "ok"}:
            return "unsupported input directive"
        if field.value in fields:
            return "duplicate input field"
        if literal.kind not in (STRING_SQ, STRING_DQ):
            return "input field requires a literal string"
        decoded = decode_string(literal.value, literal.kind, literal.line, literal.col)
        if not decoded.value or decoded.has_interpolation:
            return "input field requires a nonempty literal string"
        fields.add(field.value)
        statement = []
    return None if "message" in fields else "input message is required"
