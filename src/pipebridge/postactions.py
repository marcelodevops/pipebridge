"""Review-only inventory for directly encountered Declarative post sections.

Default inventory discards command text. Invalid sections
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
    text: str | None = None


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


def inventory_section(tokens, span: Span, owner: Span | None = None, *, retain_text: bool = False) -> PostSection:
    """Strict bounded literal shape, source order retained; retain text only for provisional conversion."""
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
                steps.append(PostStep(step.value, Span(step.line, step.col), decoded.value if retain_text else None))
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


def runtime_eligible(parsed) -> bool:
    pipeline = parsed.pipeline
    sections = parsed.post_sections
    if (pipeline is None or pipeline.blocked or parsed.has_blockers
            or not pipeline.has_agent_any or pipeline.agent_label is not None
            or pipeline.has_parallel or pipeline.has_matrix
            or parsed.credential_inventory.entries or parsed.tool_inventory.sections
            or parsed.library_inventory.libraries or parsed.library_inventory.calls
            or parsed.parameter_sections or not sections):
        return False
    owners = {stage.span for stage in pipeline.stages}
    if any((section.owner is not None and section.owner not in owners)
           or section.issue is not None for section in sections):
        return False
    return all(
        not (stage.blocked
             or stage.has_agent_any or stage.agent_label is not None)
        and 0 < len(stage.steps) <= MAX_STEPS
        and all(step.kind in ("sh", "echo") and step.script_path is None
                and not step.parameter_reference and not step.credential_binding_ids
                for step in stage.steps)
        for stage in pipeline.stages
    )


def graph_runtime_eligible(parsed) -> bool:
    """Hosted graph stages with literal steps and pipeline post."""
    pipeline = parsed.pipeline
    if (pipeline is None or pipeline.blocked or parsed.has_blockers
            or not pipeline.has_agent_any or pipeline.agent_label is not None
            or not (pipeline.has_parallel or pipeline.has_matrix)
            or parsed.credential_inventory.entries or parsed.tool_inventory.sections
            or parsed.library_inventory.libraries or parsed.library_inventory.calls
            or parsed.parameter_sections or not parsed.post_sections):
        return False
    owners = {
        leaf.span
        for stage in pipeline.stages if not stage.is_matrix
        for leaf in (stage.branches if stage.is_parallel else (stage,))
    }
    if any(section.issue is not None or (section.owner is not None and section.owner not in owners)
           for section in parsed.post_sections):
        return False

    def eligible_stage(stage) -> bool:
        return not (stage.blocked
                    or stage.has_agent_any or stage.agent_label is not None)

    for stage in pipeline.stages:
        if not eligible_stage(stage):
            return False
        if stage.is_matrix:
            if stage.when is not None or stage.matrix is None or stage.matrix.fail_fast or not stage.matrix.stages:
                return False
            leaves = stage.matrix.stages
        elif stage.is_parallel:
            if stage.when is not None or not stage.branches:
                return False
            leaves = stage.branches
        else:
            leaves = (stage,)
        for leaf in leaves:
            if (not eligible_stage(leaf) or not 0 < len(leaf.steps) <= MAX_STEPS
                    or any(step.kind not in ("sh", "echo") or step.script_path is not None
                           or step.parameter_reference or step.credential_binding_ids
                           for step in leaf.steps)):
                return False
    return True
