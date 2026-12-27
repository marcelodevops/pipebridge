#!/usr/bin/env python3
"""Reproducible static-only comparative study: pipebridge v0.1.0 vs v0.11.0.

Runs `analyze --format json` and `convert` on the seven tracked synthetic
Jenkinsfiles in `docs/compatibility-study/synthetic/` without executing any
Jenkinsfile, generated workflow, or shell step.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import yaml


FIXTURES_DIR = Path("docs/compatibility-study/synthetic")


def _archive_tag(tag: str, dest: Path) -> Path:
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
    return dest / "src"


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
    findings = []
    if p_ana.stdout.strip():
        data = json.loads(p_ana.stdout)
        findings = data.get("findings", []) if isinstance(data, dict) else []

    by_sev = Counter(f.get("severity") for f in findings)
    blockers = Counter(f.get("code") for f in findings if f.get("severity") == "blocker")
    warnings = Counter(f.get("code") for f in findings if f.get("severity") == "warning")

    with tempfile.TemporaryDirectory() as td:
        out_dir = Path(td)
        p_conv = subprocess.run(
            [sys.executable, "-m", "pipebridge", "convert", str(fixture), "--out", str(out_dir), *extra],
            env=env,
            capture_output=True,
            text=True,
        )
        out_yml = out_dir / "workflow.yml"
        yaml_valid = False
        jobs_count = 0
        steps_count = 0
        draft_disabled = None
        if out_yml.is_file():
            try:
                parsed = yaml.safe_load(out_yml.read_text(encoding="utf-8"))
                yaml_valid = isinstance(parsed, dict)
                if yaml_valid:
                    jobs = parsed.get("jobs", {})
                    if isinstance(jobs, dict):
                        jobs_count = len(jobs)
                        flags = []
                        for job in jobs.values():
                            if isinstance(job, dict):
                                steps = job.get("steps", [])
                                steps_count += len(steps) if isinstance(steps, list) else 0
                                flags.append(job.get("if") is False or job.get("if") == "false")
                        draft_disabled = bool(flags) and all(flags)
            except Exception:
                yaml_valid = False

    return {
        "analyze_exit": p_ana.returncode,
        "convert_exit": p_conv.returncode,
        "severity_counts": dict(by_sev),
        "blockers": dict(blockers),
        "warnings": dict(warnings),
        "yaml_valid": yaml_valid,
        "jobs_count": jobs_count,
        "steps_count": steps_count,
        "draft_disabled": draft_disabled,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v010-src", type=Path, help="Path to v0.1.0 src/ (defaults to git archive v0.1.0)")
    parser.add_argument("--v011-src", type=Path, help="Path to v0.11.0 src/ (defaults to git archive v0.11.0)")
    args = parser.parse_args()

    fixtures = sorted(FIXTURES_DIR.glob("*.Jenkinsfile"))
    if not fixtures:
        raise SystemExit(f"No .Jenkinsfile fixtures found in {FIXTURES_DIR}")

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        v010_src = args.v010_src or _archive_tag("v0.1.0", td_path / "v0.1.0")
        v011_src = args.v011_src or _archive_tag("v0.11.0", td_path / "v0.11.0")

        report = {"v0.1.0": {}, "v0.11.0": {}}
        for fixture in fixtures:
            report["v0.1.0"][fixture.name] = _run_fixture(v010_src, fixture)
            report["v0.1.0"][fixture.name]
            report["v0.11.0"][fixture.name] = _run_fixture(v011_src, fixture)

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
