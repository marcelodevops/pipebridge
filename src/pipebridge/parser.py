"""Recursive-descent parser for the limited declarative pipeline grammar.

Design rules:

- The grammar is deliberately limited. Anything outside it produces a
  blocker finding with a source position — never a guess.
- Unsupported blocks (``script { }``, unsupported ``withCredentials``
  forms, scripted pipelines, …) are **not traversed**: their contents are
  skipped by balanced-brace skipping and no commands are extracted from
  them. The one exception is an accepted literal ``string`` binding, whose
  body is parsed provisionally and committed only when every step is supported.
- Once a stage contains a blocker, none of its steps are translated: the
  enclosing behavior is not preserved, so extracting its commands would
  misrepresent the pipeline.
- A pipeline-level blocker (custom agent, parameters, …) stops step
  translation for the whole pipeline: the draft workflow becomes a
  reviewable skeleton.
- Groovy **around** a top-level declarative pipeline block is recognized
  within a documented, limited grammar (imports, variable declarations,
  annotations, function definitions) so the block's structure can still be
  extracted for analysis. The surrounding Groovy is never evaluated and
  never translated: imports are reported at info level, every other
  surrounding form is a blocker, and the draft stays disabled. Content
  outside the recognized grammar keeps the scripted classification.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from contextlib import contextmanager
from pathlib import Path

from .credentials import (
    CredentialHeaderMatch,
    match_credential_header,
    valid_credential_id,
    valid_variable,
)
from .errors import MalformedPipelineError
from .findings import Finding, REGISTRY, PB_AGENT, PB_ASSUME_LIBRARY, PB_CRED, PB_ENVVAL, PB_GROOVY_IMPORT, PB_GROOVY_POSTLUDE, PB_GROOVY_PRELUDE, PB_INPUT, PB_INTERP, PB_LIB, PB_LIB_CALL, PB_MATRIX, PB_MATRIX_LIMIT, PB_PARAM, PB_PARALLEL, PB_PARALLEL_FAILFAST, PB_POST, PB_SCRIPT, PB_SYNTAX, PB_TRIGGER, PB_TOOLS, PB_WHEN
from .groovystrings import Decoded, decode_string
from .librarybody import Resolver as LibraryBodyResolver
from .librarymap import LIBRARY_NAME_RE, LibraryMap
from .libraryresolver import (
    Definition,
    LibraryVar,
    POSTLUDE_SHADOWED_STEPS,
    VAR_NAME_RE,
    discover_vars,
    parse_single_definition,
    unused_library_findings,
)
from .stash import parse_stash_tokens, parse_unstash_tokens, validate_job_stashes
from .lexer import (
    ANNOTATION,
    COLON,
    COMMA,
    DOT,
    EQUALS,
    EOF,
    IDENT,
    LBRACE,
    LBRACKET,
    LPAREN,
    NEWLINE,
    NUMBER,
    OTHER,
    RBRACE,
    RBRACKET,
    RPAREN,
    SEMI,
    STRING_DQ,
    STRING_SQ,
    STRING_TD,
    STRING_TS,
    tokenize,
)
from .model import (
    STATUS_PENDING,
    STATUS_UNSUPPORTED,
    CredentialBinding,
    CredentialInventory,
    EnvVar,
    LibraryCallRecord,
    LibraryInventory,
    LoadedLibrary,
    MatrixAxis,
    MatrixExclude,
    MatrixSpec,
    ParseResult,
    Pipeline,
    Span,
    Stage,
    Step,
    ToolDeclaration,
    ToolEnvironmentEvidence,
    ToolInventory,
    ToolOwner,
    ToolSection,
    WhenAllOf,
    WhenAnyOf,
    WhenCondition,
    WhenEnv,
    WhenNot,
    assign_cell_ids,
    find_stage_for_binding,
)
from .wheneval import MAX_WHEN_AST_DEPTH, validate_when_execution_bounds

STRING_KINDS = (STRING_SQ, STRING_DQ, STRING_TS, STRING_TD)
_MAX_WHEN_DEPTH = 20

MATRIX_MAX_RAW_CELLS = 4096
MATRIX_MAX_SURVIVING_CELLS = 256
_MATRIX_AXIS_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_MATRIX_RESERVED_PREFIXES = ("GITHUB_", "RUNNER_", "PIPEBRIDGE_")
_MATRIX_RESERVED_KEYWORDS = frozenset(
    {
        "include",
        "exclude",
        "matrix",
        "strategy",
        "env",
        "job",
        "steps",
        "runner",
        "needs",
        "inputs",
        "secrets",
        "github",
    }
)

# Bounded pipeline-level agent label grammar. Deliberately narrow: it maps a
# selector, not an environment, and never evaluates Groovy.
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# Bounded diagnostic traversal: step wrappers whose closure is a steps list,
# not opaque Groovy. Only these are entered during diagnosis.
# ``withCredentials`` is recognized, but it is not a diagnostic wrapper.
# Unsupported forms stay opaque. An accepted literal ``string`` header is
# handled only by the translation path's provisional body scan. ``wrap``
# is not on the allowlist.
_WRAPPER_STEPS = frozenset(
    {"timeout", "retry", "catchError", "dir", "withEnv"}
)
_MAX_DIAGNOSTIC_DEPTH = 20


@dataclass(frozen=True)
class _HeaderMatch:
    accepted: bool
    binding_type: str
    credential_id: str | None
    variable: str | None
    body_pos: int | None
    reason: str

# Keywords that begin a Groovy statement but can never name a type. A prelude
# statement starting with one of these is arbitrary Groovy (a script), not a
# recognized declaration.
_RESERVED_STATEMENT_KEYWORDS = frozenset(
    {
        "as", "assert", "break", "case", "catch", "class", "continue", "def",
        "default", "do", "else", "enum", "extends", "false", "finally", "for",
        "if", "implements", "import", "in", "interface", "new", "null",
        "package", "pipeline", "return", "super", "switch", "this", "throw",
        "throws", "true", "try", "void", "while",
    }
)

# Declaration modifiers accepted (limited grammar) before a variable
# declaration or function definition in the surrounding Groovy.
_DECLARATION_MODIFIERS = frozenset(
    {"public", "private", "protected", "static", "final"}
)

# Groovy keywords can never be an identifier segment of an import path. A
# segment that is one of these makes the statement unsupported (a blocker),
# never an info-level import. Kept deliberately broad: rejecting a valid
# import is the safe direction, because a blocker only disables the draft.
_IMPORT_KEYWORDS = frozenset(
    {
        "abstract", "as", "assert", "boolean", "break", "byte", "case",
        "catch", "char", "class", "const", "continue", "def", "default",
        "do", "double", "else", "enum", "extends", "false", "final",
        "finally", "float", "for", "goto", "if", "implements", "import",
        "in", "instanceof", "int", "interface", "long", "native", "new",
        "null", "package", "private", "protected", "public", "return",
        "short", "static", "strictfp", "super", "switch", "synchronized",
        "this", "throw", "throws", "trait", "transient", "true", "try",
        "var", "void", "volatile", "while",
    }
)


class _Parser:
    def __init__(
        self,
        source: str,
        library_map: LibraryMap | None = None,
        source_path: str | Path | None = None,
        allow_username_password: bool = False,
        allow_parameters: bool = False,
        allow_stage_post: bool = False,
        allow_pipeline_post: bool = False,
        reviewed_input: Span | None = None,
    ) -> None:
        self.allow_username_password = allow_username_password
        self.allow_parameters = allow_parameters
        self.allow_stage_post = allow_stage_post
        self.allow_pipeline_post = allow_pipeline_post
        self.reviewed_input = reviewed_input
        self.library_map = library_map
        self.source_path = str(source_path) if source_path is not None else None
        self._tokens = tokenize(source)
        self._pos = 0
        self._findings: list[Finding] = []
        # Dedupe key for findings: the same construct at the same position is
        # reported once, even when translation and diagnosis both reach it.
        self._finding_keys: set[tuple[str, int, int]] = set()
        # Parent-scope labels for diagnostic findings (outermost first).
        self._scope: list[str] = []
        self._diag_depth = 0
        self.pipeline: Pipeline | None = None
        self.inventory = CredentialInventory()
        self.tool_inventory = ToolInventory()
        self.parameter_sections = []
        self.post_sections = []
        self.input_approvals = []
        self._tool_owners: list[ToolOwner] = []
        self._tool_sections_seen: set[tuple] = set()
        self.library_inventory = LibraryInventory(map_supplied=library_map is not None)
        self._resolved_libraries: dict[str, LoadedLibrary] = {}
        self._library_load_failed = False
        self._library_resolver: LibraryBodyResolver | None = None
        self._discovered_by_name: dict[str, list] = {}
        self._postlude_helper_names: set[str] = set()
        self._invalid_postlude_helpers: set[str] = set()
        self._postlude_helper_decls: list[tuple[str, object, str]] = []
        self._reached_postlude_helpers: set[str] = set()
        self._prescanned_postlude_findings: list[Finding] | None = None
        self._binding_seq = 0
        self._parallels_always_fail_fast = False
        # Required-structure bookkeeping: which stages parsed a steps
        # section, and which of those sections were non-empty.
        self._saw_stages_section = False
        self._stages_with_steps_section: set[int] = set()
        self._stages_with_nonempty_steps: set[int] = set()
        self._stages_with_parallel_section: set[int] = set()

    # ---- token helpers -------------------------------------------------

    def _peek(self, offset: int = 0):
        idx = min(self._pos + offset, len(self._tokens) - 1)
        return self._tokens[idx]

    def _advance(self):
        tok = self._tokens[self._pos]
        if tok.kind != EOF:
            self._pos += 1
        return tok

    def _skip_newlines(self) -> None:
        while self._peek().kind in (NEWLINE, SEMI):
            self._advance()

    def _statement_preview(self, start_index: int) -> str:
        """Render one statement's tokens for a finding message.

        Reads ahead without consuming, stopping at the depth-0 newline or
        semicolon that closes the statement (or at end of file). Punctuation
        is attached to its neighbour so the preview resembles the source.
        """
        pieces: list[str] = []
        depth = 0
        idx = start_index
        while idx < len(self._tokens):
            tok = self._tokens[idx]
            if tok.kind == EOF:
                break
            if depth == 0 and tok.kind in (NEWLINE, SEMI):
                break
            if tok.kind in (LPAREN, LBRACE, LBRACKET):
                depth += 1
            elif tok.kind in (RPAREN, RBRACE, RBRACKET):
                depth = max(0, depth - 1)
            pieces.append(tok.value)
            idx += 1
        text = ""
        for piece in pieces:
            if not text:
                text = piece
            elif piece == ".":
                if text.rsplit(" ", 1)[-1] in ("import", "static"):
                    text += " ."
                else:
                    text += "."
            elif piece in {",", ":", ")", "]"}:
                text += piece
            elif piece in {"(", "["} or text.endswith((".", "(", "[")):
                text += piece
            else:
                text += " " + piece
        return text

    def _skip_balanced(self, open_kind: str, close_kind: str) -> None:
        """Consume from the current open token through its matching close."""
        if self._peek().kind != open_kind:
            return
        depth = 0
        while True:
            tok = self._advance()
            if tok.kind == EOF:
                return
            if tok.kind == open_kind:
                depth += 1
            elif tok.kind == close_kind:
                depth -= 1
                if depth == 0:
                    return

    def _skip_remaining_arguments(self) -> None:
        """Consume through the ')' of a call whose '(' was already consumed."""
        depth = 1
        while depth > 0:
            tok = self._advance()
            if tok.kind == EOF:
                return
            if tok.kind == LPAREN:
                depth += 1
            elif tok.kind == RPAREN:
                depth -= 1

    def _skip_statement(self) -> None:
        """Consume tokens up to (not including) the next newline at depth 0."""
        depth = 0
        while True:
            tok = self._peek()
            if tok.kind == EOF:
                return
            if tok.kind in (LPAREN, LBRACE, "[") :
                depth += 1
                self._advance()
                continue
            if tok.kind in (RPAREN, RBRACE, "]"):
                if depth == 0:
                    return
                depth -= 1
                self._advance()
                continue
            if tok.kind == NEWLINE and depth == 0:
                return
            self._advance()

    def _skip_rejected_credential_tail(self) -> None:
        """Skip a rejected withCredentials call without translating a detached block.

        ``withCredentials(...); { ... }`` is not a binding body. Skip that
        closure opaquely so later siblings remain visible, and never turn
        its statements into Steps.
        """
        self._skip_step_tail()
        saved = self._pos
        while self._peek().kind in (SEMI, NEWLINE):
            self._advance()
        if self._pos != saved and self._peek().kind == LBRACE:
            self._skip_balanced(LBRACE, RBRACE)
            return
        self._pos = saved

    def _skip_step_tail(self) -> None:
        """Skip arguments/blocks that may follow an unsupported step name.

        A closure may start on the next line. Newlines are skipped only so
        that trailing string/brace tokens are recognized; a following
        statement name is left for the caller. Semicolons stay put so a
        later block is not attached to this step.
        """
        if self._peek().kind == LPAREN:
            self._skip_balanced(LPAREN, RPAREN)
        while self._peek().kind == NEWLINE:
            self._advance()
        if self._peek().kind in STRING_KINDS:
            self._advance()
        while self._peek().kind == NEWLINE:
            self._advance()
        if self._peek().kind == LBRACE:
            self._skip_balanced(LBRACE, RBRACE)

    def _skip_rest_of_block(self) -> None:
        """Consume tokens through the matching close of the enclosing block."""
        depth = 0
        while True:
            tok = self._advance()
            if tok.kind == EOF:
                return
            if tok.kind == LBRACE:
                depth += 1
            elif tok.kind == RBRACE:
                if depth == 0:
                    return
                depth -= 1

    def _mark_stage_blocked(self, stage: Stage) -> None:
        """A blocked stage translates nothing: discard any collected steps.

        Credential inventory is analysis state and is intentionally not
        touched here. Clearing steps must not erase a binding record.
        """
        stage.blocked = True
        stage.steps.clear()
        for branch in stage.branches:
            branch.blocked = True
            branch.steps.clear()

    def _mark_pipeline_blocked(self) -> None:
        """A pipeline-level blocker reduces the draft to a named skeleton."""
        if self.pipeline is None:
            return
        self.pipeline.blocked = True
        for stage in self.pipeline.stages:
            self._mark_stage_blocked(stage)

    # ---- findings ------------------------------------------------------

    def _make(self, code: str, construct: str, message: str, line: int, col: int, suggestion: str) -> Finding:
        severity, _ = REGISTRY[code]
        return Finding(
            code=code,
            severity=severity,
            construct=construct,
            message=message,
            line=line,
            col=col,
            suggestion=suggestion,
        )

    def _add(self, code: str, construct: str, message: str, line: int, col: int, suggestion: str) -> None:
        key = (code, line, col)
        if key in self._finding_keys:
            return
        self._finding_keys.add(key)
        self._findings.append(self._make(code, construct, message, line, col, suggestion))

    def _decode_step_string(self, tok, context: str, *, scoped: bool = False) -> Decoded | None:
        """Decode a string token used in a step; None when interpolated."""
        decoded = decode_string(tok.value, tok.kind, tok.line, tok.col)
        if decoded.has_interpolation:
            interp = decoded.interpolations[0]
            add = self._add_scoped if scoped else self._add
            add(
                PB_INTERP,
                f"Groovy interpolated string in {context}",
                f"Groovy would substitute '{interp.text}' at pipeline runtime; "
                "pipebridge only translates string forms whose meaning can be preserved.",
                interp.line,
                interp.col,
                "Compute the value in a workflow step (e.g. from the github context) "
                "and pass it as a shell variable, deliberately chosen by a human.",
            )
            return None
        return decoded

    # ---- entry point ---------------------------------------------------

    def parse(self) -> ParseResult:
        buffered = self._scan_prelude()
        if buffered is None:
            # Scripted pipeline (or arbitrary Groovy): classification
            # unchanged from previous releases. self._findings carries
            # exactly the one PB-SCRIPT blocker; no pipeline was parsed.
            self.library_inventory = LibraryInventory(
                map_supplied=self.library_map is not None
            )
            return ParseResult(
                pipeline=self.pipeline,
                findings=self._findings,
                credential_inventory=self.inventory,
                tool_inventory=self.tool_inventory,
                parameter_sections=self.parameter_sections,
                post_sections=self.post_sections,
                library_inventory=self.library_inventory,
            )

        self._prepare_library_resolver(buffered)
        self._parse_pipeline()
        if self.pipeline is not None:
            self._validate_required_structure()
        postlude = self._scan_postlude()

        # Commit the surrounding-Groovy findings only now that the scan has
        # terminated at a parsed top-level pipeline block.
        self._findings.extend(buffered)
        self._findings.extend(postlude)
        if (
            self._library_load_failed
            or self._parallels_always_fail_fast
            or any(
                f.code in (PB_GROOVY_PRELUDE, PB_GROOVY_POSTLUDE)
                for f in self._findings
            )
        ):
            # Executable surrounding Groovy, parallelsAlwaysFailFast(), or a
            # library load-time failure is a pipeline-level blocker: the draft
            # becomes a named skeleton (stages extracted and listed, no steps
            # translated) and is disabled like any other blocker.
            self._mark_pipeline_blocked()
        self._validate_job_stashes()
        # Source order keeps reports and diffs reviewable. The sort is stable,
        # so findings emitted at the same position keep their emission order.
        self._apply_env_collisions()
        self._check_matrix_env_and_credential_collisions()
        self._findings.sort(key=lambda f: (f.line, f.col, f.code))
        return ParseResult(
            pipeline=self.pipeline,
            findings=self._findings,
            credential_inventory=self.inventory,
            library_inventory=self.library_inventory,
            tool_inventory=self.tool_inventory,
            parameter_sections=self.parameter_sections,
            post_sections=self.post_sections,
            input_approvals=self.input_approvals,
        )

    def _validate_job_stashes(self) -> None:
        """Enforce single-job stash uniqueness and unstash-after-stash ordering."""
        if self.pipeline is not None and not (
            self.pipeline.has_parallel or self.pipeline.has_matrix
        ):
            self._findings.extend(validate_job_stashes(self.pipeline))

    def _prepare_library_resolver(self, buffered: list[Finding]) -> None:
        """Restrict library discovery and resolution to declared, mapped libraries
        and pre-scan eligible Jenkinsfile postlude helper definitions."""
        if self.library_map is not None:
            buffered.extend(
                unused_library_findings(
                    self.library_map, set(self._resolved_libraries.keys())
                )
            )
        restricted_map: LibraryMap | None = None
        discovered = []
        if self._resolved_libraries and self.library_map is not None:
            restricted_map = LibraryMap(
                entries={
                    name: self.library_map.entries[name]
                    for name in sorted(self._resolved_libraries)
                }
            )
            discovered, disc_findings = discover_vars(restricted_map)
            if disc_findings:
                buffered.extend(disc_findings)
                self._library_load_failed = True
            for item in discovered:
                self._discovered_by_name.setdefault(item.name, []).append(item)
                loaded = self._resolved_libraries.get(item.library)
                if loaded is not None and item.name not in loaded.discovered_vars:
                    loaded.discovered_vars.append(item.name)

        local_var = self._prescan_postlude_helpers()
        if restricted_map is not None or local_var is not None:
            self._library_resolver = LibraryBodyResolver(
                restricted_map,
                discovered,
                local_var=local_var,
            )

    def _find_postlude_start(self) -> int | None:
        """Return token index immediately after the closing '}' of pipeline { ... }.

        Returns None when the pipeline block is malformed/unterminated or when
        the postlude contains another 'pipeline' block occurrence (leaving the
        existing _parse_pipeline / _scan_postlude error paths unchanged).
        """
        idx = self._pos
        n = len(self._tokens)
        if idx >= n or self._tokens[idx].kind != IDENT or self._tokens[idx].value != "pipeline":
            return None
        idx += 1
        while idx < n and self._tokens[idx].kind in (NEWLINE, SEMI):
            idx += 1
        if idx >= n or self._tokens[idx].kind != LBRACE:
            return None
        depth = 0
        while idx < n:
            tok = self._tokens[idx]
            if tok.kind == EOF:
                return None
            if tok.kind == LBRACE:
                depth += 1
            elif tok.kind == RBRACE:
                depth -= 1
                if depth == 0:
                    postlude_start = idx + 1
                    break
            idx += 1
        else:
            return None

        # If any postlude token contains a top-level 'pipeline' or nested
        # 'pipeline {', defer to _scan_postlude() so MalformedPipelineError
        # is raised after _validate_required_structure() as before.
        j = postlude_start
        while j < n:
            t = self._tokens[j]
            if t.kind == IDENT and t.value == "pipeline":
                if j + 1 < n and self._tokens[j + 1].kind == LBRACE:
                    return None
            j += 1
        return postlude_start

    def _prescan_postlude_helpers(self) -> LibraryVar | None:
        """Pre-scan top-level postlude statements for eligible def helper(...) definitions."""
        postlude_start = self._find_postlude_start()
        if postlude_start is None:
            return None

        saved_pos = self._pos
        self._pos = postlude_start
        findings: list[Finding] = []
        definitions: list[Definition] = []
        seen_names: set[str] = set()
        helper_names: set[str] = set()
        invalid_helpers: set[str] = set()
        helper_decls: list[tuple[str, object, str]] = []
        caller_path = Path(self.source_path or "Jenkinsfile")

        try:
            while True:
                self._skip_newlines()
                tok = self._peek()
                if tok.kind == EOF:
                    break
                if tok.kind == IDENT and tok.value == "pipeline":
                    # Top-level pipeline token: defer to _scan_postlude.
                    return None
                stmt_start = self._pos
                start_tok = tok
                construct = self._postlude_construct()

                is_helper_candidate = (
                    tok.kind == IDENT
                    and tok.value == "def"
                    and self._peek(1).kind == IDENT
                    and self._peek(2).kind == LPAREN
                )

                if is_helper_candidate:
                    name_tok = self._peek(1)
                    name = name_tok.value
                    helper_names.add(name)
                    defn, def_findings, next_i, stop = parse_single_definition(
                        self._tokens,
                        stmt_start,
                        caller_path,
                        label="Postlude helper in",
                        postlude=True,
                    )
                    if any(f.code == PB_GROOVY_POSTLUDE for f in def_findings):
                        findings.extend(def_findings)
                        self._pos = len(self._tokens) - 1
                        break

                    if defn is None:
                        for f in def_findings:
                            findings.append(
                                replace(f, source_path=str(caller_path))
                                if f.source_path is None
                                else f
                            )
                        invalid_helpers.add(name)
                        i = next_i
                        while i < len(self._tokens) and self._tokens[i].kind not in (NEWLINE, SEMI, EOF):
                            i += 1
                        while i < len(self._tokens) and self._tokens[i].kind in (NEWLINE, SEMI):
                            i += 1
                        self._pos = i
                        if stop:
                            break
                        continue

                    # Any trailing tokens after the closing '}' of the helper body
                    # on the same statement make the helper definition malformed.
                    trail_idx = next_i
                    if (
                        trail_idx < len(self._tokens)
                        and self._tokens[trail_idx].kind not in (NEWLINE, SEMI, EOF)
                    ):
                        trail = self._tokens[trail_idx]
                        findings.append(
                            self._make(
                                PB_LIB_CALL,
                                "postlude helper",
                                f"Postlude helper '{name}' has unsupported trailing syntax '{trail.value}'.",
                                trail.line,
                                trail.col,
                                "Keep each postlude helper definition as a standalone def <name>(...) { ... } block.",
                            )
                        )
                        invalid_helpers.add(name)
                        while (
                            trail_idx < len(self._tokens)
                            and self._tokens[trail_idx].kind not in (NEWLINE, SEMI, EOF)
                        ):
                            trail_idx += 1
                        while (
                            trail_idx < len(self._tokens)
                            and self._tokens[trail_idx].kind in (NEWLINE, SEMI)
                        ):
                            trail_idx += 1
                        self._pos = trail_idx
                        continue

                    i = next_i
                    while i < len(self._tokens) and self._tokens[i].kind in (NEWLINE, SEMI):
                        i += 1
                    self._pos = i

                    if def_findings:
                        for f in def_findings:
                            findings.append(
                                replace(f, source_path=str(caller_path))
                                if f.source_path is None
                                else f
                            )
                        invalid_helpers.add(name)
                        continue

                    if name in POSTLUDE_SHADOWED_STEPS:
                        findings.append(
                            Finding(
                                code=PB_LIB_CALL,
                                severity="blocker",
                                construct="postlude helper",
                                message=f"Postlude helper '{name}' shadows a built-in step.",
                                line=name_tok.line,
                                col=name_tok.col,
                                suggestion="Rename the postlude helper so it does not shadow a built-in step.",
                                source_path=str(caller_path),
                            )
                        )
                        invalid_helpers.add(name)
                        continue

                    if name == "call":
                        findings.append(
                            Finding(
                                code=PB_LIB_CALL,
                                severity="blocker",
                                construct="postlude helper",
                                message="Postlude helper 'call' is reserved for shared-library vars/*.groovy entry points.",
                                line=name_tok.line,
                                col=name_tok.col,
                                suggestion="Rename the postlude helper to a descriptive step name.",
                                source_path=str(caller_path),
                            )
                        )
                        invalid_helpers.add(name)
                        continue

                    if name in seen_names:
                        findings.append(
                            Finding(
                                code=PB_LIB_CALL,
                                severity="blocker",
                                construct="postlude helper",
                                message=f"Postlude helper '{name}' is defined more than once.",
                                line=name_tok.line,
                                col=name_tok.col,
                                suggestion="Define each postlude helper name only once (method overloading is not supported).",
                                source_path=str(caller_path),
                            )
                        )
                        invalid_helpers.add(name)
                        continue
                    seen_names.add(name)

                    if name in self._discovered_by_name:
                        var_paths = sorted(
                            str(d.path) for d in self._discovered_by_name[name]
                        )
                        findings.append(
                            Finding(
                                code=PB_LIB_CALL,
                                severity="blocker",
                                construct="postlude helper",
                                message=f"Postlude helper '{name}' collides with library var '{var_paths[0]}'.",
                                line=name_tok.line,
                                col=name_tok.col,
                                suggestion="Rename the postlude helper or remove the colliding shared-library var.",
                                source_path=str(caller_path),
                            )
                        )
                        invalid_helpers.add(name)
                        continue

                    definitions.append(defn)
                    helper_decls.append((name, start_tok, construct))
                    continue

                # Executable / non-helper postlude statement: keep existing PB-GROOVY-POSTLUDE.
                terminated, shape = self._skip_surrounding_statement()
                if shape is not None:
                    return None
                if not terminated:
                    findings.append(
                        self._make(
                            PB_GROOVY_POSTLUDE,
                            construct,
                            "The Groovy content after the pipeline block is not "
                            "closed: the file ends in the middle of this statement. "
                            "It was skipped without evaluation.",
                            start_tok.line,
                            start_tok.col,
                            "Recreate the needed behavior deliberately in the "
                            "workflow (a step or a repository script); do not "
                            "assume this code runs after the migrated pipeline.",
                        )
                    )
                    break

                findings.append(
                    self._make(
                        PB_GROOVY_POSTLUDE,
                        construct,
                        "This Groovy content after the pipeline block is "
                        "executable; pipebridge does not evaluate or translate "
                        "it, and calls to it from steps remain unsupported and "
                        "are reported separately.",
                        start_tok.line,
                        start_tok.col,
                        "Recreate the needed behavior deliberately in the "
                        "workflow (a step or a repository script); do not "
                        "assume this code runs after the migrated pipeline.",
                    )
                )
        finally:
            self._pos = saved_pos

        self._postlude_helper_names = helper_names
        self._invalid_postlude_helpers = invalid_helpers
        self._postlude_helper_decls = helper_decls
        if invalid_helpers:
            self._library_load_failed = True
        self._prescanned_postlude_findings = findings
        if not definitions and not helper_names:
            return None
        return LibraryVar(
            name="_jenkinsfile",
            path=caller_path,
            definitions=definitions,
        )

    # ---- surrounding Groovy --------------------------------------------

    def _scripted_finding(self, tok) -> Finding:
        return self._make(
            PB_SCRIPT,
            "scripted pipeline",
            "The file is a scripted pipeline (or arbitrary Groovy), not a "
            "declarative pipeline. Scripted pipelines are not supported and "
            "their contents were not analyzed.",
            tok.line,
            tok.col,
            "Rewrite as a declarative pipeline, or migrate manually.",
        )

    def _skip_surrounding_statement(self) -> tuple[bool, tuple[int, int] | None]:
        """Skip the rest of one prelude/postlude statement.

        Consumes tokens up to (not including) the newline or semicolon that
        closes the statement at bracket depth 0. Parentheses, braces, and
        brackets inside the statement (parameter lists, function bodies,
        closure literals, subscripts) are consumed as part of it, so a
        multi-line function definition is skipped whole. Groovy strings are
        single lexer tokens, so braces or the word ``pipeline`` inside them
        are never structural.

        Returns ``(terminated, nested_pipeline_pos)``: ``terminated`` is
        False when the file ends before the statement is closed;
        ``nested_pipeline_pos`` is the (line, col) of a ``pipeline {`` token
        sequence inside the skipped span, if any.
        """
        depth = 0
        nested_pipeline: tuple[int, int] | None = None
        while True:
            tok = self._peek()
            if tok.kind == EOF:
                return False, nested_pipeline
            if (
                tok.kind == IDENT
                and tok.value == "pipeline"
                and self._peek(1).kind == LBRACE
                and nested_pipeline is None
            ):
                nested_pipeline = (tok.line, tok.col)
            if tok.kind in (LPAREN, LBRACE, LBRACKET):
                depth += 1
                self._advance()
                continue
            if tok.kind in (RPAREN, RBRACE, RBRACKET):
                if depth == 0:
                    # A stray closer inside the surrounding content: consume
                    # it so the scan always advances; the statement still
                    # ends at the next depth-0 newline or semicolon.
                    self._advance()
                    continue
                depth -= 1
                self._advance()
                continue
            if depth == 0 and tok.kind in (NEWLINE, SEMI):
                return True, nested_pipeline
            self._advance()

    def _scan_prelude(self) -> list[Finding] | None:
        """Scan the Groovy before a top-level pipeline block.

        Recognized statement classes (documented, limited grammar): import
        statements, annotations, variable declarations, and function
        definitions. Everything they contain is skipped, never evaluated.

        Returns the buffered surrounding-Groovy findings when the scan
        reaches a top-level ``pipeline`` block. Returns None when there is
        no top-level pipeline block (scripted pipeline, or an unrecognized
        statement): self._findings then carries exactly the one PB-SCRIPT
        blocker and the buffered findings are discarded, so a scripted
        file's report is unchanged from previous releases.
        """
        self._skip_newlines()
        if self._peek().kind == EOF:
            # An empty (or comments-only) file is malformed input: there is
            # no pipeline here at all, not even a scripted one to report.
            raise MalformedPipelineError(
                "the file is empty; there is no pipeline to migrate", 1, 1
            )
        first = self._peek()
        buffered: list[Finding] = []
        nested_pipeline: tuple[int, int] | None = None
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == EOF:
                self._findings = [self._scripted_finding(first)]
                return None
            if tok.kind == IDENT and tok.value == "pipeline":
                if nested_pipeline is not None:
                    raise MalformedPipelineError(
                        "more than one 'pipeline' block occurrence was found; "
                        "which one is the declarative pipeline is ambiguous",
                        nested_pipeline[0],
                        nested_pipeline[1],
                    )
                return buffered
            recognized, shape = self._scan_prelude_statement(buffered)
            if not recognized:
                # Arbitrary Groovy: the prelude is a script. Unchanged
                # scripted classification, buffered findings discarded.
                self._findings = [self._scripted_finding(first)]
                return None
            if shape is not None and nested_pipeline is None:
                nested_pipeline = shape

    def _scan_prelude_statement(self, buffered: list[Finding]) -> tuple[bool, tuple[int, int] | None]:
        """Recognize and record one prelude statement.

        Returns ``(recognized, nested_pipeline_pos)``. A False ``recognized``
        means the statement is arbitrary Groovy outside the documented
        grammar (the caller falls back to the scripted classification).
        Recognized statements are never evaluated: their text is skipped and
        reported through a finding.
        """
        tok = self._peek()
        if tok.kind == ANNOTATION:
            self._advance()
            if tok.value == "@Library":
                parsed_lib = (
                    self._parse_eligible_library_annotation()
                    if self.library_map is not None
                    else None
                )
                if (
                    parsed_lib is not None
                    and self.library_map is not None
                    and parsed_lib[0] in self.library_map.entries
                ):
                    lib_name, lib_rev = parsed_lib
                    if lib_name in self._resolved_libraries:
                        buffered.append(
                            self._make(
                                PB_LIB_CALL,
                                "shared library annotation",
                                f"Library '{lib_name}' is declared more than once.",
                                tok.line,
                                tok.col,
                                "Declare each shared library only once.",
                            )
                        )
                        self._library_load_failed = True
                    else:
                        entry = self.library_map.entries[lib_name]
                        loaded = LoadedLibrary(
                            name=lib_name,
                            path=str(entry.path),
                            revision=lib_rev,
                            span=Span(tok.line, tok.col),
                        )
                        self._resolved_libraries[lib_name] = loaded
                        self.library_inventory.libraries.append(loaded)
                        if lib_rev is not None:
                            msg = (
                                f"Local directory '{entry.path}' was used as library "
                                f"'{lib_name}'. Annotated revision '{lib_rev}' was "
                                "not fetched or checked."
                            )
                        else:
                            msg = (
                                f"Local directory '{entry.path}' was used as library "
                                f"'{lib_name}'. Jenkins library resolution was not run."
                            )
                        buffered.append(
                            self._make(
                                PB_ASSUME_LIBRARY,
                                "shared library annotation",
                                msg,
                                tok.line,
                                tok.col,
                                "Verify the local directory matches the intended Jenkins library.",
                            )
                        )
                else:
                    # Existing stable behavior for unmapped or unsupported @Library forms.
                    buffered.append(
                        self._make(
                            PB_LIB,
                            "shared library annotation",
                            "Shared libraries are not supported by the MVP.",
                            tok.line,
                            tok.col,
                            "Inline the library steps or migrate them manually; list every "
                            "custom step used from the library.",
                        )
                    )
            else:
                buffered.append(
                    self._make(
                        PB_GROOVY_PRELUDE,
                        "annotation before the pipeline block",
                        "This annotation is Groovy that pipebridge does not "
                        "evaluate; its effect on the Jenkins runtime is not "
                        "represented in the generated workflow.",
                        tok.line,
                        tok.col,
                        "Reproduce the needed effect deliberately in the "
                        "workflow, or migrate the annotation manually.",
                    )
                )
            _, shape = self._skip_surrounding_statement()
            return True, shape
        if tok.kind == IDENT and tok.value == "import":
            return self._scan_import_statement(buffered)
        if tok.kind == IDENT:
            return self._scan_declaration_or_function(buffered)
        return False, None

    def _parse_eligible_library_annotation(self) -> tuple[str, str | None] | None:
        """Recognize ``@Library('name') _`` or ``@Library('name@rev') _``."""
        t0 = self._peek(0)
        t1 = self._peek(1)
        t2 = self._peek(2)
        t3 = self._peek(3)
        t4 = self._peek(4)
        if (
            t0.kind != LPAREN
            or t1.kind not in (STRING_SQ, STRING_DQ)
            or t2.kind != RPAREN
            or t3.kind != IDENT
            or t3.value != "_"
            or t4.kind not in (NEWLINE, SEMI, EOF)
        ):
            return None
        dec = decode_string(t1.value, t1.kind, t1.line, t1.col)
        if dec.has_interpolation or dec.value is None:
            return None
        raw = dec.value
        if "@" in raw:
            name, rev = raw.split("@", 1)
            if (
                not rev
                or any(ch.isspace() for ch in rev)
                or "'" in rev
                or '"' in rev
                or "@" in rev
            ):
                return None
        else:
            name, rev = raw, None
        if LIBRARY_NAME_RE.fullmatch(name) is None:
            return None
        return name, rev

    def _scan_import_statement(self, buffered: list[Finding]) -> tuple[bool, tuple[int, int] | None]:
        """Recognize one ``import`` statement (documented, limited grammar):

        ``import [static] a.b.Class`` — one or more dotted identifier
        segments, optionally ending in the ``.*`` wildcard, terminated by a
        newline, semicolon, or end of file. Every other form is executable
        Groovy outside the grammar (``as`` aliasing, punctuation, misplaced
        wildcards, repeated/missing dots, keyword segments, …) and is
        reported as a PB-GROOVY-PRELUDE blocker, never as an info-level
        import: an unsupported import must never leave the draft enabled.
        """
        statement_start = self._pos
        start = self._advance()  # 'import'
        is_static = False
        if self._peek().kind == IDENT and self._peek().value == "static":
            self._advance()
            is_static = True
        segments: list[str] = []
        wildcard = False
        supported = True
        tok = self._peek()
        if tok.kind != IDENT or tok.value in _IMPORT_KEYWORDS:
            supported = False
        else:
            segments.append(self._advance().value)
            while supported and self._peek().kind == DOT:
                self._advance()
                nxt = self._peek()
                if nxt.kind == IDENT and nxt.value not in _IMPORT_KEYWORDS:
                    segments.append(self._advance().value)
                elif (
                    nxt.kind == OTHER
                    and nxt.value == "*"
                    and self._peek(1).kind in (NEWLINE, SEMI, EOF)
                ):
                    # The wildcard is allowed only as the final segment.
                    self._advance()
                    wildcard = True
                    break
                else:
                    supported = False
            if supported and self._peek().kind not in (NEWLINE, SEMI, EOF):
                supported = False
        if supported:
            path = ".".join(segments + (["*"] if wildcard else []))
            if is_static:
                path = "static " + path
            buffered.append(
                self._make(
                    PB_GROOVY_IMPORT,
                    "import statement",
                    f"Import '{path}' is ordinary import syntax: it only "
                    "brings symbols into the Groovy runtime. pipebridge does "
                    "not evaluate it, and nothing about it is carried into "
                    "the generated workflow.",
                    start.line,
                    start.col,
                    "No action is needed for the import itself; references "
                    "to imported symbols in steps are reported separately.",
                )
            )
            return True, None
        # Recognized as an import statement, but outside the supported
        # grammar: executable surrounding Groovy → blocker, not info.
        preview = self._statement_preview(statement_start)
        buffered.append(
            self._make(
                PB_GROOVY_PRELUDE,
                "unsupported import statement",
                f"Import statement '{preview}' uses syntax outside the "
                "supported form ('import [static] some.package.Class', "
                "optionally ending in '.*'; 'as' aliasing, punctuation, "
                "repeated dots, and misplaced wildcards are not supported). "
                "It was not evaluated.",
                start.line,
                start.col,
                "Use the supported import form, or migrate the import "
                "manually.",
            )
        )
        _, shape = self._skip_surrounding_statement()
        return True, shape

    def _scan_declaration_or_function(self, buffered: list[Finding]) -> tuple[bool, tuple[int, int] | None]:
        """Recognize one prelude variable declaration or function definition.

        Limited grammar: zero or more modifiers (public/private/protected/
        static/final), then ``def`` or a type name, then a name; a function
        definition continues with a parameter list and body. The rest of the
        statement (any initializer, parameter list, body) is skipped and
        never evaluated: even a literal initializer is reported as a blocker
        because pipebridge does not decide that any initializer is harmless.
        """
        start = self._peek()
        while (
            self._peek().kind == IDENT
            and self._peek().value in _DECLARATION_MODIFIERS
        ):
            self._advance()
        tok = self._peek()
        if tok.kind != IDENT:
            return False, None
        if tok.value in _RESERVED_STATEMENT_KEYWORDS and tok.value != "def":
            return False, None
        self._advance()  # 'def' or a type name
        name = self._peek()
        if name.kind != IDENT:
            return False, None
        self._advance()  # variable or function name
        is_function = self._peek().kind == LPAREN
        _, shape = self._skip_surrounding_statement()
        if is_function:
            construct = "function definition before the pipeline block"
            message = (
                "This function definition is executable Groovy; pipebridge "
                "does not evaluate or translate it, and calls to it from "
                "steps remain unsupported and are reported separately."
            )
        else:
            construct = "variable declaration before the pipeline block"
            message = (
                "This variable declaration is executable Groovy that runs "
                "at Jenkins runtime before the pipeline starts; pipebridge "
                "does not evaluate it, and any value it computes is not "
                "carried into the generated workflow. Even an unused "
                "variable can have a side-effecting initializer."
            )
        buffered.append(
            self._make(
                PB_GROOVY_PRELUDE,
                construct,
                message,
                start.line,
                start.col,
                "Recreate the needed value or behavior in a workflow step "
                "or repository script, deliberately chosen by a human; do "
                "not assume it exists in the migrated workflow.",
            )
        )
        return True, shape

    def _scan_postlude(self) -> list[Finding]:
        """Scan the Groovy after the pipeline block (helper functions, …).

        When postlude statements were pre-scanned, emit findings for any
        non-helper postlude statements, any invalid/colliding postlude helper
        definitions, and any valid postlude helper definitions that were never
        reached during step translation. Otherwise run the fallback postlude
        scan (including ambiguous 'pipeline' block detection).
        """
        if self._prescanned_postlude_findings is not None:
            findings = list(self._prescanned_postlude_findings)
            for name, start_tok, construct in self._postlude_helper_decls:
                if name not in self._reached_postlude_helpers:
                    findings.append(
                        self._make(
                            PB_GROOVY_POSTLUDE,
                            construct,
                            "This Groovy content after the pipeline block is "
                            "executable; pipebridge does not evaluate or translate "
                            "it, and calls to it from steps remain unsupported and "
                            "are reported separately.",
                            start_tok.line,
                            start_tok.col,
                            "Recreate the needed behavior deliberately in the "
                            "workflow (a step or a repository script); do not "
                            "assume this code runs after the migrated pipeline.",
                        )
                    )
            self._pos = len(self._tokens) - 1
            return findings

        findings: list[Finding] = []
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == EOF:
                return findings
            if tok.kind == IDENT and tok.value == "pipeline":
                raise MalformedPipelineError(
                    "more than one 'pipeline' block occurrence was found; "
                    "which one is the declarative pipeline is ambiguous",
                    tok.line,
                    tok.col,
                )
            start = tok
            construct = self._postlude_construct()
            terminated, shape = self._skip_surrounding_statement()
            if shape is not None:
                raise MalformedPipelineError(
                    "more than one 'pipeline' block occurrence was found; "
                    "which one is the declarative pipeline is ambiguous",
                    shape[0],
                    shape[1],
                )
            if terminated:
                message = (
                    "This Groovy content after the pipeline block is "
                    "executable; pipebridge does not evaluate or translate "
                    "it, and calls to it from steps remain unsupported and "
                    "are reported separately."
                )
            else:
                message = (
                    "The Groovy content after the pipeline block is not "
                    "closed: the file ends in the middle of this statement. "
                    "It was skipped without evaluation."
                )
            findings.append(
                self._make(
                    PB_GROOVY_POSTLUDE,
                    construct,
                    message,
                    start.line,
                    start.col,
                    "Recreate the needed behavior deliberately in the "
                    "workflow (a step or a repository script); do not "
                    "assume this code runs after the migrated pipeline.",
                )
            )

    def _postlude_construct(self) -> str:
        """Label the upcoming postlude statement (no tokens consumed)."""
        tok = self._peek()
        if tok.kind == ANNOTATION:
            return "annotation after the pipeline block"
        if tok.kind == IDENT:
            is_type_or_def = tok.value == "def" or tok.value not in _RESERVED_STATEMENT_KEYWORDS
            name = self._peek(1)
            paren = self._peek(2)
            if is_type_or_def and name.kind == IDENT and paren.kind == LPAREN:
                return "function definition after the pipeline block"
        return "Groovy content after the pipeline block"

    # ---- tools source inventory (never translation or map resolution) ----

    @contextmanager
    def _tool_owner(self, name: str, span: Span, scope: str):
        self._tool_owners.append(ToolOwner(name, span, scope))
        try:
            yield
        finally:
            self._tool_owners.pop()

    def _tool_section_boundary(self) -> bool:
        """An unmistakable sibling section cannot be a tool installation call."""
        tok = self._peek()
        return (
            tok.kind == IDENT
            and tok.value in {"agent", "environment", "steps", "stages", "stage", "parallel", "matrix",
                              "when", "input", "post", "options", "parameters", "triggers"}
            and (self._peek(1).kind == LBRACE or (tok.value == "stage" and self._peek(1).kind == LPAREN))
        )

    def _skip_tool_tail(self) -> None:
        """Skip one rejected argument, keeping braced expressions opaque.

        An unmatched call may recover on a newline, but a closure is always
        skipped as a whole. Never consume the tools section's closing brace.
        """
        stack: list[str] = []
        closers = {LPAREN: RPAREN, LBRACKET: RBRACKET, LBRACE: RBRACE}
        checked_multiline = False
        while True:
            tok = self._peek()
            if tok.kind == EOF:
                return
            if tok.kind in (NEWLINE, SEMI) and not stack:
                return
            if tok.kind == RBRACE and RBRACE not in stack:
                return
            if (tok.kind in (NEWLINE, SEMI) and stack and RBRACE not in stack
                    and not checked_multiline):
                # Recover an unclosed non-braced argument only when no matching
                # delimiter remains before the section's enclosing brace.
                remaining = list(stack)
                index = self._pos + 1
                while index < len(self._tokens):
                    kind = self._tokens[index].kind
                    if kind in (RBRACE, EOF):
                        break
                    if kind in closers:
                        remaining.append(closers[kind])
                    elif remaining and kind == remaining[-1]:
                        remaining.pop()
                        if not remaining:
                            break
                    index += 1
                if remaining:
                    return
                checked_multiline = True
            if tok.kind in closers:
                stack.append(closers[tok.kind])
            elif stack and tok.kind == stack[-1]:
                stack.pop()
            self._advance()

    def _parse_tools(self, header, scope: str | None = None) -> None:
        """Consume a known Declarative tools boundary and retain blocked evidence.

        The caller already emitted PB-TOOLS and consumed the `tools` token.
        Ordinary literal arguments alone are decoded; partial string prefixes
        are not mistaken for installation names. Opaque closures are not mined.
        """
        owners = tuple(self._tool_owners)
        scope = scope or (owners[-1].scope if owners else "pipeline")
        section_span = Span(header.line, header.col)
        identity = (scope, owners)
        section_issues = []
        if identity in self._tool_sections_seen:
            section_issues.append("duplicate_section")
        self._tool_sections_seen.add(identity)
        while self._peek().kind == NEWLINE:
            self._advance()
        if self._peek().kind != LBRACE:
            section_issues.append("missing_block")
            if not self._tool_section_boundary():
                self._skip_tool_tail()
                # A detached closure is still opaque, never a second section.
                saved = self._pos
                self._skip_newlines()
                if self._peek().kind == LBRACE:
                    self._skip_balanced(LBRACE, RBRACE)
                else:
                    self._pos = saved
            self.tool_inventory.sections.append(ToolSection(
                section_span, self.source_path, scope, owners, tuple(section_issues)))
            return
        self._advance()
        count = 0
        seen_types: set[str] = set()
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF or self._tool_section_boundary():
                section_issues.append("unterminated_section")
                self._add(PB_SYNTAX, "tools section", "Unterminated tools section.",
                          header.line, header.col, "Close the tools block before sibling sections.")
                break
            issues = list(section_issues)
            if scope != "pipeline":
                issues.append("unsupported_scope")
            tool_type = tok.value if tok.kind == IDENT else None
            if tool_type != "jdk":
                issues.append("unsupported_type")
            if tool_type is not None:
                if tool_type in seen_types:
                    issues.append("duplicate_type")
                seen_types.add(tool_type)
            if tool_type is not None:
                self._advance()
            name = self._peek()
            installation = None
            name_span = None
            syntax = "unsupported"
            if tool_type is not None and name.kind in (STRING_SQ, STRING_DQ):
                name_span = Span(name.line, name.col)
                decoded = self._decode_step_string(name, "tools declaration")
                self._advance()
                if decoded is None:
                    issues.append("interpolation")
                else:
                    installation = decoded.value
                    syntax = "literal"
                    if installation == "":
                        issues.append("empty_name")
                if self._peek().kind not in (NEWLINE, SEMI, RBRACE, EOF):
                    issues.append("trailing_tokens")
                    installation = None
                    syntax = "unsupported"
                    self._skip_tool_tail()
            elif name.kind in (NEWLINE, SEMI, RBRACE, EOF):
                issues.append("missing_name")
            else:
                if name.kind in (STRING_TS, STRING_TD):
                    name_span = Span(name.line, name.col)
                    issues.append("unsupported_string")
                else:
                    issues.append("unsupported_argument")
                self._skip_tool_tail()
            self.tool_inventory.entries.append(ToolDeclaration(
                tool_type, installation, Span(tok.line, tok.col), name_span,
                section_span, self.source_path, scope, owners, syntax, tuple(issues)))
            count += 1
        if count == 0:
            section_issues.append("empty_section")
        self.tool_inventory.sections.append(ToolSection(
            section_span, self.source_path, scope, owners, tuple(section_issues)))

    # ---- grammar -------------------------------------------------------

    def _validate_required_structure(self) -> None:
        """Enforce required declarative structure (official Jenkins syntax:
        'stages' requires at least one stage; every stage requires a
        'steps' section with at least one step). Violations are malformed
        input. Skipped for pipeline-level-blocked files, whose stage bodies
        were never traversed, so structure cannot be judged."""
        pipeline = self.pipeline
        if pipeline.blocked:
            return
        if not self._saw_stages_section:
            raise MalformedPipelineError(
                "the pipeline block has no 'stages' section; declarative "
                "pipelines require one (with at least one stage)",
                pipeline.span.line,
                pipeline.span.col,
            )
        if not pipeline.stages:
            raise MalformedPipelineError(
                "the 'stages' section contains no stage; declarative "
                "pipelines require at least one stage",
                pipeline.span.line,
                pipeline.span.col,
            )
        for stage in pipeline.stages:
            if stage.is_parallel or (stage.is_matrix and stage.matrix is not None):
                sub_stages = stage.branches if stage.is_parallel else stage.matrix.stages
                sub_kind = "parallel branch" if stage.is_parallel else "matrix inner stage"
                for sub in sub_stages:
                    if sub.blocked or stage.blocked:
                        continue
                    if id(sub) not in self._stages_with_steps_section:
                        raise MalformedPipelineError(
                            f"{sub_kind} '{sub.name}' in stage '{stage.name}' "
                            "has no 'steps' section; every inner stage requires one "
                            "(with at least one step)",
                            sub.span.line,
                            sub.span.col,
                        )
                    if id(sub) not in self._stages_with_nonempty_steps:
                        raise MalformedPipelineError(
                            f"the 'steps' section of {sub_kind} '{sub.name}' "
                            f"in stage '{stage.name}' is empty; it must contain one "
                            "or more steps",
                            sub.span.line,
                            sub.span.col,
                        )
                continue
            if stage.blocked:
                # A blocked stage's remaining body was deliberately not
                # traversed (the enclosing behavior is not preserved), so
                # its structure cannot be judged: report the unsupported
                # construct instead (valid-but-unsupported, exit 2).
                continue
            if id(stage) not in self._stages_with_steps_section:
                raise MalformedPipelineError(
                    f"stage '{stage.name}' has no 'steps' section; every "
                    "stage requires one (with at least one step)",
                    stage.span.line,
                    stage.span.col,
                )
            if id(stage) not in self._stages_with_nonempty_steps:
                raise MalformedPipelineError(
                    f"the 'steps' section of stage '{stage.name}' is empty; "
                    "it must contain one or more steps",
                    stage.span.line,
                    stage.span.col,
                )

    def _parse_pipeline(self) -> None:
        start = self._advance()  # 'pipeline'
        self.pipeline = Pipeline(span=Span(start.line, start.col))
        self._skip_newlines()

        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "pipeline block",
                "Expected '{' after 'pipeline'.",
                tok.line,
                tok.col,
                "Fix the pipeline block syntax.",
            )
            self._skip_statement()
            return

        self._advance()  # '{'
        saw_stages = False
        saw_agent = False
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "pipeline block",
                    "Unterminated pipeline block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "pipeline section",
                    f"Unexpected '{tok.value or tok.kind}' in pipeline body.",
                    tok.line,
                    tok.col,
                    "Use declarative sections only (agent, environment, stages, ...).",
                )
                self._mark_pipeline_blocked()
                self._advance()
                self._skip_statement()
                continue

            name = tok.value
            if name == "agent":
                if saw_agent:
                    self._add(
                        PB_SYNTAX,
                        "agent section",
                        "Duplicate 'agent' section.",
                        tok.line,
                        tok.col,
                        "Keep a single pipeline-level agent section.",
                    )
                    self._mark_pipeline_blocked()
                    # Ambiguous runner selection: fall back to the documented
                    # ubuntu-latest skeleton rather than picking a winner.
                    self.pipeline.has_agent_any = False
                    self.pipeline.agent_span = None
                    self.pipeline.agent_label = None
                    self.pipeline.agent_label_span = None
                    self._advance()
                    self._skip_statement()
                else:
                    saw_agent = True
                    self._parse_agent(pipeline_level=True)
            elif name == "environment":
                self._advance()
                self._parse_env_block(self.pipeline.env, context="pipeline environment", scope=None)
            elif name == "stages":
                if saw_stages:
                    self._add(
                        PB_SYNTAX,
                        "stages section",
                        "Duplicate 'stages' section.",
                        tok.line,
                        tok.col,
                        "Keep a single stages section.",
                    )
                    self._mark_pipeline_blocked()
                    self._advance()
                    self._skip_statement()
                else:
                    saw_stages = True
                    self._saw_stages_section = True
                    self._advance()
                    self._parse_stages()
            elif name in ("parameters",):
                self._advance()
                start = self._pos
                self._skip_step_tail()
                from .parameters import inventory_section
                section = inventory_section(self._tokens[start:self._pos], Span(tok.line, tok.col))
                if self.parameter_sections:
                    from .parameters import ParameterSection
                    self.parameter_sections = [ParameterSection(prior.span, issue="duplicate parameters section")
                                               for prior in self.parameter_sections]
                    section = ParameterSection(section.span, issue="duplicate parameters section")
                self.parameter_sections.append(section)
                if not self.allow_parameters or section.issue:
                    self._add(
                        PB_PARAM,
                        "parameters directive",
                        "The parameters directive is not supported by the MVP; the "
                        "parameters were not migrated.",
                        tok.line,
                        tok.col,
                        "Recreate parameters as workflow_dispatch inputs deliberately.",
                    )
                    self._mark_pipeline_blocked()
            elif name in ("triggers",):
                self._add(
                    PB_TRIGGER,
                    "triggers directive",
                    "The triggers directive is not supported by the MVP.",
                    tok.line,
                    tok.col,
                    "Configure GitHub-native triggers (push, schedule, ...) deliberately.",
                )
                self._mark_pipeline_blocked()
                self._advance()
                self._skip_step_tail()
            elif name == "post" and self.allow_pipeline_post:
                self._advance()
                self._inventory_post(tok, retain_text=True)
            elif name == "post":
                self._add(
                    PB_POST,
                    "post section",
                    "Post actions are not supported by the MVP; their steps were "
                    "not extracted.",
                    tok.line,
                    tok.col,
                    "Translate post conditions to job-level steps with explicit conditions.",
                )
                self._mark_pipeline_blocked()
                self._advance()
                self._inventory_post(tok)
            elif name in ("tools",):
                self._add(
                    PB_TOOLS,
                    "tools section",
                    "The tools section is not supported by the MVP; Jenkins-managed "
                    "tool installs have no automatic equivalent.",
                    tok.line,
                    tok.col,
                    "Install the tools in the workflow (setup actions or package manager).",
                )
                self._advance()
                self._parse_tools(tok)
            elif name == "library":
                self._add(
                    PB_LIB,
                    "shared library",
                    "Shared libraries are not supported by the MVP.",
                    tok.line,
                    tok.col,
                    "Migrate the option deliberately (e.g. timeout via timeout-minutes).",
                )
                self._mark_pipeline_blocked()
                self._advance()
                self._skip_step_tail()
            elif name == "options":
                self._parse_pipeline_options(tok)
            else:
                self._add(
                    PB_SYNTAX,
                    "pipeline section",
                    f"Unknown pipeline section '{name}'.",
                    tok.line,
                    tok.col,
                    "Remove it or extend pipebridge deliberately.",
                )
                self._mark_pipeline_blocked()
                self._advance()
                self._skip_step_tail()

    def _parse_pipeline_options(self, options_tok) -> None:
        """Inspect pipeline-level ``options { ... }`` for ``parallelsAlwaysFailFast()``."""
        self._advance()  # 'options'
        start = self._block_start_index()
        pff_tok = None
        has_other_options = False
        if start is not None:
            depth = 0
            idx = start
            while idx < len(self._tokens):
                t = self._tokens[idx]
                if t.kind == LBRACE:
                    depth += 1
                elif t.kind == RBRACE:
                    depth -= 1
                    if depth == 0:
                        break
                elif depth == 1 and t.kind not in (NEWLINE, SEMI):
                    if t.kind == IDENT and t.value == "parallelsAlwaysFailFast":
                        if pff_tok is None:
                            pff_tok = t
                        nxt = idx + 1
                        if nxt < len(self._tokens) and self._tokens[nxt].kind == LPAREN:
                            p_depth = 0
                            while nxt < len(self._tokens):
                                pk = self._tokens[nxt].kind
                                if pk == LPAREN:
                                    p_depth += 1
                                elif pk == RPAREN:
                                    p_depth -= 1
                                    if p_depth == 0:
                                        idx = nxt
                                        break
                                nxt += 1
                    else:
                        has_other_options = True
                idx += 1
        else:
            has_other_options = True

        if pff_tok is not None:
            self._add(
                PB_PARALLEL_FAILFAST,
                "parallelsAlwaysFailFast option",
                "Pipeline option 'parallelsAlwaysFailFast()' enables fail-fast "
                "across parallel branches; GitHub Actions has no native fail-fast "
                "cancellation across separate heterogeneous jobs.",
                pff_tok.line,
                pff_tok.col,
                "Remove parallelsAlwaysFailFast() or implement explicit cross-job "
                "cancellation manually in GitHub Actions.",
            )
            self._parallels_always_fail_fast = True

        if pff_tok is None or has_other_options:
            self._add(
                PB_SYNTAX,
                "options directive",
                "The options directive is not supported by the MVP; it changes build behavior and was not migrated.",
                options_tok.line,
                options_tok.col,
                "Migrate the option deliberately (e.g. timeout via timeout-minutes).",
            )
            self._mark_pipeline_blocked()

        self._skip_step_tail()

    def _parse_agent(self, pipeline_level: bool, branch_level: bool = False) -> None:
        tok = self._advance()  # 'agent'
        self._skip_newlines()
        nxt = self._peek()
        target_stage = None if pipeline_level else self._current_stage

        def block(
            message: str,
            *,
            code: str = PB_AGENT,
            at=None,
            suggestion: str = (
                "Choose the runner deliberately (runs-on) and document "
                "tool/network needs."
            ),
        ) -> None:
            if pipeline_level:
                self._mark_pipeline_blocked()
            else:
                self._mark_stage_blocked(target_stage)
            where = at or tok
            self._add(
                code,
                "agent declaration",
                message,
                where.line,
                where.col,
                suggestion,
            )

        if nxt.kind == IDENT and nxt.value == "any":
            self._advance()
            if pipeline_level:
                self.pipeline.has_agent_any = True
                self.pipeline.agent_span = Span(tok.line, tok.col)
            elif branch_level and target_stage is not None:
                target_stage.has_agent_any = True
                target_stage.agent_span = Span(tok.line, tok.col)
            return
        if nxt.kind == IDENT and nxt.value == "none":
            self._advance()
            block(
                "'agent none' requires per-stage agents, which are not supported "
                "by the MVP."
            )
            return
        if nxt.kind == LBRACE:
            if not pipeline_level and not branch_level:
                block(
                    "Custom agents (label, node, docker, dockerfile, kubernetes) are "
                    "not supported by the MVP; the agent configuration was not analyzed."
                )
                self._skip_balanced(LBRACE, RBRACE)
                return
            self._parse_pipeline_agent_block(tok, target_stage=target_stage)
            return
        self._add(
            PB_SYNTAX,
            "agent declaration",
            "Could not parse the agent declaration.",
            nxt.line,
            nxt.col,
            "Use 'agent any' or 'agent { label '<literal>' }', or report this "
            "pipeline as requiring manual migration.",
        )
        if pipeline_level:
            self._mark_pipeline_blocked()
        else:
            self._mark_stage_blocked(target_stage)
        self._skip_statement()

    def _parse_pipeline_agent_block(self, agent_tok, target_stage: Stage | None = None) -> None:
        """Parse one pipeline-level or parallel-branch ``agent { ... }`` block.

        Only a single ``label '<literal>'`` statement is accepted. Every other
        shape stays a ``PB-AGENT`` blocker. An interpolated label is also
        diagnosed with ``PB-INTERP`` at the interpolation, because D2 requires
        diagnostics even when translation is ineligible; it is never mapped.
        """
        self._advance()  # '{'
        self._skip_newlines()
        stmt = self._peek()

        unsupported = (
            "Only a pipeline-level 'agent { label '<literal>' }' block is "
            "supported by the MVP; this agent configuration was not analyzed."
            if target_stage is None
            else "Only 'agent any' or 'agent { label '<literal>' }' is supported on "
            "a parallel branch; this agent configuration was not analyzed."
        )

        def reject(message: str) -> None:
            if target_stage is None:
                self._mark_pipeline_blocked()
            else:
                self._mark_stage_blocked(target_stage)
            self._add(
                PB_AGENT,
                "agent declaration",
                message,
                agent_tok.line,
                agent_tok.col,
                "Use a literal label identifying an existing self-hosted runner, "
                "or choose the runner deliberately (runs-on).",
            )

        if stmt.kind != IDENT or stmt.value != "label":
            reject(unsupported)
            self._skip_rest_of_block()
            return

        self._advance()  # 'label'
        self._skip_newlines()
        value_tok = self._peek()
        if value_tok.kind not in (STRING_SQ, STRING_DQ):
            # Triple-quoted strings and the label('x') call form are outside
            # the documented single-quoted/double-quoted literal grammar.
            reject(unsupported)
            self._skip_rest_of_block()
            return

        self._advance()
        decoded = decode_string(
            value_tok.value, value_tok.kind, value_tok.line, value_tok.col
        )
        if decoded.has_interpolation:
            for interp in decoded.interpolations:
                self._add(
                    PB_INTERP,
                    "Groovy interpolated string in agent label",
                    f"Groovy would substitute '{interp.text}' in the agent label "
                    "at pipeline runtime; pipebridge only maps literal labels.",
                    interp.line,
                    interp.col,
                    "Use a literal label or choose the runner deliberately (runs-on).",
                )
            reject("The agent label is a dynamic Groovy string; it was not mapped.")
            self._skip_rest_of_block()
            return

        self._skip_newlines()
        if self._peek().kind != RBRACE:
            reject(unsupported)  # extra directive(s) in the block
            self._skip_rest_of_block()
            return
        self._advance()  # '}'

        value = decoded.value or ""
        # fullmatch, not match: `$` also matches before a trailing newline,
        # so a decoded "nodejs\n" would otherwise pass the bounded grammar.
        if not _LABEL_RE.fullmatch(value):
            reject(
                f"Agent label '{value}' is outside the supported label grammar "
                "(letters, digits, '_', '.', and '-' only; 1-64 characters)."
            )
            return
        if value.lower() == "self-hosted":
            reject(
                f"Agent label '{value}' is the reserved GitHub label "
                "'self-hosted', compared case-insensitively; it was not mapped."
            )
            return

        if target_stage is None:
            self.pipeline.agent_label = value
            self.pipeline.agent_label_span = Span(agent_tok.line, agent_tok.col)
        else:
            target_stage.agent_label = value
            target_stage.agent_label_span = Span(agent_tok.line, agent_tok.col)

    def _parse_env_block(self, target: list[EnvVar], context: str, scope: "Stage | None" = None) -> None:
        """Translate an environment block into recorded EnvVar entries."""
        self._env_block(target, context, scope)

    def _env_block(self, target: list[EnvVar] | None, context: str, scope: "Stage | None" = None) -> None:
        """Walk one environment block body, translating or diagnosing it.

        ``target`` selects the mode. With a list, values are recorded and an
        unrepresentable value blocks the enclosing scope. With ``None`` nothing
        is recorded and no scope is blocked, and findings are scoped to the
        enclosing stage. Both modes share this single walk; only the finding
        text that is mode-specific differs, and it stays byte-identical to what
        each mode reported before the merge (reports are a documented contract).
        """
        read_only = target is None
        add = self._add_scoped if read_only else self._add
        if self._peek().kind != LBRACE:
            tok = self._peek()
            add(
                PB_SYNTAX,
                context,
                "Expected '{' after 'environment'.",
                tok.line,
                tok.col,
                "Fix the environment block syntax.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        # Diagnostic mode records no entries, so the duplicate check starts
        # empty; names are still tracked for the rest of this block.
        seen_names: set[str] = set() if target is None else {v.name for v in target}
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                add(
                    PB_SYNTAX,
                    context,
                    "Unterminated environment block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind != IDENT:
                add(
                    PB_SYNTAX,
                    context,
                    f"Unexpected '{tok.value or tok.kind}' in environment block.",
                    tok.line,
                    tok.col,
                    "Use NAME = 'value' entries only.",
                )
                self._advance()
                self._skip_statement()
                continue
            name_tok = self._advance()
            eq = self._peek()
            if eq.kind != EQUALS:
                add(
                    PB_SYNTAX,
                    context,
                    f"Expected '=' after environment variable '{name_tok.value}'.",
                    eq.line,
                    eq.col,
                    "Use NAME = 'value' entries only.",
                )
                self._skip_statement()
                continue
            self._advance()  # '='
            self.tool_inventory.environment.append(ToolEnvironmentEvidence(
                name_tok.value, "environment", Span(name_tok.line, name_tok.col),
                self.source_path, tuple(self._tool_owners),
            ))
            if name_tok.value.upper().startswith("PIPEBRIDGE_"):
                add(
                    PB_ENVVAL,
                    context,
                    f"Environment variable '{name_tok.value}' uses reserved internal "
                    "prefix 'PIPEBRIDGE_'.",
                    name_tok.line,
                    name_tok.col,
                    "Rename the variable so it does not use the reserved PIPEBRIDGE_ prefix.",
                )
                if not read_only:
                    self._mark_env_scope_blocked(scope)
                self._skip_statement()
                continue
            if name_tok.value in seen_names:
                add(
                    PB_SYNTAX,
                    context,
                    f"Duplicate environment variable '{name_tok.value}' in {context}.",
                    name_tok.line,
                    name_tok.col,
                    "Declare each environment variable name at most once per environment block.",
                )
                if not read_only:
                    self._mark_env_scope_blocked(scope)
                self._skip_statement()
                continue
            seen_names.add(name_tok.value)
            self._env_value(target, name_tok, context, scope)

    def _mark_env_scope_blocked(self, scope: "Stage | None") -> None:
        if scope is None:
            self._mark_pipeline_blocked()
        else:
            self._mark_stage_blocked(scope)

    def _env_value(self, target: list[EnvVar] | None, name_tok, context: str, scope: "Stage | None") -> None:
        """Read one environment value; see ``_env_block`` for the two modes."""
        read_only = target is None
        add = self._add_scoped if read_only else self._add
        tok = self._peek()
        if tok.kind in STRING_KINDS:
            self._advance()
            decoded = decode_string(tok.value, tok.kind, tok.line, tok.col)
            if decoded.has_interpolation:
                interp = decoded.interpolations[0]
                add(
                    PB_INTERP,
                    (
                        f"Groovy interpolated string in environment variable "
                        f"'{name_tok.value}'"
                        if read_only
                        else f"Groovy interpolated string in {context}"
                    ),
                    f"Environment variable '{name_tok.value}' uses interpolation "
                    f"('{interp.text}'); its runtime value is dynamic.",
                    interp.line,
                    interp.col,
                    (
                        "Compute the value in a workflow step deliberately."
                        if read_only
                        else "Compute the value in a workflow step or use a GitHub "
                        "Actions expression, deliberately."
                    ),
                )
                if not read_only:
                    self._mark_env_scope_blocked(scope)
                return
            if target is not None:
                target.append(
                    EnvVar(
                        name_tok.value,
                        decoded.value,
                        Span(tok.line, tok.col),
                        dollar_spans=tuple(decoded.dollar_spans),
                    )
                )
            return
        if tok.kind == NUMBER:
            # Jenkins stringifies numeric environment values: meaning preserved.
            self._advance()
            if target is not None:
                target.append(EnvVar(name_tok.value, tok.value, Span(tok.line, tok.col)))
            return
        if tok.kind == IDENT and tok.value in ("true", "false"):
            self._advance()
            if target is not None:
                target.append(EnvVar(name_tok.value, tok.value, Span(tok.line, tok.col)))
            return
        if tok.kind == IDENT and tok.value == "credentials" and self._peek(1).kind == LPAREN:
            add(
                PB_CRED,
                "credentials() in environment block",
                f"Environment variable '{name_tok.value}' binds a Jenkins credential; "
                "credentials are not migrated automatically.",
                tok.line,
                tok.col,
                (
                    "Create a GitHub Actions secret and reference it explicitly."
                    if read_only
                    else "Create a GitHub Actions secret and reference it explicitly "
                    "(secrets.<NAME>)."
                ),
            )
            self._advance()  # 'credentials'
            self._skip_balanced(LPAREN, RPAREN)
            if not read_only:
                self._mark_env_scope_blocked(scope)
            return
        add(
            PB_ENVVAL,
            f"non-literal environment value for '{name_tok.value}'",
            "Environment values must be literals (string, number, true/false) in "
            "the supported subset.",
            tok.line,
            tok.col,
            (
                "Replace with a literal value or compute it in a step."
                if read_only
                else "Replace with a literal value or compute it in a workflow step, "
                "deliberately."
            ),
        )
        if not read_only:
            self._mark_env_scope_blocked(scope)
        self._skip_statement()

    def _parse_stages(self) -> None:
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "stages section",
                "Expected '{' after 'stages'.",
                tok.line,
                tok.col,
                "Fix the stages block syntax.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "stages section",
                    "Unterminated stages block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind == IDENT and tok.value == "stage":
                header = self._advance()
                self._parse_stage(header)
                continue
            self._add(
                PB_SYNTAX,
                "stages section",
                f"Unexpected '{tok.value or tok.kind}' in stages block; only "
                "stage directives are supported.",
                tok.line,
                tok.col,
                "Move the construct into a stage's steps or migrate manually.",
            )
            self.pipeline.blocked = True
            self._advance()
            self._skip_statement()

    def _parse_stage(self, header) -> None:
        # The caller has consumed the 'stage' token (passed as `header`);
        # here we parse ( name ) { body }.
        self._skip_newlines()
        if self._peek().kind != LPAREN:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "stage directive",
                "Expected '(' after 'stage'.",
                tok.line,
                tok.col,
                "Use stage('Name') { ... }.",
            )
            self._skip_statement()
            return
        self._advance()  # '('
        name_tok = self._peek()
        stage_name: str | None = None
        # Bound for every path: a non-literal stage name is reported below and
        # must still reach the Stage construction (with no dollar spans).
        decoded: Decoded | None = None
        if name_tok.kind in STRING_KINDS:
            self._advance()
            decoded = decode_string(name_tok.value, name_tok.kind, name_tok.line, name_tok.col)
            if decoded.has_interpolation:
                interp = decoded.interpolations[0]
                self._add(
                    PB_INTERP,
                    "Groovy interpolated stage name",
                    f"Stage name uses interpolation ('{interp.text}').",
                    interp.line,
                    interp.col,
                    "Use a literal stage name.",
                )
            else:
                stage_name = decoded.value
        else:
            self._add(
                PB_SYNTAX,
                "stage directive",
                "Stage name must be a string literal.",
                name_tok.line,
                name_tok.col,
                "Use stage('Name') { ... }.",
            )
            # Consume the offending name so ')' still closes the call and the
            # body is traversed under the placeholder name. A closer or line
            # break already ends the argument list: leave it to the checks
            # below rather than eating the ')' or the next statement.
            if name_tok.kind not in (RPAREN, RBRACE, NEWLINE, SEMI, EOF):
                self._advance()
        if self._peek().kind == RPAREN:
            self._advance()
        else:
            self._add(
                PB_SYNTAX,
                "stage directive",
                "Expected ')' after the stage name.",
                self._peek().line,
                self._peek().col,
                "Use stage('Name') { ... }.",
            )
        self._skip_newlines()

        stage = Stage(
            name=stage_name if stage_name is not None else "<unparsed stage>",
            span=Span(header.line, header.col),
            dollar_spans=tuple(decoded.dollar_spans) if decoded is not None and not decoded.has_interpolation else (),
        )
        self.pipeline.stages.append(stage)

        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "stage directive",
                "Expected '{' to open the stage body.",
                tok.line,
                tok.col,
                "Use stage('Name') { ... }.",
            )
            self._skip_statement()
            return

        with self._tool_owner(stage.name, stage.span, "stage"):
            if self.pipeline.blocked:
                # Non-tools pipeline blockers retain diagnostic-only evidence.
                self._advance()  # '{'
                self._diagnose_stage_body(stage.name)
                return
            start = len(self.input_approvals)
            self._parse_stage_body(stage)
            approvals = self.input_approvals[start:]
            issue = None
            if len(approvals) > 1:
                issue = "duplicate input directive"
            elif stage.is_parallel or stage.is_matrix or stage.when is not None:
                issue = "input requires a standalone sequential stage without when"
            if issue:
                self.input_approvals[start:] = [replace(item, issue=issue) for item in approvals]

    def _parse_stage_body(self, stage: Stage) -> None:
        self._current_stage = stage
        self._advance()  # '{'
        saw_agent_tok = None
        saw_failfast_tok = None
        failfast_true_tok = None
        saw_steps_tok = None
        saw_parallel_tok = None
        saw_matrix_tok = None
        saw_when_tok = None
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                stage.end_line = tok.line
                stage.end_col = tok.col
                self._advance()
                if saw_failfast_tok is not None and not stage.is_parallel and not stage.is_matrix and not stage.blocked:
                    self._add(
                        PB_SYNTAX,
                        "failFast directive",
                        f"Stage '{stage.name}' specifies failFast without a parallel or matrix section.",
                        saw_failfast_tok.line,
                        saw_failfast_tok.col,
                        "Use failFast only on a stage containing a parallel or matrix block.",
                    )
                    self._mark_stage_blocked(stage)
                if stage.is_matrix and stage.matrix is not None:
                    stage.matrix.fail_fast = bool(stage.fail_fast)
                elif not stage.is_matrix and not stage.is_parallel:
                    if stage.agent_label is not None and not stage.blocked:
                        span = stage.agent_label_span or saw_agent_tok
                        self._add(
                            PB_AGENT,
                            "agent declaration",
                            "Custom agents (label, node, docker, dockerfile, kubernetes) are "
                            "not supported by the MVP; the agent configuration was not analyzed.",
                            span.line,
                            span.col,
                            "Choose the runner deliberately (runs-on) and document tool/network needs.",
                        )
                        self._mark_stage_blocked(stage)
                    stage.agent_label = None
                    stage.has_agent_any = False
                if stage.when is not None and saw_when_tok is not None:
                    if stage.is_parallel or stage.is_matrix:
                        kind_label = "parallel" if stage.is_parallel else "matrix"
                        self._add(
                            PB_WHEN,
                            "when condition",
                            f"Stage '{stage.name}' has a `when` condition on an enclosing {kind_label} "
                            "stage; conditional execution on enclosing fan-out stages is not supported.",
                            saw_when_tok.line,
                            saw_when_tok.col,
                            f"Move the `when` condition into individual {kind_label} inner stages.",
                        )
                        stage.when = None
                        self._mark_stage_blocked(stage)
                return
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "stage block",
                    "Unterminated stage block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "stage section",
                    f"Unexpected '{tok.value or tok.kind}' in stage body.",
                    tok.line,
                    tok.col,
                    "Use stage sections only (agent, environment, steps, ...).",
                )
                self._mark_stage_blocked(stage)
                break
            name = tok.value
            if name == "agent":
                saw_agent_tok = tok
                if stage.is_parallel:
                    self._advance()
                    self._add(
                        PB_AGENT,
                        "agent declaration",
                        f"Stage '{stage.name}' declares an agent on a parallel parent "
                        "stage; place agent declarations on individual parallel "
                        "branches or at the pipeline level.",
                        tok.line,
                        tok.col,
                        "Move the agent directive onto the parallel branch stages.",
                    )
                    self._mark_stage_blocked(stage)
                    self._skip_opaque_body()
                else:
                    self._parse_agent(pipeline_level=False, branch_level=True)
            elif name == "environment":
                self._advance()
                self._parse_env_block(stage.env, context=f"stage '{stage.name}' environment", scope=stage)
                if stage.is_parallel:
                    for b in stage.branches:
                        b.parent_env = list(stage.env)
                elif stage.is_matrix and stage.matrix is not None:
                    for inner in stage.matrix.stages:
                        inner.parent_env = list(stage.env)
            elif name == "failFast":
                if saw_failfast_tok is not None:
                    self._add(
                        PB_SYNTAX,
                        "failFast directive",
                        f"Duplicate 'failFast' directive in stage '{stage.name}'.",
                        tok.line,
                        tok.col,
                        "Keep at most one failFast directive per parallel stage.",
                    )
                    self._mark_stage_blocked(stage)
                    self._advance()
                    self._skip_statement()
                else:
                    saw_failfast_tok = tok
                    ff_true = self._parse_fail_fast(stage, tok)
                    if ff_true is not None:
                        failfast_true_tok = ff_true
            elif name == "steps":
                saw_steps_tok = tok
                self._advance()
                if stage.is_parallel or stage.is_matrix:
                    kind_label = "parallel" if stage.is_parallel else "matrix"
                    self._add(
                        PB_SYNTAX,
                        "steps section",
                        f"Stage '{stage.name}' combines '{kind_label}' and 'steps' in the same stage.",
                        tok.line,
                        tok.col,
                        f"Place steps inside each {kind_label} inner stage.",
                    )
                    self._mark_stage_blocked(stage)
                    self._skip_opaque_body()
                else:
                    self._parse_steps(stage)
            elif name == "when":
                saw_when_tok = self._handle_stage_when_section(stage, f"Stage '{stage.name}'", tok, saw_when_tok)
            elif name == "input":
                self._advance()
                self._inventory_input(tok, stage)
                if self.reviewed_input == Span(tok.line, tok.col) and self.input_approvals[-1].issue is None:
                    continue
                self._add(
                    PB_INPUT,
                    "input approval gate",
                    f"Stage '{stage.name}' waits for interactive approval; no "
                    "workflow_dispatch equivalent exists.",
                    tok.line,
                    tok.col,
                    "Use a GitHub environment with required reviewers and attach the "
                    "deploy steps to a deployment job.",
                )
                self._mark_stage_blocked(stage)
            elif name == "parallel":
                if saw_parallel_tok is not None:
                    self._add(
                        PB_SYNTAX,
                        "parallel section",
                        f"Duplicate 'parallel' section in stage '{stage.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single parallel section per stage.",
                    )
                    self._mark_stage_blocked(stage)
                    self._advance()
                    self._skip_opaque_body()
                elif saw_steps_tok is not None or stage.is_matrix:
                    other = "steps" if saw_steps_tok is not None else "matrix"
                    self._add(
                        PB_SYNTAX,
                        "parallel section",
                        f"Stage '{stage.name}' combines '{other}' and 'parallel' in the same stage.",
                        tok.line,
                        tok.col,
                        "Keep 'parallel' and 'steps'/'matrix' in separate stages.",
                    )
                    self._mark_stage_blocked(stage)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_parallel_tok = tok
                    if saw_agent_tok is not None:
                        self._add(
                            PB_AGENT,
                            "agent declaration",
                            f"Stage '{stage.name}' declares an agent on a parallel parent "
                            "stage; place agent declarations on individual parallel "
                            "branches or at the pipeline level.",
                            saw_agent_tok.line,
                            saw_agent_tok.col,
                            "Move the agent directive onto the parallel branch stages.",
                        )
                        self._mark_stage_blocked(stage)
                    self._parse_parallel(stage, tok, failfast_true_tok=failfast_true_tok)
                    if not stage.is_parallel and stage.blocked:
                        self._diagnose_stage_remainder(stage.name)
                        return
            elif name == "matrix":
                if saw_matrix_tok is not None:
                    self._add(
                        PB_SYNTAX,
                        "matrix section",
                        f"Duplicate 'matrix' section in stage '{stage.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single matrix section per stage.",
                    )
                    self._mark_stage_blocked(stage)
                    self._advance()
                    self._skip_opaque_body()
                elif saw_steps_tok is not None or stage.is_parallel:
                    other = "steps" if saw_steps_tok is not None else "parallel"
                    self._add(
                        PB_SYNTAX,
                        "matrix section",
                        f"Stage '{stage.name}' combines '{other}' and 'matrix' in the same stage.",
                        tok.line,
                        tok.col,
                        "Keep 'matrix' in its own stage without 'steps' or 'parallel'.",
                    )
                    self._mark_stage_blocked(stage)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_matrix_tok = tok
                    self._parse_matrix(stage, tok)
            elif name == "stages":
                self._add(
                    PB_SYNTAX,
                    "nested stages",
                    f"Stage '{stage.name}' contains nested stages, which are "
                    "not supported by the MVP.",
                    tok.line,
                    tok.col,
                    "Migrate the construct deliberately (see documentation).",
                )
                self._mark_stage_blocked(stage)
                self._advance()
                self._diagnose_triggered(stage.name, "stages")
                self._diagnose_stage_remainder(stage.name)
                return
            elif name == "post" and self.allow_stage_post:
                self._advance()
                self._inventory_post(tok, stage.span, retain_text=True)
            elif name in ("post", "options", "tools"):
                label = {
                    "post": "post section",
                    "options": "options directive",
                    "tools": "tools section",
                }[name]
                code = {
                    "post": PB_POST,
                    "options": PB_SYNTAX,
                    "tools": PB_TOOLS,
                }[name]
                message = {
                    "post": f"Stage '{stage.name}' has a post section; post "
                    "conditions are not supported by the MVP and the stage was "
                    "not translated.",
                    "options": f"Stage '{stage.name}' has an options directive; it "
                    "changes stage behavior and is not supported by the MVP.",
                    "tools": f"Stage '{stage.name}' has a tools section; tool "
                    "installs are not supported by the MVP.",
                }[name]
                self._add(
                    code,
                    label,
                    message,
                    tok.line,
                    tok.col,
                    "Migrate the construct deliberately (see documentation).",
                )
                if name != "tools":
                    self._mark_stage_blocked(stage)
                self._advance()
                if name == "tools":
                    self._parse_tools(tok)
                elif name == "post":
                    self._inventory_post(tok, stage.span)
                else:
                    self._skip_step_tail()
            else:
                self._add(
                    PB_SYNTAX,
                    "stage section",
                    f"Unknown stage section '{name}'; the enclosing stage was not "
                    "translated.",
                    tok.line,
                    tok.col,
                    "Move it into steps or migrate manually.",
                )
                self._mark_stage_blocked(stage)
                self._advance()
                self._skip_step_tail()

            if stage.blocked and (stage.is_parallel or failfast_true_tok is None):
                # Translation stops here. Diagnose siblings, including any
                # duplicate input after a directly encountered approval.
                owner = stage if self.input_approvals and self.input_approvals[-1].owner == stage.span else None
                self._diagnose_stage_body(stage.name, approval_owner=owner)
                return

    def _inventory_input(self, tok, stage: Stage, *, diagnostic: bool = False) -> None:
        from .inputinventory import inspect_approval

        start = self._pos
        if diagnostic:
            self._skip_opaque_body()
        else:
            self._skip_step_tail()
        self.input_approvals.append(inspect_approval(
            self._tokens[start:self._pos], stage, Span(tok.line, tok.col),
        ))

    def _inventory_post(self, tok, owner: Span | None = None, *, retain_text: bool = False) -> None:
        from .postactions import PostSection, inventory_section
        start = self._pos
        self._skip_step_tail()
        section = inventory_section(self._tokens[start:self._pos], Span(tok.line, tok.col), owner,
                                    retain_text=retain_text)
        if any(prior.owner == owner for prior in self.post_sections):
            self.post_sections = [
                PostSection(prior.span, prior.owner, issue="duplicate post section")
                if prior.owner == owner else prior for prior in self.post_sections
            ]
            section = PostSection(section.span, owner, issue="duplicate post section")
        self.post_sections.append(section)

    def _parse_fail_fast(self, stage: Stage, tok):
        """Parse ``failFast true|false`` inside a stage body.

        Returns the token when ``failFast true`` was parsed (so the parallel
        parser can keep building the disabled branch job graph before marking
        branches blocked).
        """
        self._advance()  # 'failFast'
        val_tok = self._peek()
        if val_tok.kind == IDENT and val_tok.value == "false":
            self._advance()
            stage.fail_fast = False
            if stage.matrix is not None:
                stage.matrix.fail_fast = False
            return None
        if val_tok.kind == IDENT and val_tok.value == "true":
            self._advance()
            stage.fail_fast = True
            if stage.matrix is not None:
                stage.matrix.fail_fast = True
            if stage.is_parallel:
                self._emit_parallel_failfast(stage, tok)
                self._mark_stage_blocked(stage)
            return tok
        if val_tok.kind in STRING_KINDS:
            self._advance()
            dec = decode_string(val_tok.value, val_tok.kind, val_tok.line, val_tok.col)
            if dec.has_interpolation:
                interp = dec.interpolations[0]
                self._add(
                    PB_INTERP,
                    "Groovy interpolated string in failFast",
                    f"Stage '{stage.name}' uses interpolation ('{interp.text}') in failFast.",
                    interp.line,
                    interp.col,
                    "Use literal 'failFast false' or omit failFast.",
                )
                self._mark_stage_blocked(stage)
                return None
        self._add(
            PB_SYNTAX,
            "failFast directive",
            f"Stage '{stage.name}' has an invalid failFast value; only literal "
            "'failFast false' is supported.",
            val_tok.line,
            val_tok.col,
            "Use 'failFast false' or omit failFast.",
        )
        self._mark_stage_blocked(stage)
        self._skip_statement()
        return None

    def _handle_stage_when_section(self, target_stage: Stage, scope_label: str, tok, saw_when_tok):
        """Parse or diagnose a ``when { ... }`` section on a stage."""
        if saw_when_tok is not None:
            self._add(
                PB_WHEN,
                "when condition",
                f"Duplicate 'when' section in {scope_label}.",
                tok.line,
                tok.col,
                "Keep at most one `when` section per stage.",
            )
            self._mark_stage_blocked(target_stage)
            self._advance()
            self._skip_step_tail()
            return saw_when_tok
        parsed_when, when_ok = self._parse_when_block(scope_label)
        if not when_ok:
            self._mark_stage_blocked(target_stage)
        else:
            target_stage.when = parsed_when
        return tok

    def _skip_when_env_tail(self, has_paren: bool) -> None:
        """Advance past the remainder of a malformed ``environment`` condition."""
        if has_paren:
            depth = 1
            while self._peek().kind != EOF and depth > 0:
                t = self._advance()
                if t.kind == LPAREN:
                    depth += 1
                elif t.kind == RPAREN:
                    depth -= 1
        else:
            self._skip_statement()

    def _skip_when_item(self) -> None:
        """Skip one ``when`` condition item (block, parenthesized call, or statement)."""
        if self._peek().kind == IDENT:
            self._advance()
        self._skip_newlines()
        nxt = self._peek().kind
        if nxt == LBRACE:
            self._skip_opaque_body()
        elif nxt == LPAREN:
            self._advance()
            self._skip_when_env_tail(True)
        else:
            self._skip_statement()

    def _parse_when_block(self, scope_label: str) -> tuple[WhenCondition | None, bool]:
        """Parse ``when { condition+ }`` and return ``(ast, ok)``."""
        when_tok = self._peek()
        self._advance()  # 'when'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_WHEN,
                "when condition",
                f"Expected '{{' after 'when' in {scope_label}.",
                tok.line,
                tok.col,
                "Use `when { environment name: 'NAME', value: 'VALUE' }`.",
            )
            self._skip_statement()
            return None, False
        self._advance()  # '{'
        conditions: list[WhenCondition] = []
        ok = True
        while True:
            while self._peek().kind in (NEWLINE, SEMI):
                self._advance()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_WHEN,
                    "when condition",
                    f"Unterminated `when` block in {scope_label}.",
                    tok.line,
                    tok.col,
                    "Add the missing '}' to close the `when` block.",
                )
                return None, False
            cond, cond_ok = self._parse_when_condition(depth=1)
            if not cond_ok:
                ok = False
            elif cond is not None:
                conditions.append(cond)
        if not conditions and ok:
            self._add(
                PB_WHEN,
                "when condition",
                f"Empty `when` block in {scope_label}; declare at least one condition.",
                when_tok.line,
                when_tok.col,
                "Add at least one supported condition inside `when { ... }`.",
            )
            return None, False
        if not ok:
            return None, False
        if len(conditions) == 1:
            result: WhenCondition = conditions[0]
        else:
            result = WhenAllOf(
                conditions=tuple(conditions),
                span=Span(when_tok.line, when_tok.col),
            )
        bound_err = validate_when_execution_bounds(result)
        if bound_err is not None:
            self._add(
                PB_WHEN,
                "when condition",
                bound_err,
                when_tok.line,
                when_tok.col,
                f"Reduce `when` condition depth (<= {MAX_WHEN_AST_DEPTH}), node count, or literal size.",
            )
            return None, False
        return result, True

    def _parse_when_condition(self, *, depth: int) -> tuple[WhenCondition | None, bool]:
        """Parse one ``when`` condition node at 1-based ``depth`` (max ``_MAX_WHEN_DEPTH``)."""
        tok = self._peek()
        if depth > _MAX_WHEN_DEPTH:
            self._add(
                PB_WHEN,
                "when condition",
                f"`when` condition nesting exceeds maximum depth of {_MAX_WHEN_DEPTH}.",
                tok.line,
                tok.col,
                f"Reduce `when` condition nesting to at most {_MAX_WHEN_DEPTH} levels.",
            )
            self._skip_when_item()
            return None, False
        if tok.kind != IDENT:
            self._add(
                PB_WHEN,
                "when condition",
                f"Unexpected '{tok.value or tok.kind}' in `when` block.",
                tok.line,
                tok.col,
                "Use supported `when` conditions (`environment`, `allOf`, `anyOf`, `not`).",
            )
            self._skip_statement()
            return None, False

        name = tok.value
        if name == "environment":
            return self._parse_when_env()
        if name in ("allOf", "anyOf", "not"):
            self._advance()
            self._skip_newlines()
            if self._peek().kind != LBRACE:
                bad = self._peek()
                self._add(
                    PB_WHEN,
                    "when condition",
                    f"Expected '{{' after '{name}' in `when` block.",
                    bad.line,
                    bad.col,
                    f"Use `{name} {{ ... }}`.",
                )
                self._skip_statement()
                return None, False
            self._advance()  # '{'
            children: list[WhenCondition] = []
            ok = True
            while True:
                while self._peek().kind in (NEWLINE, SEMI):
                    self._advance()
                cur = self._peek()
                if cur.kind == RBRACE:
                    self._advance()
                    break
                if cur.kind == EOF:
                    self._add(
                        PB_WHEN,
                        "when condition",
                        f"Unterminated `{name}` block in `when`.",
                        cur.line,
                        cur.col,
                        f"Add the missing '}}' to close `{name}`.",
                    )
                    return None, False
                child, child_ok = self._parse_when_condition(depth=depth + 1)
                if not child_ok:
                    ok = False
                elif child is not None:
                    children.append(child)
            if not ok:
                return None, False
            if name in ("allOf", "anyOf") and not children:
                self._add(
                    PB_WHEN,
                    "when condition",
                    f"`{name}` requires at least one nested condition.",
                    tok.line,
                    tok.col,
                    f"Add one or more conditions inside `{name} {{ ... }}`.",
                )
                return None, False
            if name == "not" and len(children) != 1:
                self._add(
                    PB_WHEN,
                    "when condition",
                    f"`not` requires exactly one nested condition (got {len(children)}).",
                    tok.line,
                    tok.col,
                    "Keep a single condition inside `not { ... }`.",
                )
                return None, False
            span = Span(tok.line, tok.col)
            if name == "allOf":
                return WhenAllOf(conditions=tuple(children), span=span), True
            if name == "anyOf":
                return WhenAnyOf(conditions=tuple(children), span=span), True
            return WhenNot(condition=children[0], span=span), True

        self._add(
            PB_WHEN,
            "when condition",
            f"Unsupported `when` condition or directive '{name}'.",
            tok.line,
            tok.col,
            "Translate this condition manually or use `environment` with `allOf`/`anyOf`/`not`.",
        )
        self._advance()
        self._skip_step_tail()
        return None, False

    def _parse_when_env(self) -> tuple[WhenCondition | None, bool]:
        """Parse ``environment [ ( ] name: '...', value: '...' [ ) ]`` (either field order)."""
        env_tok = self._peek()
        self._advance()  # 'environment'
        has_paren = False
        if self._peek().kind == LPAREN:
            has_paren = True
            self._advance()

        parsed: dict[str, str] = {}
        while True:
            if has_paren:
                self._skip_newlines()
            key_tok = self._peek()
            if key_tok.kind != IDENT:
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    f"Expected 'name' or 'value' argument in `environment` condition (got '{key_tok.value or key_tok.kind}').",
                    key_tok.line,
                    key_tok.col,
                    "Use `environment name: 'NAME', value: 'VALUE'`.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            key = key_tok.value
            if key not in ("name", "value"):
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    f"Unknown argument '{key}' in `when` `environment` condition; expected 'name' and 'value'.",
                    key_tok.line,
                    key_tok.col,
                    "Use `environment name: 'NAME', value: 'VALUE'`.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            if key in parsed:
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    f"Duplicate argument '{key}' in `when` `environment` condition.",
                    key_tok.line,
                    key_tok.col,
                    "Specify 'name' and 'value' once each.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            self._advance()  # key
            if self._peek().kind != COLON:
                bad = self._peek()
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    f"Expected ':' after '{key}' in `environment` condition.",
                    bad.line,
                    bad.col,
                    f"Use `{key}: '...'`.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            self._advance()  # ':'
            if has_paren:
                self._skip_newlines()
            val_tok = self._peek()
            if val_tok.kind in (STRING_TS, STRING_TD):
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    f"Triple-quoted strings are not supported in `when` `environment` '{key}'.",
                    val_tok.line,
                    val_tok.col,
                    "Use a single- or double-quoted literal string.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            if val_tok.kind not in (STRING_SQ, STRING_DQ):
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    f"`when` `environment` '{key}' must be a literal single- or double-quoted string.",
                    val_tok.line,
                    val_tok.col,
                    "Replace dynamic or non-string expressions with a literal string.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            dec = decode_string(val_tok.value, val_tok.kind, val_tok.line, val_tok.col)
            if dec.has_interpolation or dec.value is None:
                interp = dec.interpolations[0] if dec.interpolations else None
                self._add(
                    PB_INTERP,
                    "Groovy interpolated string in when environment",
                    f"`when` `environment` '{key}' must not contain Groovy interpolation.",
                    interp.line if interp else val_tok.line,
                    interp.col if interp else val_tok.col,
                    "Use a literal single- or double-quoted string without '${...}'.",
                )
                self._skip_when_env_tail(has_paren)
                return None, False
            parsed[key] = dec.value
            self._advance()  # string literal
            if self._peek().kind == COMMA:
                self._advance()
                self._skip_newlines()
                continue
            break

        if has_paren:
            self._skip_newlines()
            if self._peek().kind != RPAREN:
                bad = self._peek()
                self._add(
                    PB_WHEN,
                    "when environment condition",
                    "Missing closing ')' in `environment(...)` condition.",
                    bad.line,
                    bad.col,
                    "Add the closing ')' or omit parentheses.",
                )
                self._skip_when_env_tail(True)
                return None, False
            self._advance()  # ')'
        elif self._peek().kind == RPAREN:
            bad = self._peek()
            self._add(
                PB_WHEN,
                "when environment condition",
                "Unexpected ')' in unparenthesized `environment` condition.",
                bad.line,
                bad.col,
                "Pair '(' and ')' or omit parentheses.",
            )
            self._advance()
            return None, False

        if "name" not in parsed or "value" not in parsed:
            self._add(
                PB_WHEN,
                "when environment condition",
                "`when` `environment` condition requires both 'name' and 'value' arguments.",
                env_tok.line,
                env_tok.col,
                "Use `environment name: 'NAME', value: 'VALUE'`.",
            )
            return None, False
        if parsed["name"] == "":
            self._add(
                PB_WHEN,
                "when environment condition",
                "`when` `environment` 'name' must not be empty.",
                env_tok.line,
                env_tok.col,
                "Provide a non-empty environment variable name.",
            )
            return None, False
        if self._peek().kind not in (NEWLINE, SEMI, RBRACE, EOF):
            bad = self._peek()
            self._add(
                PB_WHEN,
                "when environment condition",
                f"Unexpected trailing token '{bad.value or bad.kind}' after `environment` condition.",
                bad.line,
                bad.col,
                "Place each `when` condition on its own line or separate with ';'.",
            )
            self._skip_statement()
            return None, False
        return WhenEnv(name=parsed["name"], value=parsed["value"], span=Span(env_tok.line, env_tok.col)), True

    def _parse_parallel(self, parent_stage: Stage, parallel_tok, *, failfast_true_tok=None) -> None:
        """Parse a declarative ``parallel { stage('Branch') { ... }+ }`` block."""
        self._advance()  # 'parallel'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_PARALLEL,
                "parallel execution",
                f"Stage '{parent_stage.name}' contains parallel branches, which could not be parsed.",
                parallel_tok.line,
                parallel_tok.col,
                "Use parallel { stage('Branch') { steps { ... } } }.",
            )
            self._add(
                PB_SYNTAX,
                "parallel block",
                "Expected '{' after 'parallel'.",
                tok.line,
                tok.col,
                "Use parallel { stage('Branch') { steps { ... } } }.",
            )
            self._mark_stage_blocked(parent_stage)
            self._skip_statement()
            return

        self._advance()  # '{'
        parent_stage.is_parallel = True
        self._stages_with_parallel_section.add(id(parent_stage))
        self.pipeline.has_parallel = True
        seen_branch_names: set[str] = set()

        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "parallel block",
                    "Unterminated parallel block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                self._mark_stage_blocked(parent_stage)
                return
            if tok.kind == IDENT and tok.value == "stage":
                header = self._advance()
                self._parse_parallel_branch(parent_stage, header, seen_branch_names)
                continue

            if tok.kind == IDENT and tok.value == "tools":
                self._advance()
                self._add(PB_TOOLS, "parallel tools", "Parallel container tools remain blocked.",
                          tok.line, tok.col, "Move tools to a reviewed supported scope.")
                self._mark_stage_blocked(parent_stage)
                self._parse_tools(tok, scope="parallel")
                continue

            # Non-stage token inside parallel { ... }
            if not parent_stage.branches:
                parent_stage.is_parallel = False
                self._add(
                    PB_PARALLEL,
                    "parallel execution",
                    f"Stage '{parent_stage.name}' contains parallel branches, which are "
                    "not supported by the MVP.",
                    parallel_tok.line,
                    parallel_tok.col,
                    "Split into separate jobs with explicit needs/dependencies.",
                )
            self._scope.append(f"stage '{parent_stage.name}'")
            try:
                self._add_scoped(
                    PB_SYNTAX,
                    "parallel block",
                    f"Unexpected '{tok.value or tok.kind}' in the `parallel` block; "
                    "analysis of this scope stopped.",
                    tok.line,
                    tok.col,
                    "Use parallel { stage('Name') { ... } }.",
                )
            finally:
                self._scope.pop()
            self._mark_stage_blocked(parent_stage)
            self._skip_rest_of_block()
            return

        if not parent_stage.branches:
            self._add(
                PB_PARALLEL,
                "parallel execution",
                f"Stage '{parent_stage.name}' has an empty parallel block; at least "
                "one branch stage is required.",
                parallel_tok.line,
                parallel_tok.col,
                "Add one or more stage('Branch') { steps { ... } } blocks inside parallel.",
            )
            self._mark_stage_blocked(parent_stage)
            return

        if failfast_true_tok is not None:
            self._emit_parallel_failfast(parent_stage, failfast_true_tok)
            self._mark_stage_blocked(parent_stage)

    def _emit_parallel_failfast(self, stage: Stage, tok) -> None:
        self._add(
            PB_PARALLEL_FAILFAST,
            "parallel failFast",
            f"Stage '{stage.name}' sets 'failFast true' on parallel branches; "
            "GitHub Actions has no native fail-fast cancellation across "
            "separate heterogeneous jobs.",
            tok.line,
            tok.col,
            "Use 'failFast false' (or omit failFast) or implement explicit "
            "cross-job cancellation manually in GitHub Actions.",
        )

    def _parse_parallel_branch(
        self,
        parent_stage: Stage,
        header,
        seen_branch_names: set[str],
    ) -> None:
        """Parse one ``stage('<Branch>') { ... }`` inside ``parallel { ... }``."""
        self._skip_newlines()
        if self._peek().kind != LPAREN:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "parallel branch directive",
                "Expected '(' after 'stage' in parallel block.",
                tok.line,
                tok.col,
                "Use stage('Branch') { steps { ... } }.",
            )
            self._mark_stage_blocked(parent_stage)
            self._skip_statement()
            return
        self._advance()  # '('
        name_tok = self._peek()
        branch_name: str | None = None
        decoded = None
        name_blocked = False
        if name_tok.kind in STRING_KINDS:
            self._advance()
            decoded = decode_string(name_tok.value, name_tok.kind, name_tok.line, name_tok.col)
            if decoded.has_interpolation:
                interp = decoded.interpolations[0]
                self._add(
                    PB_INTERP,
                    "Groovy interpolated stage name",
                    f"Parallel branch name uses interpolation ('{interp.text}').",
                    interp.line,
                    interp.col,
                    "Use a literal branch stage name.",
                )
                name_blocked = True
            else:
                branch_name = decoded.value
                if branch_name is None or branch_name.strip() == "":
                    self._add(
                        PB_PARALLEL,
                        "parallel branch name",
                        f"Parallel branch name in stage '{parent_stage.name}' must not be empty.",
                        name_tok.line,
                        name_tok.col,
                        "Use a non-empty literal string for every parallel branch stage name.",
                    )
                    name_blocked = True
                elif branch_name in seen_branch_names:
                    self._add(
                        PB_PARALLEL,
                        "parallel branch name",
                        f"Duplicate parallel branch '{branch_name}' in stage '{parent_stage.name}'.",
                        name_tok.line,
                        name_tok.col,
                        "Give each parallel branch in the same parallel block a unique name.",
                    )
                    name_blocked = True
                else:
                    seen_branch_names.add(branch_name)
        else:
            self._add(
                PB_SYNTAX,
                "parallel branch directive",
                "Parallel branch stage name must be a string literal.",
                name_tok.line,
                name_tok.col,
                "Use stage('Branch') { steps { ... } }.",
            )
            name_blocked = True

        if self._peek().kind == RPAREN:
            self._advance()
        else:
            self._add(
                PB_SYNTAX,
                "parallel branch directive",
                "Expected ')' after the parallel branch name.",
                self._peek().line,
                self._peek().col,
                "Use stage('Branch') { steps { ... } }.",
            )
            name_blocked = True
        self._skip_newlines()

        branch = Stage(
            name=branch_name if branch_name is not None else "<unparsed branch>",
            span=Span(header.line, header.col),
            dollar_spans=tuple(decoded.dollar_spans) if decoded is not None and not decoded.has_interpolation else (),
            parent_stage_name=parent_stage.name,
            parent_env=list(parent_stage.env),
        )
        parent_stage.branches.append(branch)
        if name_blocked:
            self._mark_stage_blocked(branch)

        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "parallel branch directive",
                "Expected '{' to open the parallel branch body.",
                tok.line,
                tok.col,
                "Use stage('Branch') { steps { ... } }.",
            )
            self._mark_stage_blocked(branch)
            self._skip_statement()
            return

        saved_stage = getattr(self, "_current_stage", None)
        self._current_stage = branch
        try:
            with self._tool_owner(branch.name, branch.span, "parallel-branch"):
                self._parse_parallel_branch_body(parent_stage, branch)
        finally:
            self._current_stage = saved_stage

    def _parse_parallel_branch_body(self, parent_stage: Stage, branch: Stage) -> None:
        self._advance()  # '{'
        saw_agent = False
        saw_env = False
        saw_steps = False
        saw_when_tok = None
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                branch.end_line = tok.line
                branch.end_col = tok.col
                self._advance()
                return
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "parallel branch block",
                    "Unterminated parallel branch block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                self._mark_stage_blocked(branch)
                return
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "parallel branch section",
                    f"Unexpected '{tok.value or tok.kind}' in parallel branch body.",
                    tok.line,
                    tok.col,
                    "Use supported branch sections only (agent, environment, steps).",
                )
                self._mark_stage_blocked(branch)
                self._skip_rest_of_block()
                return

            name = tok.value
            if name == "agent":
                if saw_agent:
                    self._add(
                        PB_SYNTAX,
                        "agent section",
                        f"Duplicate 'agent' section in parallel branch '{branch.name}'.",
                        tok.line,
                        tok.col,
                        "Keep at most one agent section per parallel branch.",
                    )
                    self._mark_stage_blocked(branch)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_agent = True
                    self._parse_agent(pipeline_level=False, branch_level=True)
            elif name == "environment":
                if saw_env:
                    self._add(
                        PB_SYNTAX,
                        "environment section",
                        f"Duplicate 'environment' section in parallel branch '{branch.name}'.",
                        tok.line,
                        tok.col,
                        "Keep at most one environment section per parallel branch.",
                    )
                    self._mark_stage_blocked(branch)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_env = True
                    self._advance()
                    self._parse_env_block(
                        branch.env,
                        context=f"parallel branch '{branch.name}' environment",
                        scope=branch,
                    )
            elif name == "steps":
                if saw_steps:
                    self._add(
                        PB_SYNTAX,
                        "steps section",
                        f"Duplicate 'steps' section in parallel branch '{branch.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single steps section per parallel branch.",
                    )
                    self._mark_stage_blocked(branch)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_steps = True
                    self._advance()
                    self._parse_steps(branch)
            elif name == "when":
                saw_when_tok = self._handle_stage_when_section(
                    branch,
                    f"Parallel branch '{branch.name}' in stage '{parent_stage.name}'",
                    tok,
                    saw_when_tok,
                )
            elif name == "input":
                self._add(
                    PB_INPUT,
                    "input approval gate",
                    f"Parallel branch '{branch.name}' in stage '{parent_stage.name}' "
                    "waits for interactive approval; no workflow_dispatch equivalent exists.",
                    tok.line,
                    tok.col,
                    "Use a GitHub environment with required reviewers.",
                )
                self._mark_stage_blocked(branch)
                self._advance()
                self._skip_step_tail()
            elif name == "parallel":
                self._advance()
                nested = self._scan_parallel_branch_names()
                message = (
                    f"Parallel branch '{branch.name}' in stage '{parent_stage.name}' "
                    "contains nested parallel branches, which are not supported."
                )
                if nested:
                    message += " Branches: " + ", ".join(f"'{b}'" for b in nested) + "."
                self._add(
                    PB_PARALLEL,
                    "nested parallel execution",
                    message,
                    tok.line,
                    tok.col,
                    "Flatten nested parallel branches into top-level parallel branches.",
                )
                self._mark_stage_blocked(branch)
                self._scope.append(f"stage '{parent_stage.name}'")
                self._scope.append(f"parallel branch '{branch.name}'")
                try:
                    self._diagnose_parallel_block()
                    self._diagnose_stage_sections(branch.name)
                finally:
                    self._scope.pop()
                    self._scope.pop()
                return
            elif name == "matrix":
                self._advance()
                axes = self._scan_matrix_axis_names()
                message = (
                    f"Parallel branch '{branch.name}' in stage '{parent_stage.name}' "
                    "contains a nested matrix, which is not supported."
                )
                if axes:
                    message += " Axes: " + ", ".join(f"'{a}'" for a in axes) + "."
                self._add(
                    PB_MATRIX,
                    "nested matrix execution",
                    message,
                    tok.line,
                    tok.col,
                    "Move matrix execution to a top-level stage.",
                )
                self._mark_stage_blocked(branch)
                self._scope.append(f"stage '{parent_stage.name}'")
                self._scope.append(f"parallel branch '{branch.name}'")
                try:
                    self._diagnose_matrix_block()
                    self._diagnose_stage_sections(branch.name)
                finally:
                    self._scope.pop()
                    self._scope.pop()
                return
            elif name == "stages":
                self._add(
                    PB_SYNTAX,
                    "nested stages",
                    f"Parallel branch '{branch.name}' in stage '{parent_stage.name}' "
                    "contains nested stages, which are not supported by the MVP.",
                    tok.line,
                    tok.col,
                    "Flatten nested stages into sequential steps within the branch.",
                )
                self._mark_stage_blocked(branch)
                self._advance()
                self._scope.append(f"stage '{parent_stage.name}'")
                self._scope.append(f"parallel branch '{branch.name}'")
                try:
                    self._diagnose_stages_block()
                    self._diagnose_stage_sections(branch.name)
                finally:
                    self._scope.pop()
                    self._scope.pop()
                return
            elif name == "post" and self.allow_stage_post:
                self._advance()
                self._inventory_post(tok, branch.span, retain_text=True)
            elif name in ("post", "options", "tools"):
                label = {
                    "post": "post section",
                    "options": "options directive",
                    "tools": "tools section",
                }[name]
                code = {
                    "post": PB_POST,
                    "options": PB_SYNTAX,
                    "tools": PB_TOOLS,
                }[name]
                message = {
                    "post": f"Parallel branch '{branch.name}' has a post section; post "
                    "conditions are not supported by the MVP and the branch was not translated.",
                    "options": f"Parallel branch '{branch.name}' has an options directive; it "
                    "changes stage behavior and is not supported by the MVP.",
                    "tools": f"Parallel branch '{branch.name}' has a tools section; tool "
                    "installs are not supported by the MVP.",
                }[name]
                self._add(
                    code,
                    label,
                    message,
                    tok.line,
                    tok.col,
                    "Migrate the construct deliberately (see documentation).",
                )
                if name != "tools":
                    self._mark_stage_blocked(branch)
                self._advance()
                if name == "tools":
                    self._parse_tools(tok)
                else:
                    self._skip_step_tail()
            else:
                self._add(
                    PB_SYNTAX,
                    "parallel branch section",
                    f"Unknown section '{name}' in parallel branch '{branch.name}'; "
                    "the branch was not translated.",
                    tok.line,
                    tok.col,
                    "Move it into steps or migrate manually.",
                )
                self._mark_stage_blocked(branch)
                self._advance()
                self._skip_step_tail()

            if branch.blocked:
                self._scope.append(f"stage '{parent_stage.name}'")
                self._scope.append(f"parallel branch '{branch.name}'")
                try:
                    self._diagnose_stage_sections(branch.name)
                finally:
                    self._scope.pop()
                    self._scope.pop()
                return

    def _parse_matrix(self, parent_stage: Stage, matrix_tok) -> None:
        """Parse a bounded declarative ``matrix { axes { ... } excludes { ... } stages { ... } }`` block."""
        self._advance()  # 'matrix'
        self._skip_newlines()
        self.pipeline.has_matrix = True
        parent_stage.is_matrix = True
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_MATRIX,
                "matrix execution",
                f"Stage '{parent_stage.name}' contains a matrix block that could not be parsed.",
                matrix_tok.line,
                matrix_tok.col,
                "Use matrix { axes { ... } stages { ... } }.",
            )
            self._add(
                PB_SYNTAX,
                "matrix block",
                "Expected '{' after 'matrix'.",
                tok.line,
                tok.col,
                "Use matrix { axes { ... } stages { ... } }.",
            )
            self._mark_stage_blocked(parent_stage)
            self._skip_statement()
            return

        self._advance()  # '{'
        axes: list[MatrixAxis] | None = None
        excludes: list[MatrixExclude] | None = None
        inner_stages: list[Stage] | None = None
        matrix_invalid = False

        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix block",
                    "Unterminated `matrix` block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                self._mark_stage_blocked(parent_stage)
                return
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "matrix block",
                    f"Unexpected '{tok.value or tok.kind}' in `matrix` block.",
                    tok.line,
                    tok.col,
                    "Use matrix { axes { ... } excludes { ... } stages { ... } }.",
                )
                self._mark_stage_blocked(parent_stage)
                self._skip_rest_of_block()
                return

            name = tok.value
            if name == "axes":
                if axes is not None:
                    self._add(
                        PB_SYNTAX,
                        "matrix axes",
                        f"Duplicate 'axes' section in matrix stage '{parent_stage.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single axes { ... } section per matrix block.",
                    )
                    matrix_invalid = True
                    self._advance()
                    self._skip_opaque_body()
                else:
                    parsed_axes, ok = self._parse_matrix_axes(parent_stage, tok)
                    axes = parsed_axes
                    if not ok:
                        matrix_invalid = True
            elif name == "excludes":
                if excludes is not None:
                    self._add(
                        PB_SYNTAX,
                        "matrix excludes",
                        f"Duplicate 'excludes' section in matrix stage '{parent_stage.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single excludes { ... } section per matrix block.",
                    )
                    matrix_invalid = True
                    self._advance()
                    self._skip_opaque_body()
                else:
                    parsed_excludes, ok = self._parse_matrix_excludes(parent_stage, tok)
                    excludes = parsed_excludes
                    if not ok:
                        matrix_invalid = True
            elif name == "stages":
                if inner_stages is not None:
                    self._add(
                        PB_SYNTAX,
                        "matrix stages",
                        f"Duplicate 'stages' section in matrix stage '{parent_stage.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single stages { ... } section per matrix block.",
                    )
                    matrix_invalid = True
                    self._advance()
                    self._skip_opaque_body()
                else:
                    parsed_stages, ok = self._parse_matrix_stages(parent_stage, tok)
                    inner_stages = parsed_stages
                    if not ok:
                        matrix_invalid = True
            elif name in ("agent", "when", "input", "options", "tools", "post"):
                code_map = {
                    "agent": PB_AGENT,
                    "when": PB_WHEN,
                    "input": PB_INPUT,
                    "options": PB_SYNTAX,
                    "tools": PB_TOOLS,
                    "post": PB_POST,
                }
                self._add(
                    code_map[name],
                    f"matrix {name}",
                    f"Matrix block in stage '{parent_stage.name}' contains unsupported '{name}' section.",
                    tok.line,
                    tok.col,
                    f"Move or remove '{name}' from inside the matrix {{ ... }} block.",
                )
                matrix_invalid = True
                self._advance()
                if name == "tools":
                    self._parse_tools(tok, scope="matrix")
                else:
                    self._skip_step_tail()
            else:
                self._add(
                    PB_SYNTAX,
                    "matrix section",
                    f"Unknown section '{name}' in matrix block of stage '{parent_stage.name}'.",
                    tok.line,
                    tok.col,
                    "Use only axes, excludes, and stages inside matrix { ... }.",
                )
                matrix_invalid = True
                self._advance()
                self._skip_step_tail()

        if not axes:
            if axes is None:
                self._add(
                    PB_MATRIX,
                    "matrix axes",
                    f"Matrix block in stage '{parent_stage.name}' is missing an 'axes' section.",
                    matrix_tok.line,
                    matrix_tok.col,
                    "Add axes { axis { name '...'; values '...' } } inside matrix { ... }.",
                )
            matrix_invalid = True
        if not inner_stages:
            if inner_stages is None:
                self._add(
                    PB_MATRIX,
                    "matrix stages",
                    f"Matrix block in stage '{parent_stage.name}' is missing a 'stages' section.",
                    matrix_tok.line,
                    matrix_tok.col,
                    "Add stages { stage('...') { steps { ... } } } inside matrix { ... }.",
                )
            matrix_invalid = True

        axes_list = axes or []
        excludes_list = excludes or []
        stages_list = inner_stages or []

        if axes_list and excludes_list:
            axis_by_name = {a.name: a for a in axes_list}
            for exc in excludes_list:
                for axis_name, vals in exc.clauses:
                    target_axis = axis_by_name.get(axis_name)
                    if target_axis is None:
                        self._add(
                            PB_MATRIX,
                            "matrix exclude",
                            f"Matrix exclude references unknown axis '{axis_name}'.",
                            exc.span.line,
                            exc.span.col,
                            "Reference only axes declared in matrix.axes.",
                        )
                        matrix_invalid = True
                        continue
                    declared_vals = set(target_axis.values)
                    for val in vals:
                        if val not in declared_vals:
                            self._add(
                                PB_MATRIX,
                                "matrix exclude",
                                f"Matrix exclude for axis '{axis_name}' references undeclared value '{val}'.",
                                exc.span.line,
                                exc.span.col,
                                "Exclude only values declared on that axis.",
                            )
                            matrix_invalid = True

        if matrix_invalid or any(st.blocked for st in stages_list):
            self._mark_stage_blocked(parent_stage)
            return

        raw_count = math.prod(len(a.values) for a in axes_list)
        if raw_count > MATRIX_MAX_RAW_CELLS:
            self._add(
                PB_MATRIX_LIMIT,
                "matrix expansion limit",
                f"Matrix in stage '{parent_stage.name}' has {raw_count} raw combinations, "
                f"exceeding the {MATRIX_MAX_RAW_CELLS} raw combination limit.",
                matrix_tok.line,
                matrix_tok.col,
                "Reduce axis value counts so raw Cartesian expansion is at most 4096.",
            )
            self._mark_stage_blocked(parent_stage)
            return

        surviving = self._compute_surviving_matrix_cells(axes_list, excludes_list)
        if not surviving:
            self._add(
                PB_MATRIX_LIMIT,
                "matrix expansion limit",
                f"Matrix in stage '{parent_stage.name}' produces 0 surviving cells after exclusions; "
                "at least 1 surviving cell is required.",
                matrix_tok.line,
                matrix_tok.col,
                "Adjust axes or excludes so 1 to 256 cells survive.",
            )
            self._mark_stage_blocked(parent_stage)
            return
        if len(surviving) > MATRIX_MAX_SURVIVING_CELLS:
            self._add(
                PB_MATRIX_LIMIT,
                "matrix expansion limit",
                f"Matrix in stage '{parent_stage.name}' produces {len(surviving)} surviving cells, "
                f"exceeding the GitHub Actions limit of {MATRIX_MAX_SURVIVING_CELLS}.",
                matrix_tok.line,
                matrix_tok.col,
                "Reduce axes or add excludes so at most 256 cells survive.",
            )
            self._mark_stage_blocked(parent_stage)
            return

        parent_stage.matrix = MatrixSpec(
            axes=tuple(axes_list),
            excludes=tuple(excludes_list),
            stages=stages_list,
            cells=assign_cell_ids(surviving),
            raw_cell_count=raw_count,
            fail_fast=bool(parent_stage.fail_fast),
            span=Span(matrix_tok.line, matrix_tok.col),
        )

    @staticmethod
    def _compute_surviving_matrix_cells(
        axes: list[MatrixAxis],
        excludes: list[MatrixExclude],
    ) -> list[dict[str, str]]:
        tuples: list[dict[str, str]] = [{}]
        for axis in axes:
            next_tuples: list[dict[str, str]] = []
            for base in tuples:
                for val in axis.values:
                    entry = dict(base)
                    entry[axis.name] = val
                    next_tuples.append(entry)
            tuples = next_tuples
        if not excludes:
            return tuples
        surviving: list[dict[str, str]] = []
        for coord in tuples:
            excluded = any(
                all(coord.get(axis_name) in vals for axis_name, vals in exc.clauses)
                for exc in excludes
            )
            if not excluded:
                surviving.append(coord)
        return surviving

    def _parse_matrix_literal_string(
        self,
        *,
        construct: str,
        interp_msg: str,
        non_string_msg: str,
    ) -> tuple[str | None, bool]:
        tok = self._peek()
        if tok.kind not in STRING_KINDS:
            self._add(
                PB_MATRIX,
                construct,
                non_string_msg,
                tok.line,
                tok.col,
                "Use a non-empty literal string.",
            )
            return None, False
        self._advance()
        dec = decode_string(tok.value, tok.kind, tok.line, tok.col)
        if dec.has_interpolation:
            interp = dec.interpolations[0]
            self._add(
                PB_INTERP,
                f"Groovy interpolated string in {construct}",
                f"{interp_msg} ('{interp.text}').",
                interp.line,
                interp.col,
                "Use a literal string without Groovy interpolation.",
            )
            self._add(
                PB_MATRIX,
                construct,
                f"Dynamic expression in {construct} is not supported.",
                tok.line,
                tok.col,
                "Use a literal string.",
            )
            return None, False
        val = dec.value
        if val is None or val == "" or "\n" in val or "\r" in val:
            self._add(
                PB_MATRIX,
                construct,
                f"Matrix {construct} must be a non-empty single-line literal string.",
                tok.line,
                tok.col,
                "Provide a non-empty single-line string literal.",
            )
            return None, False
        return val, True

    def _parse_matrix_axes(self, parent_stage: Stage, axes_tok) -> tuple[list[MatrixAxis], bool]:
        self._advance()  # 'axes'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix axes",
                "Expected '{' after 'axes'.",
                tok.line,
                tok.col,
                "Use axes { axis { name '...'; values '...' } }.",
            )
            self._skip_statement()
            return [], False
        self._advance()  # '{'
        axes: list[MatrixAxis] = []
        seen_cf: set[str] = set()
        ok = True
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix axes",
                    "Unterminated `axes` block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return axes, False
            if tok.kind == IDENT and tok.value == "axis":
                axis_obj, axis_ok = self._parse_matrix_axis(seen_cf, allow_reserved_check=True)
                if not axis_ok:
                    ok = False
                elif axis_obj is not None:
                    axes.append(axis_obj)
                continue
            self._add(
                PB_SYNTAX,
                "matrix axes",
                f"Unexpected '{tok.value or tok.kind}' in `axes` block.",
                tok.line,
                tok.col,
                "Declare one or more axis { ... } blocks inside axes { ... }.",
            )
            self._skip_rest_of_block()
            return axes, False
        if not axes and ok:
            self._add(
                PB_MATRIX,
                "matrix axes",
                f"Matrix 'axes' block in stage '{parent_stage.name}' must declare at least one axis.",
                axes_tok.line,
                axes_tok.col,
                "Add at least one axis { name '...'; values '...' }.",
            )
            ok = False
        return axes, ok

    def _parse_matrix_axis(
        self,
        seen_names_cf: set[str],
        *,
        allow_reserved_check: bool,
    ) -> tuple[MatrixAxis | None, bool]:
        axis_tok = self._advance()  # 'axis'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix axis",
                "Expected '{' after 'axis'.",
                tok.line,
                tok.col,
                "Use axis { name '...'; values '...' }.",
            )
            self._skip_statement()
            return None, False
        self._advance()  # '{'
        axis_name: str | None = None
        name_tok = None
        values: list[str] | None = None
        ok = True

        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix axis",
                    "Unterminated `axis` block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return None, False
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "matrix axis",
                    f"Unexpected '{tok.value or tok.kind}' in `axis` block.",
                    tok.line,
                    tok.col,
                    "Use name '...' and values '...' inside axis { ... }.",
                )
                self._skip_rest_of_block()
                return None, False
            directive = tok.value
            if directive == "name":
                if axis_name is not None or name_tok is not None:
                    self._add(
                        PB_SYNTAX,
                        "matrix axis name",
                        "Duplicate 'name' directive in `axis` block.",
                        tok.line,
                        tok.col,
                        "Specify a single name per axis block.",
                    )
                    ok = False
                    self._advance()
                    self._skip_statement()
                    continue
                name_tok = self._advance()
                has_paren = False
                if self._peek().kind == LPAREN:
                    has_paren = True
                    self._advance()
                val, val_ok = self._parse_matrix_literal_string(
                    construct="matrix axis name",
                    interp_msg="Matrix axis name uses Groovy interpolation",
                    non_string_msg="Matrix axis name must be a literal string.",
                )
                if has_paren and self._peek().kind == RPAREN:
                    self._advance()
                if not val_ok or val is None:
                    ok = False
                    self._skip_statement_remainder()
                    continue
                if allow_reserved_check:
                    if _MATRIX_AXIS_NAME_RE.fullmatch(val) is None:
                        self._add(
                            PB_MATRIX,
                            "matrix axis name",
                            f"Matrix axis name '{val}' is invalid; must match ^[A-Za-z_][A-Za-z0-9_]{{0,63}}$.",
                            name_tok.line,
                            name_tok.col,
                            "Use a valid identifier-style axis name.",
                        )
                        ok = False
                    elif val.upper().startswith(_MATRIX_RESERVED_PREFIXES):
                        self._add(
                            PB_MATRIX,
                            "matrix axis name",
                            f"Matrix axis name '{val}' uses a reserved prefix ({', '.join(_MATRIX_RESERVED_PREFIXES)}).",
                            name_tok.line,
                            name_tok.col,
                            "Rename the axis to avoid reserved prefixes.",
                        )
                        ok = False
                    elif val.lower() in _MATRIX_RESERVED_KEYWORDS:
                        self._add(
                            PB_MATRIX,
                            "matrix axis name",
                            f"Matrix axis name '{val}' is reserved and cannot be used as a matrix axis.",
                            name_tok.line,
                            name_tok.col,
                            "Choose an axis name that is not a GitHub Actions reserved keyword.",
                        )
                        ok = False
                    elif val.casefold() in seen_names_cf:
                        self._add(
                            PB_MATRIX,
                            "matrix axis name",
                            f"Duplicate matrix axis '{val}'.",
                            name_tok.line,
                            name_tok.col,
                            "Use distinct axis names (case-insensitively).",
                        )
                        ok = False
                    else:
                        seen_names_cf.add(val.casefold())
                else:
                    if val in seen_names_cf:
                        self._add(
                            PB_MATRIX,
                            "matrix exclude",
                            f"Duplicate axis '{val}' in matrix exclude block.",
                            name_tok.line,
                            name_tok.col,
                            "Specify each axis at most once per exclude block.",
                        )
                        ok = False
                    else:
                        seen_names_cf.add(val)
                axis_name = val
                self._skip_statement_remainder()
            elif directive == "values":
                if values is not None:
                    self._add(
                        PB_SYNTAX,
                        "matrix axis values",
                        "Duplicate 'values' directive in `axis` block.",
                        tok.line,
                        tok.col,
                        "Combine all values in a single values directive.",
                    )
                    ok = False
                    self._advance()
                    self._skip_statement()
                    continue
                self._advance()
                parsed_vals, vals_ok = self._parse_matrix_values_list()
                values = parsed_vals
                if not vals_ok:
                    ok = False
            elif directive == "notValues":
                self._add(
                    PB_MATRIX,
                    "matrix notValues",
                    "Matrix 'notValues' exclusions are not supported.",
                    tok.line,
                    tok.col,
                    "Use explicit 'values' inside excludes { exclude { axis { ... } } }.",
                )
                ok = False
                self._advance()
                self._skip_statement()
            else:
                self._add(
                    PB_SYNTAX,
                    "matrix axis",
                    f"Unknown directive '{directive}' in `axis` block.",
                    tok.line,
                    tok.col,
                    "Use only name and values inside axis { ... }.",
                )
                ok = False
                self._advance()
                self._skip_statement()

        if axis_name is None:
            if name_tok is None:
                self._add(
                    PB_MATRIX,
                    "matrix axis",
                    "Matrix `axis` block is missing a 'name' directive.",
                    axis_tok.line,
                    axis_tok.col,
                    "Add name '<AXIS>' inside axis { ... }.",
                )
            ok = False
        if values is None or not values:
            if values is None:
                self._add(
                    PB_MATRIX,
                    "matrix axis",
                    "Matrix `axis` block is missing a 'values' directive.",
                    axis_tok.line,
                    axis_tok.col,
                    "Add values 'v1', 'v2' inside axis { ... }.",
                )
            ok = False
        if not ok or axis_name is None or not values:
            return None, False
        return MatrixAxis(
            name=axis_name,
            values=tuple(values),
            span=Span(axis_tok.line, axis_tok.col),
        ), True

    def _parse_matrix_values_list(self) -> tuple[list[str], bool]:
        has_paren = False
        if self._peek().kind == LPAREN:
            has_paren = True
            self._advance()
            self._skip_newlines()
        vals: list[str] = []
        seen: set[str] = set()
        ok = True
        if has_paren and self._peek().kind == RPAREN:
            tok = self._advance()
            self._add(
                PB_MATRIX,
                "matrix axis values",
                "Matrix axis 'values' must contain at least one literal string.",
                tok.line,
                tok.col,
                "Provide one or more literal string values.",
            )
            self._skip_statement_remainder()
            return [], False
        while True:
            val, val_ok = self._parse_matrix_literal_string(
                construct="matrix axis value",
                interp_msg="Matrix axis value uses Groovy interpolation",
                non_string_msg="Matrix axis values must be non-empty literal strings.",
            )
            if not val_ok or val is None:
                ok = False
                if not has_paren:
                    self._skip_statement_remainder()
                    return vals, False
            else:
                if val in seen:
                    tok = self._tokens[self._pos - 1]
                    self._add(
                        PB_MATRIX,
                        "matrix axis value",
                        f"Matrix axis contains duplicate value '{val}'.",
                        tok.line,
                        tok.col,
                        "Remove duplicate values from the axis.",
                    )
                    ok = False
                else:
                    seen.add(val)
                    vals.append(val)
            if has_paren:
                self._skip_newlines()
            if self._peek().kind == COMMA:
                self._advance()
                self._skip_newlines()
                continue
            break
        if has_paren:
            self._skip_newlines()
            if self._peek().kind == RPAREN:
                self._advance()
            else:
                tok = self._peek()
                self._add(
                    PB_SYNTAX,
                    "matrix axis values",
                    "Expected ')' after matrix axis values.",
                    tok.line,
                    tok.col,
                    "Close the parenthesized values list with ')'.",
                )
                ok = False
        self._skip_statement_remainder()
        return vals, ok

    def _skip_statement_remainder(self) -> None:
        while self._peek().kind not in (NEWLINE, SEMI, RBRACE, EOF):
            self._advance()
        if self._peek().kind == SEMI:
            self._advance()

    def _parse_matrix_excludes(
        self, parent_stage: Stage, excludes_tok
    ) -> tuple[list[MatrixExclude], bool]:
        self._advance()  # 'excludes'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix excludes",
                "Expected '{' after 'excludes'.",
                tok.line,
                tok.col,
                "Use excludes { exclude { axis { ... } } }.",
            )
            self._skip_statement()
            return [], False
        self._advance()  # '{'
        excludes: list[MatrixExclude] = []
        ok = True
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix excludes",
                    "Unterminated `excludes` block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return excludes, False
            if tok.kind == IDENT and tok.value == "exclude":
                exc_obj, exc_ok = self._parse_matrix_exclude()
                if not exc_ok:
                    ok = False
                elif exc_obj is not None:
                    excludes.append(exc_obj)
                continue
            self._add(
                PB_SYNTAX,
                "matrix excludes",
                f"Unexpected '{tok.value or tok.kind}' in `excludes` block.",
                tok.line,
                tok.col,
                "Use exclude { axis { ... } } inside excludes { ... }.",
            )
            self._skip_rest_of_block()
            return excludes, False
        return excludes, ok

    def _parse_matrix_exclude(self) -> tuple[MatrixExclude | None, bool]:
        exc_tok = self._advance()  # 'exclude'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix exclude",
                "Expected '{' after 'exclude'.",
                tok.line,
                tok.col,
                "Use exclude { axis { name '...'; values '...' } }.",
            )
            self._skip_statement()
            return None, False
        self._advance()  # '{'
        clauses: list[tuple[str, tuple[str, ...]]] = []
        seen_axes: set[str] = set()
        ok = True
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix exclude",
                    "Unterminated `exclude` block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return None, False
            if tok.kind == IDENT and tok.value == "axis":
                axis_obj, axis_ok = self._parse_matrix_axis(seen_axes, allow_reserved_check=False)
                if not axis_ok:
                    ok = False
                elif axis_obj is not None:
                    clauses.append((axis_obj.name, axis_obj.values))
                continue
            self._add(
                PB_SYNTAX,
                "matrix exclude",
                f"Unexpected '{tok.value or tok.kind}' in `exclude` block.",
                tok.line,
                tok.col,
                "Use axis { name '...'; values '...' } inside exclude { ... }.",
            )
            self._skip_rest_of_block()
            return None, False
        if not clauses and ok:
            self._add(
                PB_MATRIX,
                "matrix exclude",
                "Matrix `exclude` block must contain at least one axis clause.",
                exc_tok.line,
                exc_tok.col,
                "Add one or more axis { name '...'; values '...' } clauses.",
            )
            ok = False
        if not ok or not clauses:
            return None, False
        return MatrixExclude(clauses=tuple(clauses), span=Span(exc_tok.line, exc_tok.col)), True

    def _parse_matrix_stages(
        self, parent_stage: Stage, stages_tok
    ) -> tuple[list[Stage], bool]:
        self._advance()  # 'stages'
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix stages",
                "Expected '{' after 'stages'.",
                tok.line,
                tok.col,
                "Use stages { stage('...') { steps { ... } } }.",
            )
            self._skip_statement()
            return [], False
        self._advance()  # '{'
        inner_stages: list[Stage] = []
        seen_names: set[str] = set()
        ok = True
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                break
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix stages",
                    "Unterminated `stages` block in matrix.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return inner_stages, False
            if tok.kind == IDENT and tok.value == "stage":
                header = self._advance()
                st = self._parse_matrix_inner_stage(parent_stage, header, seen_names)
                if st is not None:
                    inner_stages.append(st)
                    if st.blocked:
                        ok = False
                else:
                    ok = False
                continue
            self._add(
                PB_SYNTAX,
                "matrix stages",
                f"Unexpected '{tok.value or tok.kind}' in matrix `stages` block.",
                tok.line,
                tok.col,
                "Declare stage('...') { ... } blocks inside matrix.stages.",
            )
            self._skip_rest_of_block()
            return inner_stages, False
        if not inner_stages and ok:
            self._add(
                PB_MATRIX,
                "matrix stages",
                f"Matrix 'stages' block in stage '{parent_stage.name}' must contain at least one stage.",
                stages_tok.line,
                stages_tok.col,
                "Add at least one stage('...') { steps { ... } } inside matrix.stages.",
            )
            ok = False
        return inner_stages, ok

    def _parse_matrix_inner_stage(
        self,
        parent_stage: Stage,
        header,
        seen_names: set[str],
    ) -> Stage | None:
        self._skip_newlines()
        if self._peek().kind != LPAREN:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix inner stage",
                "Expected '(' after 'stage' in matrix.stages.",
                tok.line,
                tok.col,
                "Use stage('Name') { steps { ... } }.",
            )
            self._skip_statement()
            return None
        self._advance()  # '('
        name_tok = self._peek()
        stage_name: str | None = None
        decoded = None
        name_blocked = False
        if name_tok.kind in STRING_KINDS:
            self._advance()
            decoded = decode_string(name_tok.value, name_tok.kind, name_tok.line, name_tok.col)
            if decoded.has_interpolation:
                interp = decoded.interpolations[0]
                self._add(
                    PB_INTERP,
                    "Groovy interpolated stage name",
                    f"Matrix inner stage name uses interpolation ('{interp.text}').",
                    interp.line,
                    interp.col,
                    "Use a literal inner stage name.",
                )
                name_blocked = True
            else:
                stage_name = decoded.value
                if stage_name is None or stage_name.strip() == "":
                    self._add(
                        PB_MATRIX,
                        "matrix inner stage",
                        f"Matrix inner stage name in '{parent_stage.name}' must not be empty.",
                        name_tok.line,
                        name_tok.col,
                        "Use a non-empty literal string for every matrix inner stage name.",
                    )
                    name_blocked = True
                elif stage_name in seen_names:
                    self._add(
                        PB_MATRIX,
                        "matrix inner stage",
                        f"Duplicate matrix inner stage '{stage_name}' in '{parent_stage.name}'.",
                        name_tok.line,
                        name_tok.col,
                        "Give each inner stage in the same matrix block a unique name.",
                    )
                    name_blocked = True
                else:
                    seen_names.add(stage_name)
        else:
            self._add(
                PB_SYNTAX,
                "matrix inner stage",
                "Matrix inner stage name must be a string literal.",
                name_tok.line,
                name_tok.col,
                "Use stage('Name') { ... }.",
            )
            name_blocked = True
            if name_tok.kind not in (RPAREN, RBRACE, EOF):
                self._advance()
        if self._peek().kind == RPAREN:
            self._advance()
        else:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix inner stage",
                "Expected ')' after matrix inner stage name.",
                tok.line,
                tok.col,
                "Use stage('Name') { ... }.",
            )
            self._skip_statement()
            return None
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "matrix inner stage",
                "Expected '{' to open matrix inner stage body.",
                tok.line,
                tok.col,
                "Use stage('Name') { steps { ... } }.",
            )
            self._skip_statement()
            return None

        inner_stage = Stage(
            name=stage_name or f"<unnamed@{header.line}>",
            span=Span(header.line, header.col),
            dollar_spans=decoded.dollar_spans if decoded is not None else (),
            blocked=name_blocked,
            parent_stage_name=parent_stage.name,
            parent_env=list(parent_stage.env),
        )
        prev_stage = self._current_stage
        self._current_stage = inner_stage
        try:
            with self._tool_owner(inner_stage.name, inner_stage.span, "matrix-inner"):
                self._parse_matrix_inner_stage_body(parent_stage, inner_stage)
        finally:
            self._current_stage = prev_stage
        return inner_stage

    def _parse_matrix_inner_stage_body(self, parent_stage: Stage, inner: Stage) -> None:
        self._advance()  # '{'
        saw_env = False
        saw_steps = False
        saw_when_tok = None
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                inner.end_line = tok.line
                inner.end_col = tok.col
                self._advance()
                return
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "matrix inner stage",
                    "Unterminated matrix inner stage block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                self._mark_stage_blocked(inner)
                return
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "matrix inner stage",
                    f"Unexpected '{tok.value or tok.kind}' in matrix inner stage body.",
                    tok.line,
                    tok.col,
                    "Use supported inner stage sections only (environment, steps).",
                )
                self._mark_stage_blocked(inner)
                self._skip_rest_of_block()
                return

            name = tok.value
            if name == "agent":
                self._add(
                    PB_AGENT,
                    "matrix inner agent",
                    f"Matrix inner stage '{inner.name}' declares an agent; inner matrix stages "
                    "cannot select runners independently.",
                    tok.line,
                    tok.col,
                    "Move the agent directive to the enclosing matrix stage or pipeline level.",
                )
                self._mark_stage_blocked(inner)
                self._advance()
                self._skip_opaque_body()
            elif name == "environment":
                if saw_env:
                    self._add(
                        PB_SYNTAX,
                        "environment section",
                        f"Duplicate 'environment' section in matrix inner stage '{inner.name}'.",
                        tok.line,
                        tok.col,
                        "Keep at most one environment section per inner stage.",
                    )
                    self._mark_stage_blocked(inner)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_env = True
                    self._advance()
                    self._parse_env_block(
                        inner.env,
                        context=f"matrix inner stage '{inner.name}' environment",
                        scope=inner,
                    )
            elif name == "steps":
                if saw_steps:
                    self._add(
                        PB_SYNTAX,
                        "steps section",
                        f"Duplicate 'steps' section in matrix inner stage '{inner.name}'.",
                        tok.line,
                        tok.col,
                        "Keep a single steps section per inner stage.",
                    )
                    self._mark_stage_blocked(inner)
                    self._advance()
                    self._skip_opaque_body()
                else:
                    saw_steps = True
                    self._advance()
                    self._parse_steps(inner)
            elif name == "parallel":
                self._advance()
                self._add(
                    PB_PARALLEL,
                    "nested parallel execution",
                    f"Matrix inner stage '{inner.name}' in stage '{parent_stage.name}' "
                    "contains nested parallel branches, which are not supported.",
                    tok.line,
                    tok.col,
                    "Move parallel execution to a top-level stage.",
                )
                self._mark_stage_blocked(inner)
                self._diagnose_parallel_block()
                self._diagnose_stage_sections(inner.name)
                return
            elif name == "matrix":
                self._advance()
                self._add(
                    PB_MATRIX,
                    "nested matrix execution",
                    f"Matrix inner stage '{inner.name}' in stage '{parent_stage.name}' "
                    "contains a nested matrix, which is not supported.",
                    tok.line,
                    tok.col,
                    "Move matrix execution to a top-level stage.",
                )
                self._mark_stage_blocked(inner)
                self._diagnose_matrix_block()
                self._diagnose_stage_sections(inner.name)
                return
            elif name == "stages":
                self._advance()
                self._add(
                    PB_SYNTAX,
                    "nested stages",
                    f"Matrix inner stage '{inner.name}' in stage '{parent_stage.name}' "
                    "contains nested stages, which are not supported.",
                    tok.line,
                    tok.col,
                    "Flatten nested stages into sequential steps.",
                )
                self._mark_stage_blocked(inner)
                self._diagnose_stages_block()
                self._diagnose_stage_sections(inner.name)
                return
            elif name == "when":
                saw_when_tok = self._handle_stage_when_section(
                    inner,
                    f"Matrix inner stage '{inner.name}' in stage '{parent_stage.name}'",
                    tok,
                    saw_when_tok,
                )
            elif name == "post" and self.allow_stage_post:
                self._advance()
                self._inventory_post(tok, inner.span, retain_text=True)
            elif name in ("input", "post", "options", "tools", "failFast"):
                code_map = {
                    "input": PB_INPUT,
                    "post": PB_POST,
                    "options": PB_SYNTAX,
                    "tools": PB_TOOLS,
                    "failFast": PB_SYNTAX,
                }
                self._add(
                    code_map[name],
                    f"matrix inner {name}",
                    f"Matrix inner stage '{inner.name}' contains unsupported '{name}' directive.",
                    tok.line,
                    tok.col,
                    "Migrate this directive manually or move failFast to the enclosing matrix stage.",
                )
                if name != "tools":
                    self._mark_stage_blocked(inner)
                self._advance()
                if name == "tools":
                    self._parse_tools(tok)
                else:
                    self._skip_step_tail()
            else:
                self._add(
                    PB_SYNTAX,
                    "matrix inner stage section",
                    f"Unknown section '{name}' in matrix inner stage '{inner.name}'.",
                    tok.line,
                    tok.col,
                    "Use only environment and steps inside matrix inner stages.",
                )
                self._mark_stage_blocked(inner)
                self._advance()
                self._skip_step_tail()

            if inner.blocked:
                self._scope.append(f"stage '{parent_stage.name}'")
                self._scope.append(f"matrix inner stage '{inner.name}'")
                try:
                    self._diagnose_stage_sections(inner.name)
                finally:
                    self._scope.pop()
                    self._scope.pop()
                return

    def _parse_steps(self, stage: Stage) -> None:
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add(
                PB_SYNTAX,
                "steps section",
                "Expected '{' after 'steps'.",
                tok.line,
                tok.col,
                "Use steps { ... }.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        # A steps section exists; record it and whether it is non-empty
        # (an empty section is a required-structure violation).
        self._stages_with_steps_section.add(id(stage))
        self._skip_newlines()
        if self._peek().kind != RBRACE:
            self._stages_with_nonempty_steps.add(id(stage))
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                self._add(
                    PB_SYNTAX,
                    "steps section",
                    "Unterminated steps block.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if stage.blocked:
                # Translation already stopped; diagnose the rest of this steps
                # list and let the caller continue with the stage siblings.
                self._diagnose_steps_remainder(stage.name)
                return
            if tok.kind != IDENT:
                self._add(
                    PB_SYNTAX,
                    "step",
                    f"Unexpected '{tok.value or tok.kind}' in steps block.",
                    tok.line,
                    tok.col,
                    "Use supported steps only (sh, echo, checkout scm).",
                )
                self._mark_stage_blocked(stage)
                self._skip_rest_of_block()
                return
            name = tok.value
            span = Span(tok.line, tok.col)
            if name == "sh":
                self._advance()
                self._parse_sh(stage, span)
            elif name == "echo":
                self._advance()
                self._parse_echo(stage, span)
            elif name == "checkout":
                self._advance()
                self._parse_checkout(stage, span)
            elif name == "script":
                self.tool_inventory.incomplete_analysis = True
                self._add(
                    PB_SCRIPT,
                    "script block",
                    f"Stage '{stage.name}' contains a script block with arbitrary "
                    "Groovy; it was not analyzed or translated.",
                    tok.line,
                    tok.col,
                    "Rewrite the logic as plain shell steps or migrate manually.",
                )
                self._mark_stage_blocked(stage)
                self._advance()
                self._skip_step_tail()
                self._diagnose_steps_remainder(stage.name)
                return
            elif name == "withCredentials":
                self._advance()
                self._parse_with_credentials(stage, span)
                if stage.blocked:
                    self._diagnose_steps_remainder(stage.name)
                    return
            elif name == "stash":
                self._advance()
                self._parse_stash(stage, span)
                if stage.blocked:
                    self._diagnose_steps_remainder(stage.name)
                    return
            elif name == "unstash":
                self._advance()
                self._parse_unstash(stage, span)
                if stage.blocked:
                    self._diagnose_steps_remainder(stage.name)
                    return
            elif name in self._postlude_helper_names and self._library_resolver is not None:
                self._parse_library_call(stage, tok, span, is_local_helper=True)
                if stage.blocked:
                    self._diagnose_steps_remainder(stage.name)
                    return
            elif self._resolved_libraries and self._library_resolver is not None:
                self._parse_library_call(stage, tok, span, is_local_helper=False)
                if stage.blocked:
                    self._diagnose_steps_remainder(stage.name)
                    return
            else:
                message = (
                    f"Step '{name}' is not supported by the MVP; the enclosing "
                    "stage was not translated."
                )
                if name not in _WRAPPER_STEPS and self._step_has_closure():
                    message += " The step body was not analyzed."
                self._add(
                    PB_SYNTAX,
                    f"step '{name}'",
                    message,
                    tok.line,
                    tok.col,
                    "Check whether the step is a shared-library or plugin step and "
                    "migrate it deliberately.",
                )
                self._mark_stage_blocked(stage)
                self._advance()
                if name in _WRAPPER_STEPS:
                    self._diagnose_wrapper_body(stage.name)
                else:
                    self._skip_step_tail()
                self._diagnose_steps_remainder(stage.name)
                return

    def _parse_library_call(
        self,
        stage: Stage,
        tok,
        span: Span,
        *,
        is_local_helper: bool = False,
    ) -> None:
        """Parse and resolve one custom step against postlude helpers or declared, mapped libraries."""
        name = tok.value
        caller_path = self.source_path or "Jenkinsfile"
        root_frame = f"{caller_path}:{name}@{span.line}:{span.col}"
        if is_local_helper:
            self._reached_postlude_helpers.add(name)
        self._advance()  # consume step identifier

        def fail_call(message: str, line: int, col: int) -> None:
            self._findings.append(
                Finding(
                    code=PB_LIB_CALL,
                    severity="blocker",
                    construct=f"library call '{name}'",
                    message=message,
                    line=line,
                    col=col,
                    suggestion="Use literal string arguments in a supported shared-library call.",
                    call_chain=(root_frame,),
                )
            )
            self.library_inventory.calls.append(
                LibraryCallRecord(
                    name=name,
                    library=None,
                    status="blocked",
                    source_path=caller_path,
                    line=span.line,
                    col=span.col,
                    stage_name=stage.name,
                    chain=(root_frame,),
                    operations=(),
                )
            )
            self._mark_stage_blocked(stage)
            self._skip_step_tail()

        if self._peek().kind != LPAREN:
            fail_call(
                f"Library call '{name}' requires parentheses '(...)'. Call chain: {root_frame}.",
                span.line,
                span.col,
            )
            return

        self._advance()  # consume '('
        args: list[str] = []
        call_arg_dollar_spans: list[tuple[str, tuple[tuple[int, int, int], ...]]] = []
        while True:
            self._skip_newlines()
            cur = self._peek()
            if cur.kind == RPAREN:
                if args:
                    fail_call(
                        f"Library call '{name}' has a trailing comma. Call chain: {root_frame}.",
                        cur.line,
                        cur.col,
                    )
                    return
                self._advance()
                break
            if cur.kind in STRING_KINDS:
                dec = decode_string(cur.value, cur.kind, cur.line, cur.col)
                if dec.has_interpolation or dec.value is None:
                    fail_call(
                        f"Library call '{name}' argument {len(args) + 1} is not a literal string. Call chain: {root_frame}.",
                        cur.line,
                        cur.col,
                    )
                    return
                args.append(dec.value)
                if dec.dollar_spans:
                    call_arg_dollar_spans.append((dec.value, tuple(dec.dollar_spans)))
                self._advance()
            else:
                fail_call(
                    f"Library call '{name}' argument {len(args) + 1} is not a literal string. Call chain: {root_frame}.",
                    cur.line,
                    cur.col,
                )
                return
            self._skip_newlines()
            sep = self._peek()
            if sep.kind == COMMA:
                self._advance()
                continue
            if sep.kind == RPAREN:
                self._advance()
                break
            fail_call(
                f"Library call '{name}' has a malformed argument list. Call chain: {root_frame}.",
                sep.line,
                sep.col,
            )
            return

        after = self._peek()
        if after.kind == SEMI:
            self._advance()
        elif after.kind not in (NEWLINE, RBRACE, EOF):
            fail_call(
                f"Library call '{name}' has unsupported trailing tokens. Call chain: {root_frame}.",
                after.line,
                after.col,
            )
            return

        if is_local_helper:
            if name in self._invalid_postlude_helpers:
                self.library_inventory.calls.append(
                    LibraryCallRecord(
                        name=name,
                        library=None,
                        status="blocked",
                        source_path=caller_path,
                        line=span.line,
                        col=span.col,
                        stage_name=stage.name,
                        chain=(root_frame,),
                        operations=(),
                    )
                )
                self._mark_stage_blocked(stage)
                return
            lib_name = None
            cands = []
            res = self._library_resolver.resolve_local(
                name,
                args,
                caller=(caller_path, span.line, span.col, name),
            )
            self._reached_postlude_helpers.update(res.visited_local_helpers)
        else:
            cands = self._discovered_by_name.get(name, [])
            lib_name = (
                cands[0].library
                if len(cands) == 1
                else next(iter(self._resolved_libraries))
            )
            res = self._library_resolver.resolve(
                lib_name,
                name,
                args,
                caller=(caller_path, span.line, span.col, name),
            )

        binding_ids: list[str] = []
        cred_collision = False
        for cred in res.credentials:
            binding_id = self._alloc_binding_id()
            self.tool_inventory.credential_owners[binding_id] = tuple(self._tool_owners)
            names = (cred.variable,) if cred.variable else self._tool_library_credential_names(cred)
            self._retain_tool_credential_names(
                names, binding_id, cred.span, stage.name, cred.source_path, cred.call_chain,
            )
            binding_ids.append(binding_id)
            status = cred.status
            reason = cred.reason
            if (
                status == STATUS_PENDING
                and cred.variable is not None
                and self._variable_collides(stage, cred.variable)
            ):
                status = STATUS_UNSUPPORTED
                reason = (
                    f"variable '{cred.variable}' collides with an environment "
                    "variable of the same name"
                )
                cred_collision = True
                self._findings.append(
                    Finding(
                        code=PB_CRED,
                        severity="blocker",
                        construct="withCredentials binding",
                        message=f"Stage '{stage.name}' binds credentials; {reason}.",
                        line=cred.span.line,
                        col=cred.span.col,
                        suggestion=self._CRED_SUGGESTION,
                        source_path=cred.source_path,
                        call_chain=cred.call_chain,
                    )
                )
            self.inventory.append(
                CredentialBinding(
                    binding_id=binding_id,
                    binding_type=cred.binding_type,
                    credential_id=cred.credential_id,
                    variable=cred.variable,
                    secret_name=None,
                    status=status,
                    reason=reason,
                    stage_name=stage.name,
                    span=cred.span,
                    source_path=cred.source_path,
                    call_chain=cred.call_chain,
                )
            )

        if res.blocked or cred_collision:
            self._findings.extend(res.findings)
            chain = (
                res.findings[-1].call_chain
                if res.findings and res.findings[-1].call_chain
                else (root_frame,)
            )
            self.library_inventory.calls.append(
                LibraryCallRecord(
                    name=name,
                    library=lib_name if cands else None,
                    status="blocked",
                    source_path=caller_path,
                    line=span.line,
                    col=span.col,
                    stage_name=stage.name,
                    chain=chain,
                    operations=(),
                )
            )
            self._mark_stage_blocked(stage)
            return

        if lib_name is not None:
            loaded = self._resolved_libraries.get(lib_name)
            if loaded is not None and name not in loaded.vars:
                loaded.vars.append(name)
        for op in res.operations:
            if op.library is not None and op.var_name is not None:
                op_loaded = self._resolved_libraries.get(op.library)
                if op_loaded is not None and op.var_name not in op_loaded.vars:
                    op_loaded.vars.append(op.var_name)

        chain = (
            res.operations[-1].call_chain
            if res.operations and res.operations[-1].call_chain
            else (root_frame,)
        )
        status = "pending" if res.pending else "resolved"
        self.library_inventory.calls.append(
            LibraryCallRecord(
                name=name,
                library=lib_name,
                status=status,
                source_path=caller_path,
                line=span.line,
                col=span.col,
                stage_name=stage.name,
                chain=chain,
                operations=tuple(res.operations),
            )
        )
        self.library_inventory.operations.extend(res.operations)

        if res.pending:
            pending_kinds = ", ".join(sorted({op.kind for op in res.operations if op.pending}))
            self._findings.append(
                Finding(
                    code=PB_LIB_CALL,
                    severity="blocker",
                    construct=f"library call '{name}'",
                    message=(
                        f"Library call '{name}' contains pending operation(s) "
                        f"({pending_kinds}) that are not yet supported for emission. "
                        f"Call chain: {' -> '.join(chain)}."
                    ),
                    line=span.line,
                    col=span.col,
                    suggestion="Wait for stash/credential execution support or inline supported steps.",
                    call_chain=chain,
                )
            )
            self._mark_stage_blocked(stage)
            return

        for op in res.operations:
            op_binding_ids = tuple(binding_ids[idx] for idx in op.credential_refs)
            if op.kind == "stash":
                stage.steps.append(
                    Step(
                        kind="stash",
                        text=op.text or "",
                        span=op.span or span,
                        credential_binding_ids=op_binding_ids,
                        stash_includes=op.args[0] if op.args else "",
                        stash_excludes=op.args[1] if len(op.args) > 1 else None,
                        source_path=str(op.path) if op.path is not None else None,
                        call_chain=op.call_chain,
                    )
                )
            elif op.kind == "unstash":
                stage.steps.append(
                    Step(
                        kind="unstash",
                        text=op.text or "",
                        span=op.span or span,
                        credential_binding_ids=op_binding_ids,
                        source_path=str(op.path) if op.path is not None else None,
                        call_chain=op.call_chain,
                    )
                )
            elif op.kind == "echo" and not op.args:
                stage.steps.append(
                    Step(
                        kind="echo",
                        text=op.text or "",
                        span=op.span or span,
                        credential_binding_ids=op_binding_ids,
                        source_path=str(op.path) if op.path is not None else None,
                        call_chain=op.call_chain,
                    )
                )
            else:
                if op.library is None:
                    rel_script = f"scripts/_jenkinsfile/{op.func_name}-{op.step_index}.sh"
                else:
                    rel_script = (
                        f"scripts/{op.library}/{op.var_name}/{op.func_name}-{op.step_index}.sh"
                    )
                step_arg_spans = tuple(
                    (a_val, a_spans)
                    for a_val, a_spans in call_arg_dollar_spans
                    if a_val in op.args
                )
                stage.steps.append(
                    Step(
                        kind="sh",
                        text=op.text or "",
                        span=op.span or span,
                        credential_binding_ids=op_binding_ids,
                        args=op.args,
                        arg_dollar_spans=step_arg_spans,
                        script_path=rel_script,
                        source_path=str(op.path) if op.path is not None else None,
                        call_chain=op.call_chain,
                    )
                )

    def _parse_stash(self, stage: Stage, span: Span) -> None:
        parsed, next_pos, err = parse_stash_tokens(self._tokens, self._pos)
        if err is not None or parsed is None:
            self._add(
                PB_SYNTAX,
                "stash step",
                f"Unsupported stash step: {err or 'invalid syntax'}.",
                span.line,
                span.col,
                "Use stash name: '<literal>', includes: '<glob>'[, excludes: '<glob>'].",
            )
            self._mark_stage_blocked(stage)
            self._skip_step_tail()
            return
        self._pos = next_pos
        after = self._peek()
        if after.kind == SEMI:
            self._advance()
        elif after.kind not in (NEWLINE, RBRACE, EOF):
            self._add(
                PB_SYNTAX,
                "stash step",
                "stash step has unsupported trailing tokens.",
                after.line,
                after.col,
                "Use stash name: '<literal>', includes: '<glob>'[, excludes: '<glob>'].",
            )
            self._mark_stage_blocked(stage)
            self._skip_step_tail()
            return
        s_name, s_inc, s_exc = parsed
        stage.steps.append(
            Step(
                kind="stash",
                text=s_name,
                span=span,
                stash_includes=s_inc,
                stash_excludes=s_exc,
            )
        )

    def _parse_unstash(self, stage: Stage, span: Span) -> None:
        u_name, next_pos, err = parse_unstash_tokens(self._tokens, self._pos)
        if err is not None or u_name is None:
            self._add(
                PB_SYNTAX,
                "unstash step",
                f"Unsupported unstash step: {err or 'invalid syntax'}.",
                span.line,
                span.col,
                "Use unstash '<literal>'.",
            )
            self._mark_stage_blocked(stage)
            self._skip_step_tail()
            return
        self._pos = next_pos
        after = self._peek()
        if after.kind == SEMI:
            self._advance()
        elif after.kind not in (NEWLINE, RBRACE, EOF):
            self._add(
                PB_SYNTAX,
                "unstash step",
                "unstash step has unsupported trailing tokens.",
                after.line,
                after.col,
                "Use unstash '<literal>'.",
            )
            self._mark_stage_blocked(stage)
            self._skip_step_tail()
            return
        stage.steps.append(Step(kind="unstash", text=u_name, span=span))

    _CRED_SUGGESTION = (
        "Create GitHub Actions secrets and reference them explicitly "
        "(secrets.<NAME>); rewrite the bound step manually."
    )

    def _alloc_binding_id(self) -> str:
        self._binding_seq += 1
        return f"cred-{self._binding_seq}"

    def _legacy_cred_message(self, stage_name: str) -> str:
        return (
            f"Stage '{stage_name}' binds credentials; credentials are not "
            "migrated automatically. The step body was not analyzed."
        )

    def _look_ahead_credential_header(self) -> CredentialHeaderMatch:
        """Classify a withCredentials header without consuming tokens.

        The name token is already consumed. An accepted match points at the
        body ``{``; anything else is unsupported and left for opaque skipping.
        """
        return match_credential_header(self._tokens, self._pos)

    @staticmethod
    def _tool_credential_names(tokens, start: int) -> tuple[str, ...]:
        """Names from a complete known literal header, never from its body.

        Credential validation intentionally rejects some of these headers. This
        tools-only evidence neither resolves nor repairs a credential binding.
        """
        header = [t for t in tokens[start:start + 128] if t.kind != NEWLINE]
        if len(header) < 10 or [t.kind for t in header[:2]] != [LPAREN, LBRACKET]:
            return ()
        specs = {
            "string": (("variable",), ()),
            "file": (("variable",), ()),
            "usernamePassword": (("usernameVariable", "passwordVariable"), ()),
            "sshUserPrivateKey": (("keyFileVariable",), ("usernameVariable", "passphraseVariable")),
        }
        if header[2].kind != IDENT or header[2].value not in specs or header[3].kind != LPAREN:
            return ()
        required, optional = specs[header[2].value]
        args = {}
        i = 4
        while i + 3 < len(header):
            key, colon, value = header[i:i + 3]
            if (key.kind != IDENT or key.value in args or colon.kind != COLON
                    or value.kind not in (STRING_SQ, STRING_DQ)):
                return ()
            decoded = decode_string(value.value, value.kind, value.line, value.col)
            if decoded.has_interpolation or decoded.value is None:
                return ()
            args[key.value] = decoded.value
            i += 3
            if header[i].kind != COMMA:
                break
            i += 1
        if [t.kind for t in header[i:i + 4]] != [RPAREN, RBRACKET, RPAREN, LBRACE]:
            return ()
        if (not {"credentialsId", *required}.issubset(args)
                or not set(args).issubset({"credentialsId", *required, *optional})):
            return ()
        return tuple(dict.fromkeys(
            args[key] for key in (*required, *optional) if key in args
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", args[key])
        ))

    def _tool_library_credential_names(self, cred) -> tuple[str, ...]:
        # The body resolver already identified this exact credential boundary.
        # Look up only its recorded token in cached definitions; discover no
        # additional credentials or declarations in opaque helper source.
        resolver = self._library_resolver
        variables = list(resolver.vars.values())
        if resolver.local_var is not None:
            variables.append(resolver.local_var)
        for var in variables:
            if str(var.path) != cred.source_path:
                continue
            for definition in var.definitions:
                for index, tok in enumerate(definition.body):
                    if (tok.line == cred.span.line and tok.col == cred.span.col
                            and tok.kind == IDENT and tok.value == "withCredentials"):
                        return self._tool_credential_names(definition.body, index + 1)
        return ()

    def _retain_tool_credential_names(
        self, names, binding_id, span, stage_name, source_path, call_chain=(),
    ) -> None:
        for name in names:
            self.tool_inventory.environment.append(ToolEnvironmentEvidence(
                name, "credential", span, source_path, tuple(self._tool_owners),
                binding_id, call_chain, stage_name,
            ))

    def _append_binding(
        self,
        binding_id: str,
        binding_type: str,
        credential_id: str | None,
        variable: str | None,
        status: str,
        reason: str | None,
        stage_name: str,
        span: Span,
        variables: tuple[str, ...] = (),
    ) -> None:
        self.tool_inventory.credential_owners[binding_id] = tuple(self._tool_owners)
        self.inventory.append(
            CredentialBinding(
                binding_id=binding_id,
                binding_type=binding_type,
                credential_id=credential_id,
                variable=variable,
                secret_name=None,
                status=status,
                reason=reason,
                stage_name=stage_name,
                span=span,
                variables=variables,
            )
        )

    def _parse_with_credentials(self, stage: Stage, span: Span) -> None:
        """Translate one withCredentials step, or block it without mining an opaque body."""
        binding_id = self._alloc_binding_id()
        header = match_credential_header(self._tokens, self._pos, allow_pair=self.allow_username_password)
        pair = header.accepted and header.binding_type == "usernamePassword"
        self._retain_tool_credential_names(
            self._tool_credential_names(self._tokens, self._pos),
            binding_id, span, stage.name, self.source_path,
        )
        if not header.accepted or header.body_pos is None or (header.variable is None and not pair):
            self._append_binding(
                binding_id,
                header.binding_type,
                header.credential_id if not header.accepted else None,
                None,
                STATUS_UNSUPPORTED,
                header.reason,
                stage.name,
                span,
                variables=header.variables if not header.accepted else (),
            )
            self._add(
                PB_CRED,
                "withCredentials binding",
                self._legacy_cred_message(stage.name),
                span.line,
                span.col,
                self._CRED_SUGGESTION,
            )
            self._mark_stage_blocked(stage)
            self._skip_rejected_credential_tail()
            return

        self._pos = header.body_pos
        self._advance()  # '{'
        steps, failure = self._scan_credential_body(strict_pair=pair)
        reason = failure
        if reason is None and not pair and self._variable_collides(stage, header.variable):
            reason = (
                f"variable '{header.variable}' collides with an environment "
                "variable of the same name"
            )
        if reason is not None:
            self._append_binding(
                binding_id,
                header.binding_type,
                header.credential_id,
                header.variable,
                STATUS_UNSUPPORTED,
                reason,
                stage.name,
                span,
            )
            self._add(
                PB_CRED,
                "withCredentials binding",
                f"Stage '{stage.name}' binds credentials; {reason}.",
                span.line,
                span.col,
                self._CRED_SUGGESTION,
            )
            self._mark_stage_blocked(stage)
            return

        stage.steps.extend(
            replace(step, credential_binding_ids=(binding_id,)) for step in steps
        )
        self._append_binding(
            binding_id,
            header.binding_type,
            header.credential_id,
            header.variable,
            STATUS_PENDING,
            None,
            stage.name,
            span,
            variables=header.variables,
        )

    def _scan_credential_body(self, *, strict_pair: bool = False) -> tuple[list[Step], str | None]:
        """Parse a binding body into a local buffer. Never mutates stage.steps.

        Interpolation is recorded and scanning continues. An unknown, nested,
        or otherwise opaque step ends the scan; its contents are not mined.
        """
        steps: list[Step] = []
        saw_interp = False
        interp_kind = "sh"
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                if saw_interp:
                    return [], f"body contains an interpolated {interp_kind} argument"
                if not steps:
                    return [], "body is empty"
                return steps, None
            if tok.kind == EOF:
                return [], "body is unterminated"
            if tok.kind != IDENT:
                self._skip_credential_body_remainder()
                return [], "body contains an unsupported statement"
            name = tok.value
            span = Span(tok.line, tok.col)
            if name not in ("sh", "echo", "checkout"):
                self._skip_credential_body_remainder()
                return [], f"body contains unsupported step '{name}'"
            self._advance()
            if strict_pair:
                pos = self._pos
                while self._tokens[pos].kind == NEWLINE:
                    pos += 1
                if self._tokens[pos].kind == LPAREN:
                    pos += 1
                    while self._tokens[pos].kind == NEWLINE:
                        pos += 1
                if name == "checkout" or (name == "sh" and self._tokens[pos].kind not in (STRING_SQ, STRING_TS)):
                    self._skip_credential_body_remainder()
                    return [], "username/password body requires literal shell or echo"
            outcome, payload = self._read_body_step(name, span)
            if outcome == "interp":
                saw_interp = True
                interp_kind = name
                continue
            if outcome == "bad":
                self._skip_credential_body_remainder()
                return [], str(payload)
            steps.append(payload)

    def _read_body_step(self, name: str, span: Span) -> tuple[str, Step | str | None]:
        """Consume one supported body step. Does not emit PB-SYNTAX."""
        if name == "checkout":
            tok = self._peek()
            if tok.kind == IDENT and tok.value == "scm":
                self._advance()
                return "ok", Step(kind="checkout", text="checkout scm", span=span)
            return "bad", "body contains an unsupported checkout argument"
        if name == "echo":
            tok = self._peek()
            if tok.kind not in STRING_KINDS:
                return "bad", "body contains an unsupported echo argument"
            self._advance()
            decoded = self._decode_step_string(tok, "echo")
            if decoded is None:
                return "interp", None
            return "ok", Step(
                kind="echo",
                text=decoded.value,
                span=span,
                dollar_spans=tuple(decoded.dollar_spans),
            )
        tok = self._peek()
        if tok.kind == LPAREN:
            self._advance()
            self._skip_newlines()
            tok = self._peek()
            if tok.kind not in STRING_KINDS:
                return "bad", "body contains an unsupported sh argument"
            self._advance()
            self._skip_newlines()
            if self._peek().kind != RPAREN:
                return "bad", "body contains an unsupported sh argument"
            self._advance()
            decoded = self._decode_step_string(tok, "sh")
            if decoded is None:
                return "interp", None
            return "ok", Step(
                kind="sh",
                text=decoded.value,
                span=span,
                dollar_spans=tuple(decoded.dollar_spans),
            )
        if tok.kind in STRING_KINDS:
            self._advance()
            decoded = self._decode_step_string(tok, "sh")
            if decoded is None:
                return "interp", None
            return "ok", Step(
                kind="sh",
                text=decoded.value,
                span=span,
                dollar_spans=tuple(decoded.dollar_spans),
            )
        return "bad", "body contains an unsupported sh argument"

    def _skip_credential_body_remainder(self) -> None:
        """Skip the rest of a binding body, including the closing brace.

        Brace depth keeps nested closures opaque. No findings are emitted.
        """
        depth = 0
        while True:
            tok = self._advance()
            if tok.kind == EOF:
                return
            if tok.kind == LBRACE:
                depth += 1
            elif tok.kind == RBRACE:
                if depth == 0:
                    return
                depth -= 1

    def _variable_collides(self, stage: Stage, variable: str) -> bool:
        names = {var.name for var in stage.env}
        names.update(var.name for var in stage.parent_env)
        if self.pipeline is not None:
            names.update(var.name for var in self.pipeline.env)
        return variable in names

    def _stage_for_binding(self, entry: CredentialBinding) -> Stage | None:
        return find_stage_for_binding(self.pipeline, entry)

    def _check_matrix_env_and_credential_collisions(self) -> None:
        """Reject case-insensitive collisions between matrix axes and env/credential vars."""
        if self.pipeline is None:
            return
        for stage in self.pipeline.stages:
            if not (stage.is_matrix and stage.matrix is not None):
                continue
            axis_by_cf = {axis.name.casefold(): axis for axis in stage.matrix.axes}
            if not axis_by_cf:
                continue
            for scope_label, env_list, target in [
                ("pipeline environment", self.pipeline.env, stage),
                (f"stage '{stage.name}' environment", stage.env, stage),
            ]:
                for var in env_list:
                    axis = axis_by_cf.get(var.name.casefold())
                    if axis is not None:
                        self._add(
                            PB_MATRIX,
                            "matrix axis environment collision",
                            f"Environment variable '{var.name}' in {scope_label} collides "
                            f"with matrix axis '{axis.name}' in stage '{stage.name}'.",
                            var.span.line,
                            var.span.col,
                            "Rename the environment variable or the matrix axis so they do not collide.",
                        )
                        self._mark_stage_blocked(target)
            for inner in stage.matrix.stages:
                for var in inner.env:
                    axis = axis_by_cf.get(var.name.casefold())
                    if axis is not None:
                        self._add(
                            PB_MATRIX,
                            "matrix axis environment collision",
                            f"Environment variable '{var.name}' in matrix inner stage '{inner.name}' "
                            f"collides with matrix axis '{axis.name}'.",
                            var.span.line,
                            var.span.col,
                            "Rename the environment variable or the matrix axis so they do not collide.",
                        )
                        self._mark_stage_blocked(inner)
            inner_ids = {id(inner): inner for inner in stage.matrix.stages}
            for entry in list(self.inventory.entries):
                target_stage = self._stage_for_binding(entry)
                if target_stage is None or id(target_stage) not in inner_ids:
                    continue
                cand_vars = (
                    [entry.variable]
                    if entry.variable
                    else list(entry.variables)
                )
                for var_name in cand_vars:
                    axis = axis_by_cf.get(var_name.casefold())
                    if axis is None:
                        continue
                    reason = (
                        f"variable '{var_name}' collides with matrix axis '{axis.name}'"
                    )
                    if entry.status == STATUS_PENDING:
                        self.inventory.replace(
                            entry.binding_id,
                            status=STATUS_UNSUPPORTED,
                            secret_name=None,
                            reason=reason,
                        )
                    self._findings.append(
                        Finding(
                            code=PB_MATRIX,
                            severity="blocker",
                            construct="matrix axis credential collision",
                            message=(
                                f"Stage '{target_stage.name}' binds credentials; {reason}."
                            ),
                            line=entry.span.line,
                            col=entry.span.col,
                            suggestion=(
                                "Rename the credential binding variable or the matrix axis "
                                "so they do not collide."
                            ),
                            source_path=entry.source_path,
                            call_chain=entry.call_chain,
                        )
                    )
                    self._mark_stage_blocked(target_stage)
                    break

    def _apply_env_collisions(self) -> None:
        """Catch environment sections that appear after a committed binding."""
        for entry in list(self.inventory.entries):
            if entry.status != STATUS_PENDING or not entry.variable:
                continue
            stage = self._stage_for_binding(entry)
            if stage is None or not self._variable_collides(stage, entry.variable):
                continue
            reason = (
                f"variable '{entry.variable}' collides with an environment "
                "variable of the same name"
            )
            self.inventory.replace(
                entry.binding_id,
                status=STATUS_UNSUPPORTED,
                secret_name=None,
                reason=reason,
            )
            self._add(
                PB_CRED,
                "withCredentials binding",
                f"Stage '{entry.stage_name}' binds credentials; {reason}.",
                entry.span.line,
                entry.span.col,
                self._CRED_SUGGESTION,
            )
            self._mark_stage_blocked(stage)

    def _register_diagnosed_credential(self, stage_name: str, tok) -> None:
        """Record one unsupported entry. Do not enter the body or resolve it."""
        header = self._look_ahead_credential_header()
        binding_id = self._alloc_binding_id()
        self._retain_tool_credential_names(
            self._tool_credential_names(self._tokens, self._pos),
            binding_id, Span(tok.line, tok.col), stage_name, self.source_path,
        )
        self._append_binding(
            binding_id,
            header.binding_type,
            header.credential_id,
            header.variable if header.accepted else None,
            STATUS_UNSUPPORTED,
            "withCredentials was reached only through diagnostic traversal; "
            "the body was not analyzed and the binding is not resolvable",
            stage_name,
            Span(tok.line, tok.col),
            variables=header.variables,
        )

    def _parse_sh(self, stage: Stage, span: Span) -> None:
        tok = self._peek()
        if tok.kind == LPAREN:
            self._advance()
            self._skip_newlines()
            tok = self._peek()
            if tok.kind in STRING_KINDS:
                self._advance()
                self._add_sh_step(stage, tok, span)
                if self._peek().kind == RPAREN:
                    self._advance()
                else:
                    self._add(
                        PB_SYNTAX,
                        "sh step",
                        "Expected ')' after the sh script string.",
                        self._peek().line,
                        self._peek().col,
                        "Use sh('command').",
                    )
                    self._skip_remaining_arguments()
                return
            self._add(
                PB_SYNTAX,
                "sh step",
                "sh with named arguments (label:, script:) is not supported by "
                "the MVP; the enclosing stage was not translated.",
                tok.line,
                tok.col,
                "Use sh '<command>' and set the environment explicitly if needed.",
            )
            stage.blocked = True
            self._skip_remaining_arguments()
            return
        if tok.kind in STRING_KINDS:
            self._advance()
            self._add_sh_step(stage, tok, span)
            return
        self._add(
            PB_SYNTAX,
            "sh step",
            "sh requires a string argument in the supported subset.",
            tok.line,
            tok.col,
            "Use sh '<command>'.",
        )
        stage.blocked = True
        self._skip_statement()

    def _add_sh_step(self, stage: Stage, tok, span: Span) -> None:
        decoded = self._decode_step_string(tok, "sh")
        if decoded is None:
            self._mark_stage_blocked(stage)
            return
        stage.steps.append(
            Step(kind="sh", text=decoded.value, span=span, dollar_spans=tuple(decoded.dollar_spans))
        )

    def _parse_echo(self, stage: Stage, span: Span) -> None:
        tok = self._peek()
        # This provisional typed node is usable only when the entire standalone
        # parameters contract passes analysis. Never evaluate Groovy.
        if self.allow_parameters:
            offset = 1 if tok.kind == LPAREN else 0
            head, dot, name = (self._peek(offset + i) for i in range(3))
            end = offset + 3
            if (head.kind == IDENT and head.value == "params" and dot.kind == DOT
                    and name.kind == IDENT and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name.value)
                    and (not offset or self._peek(end).kind == RPAREN)
                    and self._peek(end + offset).kind in (NEWLINE, SEMI, RBRACE)):
                for _ in range(end + offset):
                    self._advance()
                stage.steps.append(Step(kind="echo", text="", span=span,
                                        parameter_reference=name.value))
                return
        if tok.kind in STRING_KINDS:
            self._advance()
            decoded = self._decode_step_string(tok, "echo")
            if decoded is None:
                self._mark_stage_blocked(stage)
                return
            stage.steps.append(
                Step(kind="echo", text=decoded.value, span=span, dollar_spans=tuple(decoded.dollar_spans))
            )
            return
        self._add(
            PB_SYNTAX,
            "echo step",
            "echo requires a string argument in the supported subset.",
            tok.line,
            tok.col,
            "Use echo '<message>'.",
        )
        stage.blocked = True
        self._skip_step_tail()

    def _parse_checkout(self, stage: Stage, span: Span) -> None:
        tok = self._peek()
        if tok.kind == IDENT and tok.value == "scm":
            self._advance()
            stage.steps.append(Step(kind="checkout", text="checkout scm", span=span))
            return
        self._add(
            PB_SYNTAX,
            "checkout step",
            "Only 'checkout scm' is supported by the MVP; the enclosing stage "
            "was not translated.",
            tok.line,
            tok.col,
            "Use 'checkout scm' or configure actions/checkout deliberately.",
        )
        stage.blocked = True
        self._skip_step_tail()


    # ---- diagnostic traversal ------------------------------------------
    #
    # Diagnosis is read-only: it reports declarative constructs found inside
    # scopes where translation is ineligible. It never appends a Step, never
    # creates a Stage for the model, and never changes blocker state. Opaque
    # bodies (script, shared libraries, agent internals, when expressions,
    # post closures, unknown step closures) are reported once and skipped.

    _BOUNDARY_SUFFIX = " Nested content in this block was not analyzed."

    def _add_scoped(
        self,
        code: str,
        construct: str,
        message: str,
        line: int,
        col: int,
        suggestion: str,
    ) -> None:
        if self._scope:
            message = f"In {' → '.join(self._scope)}: {message}"
        self._add(code, construct, message, line, col, suggestion)

    def _depth_limited(self) -> bool:
        if self._diag_depth < _MAX_DIAGNOSTIC_DEPTH:
            return False
        tok = self._peek()
        self._add_scoped(
            PB_SYNTAX,
            "diagnostic traversal limit",
            f"Diagnostic traversal stopped at the nesting depth limit "
            f"({_MAX_DIAGNOSTIC_DEPTH}); deeper content was not analyzed.",
            tok.line,
            tok.col,
            "Review the nested structure manually; the draft stays disabled.",
        )
        self._skip_rest_of_block()
        return True

    def _diagnose_stage_body(self, stage_name: str, *, approval_owner: Stage | None = None) -> None:
        """Diagnose the inside of a stage body (opening brace consumed)."""
        self._scope.append(f"stage '{stage_name}'")
        try:
            self._diagnose_stage_sections(stage_name, approval_owner=approval_owner)
        finally:
            self._scope.pop()

    def _diagnose_stage_remainder(self, stage_name: str) -> None:
        """Diagnose remaining siblings after translation stopped (inside a stage)."""
        self._diagnose_stage_body(stage_name)

    def _diagnose_steps_remainder(self, stage_name: str) -> None:
        """Diagnose the rest of a steps list (opening brace already consumed)."""
        self._scope.append(f"stage '{stage_name}'")
        try:
            self._diagnose_steps_body(stage_name)
        finally:
            self._scope.pop()

    def _diagnose_triggered(self, stage_name: str, kind: str) -> None:
        """Diagnose the eligible body of the construct that blocked a stage."""
        self._scope.append(f"stage '{stage_name}'")
        try:
            if kind == "parallel":
                self._diagnose_parallel_block()
            elif kind == "matrix":
                self._diagnose_matrix_block()
            elif kind == "stages":
                self._diagnose_stages_block()
        finally:
            self._scope.pop()

    def _diagnose_stage_sections(self, stage_name: str, *, approval_owner: Stage | None = None) -> None:
        self.tool_inventory.incomplete_analysis = True
        if self._depth_limited():
            return
        self._diag_depth += 1
        try:
            while True:
                self._skip_newlines()
                tok = self._peek()
                if approval_owner is not None and tok.kind == SEMI:
                    self._advance()
                    continue
                if tok.kind == RBRACE:
                    self._advance()
                    return
                if tok.kind == EOF:
                    self._add_scoped(
                        PB_SYNTAX,
                        "stage block",
                        "Unterminated stage block; analysis of this scope stopped.",
                        tok.line,
                        tok.col,
                        "Add the missing '}'.",
                    )
                    return
                if tok.kind != IDENT:
                    self._add_scoped(
                        PB_SYNTAX,
                        "stage section",
                        f"Unrecognized declarative syntax "
                        f"'{tok.value or tok.kind}' in the stage body; analysis "
                        "of this scope stopped.",
                        tok.line,
                        tok.col,
                        "Use stage sections only (agent, environment, steps, ...).",
                    )
                    self._skip_rest_of_block()
                    return
                section = self._advance()
                if approval_owner is not None and section.value in {"when", "parallel", "matrix", "stages"}:
                    self.input_approvals = [
                        replace(item, issue="input requires a standalone sequential stage without when")
                        if item.owner == approval_owner.span else item
                        for item in self.input_approvals
                    ]
                self._diagnose_stage_section(stage_name, section, approval_owner=approval_owner)
        finally:
            self._diag_depth -= 1

    def _diagnose_stage_section(self, stage_name: str, section, *, approval_owner: Stage | None = None) -> None:
        name = section.value
        if name == "agent":
            self._diagnose_agent()
        elif name == "environment":
            self._diagnose_environment_block()
        elif name == "steps":
            self._diagnose_steps_section(stage_name)
        elif name == "when":
            self._add_scoped(
                PB_WHEN,
                "when condition",
                "A `when` condition is not supported by the MVP; conditional "
                "execution was not translated." + self._BOUNDARY_SUFFIX,
                section.line,
                section.col,
                "Translate to job/step-level 'if' conditions deliberately.",
            )
            self._skip_opaque_body()
        elif name == "input":
            self._add_scoped(
                PB_INPUT,
                "input approval gate",
                "An `input` approval gate waits for interactive approval; no "
                "workflow_dispatch equivalent exists." + self._BOUNDARY_SUFFIX,
                section.line,
                section.col,
                "Use a GitHub environment with required reviewers.",
            )
            if approval_owner is None:
                self._skip_opaque_body()
            else:
                self._inventory_input(section, approval_owner, diagnostic=True)
        elif name == "options":
            self._add_scoped(
                PB_SYNTAX,
                "options directive",
                "The `options` directive changes stage behavior and is not "
                "supported by the MVP." + self._BOUNDARY_SUFFIX,
                section.line,
                section.col,
                "Migrate the option deliberately (e.g. timeout via timeout-minutes).",
            )
            self._skip_opaque_body()
        elif name == "tools":
            self._add_scoped(
                PB_TOOLS,
                "tools section",
                "The `tools` section is not supported by the MVP; Jenkins-managed "
                "tool installs have no automatic equivalent." + self._BOUNDARY_SUFFIX,
                section.line,
                section.col,
                "Install the tools explicitly in the workflow.",
            )
            self._parse_tools(section)
        elif name == "post":
            self._add_scoped(
                PB_POST,
                "post section",
                "A `post` section is not supported by the MVP; post conditions "
                "and their steps were not translated." + self._BOUNDARY_SUFFIX,
                section.line,
                section.col,
                "Translate post conditions to job-level steps with explicit conditions.",
            )
            self._skip_opaque_body()
        elif name == "parallel":
            branches = self._scan_parallel_branch_names()
            message = "`parallel` execution is not supported by the MVP."
            if branches:
                message += " Branches: " + ", ".join(
                    f"'{branch}'" for branch in branches
                ) + "."
            self._add_scoped(
                PB_PARALLEL,
                "parallel execution",
                message,
                section.line,
                section.col,
                "Split into separate jobs with explicit needs/dependencies.",
            )
            self._diagnose_parallel_block()
        elif name == "matrix":
            axes = self._scan_matrix_axis_names()
            message = "`matrix` execution is not supported by the MVP."
            if axes:
                message += " Axes: " + ", ".join(f"'{axis}'" for axis in axes) + "."
            self._add_scoped(
                PB_MATRIX,
                "matrix execution",
                message,
                section.line,
                section.col,
                "Translate to a workflow matrix strategy deliberately.",
            )
            self._diagnose_matrix_block()
        elif name == "stages":
            self._add_scoped(
                PB_SYNTAX,
                "nested stages",
                "Nested `stages` are not supported by the MVP.",
                section.line,
                section.col,
                "Migrate the construct deliberately (see documentation).",
            )
            self._diagnose_stages_block()
        else:
            self._add_scoped(
                PB_SYNTAX,
                "stage section",
                f"Unknown stage section '{name}'; analysis of this scope stopped.",
                section.line,
                section.col,
                "Move it into steps or migrate manually.",
            )
            self._skip_rest_of_block()

    def _skip_opaque_body(self) -> None:
        """Skip a section body that is never interpreted as declarative syntax."""
        self._skip_newlines()
        if self._peek().kind == LBRACE:
            self._skip_balanced(LBRACE, RBRACE)
        else:
            self._skip_step_tail()

    def _diagnose_agent(self) -> None:
        self._skip_newlines()
        nxt = self._peek()
        if nxt.kind == IDENT and nxt.value == "any":
            self._advance()
            return
        if nxt.kind == IDENT and nxt.value == "none":
            self._advance()
            self._add_scoped(
                PB_AGENT,
                "agent declaration",
                "'agent none' requires per-stage agents, which are not "
                "supported by the MVP.",
                nxt.line,
                nxt.col,
                "Choose the runner deliberately (runs-on).",
            )
            return
        if nxt.kind == LBRACE:
            self._add_scoped(
                PB_AGENT,
                "agent declaration",
                "Custom agents (label, node, docker, dockerfile, kubernetes) are "
                "not supported by the MVP; the agent configuration was not analyzed.",
                nxt.line,
                nxt.col,
                "Choose the runner deliberately (runs-on) and document tool needs.",
            )
            self._skip_balanced(LBRACE, RBRACE)
            return
        self._add_scoped(
            PB_SYNTAX,
            "agent declaration",
            "Could not parse the agent declaration.",
            nxt.line,
            nxt.col,
            "Use 'agent any' or migrate manually.",
        )
        self._skip_statement()

    def _diagnose_environment_block(self) -> None:
        """Read-only environment scan: no EnvVar is kept and no scope is blocked."""
        self._env_block(None, "environment block")

    def _diagnose_steps_section(self, stage_name: str) -> None:
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add_scoped(
                PB_SYNTAX,
                "steps section",
                "Expected '{' after 'steps'.",
                tok.line,
                tok.col,
                "Use steps { ... }.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        self._diagnose_steps_body(stage_name)

    def _diagnose_steps_body(self, stage_name: str) -> None:
        self.tool_inventory.incomplete_analysis = True
        if self._depth_limited():
            return
        self._diag_depth += 1
        try:
            while True:
                self._skip_newlines()
                tok = self._peek()
                if tok.kind == RBRACE:
                    self._advance()
                    return
                if tok.kind == EOF:
                    self._add_scoped(
                        PB_SYNTAX,
                        "steps section",
                        "Unterminated steps block; analysis of this scope stopped.",
                        tok.line,
                        tok.col,
                        "Add the missing '}'.",
                    )
                    return
                if tok.kind != IDENT:
                    self._add_scoped(
                        PB_SYNTAX,
                        "step",
                        f"Unrecognized step syntax '{tok.value or tok.kind}' in "
                        "the steps block; analysis of this scope stopped.",
                        tok.line,
                        tok.col,
                        "Use supported steps only (sh, echo, checkout scm).",
                    )
                    self._skip_rest_of_block()
                    return
                name_tok = self._advance()
                self._diagnose_step(stage_name, name_tok.value, name_tok)
        finally:
            self._diag_depth -= 1

    def _diagnose_supported_step(self, name: str) -> None:
        """Validate a supported step's arguments without translating it."""
        if name == "sh":
            self._diagnose_sh_arguments()
        elif name == "echo":
            self._diagnose_echo_arguments()
        else:
            self._diagnose_checkout_arguments()

    def _diagnose_sh_arguments(self) -> None:
        tok = self._peek()
        if tok.kind == LPAREN:
            self._advance()
            self._skip_newlines()
            tok = self._peek()
            if tok.kind in STRING_KINDS:
                self._advance()
                self._decode_step_string(tok, "sh", scoped=True)
                self._note_dynamic_continuation("sh")
                if self._peek().kind == RPAREN:
                    self._advance()
                else:
                    self._add_scoped(
                        PB_SYNTAX,
                        "sh step",
                        "Expected ')' after the sh script string.",
                        self._peek().line,
                        self._peek().col,
                        "Use sh('command').",
                    )
                    self._skip_remaining_arguments()
                return
            self._add_scoped(
                PB_SYNTAX,
                "sh step",
                "sh with named arguments (label:, script:) is not supported by "
                "the MVP; the enclosing stage was not translated.",
                tok.line,
                tok.col,
                "Use sh '<command>' and set the environment explicitly if needed.",
            )
            self._skip_remaining_arguments()
            return
        if tok.kind in STRING_KINDS:
            self._advance()
            self._decode_step_string(tok, "sh", scoped=True)
            self._note_dynamic_continuation("sh")
            return
        self._add_scoped(
            PB_SYNTAX,
            "sh step",
            "sh requires a string argument in the supported subset.",
            tok.line,
            tok.col,
            "Use sh '<command>'.",
        )
        self._consume_dynamic_argument()

    def _diagnose_echo_arguments(self) -> None:
        tok = self._peek()
        if tok.kind in STRING_KINDS:
            self._advance()
            self._decode_step_string(tok, "echo", scoped=True)
            self._note_dynamic_continuation("echo")
            return
        self._add_scoped(
            PB_SYNTAX,
            "echo step",
            "echo requires a string argument in the supported subset.",
            tok.line,
            tok.col,
            "Use echo '<message>'.",
        )
        self._consume_dynamic_argument()

    def _diagnose_checkout_arguments(self) -> None:
        tok = self._peek()
        if tok.kind == IDENT and tok.value == "scm":
            self._advance()
            return
        self._add_scoped(
            PB_SYNTAX,
            "checkout step",
            "Only 'checkout scm' is supported by the MVP; the enclosing stage "
            "was not translated.",
            tok.line,
            tok.col,
            "Use 'checkout scm' or configure actions/checkout deliberately.",
        )
        self._consume_dynamic_argument()

    def _note_dynamic_continuation(self, context: str) -> None:
        """A literal followed by an operator is still a dynamic expression."""
        tok = self._peek()
        if tok.kind in (NEWLINE, SEMI, RBRACE, RPAREN, EOF) or tok.kind == IDENT:
            return
        self._add_scoped(
            PB_INTERP,
            f"Groovy dynamic expression in {context}",
            "The step argument continues as a dynamic Groovy expression; "
            "it was not evaluated or translated.",
            tok.line,
            tok.col,
            "Use a literal string, or compute the value in a workflow step deliberately.",
        )
        self._skip_diagnostic_argument()

    def _consume_dynamic_argument(self) -> None:
        """Consume one non-literal argument without interpreting it."""
        if self._peek().kind == LPAREN:
            self._skip_step_tail()
            return
        self._skip_diagnostic_argument()

    def _skip_diagnostic_argument(self) -> None:
        """Consume one diagnostic argument, stopping before a top-level terminator.

        Terminators are a newline or semicolon, or a closer that belongs to
        the enclosing call or block. Nested (), [], and {} keep semicolons
        that appear inside them. String tokens are atomic, so a semicolon
        inside a string is not a terminator. Shared statement recovery is
        unchanged: translation still uses ``_skip_statement``.
        """
        depth = 0
        while True:
            tok = self._peek()
            if tok.kind == EOF:
                return
            if tok.kind in (LPAREN, LBRACE, LBRACKET):
                depth += 1
                self._advance()
                continue
            if tok.kind in (RPAREN, RBRACE, RBRACKET):
                if depth == 0:
                    return
                depth -= 1
                self._advance()
                continue
            if depth == 0 and tok.kind in (NEWLINE, SEMI):
                return
            self._advance()

    def _diagnose_step(self, stage_name: str, name: str, tok) -> None:
        if name in ("sh", "echo", "checkout"):
            # The name is in the supported subset, but the argument form may
            # not be. Validate it and never record a Step.
            self._diagnose_supported_step(name)
            return
        if name == "script":
            self._add_scoped(
                PB_SCRIPT,
                "script block",
                "A `script` block contains arbitrary Groovy; it was not analyzed "
                "or translated." + self._BOUNDARY_SUFFIX,
                tok.line,
                tok.col,
                "Rewrite the logic as plain shell steps or migrate manually.",
            )
            self._skip_step_tail()
            return
        if name == "withCredentials":
            self._register_diagnosed_credential(stage_name, tok)
            self._add_scoped(
                PB_CRED,
                "withCredentials binding",
                "`withCredentials` binds credentials; credentials are not "
                "migrated automatically." + self._BOUNDARY_SUFFIX,
                tok.line,
                tok.col,
                "Create GitHub Actions secrets and reference them explicitly "
                "(secrets.<NAME>); rewrite the bound step manually.",
            )
            self._skip_rejected_credential_tail()
            return
        message = (
            f"Step '{name}' is not supported by the MVP; the enclosing stage "
            "was not translated."
        )
        if name in _WRAPPER_STEPS:
            self._add_scoped(
                PB_SYNTAX,
                f"step '{name}'",
                message,
                tok.line,
                tok.col,
                "Check whether the step is a shared-library or plugin step and "
                "migrate it deliberately.",
            )
            self._diagnose_wrapper_body(stage_name)
            return
        if self._step_has_closure():
            message += " The step body was not analyzed."
        self._add_scoped(
            PB_SYNTAX,
            f"step '{name}'",
            message,
            tok.line,
            tok.col,
            "Check whether the step is a shared-library or plugin step and "
            "migrate it deliberately.",
        )
        self._skip_step_tail()

    def _diagnose_wrapper_body(self, stage_name: str) -> None:
        """Consume a step wrapper's arguments, then diagnose its steps body."""
        self._skip_newlines()
        if self._peek().kind == LPAREN:
            self._skip_balanced(LPAREN, RPAREN)
        self._skip_newlines()
        if self._peek().kind == LBRACE:
            self._advance()  # '{'
            self._diagnose_steps_body(stage_name)
        else:
            self._skip_step_tail()

    def _diagnose_parallel_block(self) -> None:
        self._skip_newlines()
        if self._peek().kind == LPAREN:
            self._skip_balanced(LPAREN, RPAREN)
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add_scoped(
                PB_SYNTAX,
                "parallel block",
                "Could not parse the `parallel` block; analysis of this scope "
                "stopped.",
                tok.line,
                tok.col,
                "Use parallel { stage('Name') { ... } }.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                self._add_scoped(
                    PB_SYNTAX,
                    "parallel block",
                    "Unterminated `parallel` block; analysis of this scope stopped.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind == IDENT and tok.value == "stage":
                header = self._advance()
                self._diagnose_stage_directive(header, "parallel branch")
                continue
            if tok.kind == IDENT and tok.value == "tools":
                self._advance()
                self._add_scoped(PB_TOOLS, "parallel tools", "Parallel container tools remain blocked.",
                                 tok.line, tok.col, "Move tools to a reviewed supported scope.")
                self._parse_tools(tok, scope="parallel")
                continue
            self._add_scoped(
                PB_SYNTAX,
                "parallel block",
                f"Unexpected '{tok.value or tok.kind}' in the `parallel` block; "
                "analysis of this scope stopped.",
                tok.line,
                tok.col,
                "Use parallel { stage('Name') { ... } }.",
            )
            self._skip_rest_of_block()
            return

    def _diagnose_matrix_block(self) -> None:
        self._skip_newlines()
        if self._peek().kind == LPAREN:
            self._skip_balanced(LPAREN, RPAREN)
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add_scoped(
                PB_SYNTAX,
                "matrix block",
                "Could not parse the `matrix` block; analysis of this scope stopped.",
                tok.line,
                tok.col,
                "Use matrix { axes { ... } stages { ... } }.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                self._add_scoped(
                    PB_SYNTAX,
                    "matrix block",
                    "Unterminated `matrix` block; analysis of this scope stopped.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind == IDENT and tok.value == "axes":
                self._advance()
                self._skip_opaque_body()
                continue
            if tok.kind == IDENT and tok.value == "stages":
                self._advance()
                self._diagnose_stages_block(tools_scope="matrix-inner")
                continue
            if tok.kind == IDENT and tok.value == "tools":
                self._advance()
                self._add_scoped(PB_TOOLS, "matrix tools", "Matrix tools remain blocked.",
                                 tok.line, tok.col, "Migrate tools deliberately.")
                self._parse_tools(tok, scope="matrix")
                continue
            self._add_scoped(
                PB_SYNTAX,
                "matrix block",
                f"Unexpected '{tok.value or tok.kind}' in the `matrix` block; "
                "analysis of this scope stopped.",
                tok.line,
                tok.col,
                "Use matrix { axes { ... } stages { ... } }.",
            )
            self._skip_rest_of_block()
            return

    def _diagnose_stages_block(self, tools_scope: str = "nested-stage") -> None:
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add_scoped(
                PB_SYNTAX,
                "stages section",
                "Expected '{' after 'stages'.",
                tok.line,
                tok.col,
                "Fix the stages block syntax.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        while True:
            self._skip_newlines()
            tok = self._peek()
            if tok.kind == RBRACE:
                self._advance()
                return
            if tok.kind == EOF:
                self._add_scoped(
                    PB_SYNTAX,
                    "stages section",
                    "Unterminated stages block; analysis of this scope stopped.",
                    tok.line,
                    tok.col,
                    "Add the missing '}'.",
                )
                return
            if tok.kind == IDENT and tok.value == "stage":
                header = self._advance()
                self._diagnose_stage_directive(header, "nested stage", tools_scope=tools_scope)
                continue
            self._add_scoped(
                PB_SYNTAX,
                "stages section",
                f"Unexpected '{tok.value or tok.kind}' in the stages block; "
                "analysis of this scope stopped.",
                tok.line,
                tok.col,
                "Only stage directives are supported.",
            )
            self._skip_rest_of_block()
            return

    def _diagnose_stage_directive(self, header, label_kind: str, tools_scope: str = "parallel-branch") -> None:
        """Diagnose `stage('Name') { ... }` without creating a model Stage."""
        self._skip_newlines()
        name = "<unparsed stage>"
        if self._peek().kind != LPAREN:
            tok = self._peek()
            self._add_scoped(
                PB_SYNTAX,
                "stage directive",
                "Expected '(' after 'stage'.",
                tok.line,
                tok.col,
                "Use stage('Name') { ... }.",
            )
            self._skip_statement()
            return
        self._advance()  # '('
        name_tok = self._peek()
        if name_tok.kind in STRING_KINDS:
            self._advance()
            decoded = decode_string(
                name_tok.value, name_tok.kind, name_tok.line, name_tok.col
            )
            if decoded.has_interpolation:
                interp = decoded.interpolations[0]
                self._add_scoped(
                    PB_INTERP,
                    "Groovy interpolated stage name",
                    f"Stage name uses interpolation ('{interp.text}').",
                    interp.line,
                    interp.col,
                    "Use a literal stage name.",
                )
            else:
                name = decoded.value
        else:
            self._add_scoped(
                PB_SYNTAX,
                "stage directive",
                "Stage name must be a string literal.",
                name_tok.line,
                name_tok.col,
                "Use stage('Name') { ... }.",
            )
        if self._peek().kind == RPAREN:
            self._advance()
        else:
            self._add_scoped(
                PB_SYNTAX,
                "stage directive",
                "Expected ')' after the stage name.",
                self._peek().line,
                self._peek().col,
                "Use stage('Name') { ... }.",
            )
        self._skip_newlines()
        if self._peek().kind != LBRACE:
            tok = self._peek()
            self._add_scoped(
                PB_SYNTAX,
                "stage directive",
                "Expected '{' to open the stage body.",
                tok.line,
                tok.col,
                "Use stage('Name') { ... }.",
            )
            self._skip_statement()
            return
        self._advance()  # '{'
        self._scope.append(f"{label_kind} '{name}'")
        try:
            with self._tool_owner(name, Span(header.line, header.col), tools_scope):
                self._diagnose_stage_sections(name)
        finally:
            self._scope.pop()

    # ---- non-destructive token scans -----------------------------------

    def _skip_nl_from(self, index: int) -> int:
        while (
            index < len(self._tokens)
            and self._tokens[index].kind in (NEWLINE, SEMI)
        ):
            index += 1
        return index

    def _block_start_index(self) -> int | None:
        """Index of the next '{' after optional arguments, without consuming."""
        index = self._skip_nl_from(self._pos)
        if index < len(self._tokens) and self._tokens[index].kind == LPAREN:
            depth = 0
            while index < len(self._tokens):
                kind = self._tokens[index].kind
                if kind == LPAREN:
                    depth += 1
                elif kind == RPAREN:
                    depth -= 1
                    if depth == 0:
                        index += 1
                        break
                index += 1
            index = self._skip_nl_from(index)
        if index < len(self._tokens) and self._tokens[index].kind == LBRACE:
            return index
        return None

    def _scan_parallel_branch_names(self) -> list[str]:
        start = self._block_start_index()
        if start is None:
            return []
        names: list[str] = []
        depth = 0
        index = start
        while index < len(self._tokens):
            tok = self._tokens[index]
            if tok.kind == LBRACE:
                depth += 1
            elif tok.kind == RBRACE:
                depth -= 1
                if depth == 0:
                    break
            elif depth == 1 and tok.kind == IDENT and tok.value == "stage":
                name_index = self._skip_nl_from(index + 1)
                if (
                    name_index < len(self._tokens)
                    and self._tokens[name_index].kind == LPAREN
                ):
                    name_index = self._skip_nl_from(name_index + 1)
                    if (
                        name_index < len(self._tokens)
                        and self._tokens[name_index].kind in STRING_KINDS
                    ):
                        tok_name = self._tokens[name_index]
                        decoded = decode_string(
                            tok_name.value, tok_name.kind, tok_name.line, tok_name.col
                        )
                        if not decoded.has_interpolation:
                            names.append(decoded.value)
            index += 1
        return names

    def _scan_matrix_axis_names(self) -> list[str]:
        start = self._block_start_index()
        if start is None:
            return []
        names: list[str] = []
        depth = 0
        index = start
        while index < len(self._tokens):
            tok = self._tokens[index]
            if tok.kind == LBRACE:
                depth += 1
            elif tok.kind == RBRACE:
                depth -= 1
                if depth == 0:
                    break
            elif (
                depth == 1
                and tok.kind == IDENT
                and tok.value == "axes"
            ):
                axes_start = self._skip_nl_from(index + 1)
                if (
                    axes_start < len(self._tokens)
                    and self._tokens[axes_start].kind == LBRACE
                ):
                    axes_depth = 0
                    cursor = axes_start
                    while cursor < len(self._tokens):
                        inner = self._tokens[cursor]
                        if inner.kind == LBRACE:
                            axes_depth += 1
                        elif inner.kind == RBRACE:
                            axes_depth -= 1
                            if axes_depth == 0:
                                break
                        elif (
                            axes_depth == 2
                            and inner.kind == IDENT
                            and inner.value == "name"
                        ):
                            value_index = self._skip_nl_from(cursor + 1)
                            if (
                                value_index < len(self._tokens)
                                and self._tokens[value_index].kind in STRING_KINDS
                            ):
                                tok_name = self._tokens[value_index]
                                decoded = decode_string(
                                    tok_name.value,
                                    tok_name.kind,
                                    tok_name.line,
                                    tok_name.col,
                                )
                                if not decoded.has_interpolation:
                                    names.append(decoded.value)
                        cursor += 1
                    index = cursor
            index += 1
        return names

    def _step_has_closure(self) -> bool:
        """Whether the step at the current position is followed by a closure."""
        index = self._skip_nl_from(self._pos)
        if index < len(self._tokens) and self._tokens[index].kind == LPAREN:
            depth = 0
            while index < len(self._tokens):
                kind = self._tokens[index].kind
                if kind == LPAREN:
                    depth += 1
                elif kind == RPAREN:
                    depth -= 1
                    if depth == 0:
                        index += 1
                        break
                index += 1
            index = self._skip_nl_from(index)
        elif (
            index < len(self._tokens)
            and self._tokens[index].kind in STRING_KINDS
        ):
            index = self._skip_nl_from(index + 1)
        elif (
            index < len(self._tokens)
            and self._tokens[index].kind == IDENT
            and self._tokens[index].value == "scm"
        ):
            index = self._skip_nl_from(index + 1)
        return (
            index < len(self._tokens)
            and self._tokens[index].kind == LBRACE
        )


def parse(
    source: str,
    library_map: LibraryMap | None = None,
    source_path: str | Path | None = None,
    allow_username_password: bool = False,
    allow_parameters: bool = False,
    allow_stage_post: bool = False,
    allow_pipeline_post: bool = False,
    reviewed_input: Span | None = None,
) -> ParseResult:
    return _Parser(source, library_map=library_map, source_path=source_path,
                   allow_username_password=allow_username_password, allow_parameters=allow_parameters,
                   allow_stage_post=allow_stage_post, allow_pipeline_post=allow_pipeline_post,
                   reviewed_input=reviewed_input).parse()
