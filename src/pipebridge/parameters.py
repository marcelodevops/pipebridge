"""Bounded static inventory of direct Declarative parameter sections.

Unsupported and malformed sections are opaque; no executable workflow input
or consumer is produced here. Never retain values from unsupported types.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .groovystrings import decode_string
from .lexer import (IDENT, COLON, COMMA, LBRACE, RBRACE, LPAREN, RPAREN,
                    LBRACKET, RBRACKET, NEWLINE, SEMI, STRING_SQ, STRING_DQ)
from .model import Span

MAX_PARAMETERS = 10  # conservative portability bound
MAX_CHOICES = 32
MAX_TEXT_BYTES = 1024
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")


@dataclass(frozen=True)
class ParameterDeclaration:
    name: str
    kind: str
    default: str | bool
    description: str
    choices: tuple[str, ...]
    span: Span


@dataclass(frozen=True)
class ParameterSection:
    span: Span
    declarations: tuple[ParameterDeclaration, ...] = ()
    issue: str | None = None


class _Invalid(ValueError):
    pass


def inventory_section(tokens, span: Span) -> ParameterSection:
    """All-or-nothing section parsing; never mine unknown/nested constructs."""
    index = 0

    def skip():
        nonlocal index
        while index < len(tokens) and tokens[index].kind == NEWLINE:
            index += 1

    def peek():
        skip()
        return tokens[index] if index < len(tokens) else None

    def take(kind):
        nonlocal index
        tok = peek()
        if tok is None or tok.kind != kind:
            raise _Invalid("malformed literal parameter section")
        index += 1
        return tok

    def text():
        nonlocal index
        tok = peek()
        if tok is None or tok.kind not in (STRING_SQ, STRING_DQ):
            raise _Invalid("parameter field requires a non-interpolated literal string")
        index += 1
        decoded = decode_string(tok.value, tok.kind, tok.line, tok.col)
        value = decoded.value
        if (value is None or decoded.has_interpolation or "${{" in value
                or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
                or len(value.encode("utf-8")) > MAX_TEXT_BYTES):
            raise _Invalid("unsupported parameter string value")
        return value

    def choices():
        take(LBRACKET)
        values = [text()]
        while peek() is not None and peek().kind == COMMA:
            take(COMMA)
            if len(values) >= MAX_CHOICES:
                raise _Invalid("choice count exceeds static bound")
            values.append(text())
        take(RBRACKET)
        if any(not v for v in values) or len(set(values)) != len(values):
            raise _Invalid("choice values must be distinct and non-empty")
        return tuple(values)

    try:
        take(LBRACE)
        declarations = []
        names = set()
        while peek() is not None and peek().kind != RBRACE:
            tok = take(IDENT)
            kind = tok.value
            if kind not in ("string", "booleanParam", "choice"):
                raise _Invalid("unsupported parameter type or statement")
            if len(declarations) >= MAX_PARAMETERS:
                raise _Invalid("parameter count exceeds static bound")
            take(LPAREN)
            args = {}
            while True:
                field = take(IDENT).value
                take(COLON)
                allowed = {"name", "description", "choices" if kind == "choice" else "defaultValue"}
                if field not in allowed or field in args:
                    raise _Invalid("unexpected or repeated parameter field")
                if field == "choices":
                    args[field] = choices()
                elif field == "defaultValue" and kind == "booleanParam":
                    val = take(IDENT).value
                    if val not in ("true", "false"):
                        raise _Invalid("boolean default must be literal true or false")
                    args[field] = val == "true"
                else:
                    args[field] = text()
                if peek() is None or peek().kind != COMMA:
                    break
                take(COMMA)
            take(RPAREN)
            required = {"name", "choices" if kind == "choice" else "defaultValue"}
            if not required.issubset(args):
                raise _Invalid("missing explicit parameter name or default")
            name = args["name"]
            if not _NAME.fullmatch(name) or name.casefold() in names:
                raise _Invalid("invalid or duplicate parameter name")
            names.add(name.casefold())
            opts = args.get("choices", ())
            declarations.append(ParameterDeclaration(name, kind,
                opts[0] if opts else args["defaultValue"], args.get("description", ""),
                opts, Span(tok.line, tok.col)))
            # Require a statement separator; do not guess adjacent syntax.
            if index < len(tokens) and tokens[index].kind not in (SEMI, NEWLINE, RBRACE):
                raise _Invalid("missing parameter statement separator")
            if index < len(tokens) and tokens[index].kind == SEMI:
                index += 1
        take(RBRACE)
        if peek() is not None or not declarations:
            raise _Invalid("empty or malformed parameter section")
        return ParameterSection(span, tuple(declarations))
    except _Invalid as exc:
        return ParameterSection(span, issue=str(exc))


def runtime_eligible(parsed) -> bool:
    """Conservative standalone hosted shell/echo contract, with no composition."""
    from .toolresolver import _reserved
    from .analysis import JENKINS_VARIABLES
    p = parsed.pipeline
    sections = parsed.parameter_sections
    if (p is None or p.blocked or parsed.has_blockers or not p.has_agent_any
            or p.agent_label is not None or p.has_parallel or p.has_matrix or p.env
            or parsed.credential_inventory.entries or parsed.library_inventory.libraries
            or parsed.library_inventory.calls or parsed.tool_inventory.sections
            or len(sections) != 1 or sections[0].issue or not sections[0].declarations):
        return False
    reserved = {n.casefold() for n in JENKINS_VARIABLES} | {
        "path", "home", "user", "logname", "shell", "ifs", "shellopts", "bashopts",
        "ps1", "ps2", "ps4", "pwd", "oldpwd", "cdpath", "globignore", "env",
        "tmp", "temp", "tmpdir", "ci", "lang", "language", "term", "pager", "editor",
        "gconv_path", "locpath", "hostname", "shlvl", "mail", "node_options",
        "rubyopt", "perl5opt", "perl5lib", "npm_config_prefix", "boto_config", "params",
        "prompt_command", "histfile", "inputrc", "zshenv", "zshdotdir", "bats_lib_path",
    }
    for item in sections[0].declarations:
        n = item.name.casefold()
        if (_reserved(item.name, gradle=True) or n in reserved or n.startswith(
                ("bash", "github_", "runner_", "actions_", "git_", "ssh_", "sudo_",
                 "lc_", "xdg_", "ssl_", "curl_", "node_", "npm_", "aws_", "docker_",
                 "systemd_", "java_", "maven_", "ruby", "perl", "pip_", "go_", "kube"))):
            return False
    declared = {item.name: item.kind for item in sections[0].declarations}
    for stage in p.stages:
        if (stage.blocked or stage.when is not None or stage.env or stage.has_agent_any
                or stage.agent_label is not None or not stage.steps):
            return False
        for step in stage.steps:
            if step.parameter_reference is not None and (
                step.kind != "echo" or declared.get(step.parameter_reference) not in ("string", "choice")
            ):
                return False
            if (step.kind not in ("sh", "echo") or step.script_path is not None
                    or step.credential_binding_ids or re.search(
                        r"\b(?:params|GITHUB_ENV|GITHUB_PATH|GITHUB_OUTPUT)\b", step.text, re.I)):
                return False
    return bool(p.stages)
