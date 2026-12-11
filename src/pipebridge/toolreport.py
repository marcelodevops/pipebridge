"""Append-only static tools evidence for reports; never enables conversion."""
from __future__ import annotations

from dataclasses import asdict
import json
import unicodedata

from .toolresolver import resolve_tools
from .toolmap import GRADLE_SHA256, GRADLE_VERSION, GradleToolEntry, MAVEN_SHA512, MAVEN_VERSION, MavenToolEntry

_ACTION = {
    "uses": "actions/setup-java@dd06d9cba3e5552c54d9f8ea23572deb30010f7c",
    "tag": "v6.0.0",
}


def tools_section(analysis) -> dict | None:
    """Project retained evidence only when the source contains tools inventory."""
    inventory = getattr(analysis, "tool_inventory", None)
    if inventory is None or not (inventory.sections or inventory.entries):
        return None
    resolution = getattr(analysis, "tool_resolution", None)
    if resolution is None:
        resolution = resolve_tools(analysis, None)
    return {
        "source_sha256": resolution.source_sha256,
        "sections": [asdict(section) for section in inventory.sections],
        "entries": [asdict(entry) for entry in resolution.entries],
        "map_metadata": asdict(resolution.map_metadata) if resolution.map_metadata else None,
        "action": dict(_ACTION),
        **({"gradle_adapter": {
            "version": GRADLE_VERSION,
            "archive_sha256": GRADLE_SHA256,
            "conversion_enabled": analysis.tools_enabled and resolution.gradle_scoped,
            "runtime_verification": "not_performed",
            "integrity": "Reviewed distribution pin; not publisher signature verification.",
        }} if any(isinstance(entry.requested, GradleToolEntry) for entry in resolution.entries) else {}),
        **({"maven_adapter": {
            "version": MAVEN_VERSION,
            "archive_sha512": MAVEN_SHA512,
            "conversion_enabled": analysis.tools_enabled and resolution.maven_scoped,
            "runtime_verification": "not_performed",
            "integrity": "Reviewed distribution pin; not publisher signature verification.",
        }} if any(isinstance(entry.requested, MavenToolEntry) for entry in resolution.entries) else {}),
        "static_eligible": resolution.static_eligible,
        "runtime_verification": "not_performed",
        "conversion_enabled": analysis.tools_enabled,
        **({"stage_scope": "single_direct_stage_shell_only; child environment restoration; PATH/JAVA_HOME drift fails closed"} if resolution.stage_scoped and analysis.tools_enabled else {}),
        **({"job_replication": [
            {"job_id": job.id, "kind": job.kind,
             "instances": len(job.matrix.cells) if job.matrix is not None else 1}
            for job in analysis.job_graph.jobs
        ]} if analysis.tools_enabled and not analysis.job_graph.is_legacy_sequential else {}),
        "issues": [asdict(issue) for issue in resolution.issues],
        "collisions": [asdict(collision) for collision in resolution.collisions],
        "unused_mappings": [asdict(mapping) for mapping in resolution.unused_mappings],
        "source_blockers": [
            {"code": finding.code, "line": finding.line, "col": finding.col,
             "source_path": finding.source_path, "call_chain": list(finding.call_chain)}
            for finding in resolution.source_blockers
        ],
        "side_effects": {
            "maven_settings": "Isolated runner-temp settings; overwrite-settings false preserves existing settings but creates a missing file.",
            "maven_toolchain": "At the reviewed action pin, toolchains.xml is generated under the isolated runner-temp settings-path; default Maven files were unchanged in hosted probes.",
            "acknowledgement": "Each requested maven_configuration acknowledges these effects; runner_contract.acknowledged is an operator assertion, not runtime verification.",
            "availability": "Runner, archive digest, vendor availability and installed version remain runtime unverified; the action pin establishes action identity only.",
        },
    }


def markdown_text(value) -> str:
    """Keep untrusted text on one inert line, including bidi/control characters."""
    text = str(value)
    out = []
    for char in text:
        if unicodedata.category(char).startswith('C') or char in '\n\r\t\u2028\u2029':
            out.append(f'\\u{ord(char):04x}')
        elif char in '&<>`|\\[]*_#~':
            out.append(f'&#{ord(char)};')
        else:
            out.append(char)
    return ''.join(out)


def markdown_tools(tools: dict) -> list[str]:
    """Render all retained evidence as escaped field/value tables."""
    lines = [
        '## Tools', '',
        ('Explicit bounded tools opt-in. Runtime verification: not_performed. '
         'Review the generated workflow and commit its verifier before execution.'
         if tools['conversion_enabled'] else
         'Static mapping only. Runtime verification: not_performed. Conversion remains disabled.'), '',
        ('**Next action:** Review the requested JDK and run the workflow on the acknowledged runner.'
         if tools['conversion_enabled'] else
         '**Next action:** Review declaration and section issues, supply exact mappings, '
         'resolve collisions and acknowledge runner/Maven effects. Static eligibility '
         'does not enable tools conversion in this slice.'), '',
    ]

    def rows(value, path=''):
        if isinstance(value, dict) and value:
            for key, item in value.items():
                yield from rows(item, f'{path}.{key}' if path else key)
        elif isinstance(value, (list, tuple)) and value:
            for index, item in enumerate(value):
                yield from rows(item, f'{path}[{index}]')
        else:
            rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            yield f'| {markdown_text(path)} | {markdown_text(rendered)} |'

    for name, value in tools.items():
        lines.extend([f'### {name.replace("_", " ").capitalize()}', '', '| Field | Value |', '| --- | --- |'])
        lines.extend(rows(value, name))
        lines.append('')
    return lines


def markdown_report_fields(report: dict) -> dict:
    """Escape legacy text slots for tools reports without changing canonical JSON.

    Tools evidence is escaped by its own renderer. Reports without tools never
    take this path, preserving their existing byte contract.
    """
    def escape(value):
        if isinstance(value, str):
            return markdown_text(value)
        if isinstance(value, dict):
            return {key: escape(item) for key, item in value.items()}
        if isinstance(value, list):
            return [escape(item) for item in value]
        return value

    return {key: value if key == 'tools' else escape(value) for key, value in report.items()}
