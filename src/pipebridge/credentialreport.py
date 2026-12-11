"""Proposed credential-map generation and sanitized discovery reporting.

Implements Increment 3 of ``docs/jenkins-credential-discovery-design.md``:
- Consumes :class:`~pipebridge.credentialdiscovery.DiscoveryInventoryResult`
  without performing any network requests.
- Generates a reviewable ``schema_version: 1`` proposed credential map while
  preserving any existing :class:`~pipebridge.credentials.CredentialMap` entries
  verbatim and reserving their secret names first.
- Emits sanitized JSON and Markdown discovery guidance with separate
  discovery, lookup-coverage, mapping, provisioning, and translation statuses.
- Never reads, invents, logs, prints, or provisions secret values, and never
  clears ``PB-CRED-SETUP`` or implies ``--secrets-ready``.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Literal, Sequence

from .credentialdiscovery import (
    ContextQualifiedCredential,
    DiscoveredCredentialRecord,
    DiscoveryInventoryResult,
)
from .credentials import CredentialMap, MappedSecret, MappedUsernamePassword, mapped_names, _colliding_ids, valid_secret_name
from .findings import (
    Finding,
    PB_GROOVY_POSTLUDE,
    PB_GROOVY_PRELUDE,
    PB_LIB,
    PB_LIB_CALL,
    PB_MATRIX,
    PB_MATRIX_LIMIT,
    PB_PARALLEL,
    PB_POST,
    PB_SCRIPT,
    PB_SYNTAX,
    PB_WHEN,
)

# Findings that leave pipeline regions opaque/unparsed for withCredentials extraction.
SOURCE_INCOMPLETE_FINDING_CODES = frozenset(
    {
        PB_SCRIPT,
        PB_LIB,
        PB_LIB_CALL,
        PB_GROOVY_PRELUDE,
        PB_GROOVY_POSTLUDE,
        PB_SYNTAX,
        PB_POST,
        PB_PARALLEL,
        PB_MATRIX,
        PB_MATRIX_LIMIT,
        PB_WHEN,
    }
)

_COMPATIBLE_STRING_TYPE_NAMES = frozenset({"Secret text"})
_RESERVED_SECRET_PREFIXES = ("GITHUB_", "RUNNER_", "PIPEBRIDGE_")
_MAX_SECRET_LEN = 100
_NON_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")

MappingStatus = Literal[
    "existing_mapped",
    "proposed",
    "confirmation_required",
    "incompatible_type",
    "invalid_secret_name",
    "collision",
    "review_required",
    "unsupported_binding",
    "unresolved",
]


@dataclass(frozen=True)
class CredentialDiscoveryArtifacts:
    """Generated discovery outputs for review by an operator."""

    proposed_map: dict
    report_json: dict
    report_markdown: str

    def render_proposed_map_json(self) -> str:
        return json.dumps(self.proposed_map, indent=2) + "\n"

    def render_report_json(self) -> str:
        return json.dumps(self.report_json, indent=2) + "\n"


def suggest_secret_name(
    credential_id: str,
    reserved_folded: set[str],
) -> tuple[str, bool]:
    """Deterministically normalize a credential ID to a valid GitHub secret name.

    Reserves names in ``reserved_folded`` (mutating it with the chosen
    case-folded name) and resolves collisions after truncation/suffixing.
    Returns ``(secret_name, collision_resolved)``.
    """
    cleaned = _NON_IDENT_RE.sub("_", credential_id).upper()
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned).strip("_")
    if not cleaned:
        cleaned = "CRED"
    elif cleaned[0].isdigit():
        cleaned = f"CRED_{cleaned}"
    if cleaned.startswith(_RESERVED_SECRET_PREFIXES):
        cleaned = f"JENKINS_{cleaned}"
    base = cleaned[:_MAX_SECRET_LEN].rstrip("_") or "CRED"

    if base.casefold() not in reserved_folded and valid_secret_name(base):
        reserved_folded.add(base.casefold())
        return base, False

    suffix_num = 2
    while True:
        suffix = f"_{suffix_num}"
        stem = base[: _MAX_SECRET_LEN - len(suffix)].rstrip("_") or "CRED"
        candidate = f"{stem}{suffix}"
        if candidate.casefold() not in reserved_folded and valid_secret_name(candidate):
            reserved_folded.add(candidate.casefold())
            return candidate, True
        suffix_num += 1


def _escape_md(value: str | None, *, code: bool = False) -> str:
    """Escape untrusted metadata for safe Markdown table/text rendering."""
    if value is None or value == "":
        return "-"
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32 and ord(ch) != 127)
    if code:
        # GFM table cells split on unescaped '|' before inline code parsing;
        # CommonMark code spans use a backtick fence longer than any inner run.
        safe = cleaned.replace("|", "\\|")
        runs = re.findall(r"`+", safe)
        max_ticks = max((len(r) for r in runs), default=0)
        fence = "`" * (max_ticks + 1)
        if safe.startswith("`") or safe.endswith("`"):
            return f"{fence} {safe} {fence}"
        return f"{fence}{safe}{fence}"
    return (
        cleaned.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("`", "\\`")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("<", "\\<")
        .replace(">", "\\>")
    )


def _detect_conflicting_ids(
    records: tuple[DiscoveredCredentialRecord, ...],
) -> set[str]:
    """Return credential IDs used across conflicting binding types (e.g. string + file)."""
    types_by_id: dict[str, set[str]] = {}
    for rec in records:
        if rec.credential_id is not None:
            types_by_id.setdefault(rec.credential_id, set()).add(rec.binding_type)
    return {cid for cid, btypes in types_by_id.items() if len(btypes) > 1}


def _has_compatible_type(candidates: tuple[ContextQualifiedCredential, ...]) -> tuple[bool, str | None]:
    if len(candidates) != 1:
        return False, None
    tname = candidates[0].type_name
    if tname in _COMPATIBLE_STRING_TYPE_NAMES:
        return True, None
    if tname is None:
        return False, "Jenkins credential metadata omitted 'typeName'; compatibility unverified"
    return (
        False,
        f"Jenkins credential type '{tname}' is not compatible with literal string() binding",
    )


def _records_consistent(group: list[DiscoveredCredentialRecord]) -> bool:
    """Return True if all string records for one credential_id agree on status, coverage, and candidates."""
    first = group[0]
    first_cands = tuple(
        (c.context_path, c.store_id, c.domain_name, c.credential_id, c.type_name)
        for c in first.candidates
    )
    for rec in group[1:]:
        if (
            rec.discovery_status != first.discovery_status
            or rec.lookup_coverage != first.lookup_coverage
        ):
            return False
        rec_cands = tuple(
            (c.context_path, c.store_id, c.domain_name, c.credential_id, c.type_name)
            for c in rec.candidates
        )
        if rec_cands != first_cands:
            return False
    return True


def build_credential_discovery_artifacts(
    discovery: DiscoveryInventoryResult,
    existing_map: CredentialMap | None = None,
    source_findings: Sequence[Finding] = (),
) -> CredentialDiscoveryArtifacts:
    """Build proposed-credential-map.json, credential-discovery.json, and Markdown."""
    proposed_entries: dict[str, dict[str, str]] = {}
    reserved_folded: set[str] = set()
    existing_colliding = _colliding_ids(existing_map)
    version = existing_map.schema_version if existing_map is not None else 1

    if existing_map is not None:
        for cred_id, mapped in existing_map.entries.items():
            if isinstance(mapped, MappedUsernamePassword):
                proposed_entries[cred_id] = {"type": "usernamePassword",
                    "username_secret": mapped.username_secret, "password_secret": mapped.password_secret}
            else:
                proposed_entries[cred_id] = {"secret": mapped.secret}
                if version == 2:
                    proposed_entries[cred_id]["type"] = "string"
            for name in mapped_names(mapped):
                if valid_secret_name(name):
                    reserved_folded.add(name.casefold())

    conflicting_ids = _detect_conflicting_ids(discovery.records)
    string_groups: dict[str, list[DiscoveredCredentialRecord]] = {}
    for rec in discovery.records:
        if rec.credential_id is not None and rec.binding_type == "string":
            string_groups.setdefault(rec.credential_id, []).append(rec)

    decided_by_id: dict[str, tuple[MappingStatus, str | None, str | None, bool, str | None]] = {}

    # Evaluate all string uses of each credential_id before proposing any mapping.
    for cid, group in string_groups.items():
        if existing_map is not None and cid in existing_map.entries:
            mapped = existing_map.entries[cid]
            if not isinstance(mapped, MappedSecret) or (version == 2 and cid in conflicting_ids):
                decided_by_id[cid] = ("incompatible_type", None, None, False,
                    "Typed credential mapping conflicts with string binding")
                continue
            if not valid_secret_name(mapped.secret):
                decided_by_id[cid] = (
                    "invalid_secret_name",
                    mapped.secret,
                    None,
                    False,
                    f"Existing credential map secret name {mapped.secret!r} is not a valid GitHub Actions secret name.",
                )
                continue
            if cid in existing_colliding:
                decided_by_id[cid] = (
                    "collision",
                    mapped.secret,
                    None,
                    False,
                    f"Existing credential map entry '{cid}' collides with another mapping on secret name '{mapped.secret}'.",
                )
                continue
            if not _records_consistent(group):
                decided_by_id[cid] = (
                    "review_required",
                    mapped.secret,
                    None,
                    False,
                    f"Multiple uses of '{cid}' have inconsistent discovery coverage or candidates; review manually.",
                )
                continue
            rep_rec = group[0]
            if len(rep_rec.candidates) == 1:
                compatible, type_reason = _has_compatible_type(rep_rec.candidates)
                if not compatible:
                    decided_by_id[cid] = (
                        "incompatible_type",
                        mapped.secret,
                        None,
                        False,
                        type_reason,
                    )
                    continue
            decided_by_id[cid] = (
                "existing_mapped",
                mapped.secret,
                None,
                False,
                None,
            )
            continue

        if cid in conflicting_ids or not _records_consistent(group):
            decided_by_id[cid] = (
                "review_required",
                None,
                None,
                False,
                f"Credential ID '{cid}' has conflicting binding types, coverage, or candidates; review manually.",
            )
            continue

        rep_rec = group[0]
        if rep_rec.discovery_status == "found" and rep_rec.lookup_coverage == "complete":
            compatible, type_reason = _has_compatible_type(rep_rec.candidates)
            if not compatible:
                decided_by_id[cid] = ("incompatible_type", None, None, False, type_reason)
                continue
            secret_name, collided = suggest_secret_name(cid, reserved_folded)
            proposed_entries[cid] = {"secret": secret_name}
            if version == 2:
                proposed_entries[cid]["type"] = "string"
            decided_by_id[cid] = ("proposed", secret_name, None, collided, None)
            continue

        if rep_rec.discovery_status == "incomplete_coverage" or (
            rep_rec.discovery_status == "found" and rep_rec.lookup_coverage != "complete"
        ):
            compatible, type_reason = _has_compatible_type(rep_rec.candidates)
            if not compatible:
                decided_by_id[cid] = ("incompatible_type", None, None, False, type_reason)
                continue
            suggested, collided = suggest_secret_name(cid, reserved_folded)
            decided_by_id[cid] = (
                "confirmation_required",
                None,
                suggested,
                collided,
                "Lookup coverage is incomplete; confirm no shadowing credential exists in inaccessible contexts.",
            )
            continue

        decided_by_id[cid] = ("unresolved", None, None, False, None)

    proposed_map = {
        "schema_version": version,
        "credentials": proposed_entries,
    }

    source_gaps = [
        {
            "code": f.code,
            "line": f.line,
            "col": f.col,
            "construct": f.construct,
            "message": f.message,
        }
        for f in source_findings
        if f.code in SOURCE_INCOMPLETE_FINDING_CODES
    ]
    source_inventory_coverage: Literal["complete", "incomplete"] = (
        "incomplete" if source_gaps else "complete"
    )

    json_records: list[dict] = []
    all_clean = (
        discovery.lookup_coverage == "complete"
        and source_inventory_coverage == "complete"
    )
    for rec in discovery.records:
        translation_status = "supported" if rec.binding_type == "string" else "unsupported"
        if rec.binding_type != "string":
            mapping_status: MappingStatus = "unsupported_binding"
            proposed_secret: str | None = None
            suggested_secret: str | None = None
            collision_resolved = False
            reason = (
                f"Binding type '{rec.binding_type}' is not supported for automatic translation."
            )
        elif rec.credential_id is None:
            mapping_status = "unresolved"
            proposed_secret = None
            suggested_secret = None
            collision_resolved = False
            reason = "Dynamic, malformed, or multi-entry binding has no static credential ID."
        else:
            (
                mapping_status,
                proposed_secret,
                suggested_secret,
                collision_resolved,
                reason,
            ) = decided_by_id[rec.credential_id]

        if not (
            rec.discovery_status == "found"
            and translation_status == "supported"
            and mapping_status in ("existing_mapped", "proposed")
        ):
            all_clean = False

        entry_dict: dict = {
            "binding_id": rec.binding_id,
            "credential_id": rec.credential_id,
            "binding_type": rec.binding_type,
            "variable": rec.variable,
            "variables": list(rec.variables),
            "stage_name": rec.stage_name,
            "span": {"line": rec.span.line, "col": rec.span.col},
            "source_path": rec.source_path,
            "call_chain": list(rec.call_chain),
            "discovery_status": rec.discovery_status,
            "lookup_coverage": rec.lookup_coverage,
            "mapping_status": mapping_status,
            "provisioning_status": "not_verified",
            "binding_translation_status": translation_status,
            "proposed_secret_name": proposed_secret,
            "candidates": [
                {
                    "context_path": c.context_path,
                    "store_id": c.store_id,
                    "domain_name": c.domain_name,
                    "type_name": c.type_name,
                    "description": c.description,
                    "display_name": c.display_name,
                    "full_name": c.full_name,
                    "is_external_provider": c.is_external_provider,
                }
                for c in rec.candidates
            ],
        }
        if version == 2 and existing_map is not None and rec.credential_id is not None:
            mapped = existing_map.entries.get(rec.credential_id)
            if (isinstance(mapped, MappedUsernamePassword)
                    and rec.binding_type == "usernamePassword"
                    and rec.credential_id not in conflicting_ids
                    and len(rec.variables) == 2
                    and rec.variables[0].casefold() != rec.variables[1].casefold()):
                entry_dict["mapped_roles"] = [
                    {"role": "username", "variable": rec.variables[0], "secret_name": mapped.username_secret},
                    {"role": "password", "variable": rec.variables[1], "secret_name": mapped.password_secret},
                ]
        if suggested_secret is not None:
            entry_dict["suggested_secret_name"] = suggested_secret
        if collision_resolved:
            entry_dict["collision_resolved"] = True
        if reason is not None:
            entry_dict["reason"] = reason
        json_records.append(entry_dict)

    required_secrets = [
        name
        for spec in proposed_entries.values()
        for key, name in spec.items()
        if key in {"secret", "username_secret", "password_secret"} and valid_secret_name(name)
    ]

    report_json = {
        "schema_version": 1,
        "jenkins_url": discovery.jenkins_url,
        "jenkins_job": discovery.jenkins_job,
        "folder_context_searched": discovery.folder_context_searched,
        "source_inventory_coverage": source_inventory_coverage,
        "source_inventory_gaps": source_gaps,
        "lookup_coverage": discovery.lookup_coverage,
        "has_provider_limitation": discovery.has_provider_limitation,
        "exit_code": 0 if all_clean else 2,
        "conversion_enabled": False,
        "secrets_ready_implied": False,
        "proposed_requires_review": True,
        "contexts_queried": [
            {
                "context_path": ctx.context_path,
                "status": ctx.status,
                "stores_queried": list(ctx.stores_queried),
                "inaccessible_stores": list(ctx.inaccessible_stores),
                "unverified_stores": list(ctx.unverified_stores),
                "provider_limited_stores": list(ctx.provider_limited_stores),
            }
            for ctx in discovery.contexts_queried
        ],
        "required_secrets": required_secrets,
        "credentials": json_records,
    }
    report_markdown = render_discovery_markdown(report_json)
    return CredentialDiscoveryArtifacts(
        proposed_map=proposed_map,
        report_json=report_json,
        report_markdown=report_markdown,
    )


def render_discovery_markdown(report: dict) -> str:
    """Render sanitized Markdown guidance from a credential discovery report."""
    lines: list[str] = [
        "# Jenkins Credential Discovery Report",
        "",
        f"- **Jenkins URL:** {_escape_md(report.get('jenkins_url'), code=True)}",
        f"- **Target context:** {_escape_md(report.get('jenkins_job'), code=True)}",
        f"- **Source inventory coverage:** {_escape_md(report.get('source_inventory_coverage', 'complete'), code=True)}",
        f"- **Lookup coverage:** {_escape_md(report.get('lookup_coverage'), code=True)}",
        f"- **Provider limitations:** {'yes' if report.get('has_provider_limitation') else 'no'}",
        f"- **Discovery exit code:** `{report.get('exit_code')}`",
        "- **Provisioning status:** `not_verified` (discovery never reads or verifies secret values)",
        "- **Conversion enabled:** `false` (discovery never clears `PB-CRED-SETUP` or implies `--secrets-ready`)",
        "",
        "## Discovered Credentials",
        "",
        "| Credential ID | Binding | Jenkins Type | Context / Store / Domain | Discovery | Mapping | Provisioning | Translation | Proposed / Suggested Secret |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    credentials = report.get("credentials") or []
    for rec in credentials:
        candidates = rec.get("candidates") or []
        if len(candidates) == 1:
            c = candidates[0]
            ctx_text = f"{c['context_path']} / {c['store_id']} / {c['domain_name']}"
            jtype = c.get("type_name")
        elif len(candidates) > 1:
            ctx_text = f"{len(candidates)} matches: " + "; ".join(
                f"{c['context_path']}/{c['store_id']}/{c['domain_name']}" for c in candidates
            )
            jtype = candidates[0].get("type_name")
        else:
            ctx_text = "-"
            jtype = None

        proposed = rec.get("proposed_secret_name")
        suggested = rec.get("suggested_secret_name")
        if proposed:
            secret_col = _escape_md(proposed, code=True)
            if rec.get("mapping_status") == "existing_mapped":
                secret_col += " (existing)"
            elif rec.get("collision_resolved"):
                secret_col += " (collision resolved)"
        elif suggested:
            secret_col = f"{_escape_md(suggested, code=True)} (suggested; unconfirmed)"
        else:
            secret_col = "-"

        lines.append(
            "| {cid} | {btype} | {jtype} | {ctx} | {disc} | {mstat} | {prov} | {trans} | {sec} |".format(
                cid=_escape_md(rec.get("credential_id"), code=True),
                btype=_escape_md(rec.get("binding_type"), code=True),
                jtype=_escape_md(jtype),
                ctx=_escape_md(ctx_text),
                disc=_escape_md(rec.get("discovery_status"), code=True),
                mstat=_escape_md(rec.get("mapping_status"), code=True),
                prov=_escape_md(rec.get("provisioning_status"), code=True),
                trans=_escape_md(rec.get("binding_translation_status"), code=True),
                sec=secret_col,
            )
        )

    lines.extend(["", "## Action Required Before Conversion", ""])

    source_gaps = report.get("source_inventory_gaps") or []
    if source_gaps:
        lines.append("### Incomplete Source Inventory")
        lines.append(
            "Unsupported or opaque Jenkinsfile regions prevented full static credential extraction:"
        )
        for gap in source_gaps:
            lines.append(
                "- `{code}` (line {line}:{col}, {construct}): {msg}".format(
                    code=_escape_md(gap.get("code")),
                    line=gap.get("line", 0),
                    col=gap.get("col", 0),
                    construct=_escape_md(gap.get("construct")),
                    msg=_escape_md(gap.get("message")),
                )
            )
        lines.append("")

    unresolved_notes: list[str] = []
    unsupported_notes: list[str] = []
    for rec in credentials:
        cid = _escape_md(rec.get("credential_id"), code=True)
        loc = f"stage {_escape_md(rec.get('stage_name'), code=True)} line {rec['span']['line']}"
        if rec.get("source_path"):
            loc += f" in {_escape_md(rec['source_path'], code=True)}"
        if rec.get("call_chain"):
            chain = " -> ".join(_escape_md(s, code=True) for s in rec["call_chain"])
            loc += f" (call chain: {chain})"

        if rec.get("binding_translation_status") == "unsupported":
            vars_text = ", ".join(_escape_md(v, code=True) for v in (rec.get("variables") or []))
            unsupported_notes.append(
                f"- {cid} ({_escape_md(rec.get('binding_type'), code=True)}, "
                f"variables: {vars_text or '-'}, {loc}): "
                "Pipebridge translates only literal `string(...)` bindings (`PB-CRED`). "
                "Migrate this binding manually in GitHub Actions."
            )
        elif rec.get("mapping_status") not in ("existing_mapped", "proposed"):
            detail = _escape_md(rec.get("reason") or rec.get("discovery_status"))
            unresolved_notes.append(
                f"- {cid} ({loc}, status `{_escape_md(rec.get('discovery_status'))}` / "
                f"`{_escape_md(rec.get('mapping_status'))}`): {detail}"
            )

    if unresolved_notes:
        lines.append("### Unresolved / Confirmation Required")
        lines.extend(unresolved_notes)
        lines.append("")

    if unsupported_notes:
        lines.append("### Unsupported Binding Checklist")
        lines.extend(unsupported_notes)
        lines.append("")

    lines.extend(
        [
            "### Provision Secret Values in GitHub Actions",
            "",
            "Discovery never reads or transfers secret values. Provision each required secret using one of:",
            "1. **Original secret manager:** Retrieve the authoritative value from your secret manager using the Jenkins ID and context.",
            "2. **Newly issued / rotated credential:** Issue a dedicated credential for GitHub Actions.",
            "3. **Manual GitHub secret setup:** Run interactive `gh secret set <NAME>` (reads value from stdin/prompt; never pass secret values on the command line):",
            "",
        ]
    )

    req_secrets = [s for s in (report.get("required_secrets") or []) if valid_secret_name(s)]
    if req_secrets:
        for name in req_secrets:
            lines.append(f"   - `gh secret set {name}`")
    else:
        lines.append("   - _(No validated proposed secrets yet; confirm or map credentials first.)_")

    lines.extend(
        [
            "",
            "After reviewing `proposed-credential-map.json` and provisioning all secrets, run `pipebridge convert` with `--credential-map <map.json>` and `--secrets-ready`.",
            "",
        ]
    )
    return "\n".join(lines)
