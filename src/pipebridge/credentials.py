"""Explicit Jenkins credential-ID → GitHub secret-name mapping.

The mapping file contains names only. This module never reads a secret
value, invokes ``gh``, or contacts GitHub.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .errors import PipebridgeError
from .groovystrings import decode_string
from .lexer import (
    COLON,
    COMMA,
    IDENT,
    LBRACE,
    LBRACKET,
    LPAREN,
    NEWLINE,
    RBRACKET,
    RPAREN,
    STRING_DQ,
    STRING_SQ,
)
from .findings import (
    Finding,
    PB_ASSUME_CREDENTIALS,
    PB_CRED_MAP,
    PB_CRED_MAP_UNUSED,
    PB_CRED_SETUP,
)
from .model import (
    STATUS_COLLISION,
    STATUS_INVALID_SECRET_NAME,
    STATUS_MISSING_MAPPING,
    STATUS_PENDING,
    STATUS_RESOLVED,
    STATUS_UNSUPPORTED,
    CredentialBinding,
    CredentialInventory,
    Pipeline,
    Span,
    find_stage_for_binding,
)

_VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SECRET_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,99}$")
_RESERVED_PREFIXES = ("GITHUB_", "RUNNER_", "PIPEBRIDGE_")
_MAP_SUGGESTION = (
    "Add an explicit credential-ID to secret-name mapping. pipebridge does "
    "not guess, trim, or case-fold credential IDs."
)


class CredentialMapError(PipebridgeError):
    """The mapping file is missing, unreadable, or structurally invalid."""


@dataclass(frozen=True)
class CredentialHeaderMatch:
    accepted: bool
    binding_type: str
    credential_id: str | None
    variable: str | None
    body_pos: int | None
    reason: str
    variables: tuple[str, ...] = ()


_UNSUPPORTED_METADATA_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # binding_type -> (required_var_keys, optional_var_keys)
    "usernamePassword": (("usernameVariable", "passwordVariable"), ()),
    "file": (("variable",), ()),
    "sshUserPrivateKey": (("keyFileVariable",), ("usernameVariable", "passphraseVariable")),
}


def _extract_unsupported_metadata(
    binding_type: str, args: dict[str, str]
) -> tuple[str | None, tuple[str, ...]]:
    """Extract literal credentialsId and variables for known unsupported bindings."""
    spec = _UNSUPPORTED_METADATA_SPECS.get(binding_type)
    if spec is None:
        return None, ()
    req_vars, opt_vars = spec
    allowed_keys = {"credentialsId", *req_vars, *opt_vars}
    required_keys = {"credentialsId", *req_vars}
    if not required_keys.issubset(args) or not set(args).issubset(allowed_keys):
        return None, ()
    credential_id = args["credentialsId"]
    if not valid_credential_id(credential_id):
        return None, ()
    extracted_vars: list[str] = []
    for key in (*req_vars, *opt_vars):
        if key in args:
            var_name = args[key]
            if not valid_variable(var_name):
                return None, ()
            extracted_vars.append(var_name)
    return credential_id, tuple(extracted_vars)


def match_credential_header(tokens, start_pos: int, *, allow_pair: bool = False) -> CredentialHeaderMatch:
    """Classify a withCredentials header starting after the ``withCredentials`` token."""

    def skip(index: int) -> int:
        while index < len(tokens) and tokens[index].kind == NEWLINE:
            index += 1
        return min(index, len(tokens) - 1)

    def fail(
        binding_type: str,
        reason: str,
        credential_id: str | None = None,
        variable: str | None = None,
        variables: tuple[str, ...] = (),
    ) -> CredentialHeaderMatch:
        return CredentialHeaderMatch(
            False, binding_type, credential_id, variable, None, reason, variables=variables
        )

    if not tokens:
        return fail("unknown", "withCredentials call is not the accepted literal string form")
    index = skip(start_pos)
    if tokens[index].kind != LPAREN:
        return fail("unknown", "withCredentials call is not the accepted literal string form")
    index = skip(index + 1)
    if tokens[index].kind != LBRACKET:
        return fail("unknown", "withCredentials argument is not a single-element list")
    index = skip(index + 1)
    if tokens[index].kind != IDENT:
        return fail("unknown", "credential binding type is not a literal identifier")
    binding_type = tokens[index].value
    index = skip(index + 1)
    if tokens[index].kind != LPAREN:
        return fail(binding_type, f"credential binding '{binding_type}' is not a named-argument call")
    index = skip(index + 1)

    args: dict[str, str] = {}
    if tokens[index].kind == RPAREN:
        return fail(binding_type, f"credential binding '{binding_type}' has no arguments")
    while True:
        index = skip(index)
        if tokens[index].kind != IDENT:
            return fail(binding_type, f"credential binding '{binding_type}' has a non-literal argument")
        arg_name = tokens[index].value
        index = skip(index + 1)
        if tokens[index].kind != COLON:
            return fail(binding_type, f"credential binding '{binding_type}' is not named arguments")
        index = skip(index + 1)
        value = tokens[index]
        if value.kind not in (STRING_SQ, STRING_DQ):
            return fail(
                binding_type,
                f"credential binding '{binding_type}' argument is not a "
                "single- or double-quoted literal",
            )
        if arg_name in args:
            return fail(binding_type, f"credential binding '{binding_type}' repeats argument '{arg_name}'")
        decoded = decode_string(value.value, value.kind, value.line, value.col)
        if decoded.has_interpolation or decoded.value is None:
            return fail(binding_type, f"credential binding '{binding_type}' argument '{arg_name}' is dynamic")
        args[arg_name] = decoded.value
        index = skip(index + 1)
        if tokens[index].kind == COMMA:
            nxt = skip(index + 1)
            if tokens[nxt].kind == RPAREN:
                return fail(binding_type, f"credential binding '{binding_type}' has a trailing comma")
            index = nxt
            continue
        if tokens[index].kind == RPAREN:
            break
        return fail(binding_type, f"credential binding '{binding_type}' has unexpected argument syntax")

    index = skip(index + 1)
    if tokens[index].kind == COMMA:
        return fail(binding_type, "credential binding list has more than one entry")
    if tokens[index].kind != RBRACKET:
        return fail(binding_type, "credential binding list is not closed")
    index = skip(index + 1)
    if tokens[index].kind != RPAREN:
        return fail(binding_type, "withCredentials call is not closed")
    index = skip(index + 1)
    if tokens[index].kind != LBRACE:
        return fail(binding_type, "withCredentials body is missing")
    if binding_type == "usernamePassword" and allow_pair:
        cred_id, variables = _extract_unsupported_metadata(binding_type, args)
        if cred_id is not None and len(variables) == 2 and variables[0].casefold() != variables[1].casefold():
            return CredentialHeaderMatch(True, binding_type, cred_id, None, index, "", variables)
        return fail(binding_type, "invalid or colliding literal username/password roles")
    if binding_type != "string":
        meta_cred_id, meta_vars = _extract_unsupported_metadata(binding_type, args)
        return fail(
            binding_type,
            f"credential binding type '{binding_type}' is not the accepted string form",
            credential_id=meta_cred_id,
            variables=meta_vars,
        )
    if set(args) != {"credentialsId", "variable"}:
        return fail("string", "string binding must have exactly credentialsId and variable")
    credential_id = args["credentialsId"]
    variable = args["variable"]
    if not valid_credential_id(credential_id):
        return fail(
            "string",
            "credentialsId is empty, has surrounding whitespace, or contains a control character",
            credential_id,
            variable,
        )
    if not valid_variable(variable):
        return fail(
            "string",
            "variable is not a valid environment name or uses a reserved prefix",
            credential_id,
            variable,
        )
    return CredentialHeaderMatch(
        True,
        "string",
        credential_id,
        variable,
        index,
        "",
        variables=(variable,),
    )


@dataclass(frozen=True)
class MappedSecret:
    secret: str


@dataclass(frozen=True)
class MappedUsernamePassword:
    username_secret: str
    password_secret: str


@dataclass(frozen=True)
class CredentialMap:
    entries: dict[str, MappedSecret | MappedUsernamePassword]
    schema_version: int = 1


def mapped_names(mapped: MappedSecret | MappedUsernamePassword) -> tuple[str, ...]:
    if isinstance(mapped, MappedUsernamePassword):
        return (mapped.username_secret, mapped.password_secret)
    return (mapped.secret,)


def valid_credential_id(value: str) -> bool:
    """Exact Jenkins credential ID: non-empty, no surrounding whitespace, no controls."""
    if value == "" or value != value.strip():
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def valid_variable(name: str) -> bool:
    """POSIX environment name, excluding GitHub-reserved prefixes."""
    if _VARIABLE_RE.fullmatch(name) is None:
        return False
    upper = name.upper()
    return not upper.startswith(_RESERVED_PREFIXES)


def valid_secret_name(name: str) -> bool:
    """Uppercase GitHub secret name. Case-folding then equals exact comparison."""
    if _SECRET_RE.fullmatch(name) is None:
        return False
    return not name.startswith(_RESERVED_PREFIXES)


def load_credential_map(path: Path) -> CredentialMap:
    """Load a strict versioned mapping file. Raises CredentialMapError."""
    if not path.exists():
        raise CredentialMapError(f"credential map not found: {path}")
    if not path.is_file():
        raise CredentialMapError(f"credential map path is not a file: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CredentialMapError(f"cannot read credential map {path}: {exc}") from exc
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except CredentialMapError:
        raise
    except json.JSONDecodeError as exc:
        raise CredentialMapError(f"credential map is not valid JSON: {exc}") from exc
    return _validate_map(data)


def resolve_credentials(
    inventory: CredentialInventory,
    pipeline: Pipeline | None,
    credential_map: CredentialMap | None,
    secrets_ready: bool,
) -> list[Finding]:
    """Finalize pending inventory entries. Never removes an entry.

    Unresolved mappings block only the stages named by those entries and
    clear their steps. A resolved entry keeps its steps unless that stage
    is blocked for another reason. ``pending`` is never left behind.
    """
    findings: list[Finding] = []
    referenced = {
        entry.credential_id
        for entry in inventory.entries
        if entry.credential_id is not None and entry.status != STATUS_UNSUPPORTED
    }
    colliding = _colliding_ids(credential_map)
    # Typed mappings are review evidence only for the new binding family.
    # Never attach a resolved runtime binding or expose the secret names to YAML.
    if credential_map is not None and credential_map.schema_version == 2:
        types: dict[str, set[str]] = {}
        for entry in inventory.entries:
            if entry.credential_id is not None:
                types.setdefault(entry.credential_id, set()).add(entry.binding_type)
        for entry in list(inventory.entries):
            if entry.binding_type != "usernamePassword" or entry.credential_id is None:
                continue
            mapped = credential_map.entries.get(entry.credential_id)
            if (isinstance(mapped, MappedUsernamePassword)
                    and all(valid_secret_name(name) for name in mapped_names(mapped))
                    and entry.credential_id not in colliding and len(entry.variables) == 2
                    and entry.variables[0].casefold() != entry.variables[1].casefold()
                    and types[entry.credential_id] == {"usernamePassword"}):
                inventory.replace(entry.binding_id, mapped_roles=(
                    ("username", entry.variables[0], mapped.username_secret),
                    ("password", entry.variables[1], mapped.password_secret),
                ))
                referenced.add(entry.credential_id)
            elif mapped is not None:
                findings.append(_map_finding(entry.span,
                    "Typed username/password mapping does not match the binding roles or uses", entry))
        # Mixed binding types must not make an otherwise-valid string mapping runnable.
        colliding.update(cid for cid, kinds in types.items() if len(kinds) > 1)
    resolved: list = []
    unresolved_entries: list[CredentialBinding] = []

    for entry in list(inventory.entries):
        if entry.status != STATUS_PENDING:
            continue
        updated, finding = _resolve_one(entry, credential_map, colliding, inventory)
        if finding is not None:
            findings.append(finding)
        if updated.status != STATUS_RESOLVED:
            unresolved_entries.append(updated)
        else:
            resolved.append(updated)

    if pipeline is not None and unresolved_entries:
        for entry in unresolved_entries:
            target = find_stage_for_binding(pipeline, entry)
            if target is not None:
                target.blocked = True
                target.steps.clear()

    if resolved:
        anchor = resolved[0]
        anchor_src = getattr(anchor, "source_path", None)
        anchor_chain = getattr(anchor, "call_chain", ())
        if secrets_ready:
            findings.append(
                Finding(
                    code=PB_ASSUME_CREDENTIALS,
                    severity="info",
                    construct="credential setup acknowledgement",
                    message=(
                        "The user acknowledged that every secret named in the "
                        "credential checklist exists in the target repository. "
                        "pipebridge did not verify that and never reads secret values."
                    ),
                    line=anchor.span.line,
                    col=anchor.span.col,
                    suggestion=(
                        "Confirm each secret name matches the checklist exactly "
                        "before enabling the workflow."
                    ),
                    source_path=anchor_src,
                    call_chain=anchor_chain,
                )
            )
        else:
            findings.append(
                Finding(
                    code=PB_CRED_SETUP,
                    severity="blocker",
                    construct="credential setup acknowledgement",
                    message=(
                        "The credential mapping is resolved, but secret setup has "
                        "not been acknowledged. Re-run with --secrets-ready after "
                        "creating each required secret. pipebridge does not verify values."
                    ),
                    line=anchor.span.line,
                    col=anchor.span.col,
                    suggestion=(
                        "Create the secrets listed in the report, then re-run with "
                        "the same --credential-map and --secrets-ready."
                    ),
                    source_path=anchor_src,
                    call_chain=anchor_chain,
                )
            )

    if credential_map is not None:
        span = pipeline.span if pipeline is not None else Span(1, 1)
        for cred_id, mapped in credential_map.entries.items():
            if cred_id in referenced:
                continue
            if all(valid_secret_name(name) for name in mapped_names(mapped)):
                findings.append(
                    Finding(
                        code=PB_CRED_MAP_UNUSED,
                        severity="info",
                        construct="credential map",
                        message=(
                            f"Credential map entry '{cred_id}' is not referenced "
                            "by this Jenkinsfile."
                        ),
                        line=span.line,
                        col=span.col,
                        suggestion="Remove the unused mapping entry or keep it deliberately.",
                    )
                )
            else:
                findings.append(
                    _map_finding(
                        span,
                        (
                            f"Unused credential map entry '{cred_id}' has secret name "
                            f"{mapped.secret!r}, which is not a valid GitHub Actions "
                            "secret name." if isinstance(mapped, MappedSecret)
                            else "Unused typed credential map entry has an invalid secret name."
                        ),
                    )
                )
    return findings


def _resolve_one(entry, credential_map, colliding, inventory):
    cred_id = entry.credential_id
    if credential_map is None or cred_id is None or cred_id not in credential_map.entries:
        shown = cred_id if cred_id is not None else ""
        reason = f"no mapping for credential ID `{shown}`"
        updated = inventory.replace(
            entry.binding_id,
            status=STATUS_MISSING_MAPPING,
            secret_name=None,
            reason=reason,
        )
        return updated, _map_finding(entry.span, reason, entry)

    mapped = credential_map.entries[cred_id]
    if not isinstance(mapped, MappedSecret):
        reason = "Typed credential mapping is incompatible with a string binding"
        updated = inventory.replace(entry.binding_id, status=STATUS_UNSUPPORTED,
                                    secret_name=None, reason=reason)
        return updated, _map_finding(entry.span, reason, entry)
    if not valid_secret_name(mapped.secret):
        reason = (
            f"secret name for credential ID `{cred_id}` is not a valid "
            f"GitHub Actions secret name ({mapped.secret!r})"
        )
        updated = inventory.replace(
            entry.binding_id,
            status=STATUS_INVALID_SECRET_NAME,
            secret_name=None,
            reason=reason,
        )
        return updated, _map_finding(entry.span, reason, entry)

    if cred_id in colliding:
        reason = (
            f"credential ID `{cred_id}` collides with another mapping on "
            f"secret name `{mapped.secret}`"
        )
        updated = inventory.replace(
            entry.binding_id,
            status=STATUS_COLLISION,
            secret_name=None,
            reason=reason,
        )
        return updated, _map_finding(entry.span, reason, entry)

    updated = inventory.replace(
        entry.binding_id,
        status=STATUS_RESOLVED,
        secret_name=mapped.secret,
        reason=None,
    )
    return updated, None


def _colliding_ids(credential_map: CredentialMap | None) -> set[str]:
    if credential_map is None:
        return set()
    folded: dict[str, list[str]] = {}
    for cred_id, mapped in credential_map.entries.items():
        # Invalid names are their own finding; they do not collide with a
        # valid name that merely case-folds to the same text.
        for name in mapped_names(mapped):
            if not valid_secret_name(name):
                continue
            folded.setdefault(name.casefold(), []).append(cred_id)
    colliding: set[str] = set()
    for ids in folded.values():
        if len(ids) > 1:
            colliding.update(ids)
    return colliding


def _map_finding(span: Span, message: str, entry=None) -> Finding:
    return Finding(
        code=PB_CRED_MAP,
        severity="blocker",
        construct="credential mapping",
        message=message,
        line=span.line,
        col=span.col,
        suggestion=_MAP_SUGGESTION,
        source_path=getattr(entry, "source_path", None) if entry is not None else None,
        call_chain=getattr(entry, "call_chain", ()) if entry is not None else (),
    )


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    seen: dict[str, object] = {}
    for key, value in pairs:
        if key in seen:
            raise CredentialMapError(f"duplicate JSON member '{key}'")
        seen[key] = value
    return seen


def _validate_map(data: object) -> CredentialMap:
    if not isinstance(data, dict):
        raise CredentialMapError("credential map must be a JSON object")
    if set(data) != {"schema_version", "credentials"}:
        raise CredentialMapError(
            "credential map must contain exactly schema_version and credentials"
        )
    version = data["schema_version"]
    if type(version) is not int or version not in (1, 2):
        raise CredentialMapError("credential map schema_version must be the integer 1 or 2")
    raw_credentials = data["credentials"]
    if not isinstance(raw_credentials, dict):
        raise CredentialMapError("credential map credentials must be an object")
    entries: dict[str, MappedSecret | MappedUsernamePassword] = {}
    for cred_id, spec in raw_credentials.items():
        if not isinstance(cred_id, str) or not valid_credential_id(cred_id):
            raise CredentialMapError(
                f"credential map key {cred_id!r} is not a valid credential ID"
            )
        if version == 2:
            if not isinstance(spec, dict):
                raise CredentialMapError("typed credential entry must be an object")
            kind = spec.get("type")
            if kind == "string" and set(spec) == {"type", "secret"}:
                names = (spec["secret"],)
                mapped = MappedSecret(spec["secret"])
            elif kind == "usernamePassword" and set(spec) == {"type", "username_secret", "password_secret"}:
                names = (spec["username_secret"], spec["password_secret"])
                mapped = MappedUsernamePassword(*names)
            else:
                raise CredentialMapError("invalid typed credential entry shape or type")
            if not all(isinstance(name, str) and valid_secret_name(name) for name in names):
                raise CredentialMapError("invalid typed credential secret name")
            entries[cred_id] = mapped
            continue
        if not isinstance(spec, dict) or set(spec) != {"secret"}:
            raise CredentialMapError(
                f"credential map entry {cred_id!r} must be an object with exactly 'secret'"
            )
        secret = spec["secret"]
        if not isinstance(secret, str):
            raise CredentialMapError(
                f"credential map secret for {cred_id!r} must be a string"
            )
        entries[cred_id] = MappedSecret(secret=secret)
    result = CredentialMap(entries=entries, schema_version=version)
    if version == 2 and _colliding_ids(result):
        raise CredentialMapError("typed credential secret names must not collide")
    return result
