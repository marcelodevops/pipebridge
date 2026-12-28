#!/usr/bin/env python3
"""Reproducible static-only comparative study: pipebridge v0.1.0 vs v0.11.0.

Runs `analyze --format json` and `convert --output` on the seven tracked
synthetic Jenkinsfiles in `docs/compatibility-study/synthetic/` without
executing any Jenkinsfile, generated workflow, or shell step.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import yaml


FIXTURES_DIR = Path("docs/compatibility-study/synthetic")

EXPECTED_TAGS = {
    "v0.1.0": "4bcf4cc68b1e1cb3a5b49216527771904415cf94",
    "v0.11.0": "8dee13f36040a8fbb2aa44c4e4dcb44954bc570a",
}

EXPECTED_FIXTURES = frozenset(
    {
        "container-k8s-memphis-like.Jenkinsfile",
        "infra-deploy-hmrc-like.Jenkinsfile",
        "java-maven-jetty-like.Jenkinsfile",
        "node-minimal-do400-like.Jenkinsfile",
        "node-release-tutanota-like.Jenkinsfile",
        "python-app-couchbase-cli-like.Jenkinsfile",
        "python-gpu-kymatio-like.Jenkinsfile",
    }
)

BOUNDED_OPT_IN_FLAGS = [
    "--enable-pipeline-post",
    "--enable-stage-post",
    "--enable-parameters",
]


def _digest_tree(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def _resolve_tag_sha(tag: str) -> str:
    tag_res = subprocess.run(
        ["git", "rev-parse", tag],
        check=True,
        capture_output=True,
        text=True,
    )
    tag_sha = tag_res.stdout.strip()
    expected = EXPECTED_TAGS[tag]
    if tag_sha != expected:
        raise RuntimeError(f"Tag {tag} resolved to {tag_sha}, expected {expected}")
    commit_res = subprocess.run(
        ["git", "rev-parse", f"{tag}^{{commit}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return commit_res.stdout.strip()


def _archive_tag(tag: str, dest: Path) -> tuple[Path, str]:
    sha = _resolve_tag_sha(tag)
    dest.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "archive", tag],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["tar", "-x", "-C", str(dest)],
        input=archive.stdout,
        check=True,
    )
    src_dir = dest / "src"
    if not src_dir.is_dir():
        raise RuntimeError(f"Archived tag {tag} missing src/ directory")
    return src_dir, sha


def _probe_version(src_path: Path) -> str:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(src_path)
    res = subprocess.run(
        [sys.executable, "-m", "pipebridge", "--version"],
        env=env,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"Failed to probe version from {src_path} (exit {res.returncode}): {res.stderr.strip()}"
        )
    return res.stdout.strip()


def _resolve_source(
    tag: str,
    override: Path | None,
    td_path: Path,
) -> tuple[Path, dict]:
    if override is not None:
        if not override.is_dir():
            raise RuntimeError(f"Source override does not exist: {override}")
        reported_version = _probe_version(override)
        return override, {
            "source_type": "override",
            "path": str(override),
            "tag": None,
            "commit_sha": None,
            "source_digest": _digest_tree(override),
            "reported_version": reported_version,
        }

    src_path, sha = _archive_tag(tag, td_path / tag)
    reported_version = _probe_version(src_path)
    expected_ver = tag.lstrip("v")
    if expected_ver not in reported_version:
        raise RuntimeError(
            f"Version mismatch for {tag}: expected {expected_ver!r} in {reported_version!r}"
        )
    return src_path, {
        "source_type": "git_tag",
        "path": None,
        "tag": tag,
        "commit_sha": sha,
        "source_digest": _digest_tree(src_path),
        "reported_version": reported_version,
    }


def _run_fixture(src_path: Path, fixture: Path, extra_args: list[str] | None = None) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(src_path)
    extra = extra_args or []

    p_ana = subprocess.run(
        [sys.executable, "-m", "pipebridge", "analyze", str(fixture), "--format", "json", *extra],
        env=env,
        capture_output=True,
        text=True,
    )
    if p_ana.returncode not in (0, 2):
        raise RuntimeError(
            f"analyze failed loudly for {fixture.name} (exit {p_ana.returncode}): {p_ana.stderr.strip()}"
        )
    if not p_ana.stdout.strip():
        raise RuntimeError(f"analyze produced empty stdout for {fixture.name}")
    try:
        data = json.loads(p_ana.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"analyze produced invalid JSON for {fixture.name}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise RuntimeError(f"analyze JSON missing findings list for {fixture.name}")

    findings = data["findings"]
    raw_summary = data.get("summary")
    analysis_summary = (
        {
            "translated_stages": raw_summary.get("translated_stages", 0),
            "translated_steps": raw_summary.get("translated_steps", 0),
        }
        if isinstance(raw_summary, dict)
        else {"translated_stages": 0, "translated_steps": 0}
    )

    by_sev = Counter(f.get("severity") for f in findings)
    blockers = Counter(f.get("code") for f in findings if f.get("severity") == "blocker")
    warnings = Counter(f.get("code") for f in findings if f.get("severity") == "warning")

    with tempfile.TemporaryDirectory() as td:
        out_dir = Path(td)
        p_conv = subprocess.run(
            [sys.executable, "-m", "pipebridge", "convert", str(fixture), "--output", str(out_dir), *extra],
            env=env,
            capture_output=True,
            text=True,
        )
        if p_conv.returncode not in (0, 2):
            raise RuntimeError(
                f"convert failed loudly for {fixture.name} (exit {p_conv.returncode}): {p_conv.stderr.strip()}"
            )
        out_yml = out_dir / "workflow.yml"
        if not out_yml.is_file():
            raise RuntimeError(f"convert did not produce {out_yml} for {fixture.name}")

        try:
            parsed = yaml.safe_load(out_yml.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise RuntimeError(f"convert produced invalid YAML for {fixture.name}: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError(f"convert YAML root is not a mapping for {fixture.name}")

        jobs = parsed.get("jobs", {})
        if not isinstance(jobs, dict) or not jobs:
            raise RuntimeError(f"convert YAML missing jobs mapping for {fixture.name}")

        jobs_count = len(jobs)
        steps_count = 0
        flags = []
        for job in jobs.values():
            if not isinstance(job, dict):
                raise RuntimeError(f"convert YAML job entry is not a mapping for {fixture.name}")
            steps = job.get("steps", [])
            steps_count += len(steps) if isinstance(steps, list) else 0
            flags.append(job.get("if") is False or job.get("if") == "false")
        draft_disabled = bool(flags) and all(flags)

    if (p_ana.returncode == 2 or p_conv.returncode == 2) and not draft_disabled:
        raise RuntimeError(
            f"Fail-closed assertion failed for {fixture.name}: blocked draft must have all jobs if: false"
        )

    return {
        "analyze_exit": p_ana.returncode,
        "convert_exit": p_conv.returncode,
        "analysis_summary": analysis_summary,
        "severity_counts": dict(by_sev),
        "blockers": dict(blockers),
        "warnings": dict(warnings),
        "yaml_valid": True,
        "jobs_count": jobs_count,
        "steps_count": steps_count,
        "draft_disabled": draft_disabled,
    }


def _aggregate(results: dict[str, dict]) -> dict:
    return {
        "recognized_stages": sum(r["analysis_summary"]["translated_stages"] for r in results.values()),
        "translated_steps": sum(r["analysis_summary"]["translated_steps"] for r in results.values()),
        "unblocked_migrations": sum(1 for r in results.values() if r["analyze_exit"] == 0 and r["convert_exit"] == 0),
        "blocker_findings": sum(r["severity_counts"].get("blocker", 0) for r in results.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v010-src", type=Path, help="Path to v0.1.0 src/ (defaults to git archive v0.1.0)")
    parser.add_argument("--v011-src", type=Path, help="Path to v0.1.0 src/ (defaults to git archive v0.11.0)")
    args = parser.parse_args()

    fixtures = sorted(FIXTURES_DIR.glob("*.Jenkinsfile"))
    found_names = {f.name for f in fixtures}
    if found_names != EXPECTED_FIXTURES:
        missing = sorted(EXPECTED_FIXTURES - found_names)
        extra = sorted(found_names - EXPECTED_FIXTURES)
        raise SystemExit(
            f"Fixture set mismatch in {FIXTURES_DIR}: missing={missing}, extra={extra}"
        )

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        v010_src, v010_prov = _resolve_source("v0.1.0", args.v010_src, td_path)
        v011_src, v011_prov = _resolve_source("v0.11.0", args.v011_src, td_path)

        v010_res = {}
        v011_res = {}
        v011_opt_in_res = {}
        for fixture in fixtures:
            v010_res[fixture.name] = _run_fixture(v010_src, fixture)
            v011_res[fixture.name] = _run_fixture(v011_src, fixture)
            v011_opt_in_res[fixture.name] = _run_fixture(v011_src, fixture, BOUNDED_OPT_IN_FLAGS)

        report = {
            "provenance": {
                "v0.1.0": v010_prov,
                "v0.11.0": v011_prov,
                "bounded_opt_in_flags": BOUNDED_OPT_IN_FLAGS,
                "static_only": True,
                "workflow_executed": False,
            },
            "aggregate": {
                "v0.1.0": _aggregate(v010_res),
                "v0.11.0": _aggregate(v011_res),
                "v0.11.0_bounded_opt_in": _aggregate(v011_opt_in_res),
            },
            "v0.1.0": v010_res,
            "v0.11.0": v011_res,
            "v0.11.0_bounded_opt_in": v011_opt_in_res,
        }

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
