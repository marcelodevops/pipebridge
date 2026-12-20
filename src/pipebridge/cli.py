"""Command-line interface: analyze, convert, --version.

Exit codes:
- 0: analysis or conversion completed without migration blockers
- 1: malformed input, I/O failure, usage error, or internal error
- 2: analysis or conversion completed with migration blockers
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

from . import __version__
from .analysis import analyze_source
from .credentialdiscovery import build_ancestor_chain, resolve_credential_contexts
from .credentialreport import build_credential_discovery_artifacts
from .credentials import load_credential_map
from .errors import PipebridgeError
from .findings import Finding, PB_SHELLCHECK
from .jenkinsclient import (
    DEFAULT_TIMEOUT_SECONDS,
    JenkinsClient,
    load_jenkins_auth,
)
from .librarymap import load_library_map
from .reporting import build_report, render_json_report, render_markdown_report
from .stash import STASH_HELPER_SOURCE, UNSTASH_HELPER_SOURCE
from .stasharchive import with_archive_mode
from .validation import validate_generated_workflow
from .wheneval import WHEN_HELPER_SOURCE
from .workflow import generate_workflow
from .workspace import load_workspace_contract
from .toolmap import load_tool_map


class _UsageError(PipebridgeError):
    pass


class _Parser(argparse.ArgumentParser):
    # Usage errors are "malformed input" for pipebridge: exit 1, not argparse's 2.
    def error(self, message):  # noqa: D401
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="pipebridge",
        description=(
            "Migrate declarative Jenkins pipelines to GitHub Actions workflows "
            "with actionable migration reports."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"pipebridge {__version__}"
    )
    sub = parser.add_subparsers(dest="command")

    p_analyze = sub.add_parser(
        "analyze", help="analyze a Jenkinsfile and print findings; writes nothing"
    )
    p_analyze.add_argument("jenkinsfile", help="path to the Jenkinsfile")
    p_analyze.add_argument(
        "--format", choices=["text", "json"], default="text", help="output format"
    )
    _add_credential_args(p_analyze)
    _add_library_arg(p_analyze)
    _add_workspace_contract_arg(p_analyze)
    _add_tool_map_arg(p_analyze)

    p_convert = sub.add_parser(
        "convert", help="generate workflow.yml and migration reports"
    )
    p_convert.add_argument("jenkinsfile", help="path to the Jenkinsfile")
    p_convert.add_argument(
        "--output", required=True, help="directory for generated artifacts"
    )
    p_convert.add_argument(
        "--force",
        action="store_true",
        help="replace existing generated files (default: never overwrite)",
    )
    _add_credential_args(p_convert)
    _add_library_arg(p_convert)
    _add_workspace_contract_arg(p_convert)
    _add_tool_map_arg(p_convert)

    p_approval = sub.add_parser(
        "inspect-approval-environment", help="check reviewer policy in a saved GitHub environment response"
    )
    p_approval.add_argument("snapshot", help="JSON response from the GitHub environment endpoint")
    p_approval.add_argument("--repository", required=True, help="expected GitHub owner/repository")
    p_approval.add_argument("--environment", required=True, help="expected environment name")
    p_approval.add_argument("--environment-id", type=int, help="expected numeric GitHub environment ID")
    p_approval.add_argument("--reviewer", action="append", default=[],
                            help="expected reviewer User:ID or Team:ID (repeat for the complete set)")
    p_approval.add_argument("--jenkinsfile", help="source Jenkinsfile for a specific approval directive")
    p_approval.add_argument("--input-line", type=int, help="one-based line of that input directive")
    p_approval.add_argument("--require-no-admin-bypass", action="store_true",
                            help="require explicit evidence that administrator bypass is disabled")
    p_approval.add_argument("--review-history", help="saved GitHub Actions approval history JSON")
    p_approval.add_argument("--dispatcher-id", type=int, help="numeric GitHub user ID of the dispatcher")
    p_approval.add_argument("--run-attempt", type=int, help="attempt number associated with the approval history")
    p_approval.add_argument("--branch", help="expected literal deployment branch")
    p_approval.add_argument("--source-sha256", help="reviewed Jenkinsfile SHA-256 for the disabled preview")
    preview = p_approval.add_mutually_exclusive_group()
    preview.add_argument("--emit-approval-workflow", action="store_true",
                         help="opt in to a reviewed single-stage approval workflow")
    preview.add_argument("--emit-sandbox-preview", action="store_true",
                         help="emit an inert runnable preview for the dedicated approval sandbox")
    preview.add_argument("--emit-disabled-preview", action="store_true",
                            help="emit a disabled migration preview for the reviewed mapping")
    p_approval.add_argument("--branch-policies", help="saved deployment branch policies JSON response")

    p_discover = sub.add_parser(
        "discover-credentials",
        help="query read-only Jenkins Credentials API metadata and propose mappings",
    )
    p_discover.add_argument("jenkinsfile", help="path to the Jenkinsfile")
    p_discover.add_argument(
        "--jenkins-url",
        required=True,
        help="Jenkins controller base URL (https://...)",
    )
    p_discover.add_argument(
        "--jenkins-job",
        default=None,
        help="optional folder/job context path (e.g. team-a/app)",
    )
    p_discover.add_argument(
        "--jenkins-auth-file",
        default=None,
        help="owner-only (0600) file containing Jenkins username and api_token",
    )
    p_discover.add_argument(
        "--ca-bundle",
        default=None,
        help="PEM CA bundle for verifying Jenkins TLS certificates",
    )
    p_discover.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP request timeout in seconds (1..60)",
    )
    p_discover.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="allow http:// Jenkins URLs for local testing only",
    )
    p_discover.add_argument(
        "--credential-map",
        help=(
            "existing schema_version 1 or 2 credential map to preserve. "
            "Names only; pipebridge never reads secret values."
        ),
    )
    _add_library_arg(p_discover)
    p_discover.add_argument(
        "--output",
        default=None,
        help=(
            "optional directory to write credential-discovery.json, "
            "credential-discovery.md, and proposed-credential-map.json"
        ),
    )
    p_discover.add_argument(
        "--force",
        action="store_true",
        help="replace existing generated files (default: never overwrite)",
    )
    p_discover.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="stdout output format",
    )
    return parser


def _add_credential_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--enable-pipeline-post", action="store_true",
                        help="Opt in to bounded sequential pipeline post actions.")
    parser.add_argument("--enable-stage-post", action="store_true",
                        help="Opt in to bounded sequential stage post actions.")
    parser.add_argument("--enable-parameters", action="store_true",
                        help="Opt in to bounded manual dispatch parameters.")
    parser.add_argument("--enable-username-password", action="store_true",
                        help="Opt in to bounded sequential username/password bindings.")
    parser.add_argument(
        "--credential-map",
        help=(
            "JSON file mapping Jenkins credential IDs to GitHub secret names. "
            "Names only; pipebridge never reads secret values."
        ),
    )
    parser.add_argument(
        "--secrets-ready",
        action="store_true",
        help=(
            "Acknowledge that every secret named by the credential map exists "
            "in the target repository. Does not read or verify values."
        ),
    )


def _add_library_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--library-map",
        help=(
            "JSON file mapping Jenkins shared-library names to local "
            "directories. Paths only; pipebridge never fetches repositories "
            "or executes Groovy."
        ),
    )


def _add_workspace_contract_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace-contract",
        help=(
            "JSON file acknowledging multi-job workspace isolation and declaring "
            "per-job cross-job stash production/consumption."
        ),
    )


def _add_tool_map_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--tool-map", help="Strict local JSON tool map; tools jobs remain disabled unless explicitly enabled."
    )
    parser.add_argument("--enable-stage-tools", action="store_true",
                        help="Additional opt-in for one direct sequential stage JDK scope; requires --enable-tools.")
    parser.add_argument("--enable-maven-tools", action="store_true",
                        help="Additional opt-in for sequential pipeline JDK plus exact Maven; requires --enable-tools.")
    parser.add_argument("--enable-gradle-tools", action="store_true",
                        help="Additional opt-in for sequential pipeline JDK plus exact Gradle; requires --enable-tools.")
    parser.add_argument("--enable-tools", action="store_true",
                        help="Opt in to bounded mapped JDK output; unsupported configurations remain blocked.")


def _load_tool_map(args):
    path = getattr(args, "tool_map", None)
    return load_tool_map(Path(path)) if path is not None else None


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        if not getattr(args, "command", None):
            parser.error("a command is required")
        if args.command == "analyze":
            return _cmd_analyze(args)
        if args.command == "discover-credentials":
            return _cmd_discover_credentials(args)
        if args.command == "inspect-approval-environment":
            return _cmd_inspect_approval_environment(args)
        return _cmd_convert(args)
    except SystemExit as exc:  # --version / -h exit via SystemExit(0)
        return int(exc.code or 0)
    except PipebridgeError as exc:
        print(f"pipebridge: error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # internal error: report honestly, exit 1
        print(f"pipebridge: internal error: {exc!r}", file=sys.stderr)
        return 1


def _cmd_inspect_approval_environment(args) -> int:
    from .approvalevidence import approved_review_matches, inspect_environment, parse_snapshot

    if (args.branch is None) != (args.branch_policies is None):
        raise PipebridgeError("--branch and --branch-policies must be supplied together")

    if (args.jenkinsfile is None) != (args.input_line is None):
        raise PipebridgeError("--jenkinsfile and --input-line must be supplied together")
    if args.input_line is not None and args.input_line < 1:
        raise PipebridgeError("--input-line must be a positive line number")

    if args.review_history is None and (args.dispatcher_id is not None or args.run_attempt is not None):
        raise PipebridgeError("--dispatcher-id and --run-attempt require --review-history")
    if args.review_history is not None and (
        args.environment_id is None or args.dispatcher_id is None or args.dispatcher_id <= 0
        or args.run_attempt is None or args.run_attempt <= 0
        or not args.reviewer or any(not item.startswith("User:") for item in args.reviewer)
    ):
        raise PipebridgeError("review history requires an environment ID, dispatcher ID, run attempt, and explicit user reviewers")

    emit_preview = args.emit_disabled_preview or args.emit_sandbox_preview or args.emit_approval_workflow
    if args.source_sha256 is not None and not emit_preview:
        raise PipebridgeError("--source-sha256 requires a preview option")
    if emit_preview and (
        args.source_sha256 is None
        or args.jenkinsfile is None or args.environment_id is None or args.branch is None
        or not args.require_no_admin_bypass or not args.reviewer
        or any(not reviewer.startswith("User:") for reviewer in args.reviewer)
        or args.review_history is not None
    ):
        raise PipebridgeError(
            "disabled preview requires source input and digest, environment ID, branch policy, "
            "explicit user reviewers, and disabled admin bypass"
        )

    def read_snapshot(path_text):
        path = Path(path_text)
        if not path.is_file():
            raise PipebridgeError(f"snapshot path is not a regular file: {path}")
        try:
            raw = path.read_bytes()
            source = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PipebridgeError(f"cannot read snapshot {path}: {exc}") from exc
        return parse_snapshot(source), hashlib.sha256(raw).hexdigest()

    environment_snapshot, environment_digest = read_snapshot(args.snapshot)
    digests = {"environment": environment_digest}
    branch_snapshot = None
    if args.branch_policies is not None:
        branch_snapshot, digests["branch_policies"] = read_snapshot(args.branch_policies)

    report = inspect_environment(
        environment_snapshot, args.repository, args.environment,
        branch=args.branch, expected_reviewers=tuple(args.reviewer),
        require_no_admin_bypass=args.require_no_admin_bypass,
        expected_environment_id=args.environment_id,
        branch_snapshot=branch_snapshot,
    )
    if args.review_history is not None:
        history, digests["review_history"] = read_snapshot(args.review_history)
        users = {int(item.split(":")[1]) for item in args.reviewer}
        matched = not report["blockers"] and approved_review_matches(
            history, args.environment_id, users, args.dispatcher_id, args.run_attempt,
        )
        report["approval_record"] = "matched_in_snapshot" if matched else "unconfirmed"
        report["not_checked"].append("review history run and attempt provenance")
        if not matched:
            report["blockers"].append("expected first-attempt approval by a non-dispatcher reviewer is unconfirmed")
    report["snapshot_sha256"] = digests
    if args.jenkinsfile is not None:
        _, source = _read_source(args.jenkinsfile)
        analysis = analyze_source(source)
        matches = [item for item in analysis.input_approvals if item.span.line == args.input_line]
        source_approval = {
            "source_sha256": analysis.source_sha256,
            "line": args.input_line,
            "status": "unconfirmed",
        }
        if len(matches) != 1:
            report["blockers"].append("source line must identify exactly one inventoried input directive")
        else:
            approval = matches[0]
            source_approval.update(stage=approval.stage_name, column=approval.span.col)
            if approval.issue is not None:
                report["blockers"].append("selected input directive is outside the parameterless approval subset")
            else:
                source_approval["status"] = "parameterless_input_identified"
        report["source_approval"] = source_approval

    if emit_preview and not report["blockers"]:
        if args.source_sha256 != analysis.source_sha256:
            raise PipebridgeError("reviewed source digest does not match the Jenkinsfile")
        rules = environment_snapshot["protection_rules"]
        if len(rules) != 2 or {rule.get("type") for rule in rules if isinstance(rule, dict)
                               and isinstance(rule.get("type"), str)} != {"branch_policy", "required_reviewers"}:
            raise PipebridgeError("disabled preview requires only reviewer and branch protection rules")
        if len(analysis.input_approvals) != 1 or not any(
            finding.code == "PB-INPUT" and finding.is_blocker for finding in analysis.findings
        ):
            raise PipebridgeError("disabled preview requires one inventoried input and a PB-INPUT blocker")
        mapping = {
            "source": source_approval,
            "repository": args.repository,
            "environment": args.environment,
            "environment_id": args.environment_id,
            "reviewers": sorted(args.reviewer),
            "branch": args.branch,
            "snapshot_sha256": digests,
        }
        if args.emit_approval_workflow:
            from .approvalpreview import render_approval_workflow

            workflow = render_approval_workflow(mapping, source, approval.span)
        elif args.emit_sandbox_preview:
            from .approvalpreview import render_sandbox_preview

            workflow = render_sandbox_preview(mapping)
        else:
            workflow = generate_workflow(analysis, source_name=Path(args.jenkinsfile).name)
        print("# Reviewed approval mapping: " + json.dumps(mapping, sort_keys=True))
        print(workflow, end="")
        return 0

    print(render_json_report(report), end="")
    return 2 if report["blockers"] else 0


# ---- shared helpers -----------------------------------------------------


def _read_source(path_text: str) -> tuple[Path, str]:
    path = Path(path_text)
    if not path.exists():
        raise PipebridgeError(f"input file not found: {path}")
    if not path.is_file():
        raise PipebridgeError(f"input path is not a file: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PipebridgeError(f"cannot read {path}: {exc}") from exc
    return path, text


# ---- analyze ------------------------------------------------------------


def _load_credential_map(args):
    path_text = getattr(args, "credential_map", None)
    if not path_text:
        return None
    return load_credential_map(Path(path_text))


def _load_library_map(args):
    path_text = getattr(args, "library_map", None)
    if not path_text:
        return None
    return load_library_map(Path(path_text))


def _load_workspace_contract(args):
    path_text = getattr(args, "workspace_contract", None)
    if not path_text:
        return None
    return load_workspace_contract(Path(path_text))


def _cmd_analyze(args) -> int:
    credential_map = _load_credential_map(args)
    library_map = _load_library_map(args)
    tool_map = _load_tool_map(args)
    workspace_contract = _load_workspace_contract(args)
    path, text = _read_source(args.jenkinsfile)
    analysis = analyze_source(
        text,
        credential_map=credential_map,
        secrets_ready=bool(args.secrets_ready),
        enable_username_password=bool(args.enable_username_password),
        enable_parameters=bool(args.enable_parameters),
        enable_stage_post=bool(args.enable_stage_post),
        enable_pipeline_post=bool(args.enable_pipeline_post),
        library_map=library_map,
        source_path=str(path),
        workspace_contract=workspace_contract,
        tool_map=tool_map,
        enable_tools=bool(args.enable_tools),
        enable_stage_tools=bool(args.enable_stage_tools),
        enable_maven_tools=bool(args.enable_maven_tools),
        enable_gradle_tools=bool(args.enable_gradle_tools),
    )
    report = build_report(analysis, source_path=str(path), validation=None)
    if args.format == "json":
        sys.stdout.write(render_json_report(report))
    else:
        sys.stdout.write(render_markdown_report(report))
    return int(report["exit_code"])


# ---- discover-credentials -----------------------------------------------

_DISCOVERY_OUTPUT_FILES = (
    "credential-discovery.json",
    "credential-discovery.md",
    "proposed-credential-map.json",
)


def _collect_protected_inputs(args, jenkinsfile_path: Path) -> list[Path]:
    protected: list[Path] = [jenkinsfile_path]
    for attr in ("jenkins_auth_file", "credential_map", "library_map", "ca_bundle", "workspace_contract", "tool_map"):
        val = getattr(args, attr, None)
        if val:
            protected.append(Path(val))
    return protected


def _check_output_targets(
    targets: list[Path],
    *,
    force: bool,
    protected_inputs: list[Path],
) -> None:
    resolved_protected = [p.resolve() for p in protected_inputs]
    for target in targets:
        resolved_target = target.resolve()
        for idx, prot in enumerate(resolved_protected):
            if resolved_target == prot:
                label = "input Jenkinsfile" if idx == 0 else "input file"
                raise PipebridgeError(
                    f"refusing to overwrite protected {label}: {target}"
                )
    existing = [t for t in targets if t.exists()]
    if existing and not force:
        listing = ", ".join(str(t) for t in existing)
        raise PipebridgeError(
            f"refusing to overwrite existing file(s): {listing}. Use --force to replace them."
        )


def _cmd_discover_credentials(args) -> int:
    # Validate all local inputs and output path conflicts BEFORE contacting Jenkins.
    credential_map = _load_credential_map(args)
    library_map = _load_library_map(args)
    path, text = _read_source(args.jenkinsfile)
    auth_file = Path(args.jenkins_auth_file) if args.jenkins_auth_file else None
    ca_bundle = Path(args.ca_bundle) if args.ca_bundle else None
    auth = load_jenkins_auth(auth_file=auth_file)
    client = JenkinsClient(
        args.jenkins_url,
        auth,
        timeout=float(args.timeout),
        ca_bundle=ca_bundle,
        allow_insecure_http=bool(args.allow_insecure_http),
    )
    build_ancestor_chain(args.jenkins_job)

    protected_inputs = _collect_protected_inputs(args, path)
    output_dir: Path | None = None
    targets: list[Path] = []
    if args.output is not None:
        output_dir = Path(args.output)
        if output_dir.exists() and not output_dir.is_dir():
            raise PipebridgeError(
                f"output path exists and is not a directory: {output_dir}"
            )
        targets = [output_dir / name for name in _DISCOVERY_OUTPUT_FILES]
        _check_output_targets(
            targets, force=bool(args.force), protected_inputs=protected_inputs
        )

    analysis = analyze_source(
        text,
        credential_map=credential_map,
        secrets_ready=False,
        library_map=library_map,
        source_path=str(path),
    )
    discovery = resolve_credential_contexts(
        analysis.credential_inventory,
        client,
        jenkins_job=args.jenkins_job,
    )
    artifacts = build_credential_discovery_artifacts(
        discovery,
        existing_map=credential_map,
        source_findings=analysis.findings,
    )

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        _write_all(
            [
                (targets[0], artifacts.render_report_json()),
                (targets[1], artifacts.report_markdown),
                (targets[2], artifacts.render_proposed_map_json()),
            ],
            protected=protected_inputs,
        )

    exit_code = int(artifacts.report_json["exit_code"])
    if args.format == "json":
        if output_dir is not None:
            print(
                f"Wrote {targets[0]}, {targets[1]}, {targets[2]}",
                file=sys.stderr,
            )
        sys.stdout.write(artifacts.render_report_json())
    else:
        if output_dir is not None:
            print(f"Wrote {targets[0]}, {targets[1]}, {targets[2]}")
            creds = artifacts.report_json["credentials"]
            proposed_count = len(artifacts.proposed_map["credentials"])
            print(
                f"Discovered {len(creds)} credential binding(s); "
                f"{proposed_count} mapped/proposed entry(ies); "
                f"source_inventory={artifacts.report_json['source_inventory_coverage']}; "
                f"coverage={artifacts.report_json['lookup_coverage']}; "
                f"exit code {exit_code}"
            )
            print(
                "Discovery never reads secret values, enables workflows, or implies --secrets-ready."
            )
        else:
            sys.stdout.write(artifacts.report_markdown)
    return exit_code


# ---- convert ------------------------------------------------------------

_OUTPUT_FILES = ("workflow.yml", "migration-report.md", "migration-report.json")


def _cmd_convert(args) -> int:
    # Structural map errors must fail before any artifact is written.
    credential_map = _load_credential_map(args)
    library_map = _load_library_map(args)
    tool_map = _load_tool_map(args)
    workspace_contract = _load_workspace_contract(args)
    path, text = _read_source(args.jenkinsfile)
    analysis = analyze_source(
        text,
        credential_map=credential_map,
        secrets_ready=bool(args.secrets_ready),
        enable_username_password=bool(args.enable_username_password),
        enable_parameters=bool(args.enable_parameters),
        enable_stage_post=bool(args.enable_stage_post),
        enable_pipeline_post=bool(args.enable_pipeline_post),
        library_map=library_map,
        source_path=str(path),
        workspace_contract=workspace_contract,
        tool_map=tool_map,
        enable_tools=bool(args.enable_tools),
        enable_stage_tools=bool(args.enable_stage_tools),
        enable_maven_tools=bool(args.enable_maven_tools),
        enable_gradle_tools=bool(args.enable_gradle_tools),
    )
    output_dir = Path(args.output)
    if output_dir.exists() and not output_dir.is_dir():
        raise PipebridgeError(f"output path exists and is not a directory: {output_dir}")

    script_items = _collect_library_scripts(analysis, output_dir)
    script_items.extend(_collect_tool_scripts(analysis, output_dir))
    workflow_text = generate_workflow(
        analysis, source_name=path.name, output_dir=output_dir
    )

    targets = [output_dir / name for name in _OUTPUT_FILES] + [
        target for target, _content in script_items
    ]
    protected_inputs = _collect_protected_inputs(args, path)
    _check_output_targets(targets, force=bool(args.force), protected_inputs=protected_inputs)

    # Validate the fully rendered workflow BEFORE creating anything, so a
    # failed conversion never leaves a partial set of artifacts. The
    # deliberate `if: false` disabled state is disclosed as the single
    # suppressed lint rule.
    validation = validate_generated_workflow(
        workflow_text,
        targets[0],
        disabled=bool(analysis.conversion_blocked),
    )

    # shellcheck notes are about the user's faithfully-migrated script:
    # surface them as warnings instead of failing the conversion.
    notes = (validation.get("actionlint") or {}).get("shellcheck_notes") or []
    for note in notes:
        analysis.findings.append(
            Finding(
                code=PB_SHELLCHECK,
                severity="warning",
                construct="generated workflow script",
                message=note,
                line=0,
                col=0,
                suggestion=(
                    "The script text was preserved verbatim from the source; fix the "
                    "quoting in the Jenkinsfile (or the generated workflow) deliberately."
                ),
            )
        )

    report = build_report(analysis, source_path=str(path), validation=validation)
    markdown_text = render_markdown_report(report)
    json_text = render_json_report(report)

    output_dir.mkdir(parents=True, exist_ok=True)
    _write_all(
        [
            (targets[0], workflow_text),
            (targets[1], markdown_text),
            (targets[2], json_text),
            *script_items,
        ],
        protected=protected_inputs,
    )

    summary = report["summary"]
    print(
        f"Wrote {targets[0]}, {targets[1]}, {targets[2]}"
    )
    print(
        f"Result: {summary['blockers']} blocker(s), {summary['warnings']} warning(s), "
        f"{summary['info']} info finding(s); exit code {report['exit_code']}"
    )
    if summary["blockers"]:
        print(
            "The generated job is disabled with `if: false`; resolve every "
            "blocker in the report before enabling it."
        )
    elif int(report["exit_code"]) != 0:
        print(
            "The generated job is disabled with `if: false` because "
            "shared-library script emission is deferred."
        )
    return int(report["exit_code"])


def _collect_tool_scripts(analysis, output_dir: Path) -> list[tuple[Path, str]]:
    from .tooladapter import adapter_scripts

    if analysis.tool_resolution is not None and analysis.tool_resolution.stage_scoped:
        from .stageadapter import stage_scripts
        scripts = stage_scripts(analysis) if analysis.tools_enabled else {}
    else:
        scripts = adapter_scripts(analysis.tool_resolution)
    if not scripts:
        return []
    if output_dir.is_absolute() or ".." in output_dir.parts:
        raise PipebridgeError("--output must be a relative path under the working directory when tool scripts are emitted.")
    resolved_out = output_dir.resolve()
    try:
        resolved_out.relative_to(Path.cwd().resolve())
    except ValueError as exc:
        raise PipebridgeError("tool output directory escapes working directory") from exc
    items = []
    for rel, content in scripts.items():
        target = output_dir / rel
        try:
            target.resolve().relative_to(resolved_out)
        except ValueError as exc:
            raise PipebridgeError("tool script path escapes output directory") from exc
        items.append((target, content))
    return items


def _collect_library_scripts(analysis, output_dir: Path) -> list[tuple[Path, str]]:
    """Collect deduplicated (target_path, content) pairs for surviving library and stash steps."""
    pipeline = analysis.pipeline
    if pipeline is None or pipeline.blocked:
        return []
    script_items: list[tuple[Path, str]] = []
    seen: dict[Path, str] = {}
    resolved_out: Path | None = None

    def add_rel_file(rel_str: str, content: str) -> None:
        nonlocal resolved_out
        if output_dir.is_absolute() or ".." in output_dir.parts:
            raise PipebridgeError(
                "--output must be a relative path under the working directory "
                "when library scripts are emitted."
            )
        rel = Path(rel_str)
        if rel.is_absolute() or ".." in rel.parts:
            raise PipebridgeError(
                f"library script path escapes output directory: {rel_str}"
            )
        if resolved_out is None:
            resolved_out = output_dir.resolve()
        resolved_target = (resolved_out / rel).resolve()
        try:
            resolved_target.relative_to(resolved_out)
        except ValueError as exc:
            raise PipebridgeError(
                f"library script path escapes output directory: {rel_str}"
            ) from exc
        target = output_dir / rel
        if target in seen:
            if seen[target] != content:
                raise PipebridgeError(
                    f"conflicting script content for {target}"
                )
        else:
            seen[target] = content
            script_items.append((target, content))

    need_stash = False
    need_unstash = False
    stages_to_scan = []
    for stage in pipeline.stages:
        if stage.is_parallel and stage.branches:
            if not stage.blocked:
                stages_to_scan.extend(stage.branches)
        elif stage.is_matrix and stage.matrix is not None:
            if not stage.blocked:
                stages_to_scan.extend(stage.matrix.stages)
        else:
            stages_to_scan.append(stage)
    for stage in stages_to_scan:
        if stage.blocked:
            continue
        for step in stage.steps:
            if step.kind == "stash":
                need_stash = True
            elif step.kind == "unstash":
                need_unstash = True
            elif step.script_path is not None:
                body = (step.text.rstrip("\n") + "\n") if step.text else "\n"
                add_rel_file(step.script_path, body)

    archive_mode = any(step.artifact_name for stage in stages_to_scan if not stage.blocked for step in stage.steps)
    if need_stash:
        content = with_archive_mode(STASH_HELPER_SOURCE, "stash") if archive_mode else STASH_HELPER_SOURCE
        add_rel_file("scripts/pipebridge_stash.py", content)
    if need_unstash:
        content = with_archive_mode(UNSTASH_HELPER_SOURCE, "unstash") if archive_mode else UNSTASH_HELPER_SOURCE
        add_rel_file("scripts/pipebridge_unstash.py", content)
    need_when = not bool(getattr(analysis, "library_emission_deferred", False)) and any(
        not stage.blocked and stage.when is not None for stage in stages_to_scan
    )
    if need_when:
        add_rel_file("scripts/pipebridge_when.py", WHEN_HELPER_SOURCE)
    return script_items


def _write_all(
    items: list[tuple[Path, str]],
    protected: Path | list[Path] | None = None,
) -> None:
    """Stage every artifact, then commit replacements one rename at a time.

    Guarantees (deliberately honest — this is NOT a crash-atomic
    multi-file transaction; a process kill between renames can leave a
    partial set on disk):

    - Nothing is written until ALL artifacts are staged and the previous
      contents backed up; staging/backup failures leave every target
      untouched. Temporary and backup paths are registered BEFORE the
      write/copy that creates them, so a failure that leaves partially
      written bytes on disk is still cleaned up.
    - A handled (OSError) failure during the commit renames rolls back:
      previously existing files are restored byte-for-byte from backups,
      newly introduced outputs are removed, and all temporary files are
      cleaned. Unrelated files are never touched.
    - Rollback attempts EVERY committed target even if one restoration
      fails. A restoration that fails is reported as an INCOMPLETE
      rollback: the backup is preserved (it holds the only surviving copy
      of the original bytes) and the error names each affected target and
      the exact backup path for manual recovery. A rollback with no such
      failures is reported as complete. Backups are only ever removed
      after the replacement was committed (success path) or restored
      (consumed by the rollback rename) — or when the target itself still
      holds the original bytes (never committed), making the backup a
      redundant copy.
    - Temporary paths are unique per run (uuid-suffixed) so parallel or
      repeated runs cannot collide.
    - Any target that resolves to ``protected`` (the input Jenkinsfile) is
      rejected before anything is written.
    """
    if protected is None:
        protected_list: list[Path] = []
    elif isinstance(protected, Path):
        protected_list = [protected]
    else:
        protected_list = list(protected)
    protected_resolved = [p.resolve() for p in protected_list]
    for target, _content in items:
        resolved_target = target.resolve()
        for idx, prot in enumerate(protected_resolved):
            if resolved_target == prot:
                label = "input Jenkinsfile" if idx == 0 else "input file"
                raise PipebridgeError(
                    f"refusing to overwrite protected {label}: {target}"
                )

    staged: list[tuple[Path, Path]] = []  # (temp, target)
    backups: list[tuple[Path, Path]] = []  # (backup, target), existing targets only
    committed: list[tuple[Path, Path | None]] = []  # (target, backup-or-None)
    # Restorations that failed: (target, backup). The backup is the only
    # surviving copy of the original bytes and must never be deleted.
    unrestored: list[tuple[Path, Path]] = []
    try:
        # Phase 1: stage every artifact next to its target (same directory
        # => same filesystem => the later rename is atomic). The temp path
        # is registered BEFORE writing so a partial write that raises is
        # still removed by cleanup.
        for target, content in items:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            staged.append((temp, target))
            temp.write_text(content, encoding="utf-8")

        # Phase 2: back up every pre-existing target byte-for-byte. The
        # backup path is registered BEFORE copying so a partial copy that
        # raises is still removed by cleanup.
        for _temp, target in staged:
            if target.exists():
                backup = target.with_name(f".{target.name}.{uuid.uuid4().hex}.bak")
                backups.append((backup, target))
                shutil.copyfile(target, backup)

        # Phase 3: commit. On a handled failure, undo everything that was
        # committed so far.
        try:
            for temp, target in staged:
                os.replace(temp, target)
                committed.append((target, _backup_for(backups, target)))
        except OSError as exc:
            unrestored, unremoved = _rollback(committed)
            parts = [f"failed writing generated files: {exc}"]
            if not unrestored and not unremoved:
                parts.append("rolled back completely")
            else:
                parts.append(
                    "ROLLBACK INCOMPLETE: rollback could not be completed "
                    "for every target"
                )
                if unrestored:
                    recovery = "; ".join(
                        f"{target} -> recover previous contents from {backup}"
                        for target, backup in unrestored
                    )
                    parts.append(
                        "previous contents were NOT restored and are preserved "
                        f"in recovery backups: {recovery}"
                    )
                if unremoved:
                    parts.append(
                        "newly written files could NOT be removed: "
                        + ", ".join(str(t) for t in unremoved)
                    )
            raise PipebridgeError("; ".join(parts)) from exc
    except PipebridgeError:
        _cleanup(staged, backups, preserve_backups={b for _, b in unrestored})
        raise
    except OSError as exc:
        _cleanup(staged, backups)
        raise PipebridgeError(f"failed writing generated files: {exc}") from exc
    # Success: every replacement was committed; consume the backups (they
    # are no longer needed).
    for backup, _target in backups:
        backup.unlink(missing_ok=True)


def _backup_for(backups: list[tuple[Path, Path]], target: Path) -> Path | None:
    for backup, backed_up in backups:
        if backed_up == target:
            return backup
    return None


def _rollback(
    committed: list[tuple[Path, Path | None]],
) -> tuple[list[tuple[Path, Path]], list[Path]]:
    """Undo committed replacements, newest first.

    Every committed target is attempted even if an earlier restoration
    fails. Returns (unrestored, unremoved): restorations that failed —
    their backups still hold the only surviving copy of the original
    bytes — and newly-introduced targets that could not be removed.
    """
    unrestored: list[tuple[Path, Path]] = []
    unremoved: list[Path] = []
    for target, backup in reversed(committed):
        try:
            if backup is not None:
                os.replace(backup, target)  # byte-for-byte restore
            else:
                target.unlink(missing_ok=True)  # newly introduced: remove
        except OSError:
            if backup is not None:
                unrestored.append((target, backup))
            else:
                unremoved.append(target)
    return unrestored, unremoved


def _cleanup(
    staged: list[tuple[Path, Path]],
    backups: list[tuple[Path, Path]],
    preserve_backups: frozenset[Path] | set[Path] = frozenset(),
) -> None:
    """Best-effort removal of temporary files left behind.

    Backups in ``preserve_backups`` (restorations that failed) are NEVER
    removed: they hold the only surviving copy of the user's original
    data.
    """
    for temp, _target in staged:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    for backup, _target in backups:
        if backup in preserve_backups:
            continue
        try:
            backup.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
