"""Migration reports in JSON and Markdown."""

from __future__ import annotations

import datetime
import json
import re

from . import __version__
from .model import (
    STATUS_RESOLVED,
    CredentialInventory,
    JobGraph,
    LibraryInventory,
    build_job_graph,
)
from .wheneval import serialize_when_ast
from .toolreport import markdown_report_fields, markdown_tools, tools_section

_TRUNCATE = 72


def build_report(analysis, source_path: str, validation: dict | None) -> dict:
    """Assemble the canonical report dict shared by JSON and Markdown output."""
    findings = analysis.findings
    blockers = [f for f in findings if f.severity == "blocker"]
    warnings = [f for f in findings if f.severity == "warning"]
    infos = [f for f in findings if f.severity == "info"]

    translated_stages: list[dict] = []
    translated_steps = 0
    pipeline = analysis.pipeline
    if pipeline is not None:
        for stage in pipeline.stages:
            if stage.is_parallel and stage.branches:
                for branch in stage.branches:
                    b_blocked = pipeline.blocked or stage.blocked or branch.blocked
                    entry = {
                        "stage": f"{stage.name} / {branch.name}",
                        "source_line": branch.span.line,
                        "blocked": b_blocked,
                        "steps": [],
                    }
                    if branch.when is not None:
                        entry["when"] = serialize_when_ast(branch.when)
                    if not b_blocked:
                        for step in branch.steps:
                            step_entry: dict = {
                                "kind": step.kind,
                                "source_line": step.span.line,
                                "detail": step.text,
                            }
                            if getattr(step, "script_path", None) is not None:
                                step_entry["script_path"] = step.script_path
                            if getattr(step, "source_path", None) is not None:
                                step_entry["source_path"] = step.source_path
                            if getattr(step, "args", ()):
                                step_entry["args"] = list(step.args)
                            entry["steps"].append(step_entry)
                            translated_steps += 1
                    translated_stages.append(entry)
                continue
            entry = {
                "stage": stage.name,
                "source_line": stage.span.line,
                "blocked": stage.blocked,
                "steps": [],
            }
            if stage.when is not None:
                entry["when"] = serialize_when_ast(stage.when)
            if not stage.blocked:
                for step in stage.steps:
                    step_entry: dict = {
                        "kind": step.kind,
                        "source_line": step.span.line,
                        "detail": step.text,
                    }
                    if step.parameter_reference is not None:
                        step_entry["parameter_reference"] = step.parameter_reference
                        step_entry["detail"] = "params." + step.parameter_reference
                    if getattr(step, "script_path", None) is not None:
                        step_entry["script_path"] = step.script_path
                    if getattr(step, "source_path", None) is not None:
                        step_entry["source_path"] = step.source_path
                    if getattr(step, "args", ()):
                        step_entry["args"] = list(step.args)
                    entry["steps"].append(step_entry)
                    translated_steps += 1
            translated_stages.append(entry)

    if validation is None:
        validation = {
            "yaml_parse": {
                "ok": None,
                "error": None,
                "note": "not run (no workflow generated)",
            },
            "actionlint": {
                "available": False,
                "ok": None,
                "note": "not run (no workflow generated)",
            },
            "runtime": {
                "performed": False,
                "note": "not performed (no workflow generated)",
            },
        }

    library_deferred = bool(getattr(analysis, "library_emission_deferred", False))
    conversion_blocked = bool(blockers) or library_deferred

    report = {
        "tool": {"name": "pipebridge", "version": __version__},
        "generated_at": datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "source": {"path": source_path, "sha256": analysis.source_sha256},
        "exit_code": 2 if conversion_blocked else 0,
        "summary": {
            "blockers": len(blockers),
            "warnings": len(warnings),
            "info": len(infos),
            "translated_stages": len(translated_stages),
            "translated_steps": translated_steps,
        },
        "findings": [_finding_dict(f) for f in findings],
        "blockers": [f.code for f in blockers],
        "assumptions": [f.code for f in infos],
        "translated": translated_stages,
        "jobs": _jobs_section(analysis, conversion_blocked),
        "workspace_contract": _workspace_contract_section(analysis),
        "credentials": _credentials_section(analysis),
        "libraries": _libraries_section(analysis),
        "validation": validation,
    }

    sections = getattr(analysis, "parameter_sections", [])
    if sections:
        report["parameters"] = {
            "conversion_enabled": analysis.parameters_enabled,
            "runtime_verification": "not_performed",
            "sections": [{"source_line": section.span.line, "source_col": section.span.col,
                          "issue": section.issue, "declarations": [
                              {"name": item.name, "type": item.kind, "default": item.default,
                               "description": item.description, "choices": list(item.choices),
                               "source_line": item.span.line, "source_col": item.span.col}
                              for item in section.declarations]} for section in sections],
        }
        if analysis.parameters_enabled and any(
            item.kind == "string" and item.default != ""
            for section in sections for item in section.declarations
        ):
            report["parameters"]["dispatch_limitation"] = (
                "GitHub replaces explicitly blank strings with their non-empty defaults "
                "before dispatch contexts reach the runner. Do not use this migration "
                "if an empty override must be distinguishable from using the default."
            )
    post_sections = getattr(analysis, "post_sections", [])
    if post_sections and all(f.code == "PB-POST" for f in blockers):
        report["post"] = {
            "conversion_enabled": analysis.stage_post_enabled or analysis.pipeline_post_enabled,
            "runtime_verification": "not_performed",
            "sections": [
                {"scope": "pipeline" if s.owner is None else "stage",
                 "owner_line": s.owner.line if s.owner is not None else None,
                 "owner_col": s.owner.col if s.owner is not None else None,
                 "source_line": s.span.line, "source_col": s.span.col,
                 "issue": s.issue,
                 "conditions": [
                     {"kind": c.kind, "source_line": c.span.line, "source_col": c.span.col,
                      "steps": [{"kind": step.kind, "source_line": step.span.line,
                                 "source_col": step.span.col} for step in c.steps]}
                     for c in s.conditions]}
                for s in post_sections],
        }
    if analysis.input_approvals:
        report["input_approvals"] = [
            {"stage": item.stage_name, "stage_line": item.owner.line, "stage_col": item.owner.col,
             "source_line": item.span.line, "source_col": item.span.col, "issue": item.issue}
            for item in analysis.input_approvals
        ]
    tools = tools_section(analysis)
    if tools is not None:
        report["tools"] = tools
    return report


def _jobs_section(analysis, conversion_blocked: bool) -> list[dict]:
    job_graph: JobGraph = getattr(analysis, "job_graph", None) or build_job_graph(
        getattr(analysis, "pipeline", None)
    )
    out: list[dict] = []
    for job in job_graph.jobs:
        entry = {
            "id": job.id,
            "name": job.name,
            "kind": job.kind,
            "needs": list(job.needs),
            "runs_on": list(job.runs_on)
            if isinstance(job.runs_on, list)
            else job.runs_on,
            "blocked": bool(job.blocked or conversion_blocked),
            "stages": [stage.name for stage in job.stages],
            "stashes_produced": list(job.stashes_produced),
            "stashes_consumed": list(job.stashes_consumed),
            "artifact_stashes": [
                {"name": step.text, "kind": step.kind, "artifact_name": step.artifact_name}
                for stage in job.stages if not stage.blocked
                for step in stage.steps if step.artifact_name is not None
            ],
        }
        conditional_stages = [
            {
                "stage": stage.name,
                "source_line": stage.span.line,
                "eligible": not (job.blocked or conversion_blocked or stage.blocked),
                "condition": serialize_when_ast(stage.when),
            }
            for stage in job.stages
            if stage.when is not None
        ]
        if conditional_stages:
            entry["conditional_stages"] = conditional_stages
        if job.kind == "matrix":
            if job.matrix is not None:
                entry["cell_count"] = len(job.matrix.cells)
                entry["matrix_cells"] = [
                    {
                        "cell_id": cell.cell_id,
                        "coordinates": dict(cell.coordinates),
                    }
                    for cell in job.matrix.cells
                ]
                entry["matrix_summary"] = {
                    "axes": [
                        {"name": axis.name, "values": list(axis.values)}
                        for axis in job.matrix.axes
                    ],
                    "excludes": [
                        {axis_name: list(vals) for axis_name, vals in exc.clauses}
                        for exc in job.matrix.excludes
                    ],
                    "fail_fast": bool(job.matrix.fail_fast),
                    "raw_cell_count": job.matrix.raw_cell_count,
                }
            else:
                entry["cell_count"] = None
                entry["matrix_cells"] = []
                entry["matrix_summary"] = None
        out.append(entry)
    return out


def _workspace_contract_section(analysis) -> dict:
    raw = getattr(analysis, "workspace_contract_report", None)
    if isinstance(raw, dict):
        return raw
    return {
        "required": False,
        "supplied": False,
        "status": "not_required",
        "expected_contract": {
            "schema_version": 1,
            "isolated_jobs_acknowledged": True,
            "jobs": {},
        },
    }


def _libraries_section(analysis) -> dict:
    inventory = getattr(analysis, "library_inventory", None) or LibraryInventory()
    loaded = [
        {
            "name": lib.name,
            "path": lib.path,
            "revision": lib.revision,
            "discovered_vars": list(lib.discovered_vars),
            "vars": list(lib.vars),
        }
        for lib in inventory.libraries
    ]
    calls = [
        {
            "name": call.name,
            "status": call.status,
            "source_path": call.source_path,
            "line": call.line,
            "col": call.col,
            "chain": list(call.chain),
        }
        for call in inventory.calls
    ]
    return {
        "map_supplied": bool(inventory.map_supplied),
        "conversion_deferred": bool(
            getattr(analysis, "library_emission_deferred", False)
        ),
        "loaded": loaded,
        "calls": calls,
    }


def _credentials_section(analysis) -> dict:
    inventory = getattr(analysis, "credential_inventory", None) or CredentialInventory()
    bindings = []
    grouped: dict[str, dict[str, list[str]]] = {}
    for entry in inventory.entries:
        row = {
            "binding_id": entry.binding_id,
            "binding_type": entry.binding_type,
            "credential_id": entry.credential_id,
            "variable": entry.variable,
            "secret_name": entry.secret_name,
            "stage": entry.stage_name,
            "source_line": entry.span.line,
            "source_col": entry.span.col,
            "status": entry.status,
            "reason": entry.reason,
        }
        if getattr(entry, "source_path", None) is not None:
            row["source_path"] = entry.source_path
        if getattr(entry, "call_chain", ()):
            row["call_chain"] = list(entry.call_chain)
        if entry.mapped_roles:
            row["runtime_verification"] = "not_performed"
            row["mapped_roles"] = [{"role": role, "variable": var, "secret_name": name}
                                   for role, var, name in entry.mapped_roles]
        bindings.append(row)
        if entry.status == STATUS_RESOLVED and entry.binding_type == "usernamePassword":
            for _, variable, name in entry.mapped_roles:
                bucket = grouped.setdefault(name, {"credential_ids": [], "variables": []})
                if entry.credential_id and entry.credential_id not in bucket["credential_ids"]:
                    bucket["credential_ids"].append(entry.credential_id)
                if variable not in bucket["variables"]:
                    bucket["variables"].append(variable)
        if entry.status == STATUS_RESOLVED and entry.secret_name:
            bucket = grouped.setdefault(
                entry.secret_name, {"credential_ids": [], "variables": []}
            )
            if entry.credential_id and entry.credential_id not in bucket["credential_ids"]:
                bucket["credential_ids"].append(entry.credential_id)
            if entry.variable and entry.variable not in bucket["variables"]:
                bucket["variables"].append(entry.variable)
    required = sorted(grouped)
    return {
        "map_supplied": bool(getattr(analysis, "credential_map_supplied", False)),
        "setup_acknowledged": bool(getattr(analysis, "secrets_ready", False)),
        "bindings": bindings,
        "required_secrets": required,
        "checklist": [
            {
                "secret_name": name,
                "credential_ids": grouped[name]["credential_ids"],
                "variables": grouped[name]["variables"],
            }
            for name in required
        ],
    }


def _markdown_credentials(credentials: dict) -> list[str]:
    bindings = credentials.get("bindings") or []
    if not bindings:
        return []
    lines = [
        "## Required GitHub Actions secrets",
        "",
        "pipebridge never reads, prints, embeds, or invents secret values. It only "
        "knows the secret names supplied in the mapping file.",
        "",
        "| Credential ID | Bound variable | GitHub secret | Status | Reason |",
        "| --- | --- | --- | --- | --- |",
    ]
    for entry in bindings:
        lines.append(
            "| {cid} | {var} | {secret} | {status} | {reason} |".format(
                cid=_md_cell(entry.get("credential_id")),
                var=_md_cell(entry.get("variable")),
                secret=_md_cell(entry.get("secret_name")),
                status=entry.get("status") or "—",
                reason=_md_cell(entry.get("reason"), quote=False),
            )
        )
    lines.append("")
    if any(entry.get("mapped_roles") for entry in bindings):
        heading = "### Typed mapping review (not enabled)" if all(entry.get("status") != STATUS_RESOLVED for entry in bindings if entry.get("mapped_roles")) else "### Typed mapping (runtime verification not performed)"
        lines.extend([heading, "",
                      "| Credential ID | Role | Variable | Secret name |",
                      "| --- | --- | --- | --- |"])
        for entry in bindings:
            for role in entry.get("mapped_roles", []):
                lines.append("| {} | {} | {} | {} |".format(
                    _md_cell(entry["credential_id"]), role["role"],
                    _md_cell(role["variable"]), _md_cell(role["secret_name"])))
        lines.append("")
    unresolved = [entry for entry in bindings if entry.get("status") != STATUS_RESOLVED]
    if unresolved:
        lines.append(
            "An explicit credential-ID to secret-name mapping is required for every "
            "unresolved row. pipebridge does not guess a secret name or emit a "
            "create command for those rows."
        )
        lines.append("")
    required = credentials.get("required_secrets") or []
    if required:
        lines.extend(
            [
                "### Create each secret",
                "",
                "GitHub UI:",
                "",
                "1. Open the target repository on GitHub.",
                "2. Go to **Settings → Secrets and variables → Actions**.",
                "3. Select **New repository secret**.",
                "4. Enter the name **exactly** as shown above.",
                "5. Enter the value yourself. pipebridge never sees, prints, or stores it.",
                "6. Select **Add secret**.",
                "",
                "`gh` CLI, from a clone of the target repository with `gh auth login` already completed:",
                "",
                "```sh",
            ]
        )
        for name in required:
            lines.append(f"gh secret set {name}")
        lines.extend(
            [
                "# gh prompts for the value; do not pass the value on the command line.",
                "```",
                "",
                "Outside the clone, add `--repo <owner>/<repo>` yourself. pipebridge does not "
                "guess or invent the repository.",
                "",
                "After every secret above exists, re-run the same conversion with the same "
                "`--credential-map` plus `--secrets-ready`. That flag is an acknowledgement, "
                "not a verification: pipebridge still does not read or test the secret.",
                "",
            ]
        )
    return lines


def _markdown_workspace_contract(workspace_contract: dict, jobs: list[dict]) -> list[str]:
    if not workspace_contract.get("required"):
        return []
    lines: list[str] = [
        "## Execution graph (jobs)",
        "",
        "| Job ID | Name | Kind | Needs | Runs-on | Blocked |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for job in jobs:
        needs = ", ".join(job.get("needs") or [])
        runs_on = job.get("runs_on")
        if isinstance(runs_on, list):
            runs_on_str = "[" + ", ".join(str(x) for x in runs_on) + "]"
        else:
            runs_on_str = str(runs_on or "ubuntu-latest")
        lines.append(
            "| {jid} | {name} | {kind} | {needs} | {runs_on} | {blocked} |".format(
                jid=_md_cell(job.get("id")),
                name=_md_cell(job.get("name")),
                kind=_md_cell(job.get("kind")),
                needs=_md_cell(needs or None),
                runs_on=_md_cell(runs_on_str),
                blocked="yes" if job.get("blocked") else "no",
            )
        )
    lines.extend(
        [
            "",
            "## Workspace isolation contract",
            "",
            "Multi-job workflow generation splits Jenkins execution across isolated "
            "GitHub Actions runner workspaces. Save the expected contract below to a "
            "JSON file (for example `workspace-contract.json`) and pass "
            "`--workspace-contract workspace-contract.json` after verifying that no "
            "job relies on undeclared filesystem state from another job:",
            "",
            "```json",
            json.dumps(workspace_contract.get("expected_contract") or {}, indent=2, ensure_ascii=False),
            "```",
            "",
        ]
    )
    return lines


def _markdown_matrix_jobs(jobs: list[dict]) -> list[str]:
    matrix_jobs = [job for job in jobs if job.get("kind") == "matrix"]
    if not matrix_jobs:
        return []
    lines: list[str] = ["## Matrix strategy", ""]
    for job in matrix_jobs:
        jid = _md_cell(job.get("id"))
        jname = _md_cell(job.get("name"))
        summary = job.get("matrix_summary")
        if summary is None:
            lines.append(
                f"### {jid} ({jname}) — expansion unavailable"
            )
            lines.append("")
            lines.append(
                "Matrix expansion is unavailable because matrix parsing or expansion limits failed (see Blockers)."
            )
            lines.append("")
            continue

        cell_count = job.get("cell_count")
        raw_count = summary.get("raw_cell_count")
        fail_fast_str = "true" if summary.get("fail_fast") else "false"
        status_note = (
            f"valid expansion ({cell_count} cell(s) from {raw_count} raw), execution blocked by findings"
            if job.get("blocked")
            else f"enabled ({cell_count} cell(s) from {raw_count} raw)"
        )
        axes_parts = []
        for axis in summary.get("axes") or []:
            vals_str = ", ".join(_md_cell(v) for v in axis.get("values") or [])
            axes_parts.append(f"{_md_cell(axis.get('name'))}: [{vals_str}]")
        excludes = summary.get("excludes") or []
        if excludes:
            excl_parts = []
            for exc in excludes:
                clause_str = " & ".join(
                    f"{_md_cell(k)} in [{', '.join(_md_cell(v) for v in vs)}]"
                    for k, vs in exc.items()
                )
                excl_parts.append(f"({clause_str})")
            excl_str = "; ".join(excl_parts)
        else:
            excl_str = "None"

        lines.extend(
            [
                f"### {jid} ({jname})",
                "",
                "| Property | Value |",
                "| --- | --- |",
                f"| Status | {status_note} |",
                f"| Fail-fast (`strategy.fail-fast`) | `{fail_fast_str}` |",
                f"| Surviving cells | `{cell_count}` (of `{raw_count}` raw) |",
                f"| Axes | {'; '.join(axes_parts) if axes_parts else '—'} |",
                f"| Exclusions | {excl_str} |",
                "",
            ]
        )
        cells = job.get("matrix_cells") or []
        if cells:
            lines.extend(
                [
                    "| Cell ID | Coordinates |",
                    "| --- | --- |",
                ]
            )
            for cell in cells:
                coord_str = ", ".join(
                    f"{_md_cell(k)}={_md_cell(v)}"
                    for k, v in (cell.get("coordinates") or {}).items()
                )
                lines.append(f"| {_md_cell(cell.get('cell_id'))} | {coord_str} |")
            lines.append("")
    return lines


def _format_when_condition(cond: dict) -> str:
    """Format a serialized ``WhenCondition`` AST without runner values."""
    op = cond.get("op")
    if op == "env":
        return f"environment(name={cond['name']!r}, value={cond['value']!r})"
    if op in ("allOf", "anyOf"):
        inner = ", ".join(_format_when_condition(c) for c in cond.get("conditions", ()))
        return f"{op}({inner})"
    if op == "not":
        return f"not({_format_when_condition(cond['condition'])})"
    return str(cond)


def _markdown_conditional_stages(jobs: list[dict]) -> list[str]:
    rows: list[tuple[str, str, int, str, str]] = []
    for job in jobs:
        for item in job.get("conditional_stages") or ():
            elig = "eligible" if item.get("eligible") else "blocked"
            cond_text = _format_when_condition(item["condition"])
            rows.append((
                str(item["stage"]),
                str(job["id"]),
                int(item["source_line"]),
                elig,
                cond_text,
            ))
    if not rows:
        return []
    lines = [
        "## Conditional stages (`when`)",
        "",
        "| Stage | Job | Source line | Execution eligibility | Condition |",
        "| --- | --- | --- | --- | --- |",
    ]
    for stage_name, job_id, line_no, elig, cond_text in rows:
        lines.append(
            f"| {_md_cell(stage_name, quote=False)} | {_md_cell(job_id)} | {line_no} | "
            f"{_md_cell(elig)} | {_md_cell(cond_text)} |"
        )
    lines.append("")
    return lines


def _md_cell(value: str | None, quote: bool = True) -> str:
    if not value:
        return "—"
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    if quote:
        safe = cleaned.replace("|", "\\|")
        max_ticks = max((len(r) for r in re.findall(r"`+", safe)), default=0)
        fence = "`" * (max_ticks + 1)
        if safe.startswith("`") or safe.endswith("`"):
            return f"{fence} {safe} {fence}"
        return f"{fence}{safe}{fence}"
    return (
        cleaned.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("`", "\\`")
    )


def _finding_dict(f) -> dict:
    item = {
        "code": f.code,
        "severity": f.severity,
        "construct": f.construct,
        "message": f.message,
        "line": f.line,
        "col": f.col,
        "suggestion": f.suggestion,
    }
    if getattr(f, "source_path", None) is not None:
        item["source_path"] = f.source_path
    if getattr(f, "call_chain", ()):
        item["call_chain"] = list(f.call_chain)
    return item


def render_json_report(report: dict) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


def render_markdown_report(report: dict) -> str:
    if "tools" in report:
        report = markdown_report_fields(report)
    lines: list[str] = []
    summary = report["summary"]
    src = report["source"]
    lines.append("# Migration report")
    lines.append("")
    lines.append(f"- **Source:** `{src['path']}` (sha256 `{src['sha256']}`)")
    lines.append(
        f"- **Tool:** {report['tool']['name']} {report['tool']['version']}"
    )
    lines.append(f"- **Generated:** {report['generated_at']}")
    if summary["blockers"]:
        lines.append(
            f"- **Result:** converted **with {summary['blockers']} blocker(s)** — "
            "the generated job is DISABLED (`if: false`)"
        )
    elif report["exit_code"] != 0:
        lines.append(
            "- **Result:** converted **with deferred library emission** — "
            "the generated job is DISABLED (`if: false`)"
        )
    else:
        lines.append("- **Result:** converted without blockers (review assumptions below)")
    lines.append(f"- **Exit code:** {report['exit_code']}")
    lines.append("")

    lines.append("## Summary")
    lines.append("")
    lines.append("| Severity | Count |")
    lines.append("| --- | --- |")
    lines.append(f"| blocker | {summary['blockers']} |")
    lines.append(f"| warning | {summary['warnings']} |")
    lines.append(f"| info | {summary['info']} |")
    lines.append(f"| translated stages | {summary['translated_stages']} |")
    lines.append(f"| translated steps | {summary['translated_steps']} |")
    lines.append("")

    lines.append("## Translated items")
    lines.append("")
    lines.append("| Stage | Step kind | Source line | Detail |")
    lines.append("| --- | --- | --- | --- |")
    had_stage = False
    for stage in report["translated"]:
        had_stage = True
        if stage["blocked"]:
            lines.append(
                f"| {stage['stage']} | — | {stage['source_line']} | "
                "**not migrated** (contains blockers; placeholder step fails loudly) |"
            )
            continue
        for i, step in enumerate(stage["steps"], start=1):
            lines.append(
                f"| {stage['stage']} | {step['kind']} | {step['source_line']} | "
                f"`{_short(step['detail'])}` |"
            )
        if not stage["steps"]:
            lines.append(f"| {stage['stage']} | — | {stage['source_line']} | (no steps) |")
    if not had_stage:
        lines.append("| — | — | — | No declarative pipeline was parsed. |")
    lines.append("")

    if "parameters" in report:
        enabled = report["parameters"]["conversion_enabled"]
        lines.extend(["## Parameter inventory" if enabled else "## Parameter inventory (review only)", "",
                      "Explicit opt-in: manual dispatch inputs; hosted runtime not verified."
                      if enabled else "Parameters are not translated; the workflow remains disabled.", ""])
        if "dispatch_limitation" in report["parameters"]:
            lines.extend([report["parameters"]["dispatch_limitation"], ""])
        for section in report["parameters"]["sections"]:
            lines.append(f"- Section at line {section['source_line']}: " +
                         (section["issue"] or "literal declarations retained in JSON report"))
            for item in section["declarations"]:
                lines.append(f"  - {_md_cell(item['name'])}: {item['type']} (line {item['source_line']})")
        lines.append("")
    if "input_approvals" in report:
        lines.extend(["## Input approvals (review only)", ""])
        for item in report["input_approvals"]:
            status = item["issue"] or "parameterless approval"
            lines.append(f"- {_md_cell(item['stage'])} at line {item['source_line']}: {status}")
        lines.append("")
    if "post" in report:
        enabled = report["post"]["conversion_enabled"]
        lines.extend(["## Post inventory" if enabled else "## Post inventory (review only)", "",
                      "Explicit opt-in for sequential post actions."
                      if enabled else "No post actions translated; the workflow remains disabled.", ""])
        for section in report["post"]["sections"]:
            lines.append(f"- {section['scope']} post at line {section['source_line']}: " +
                         (section["issue"] or "bounded literal shape"))
            for condition in section["conditions"]:
                lines.append(f"  - {condition['kind']}: {len(condition['steps'])} step(s)")
        lines.append("")
    if "tools" in report:
        lines.extend(markdown_tools(report["tools"]))

    cred_lines = _markdown_credentials(report.get("credentials") or {})
    if cred_lines:
        lines.extend(cred_lines)

    lib_lines = _markdown_libraries(report.get("libraries") or {})
    if lib_lines:
        lines.extend(lib_lines)

    ws_lines = _markdown_workspace_contract(
        report.get("workspace_contract") or {},
        report.get("jobs") or [],
    )
    if ws_lines:
        lines.extend(ws_lines)

    finalizer = (report.get("workspace_contract") or {}).get("finalizer")
    if finalizer:
        lines.extend(["## Parallel finalizer artifact contract", "",
                      f"- Status: `{finalizer['status']}`"])
        for item in finalizer["inputs"]:
            lines.append(f"- `{item['producer_job']}` source `{item['source']}` "
                         f"to `.pipebridge-finalizer/{item['destination']}`")
        lines.append("")

    matrix_lines = _markdown_matrix_jobs(report.get("jobs") or [])
    if matrix_lines:
        lines.extend(matrix_lines)

    when_lines = _markdown_conditional_stages(report.get("jobs") or [])
    if when_lines:
        lines.extend(when_lines)

    findings = report["findings"]
    for title, severity in (("Blockers", "blocker"), ("Warnings", "warning"), ("Assumptions", "info")):
        lines.append(f"## {title}")
        lines.append("")
        group = [f for f in findings if f["severity"] == severity]
        if not group:
            lines.append("None.")
            lines.append("")
            continue
        for f in group:
            lines.append(
                f"### {f['code']} — {f['construct']} {_finding_location(f)}"
            )
            lines.append("")
            lines.append(f"- {f['message']}")
            if f.get("call_chain"):
                chain_text = " -> ".join(f["call_chain"])
                lines.append(f"- **Call chain:** `{chain_text}`")
            lines.append(f"- **Next action:** {f['suggestion']}")
            lines.append("")

    lines.append("## Validation")
    lines.append("")
    lines.append("| Check | Result |")
    lines.append("| --- | --- |")
    v = report["validation"]
    yaml_v = v.get("yaml_parse") or {}
    lint_v = v.get("actionlint") or {}
    runtime_v = v.get("runtime") or {}
    lines.append(f"| YAML parse | {_fmt_yaml(yaml_v)} |")
    lines.append(f"| actionlint | {_fmt_actionlint(lint_v)} |")
    lines.append(f"| Runtime execution | {_fmt_runtime(runtime_v)} |")
    lines.append("")
    lines.append(
        "> pipebridge reports what it verified and nothing more: YAML parsing and "
        "linting are static checks; runtime behavior was **not** validated."
    )
    lines.append("")
    return "\n".join(lines)


def _markdown_libraries(libraries: dict) -> list[str]:
    loaded = libraries.get("loaded") or []
    calls = libraries.get("calls") or []
    if not loaded and not calls:
        return []
    lines = [
        "## Libraries",
        "",
        "Local library directories were used for static analysis only; pipebridge "
        "did not fetch repositories or execute Groovy.",
        "",
    ]
    if libraries.get("conversion_deferred"):
        lines.append(
            "Shared-library script emission is deferred; conversion remains "
            "blocked (exit 2, `if: false`) even when static resolution succeeds."
        )
        lines.append("")
    if loaded:
        lines.extend(
            [
                "| Library | Local path | Revision (unverified) | Discovered vars | Reached vars |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for lib in loaded:
            disc = ", ".join(lib.get("discovered_vars") or [])
            reached = ", ".join(lib.get("vars") or [])
            lines.append(
                "| {name} | {path} | {rev} | {disc} | {reached} |".format(
                    name=_md_cell(lib.get("name")),
                    path=_md_cell(lib.get("path")),
                    rev=_md_cell(lib.get("revision")),
                    disc=_md_cell(disc or None),
                    reached=_md_cell(reached or None),
                )
            )
        lines.append("")
    if calls:
        lines.extend(
            [
                "| Call | Status | Source | Call chain |",
                "| --- | --- | --- | --- |",
            ]
        )
        for call in calls:
            src_path = call.get("source_path") or "Jenkinsfile"
            loc = f"{src_path}:{call.get('line')}:{call.get('col')}"
            chain = " -> ".join(call.get("chain") or [])
            lines.append(
                "| {name} | {status} | {loc} | {chain} |".format(
                    name=_md_cell(call.get("name")),
                    status=call.get("status") or "—",
                    loc=_md_cell(loc),
                    chain=_md_cell(chain or None),
                )
            )
        lines.append("")
    return lines


def _finding_location(f: dict) -> str:
    """Findings at line 0 point into the generated workflow, not the source."""
    if f["line"] == 0:
        return "(generated workflow)"
    if f.get("source_path"):
        return f"({f['source_path']}, line {f['line']}, col {f['col']})"
    return f"(line {f['line']}, col {f['col']})"


def _fmt_yaml(v: dict) -> str:
    if v.get("ok") is True:
        return "✅ passes (`yaml.safe_load`)"
    if v.get("ok") is False:
        return f"❌ failed: {v.get('error')}"
    return f"— {v.get('note', 'not run')}"


def _fmt_actionlint(v: dict) -> str:
    if not v.get("available"):
        return "— not available on PATH (linting skipped)"
    version = v.get("version", "")
    suffix = f", {version}" if version else ""
    if v.get("ok") is True:
        return f"✅ passes (exit 0{suffix})"
    if v.get("ok") is False:
        return f"❌ failed (exit {v.get('exit_code')}{suffix}): {_short(v.get('output', ''), 160)}"
    return f"— {v.get('note', 'not run')}"


def _fmt_runtime(v: dict) -> str:
    note = v.get("note", "not performed")
    return f"⚠️ {note}"


def _short(text: str, limit: int = _TRUNCATE) -> str:
    text = text.replace("\n", " ⏎ ")
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
