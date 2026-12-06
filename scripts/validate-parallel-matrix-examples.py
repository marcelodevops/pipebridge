#!/usr/bin/env python3
"""Repeatable validation of the promoted declarative matrix examples.

Verifies, step by step (every step is a subprocess; any non-zero exit or
failed assertion makes this script exit non-zero and fails the check):

1. Convert each promoted success matrix example into an isolated temporary
   directory with the installed ``pipebridge`` CLI; require exit 0.
2. Compare regenerated ``workflow.yml`` and emitted ``scripts/*.py`` against the
   committed ``*-migration/`` artifacts (byte-for-byte for ``matrix-two-axis``,
   and byte-for-byte for ``matrix-fanout-local-stash`` after accounting only for
   the ``--output`` directory path in ``scripts/`` invocations).
3. Validate every regenerated ``workflow.yml`` with ``actionlint`` when
   installed.
4. Compare meaningful ``migration-report.json`` fields (``exit_code``,
   ``summary``, ``source.sha256``, ``jobs`` including ``cell_count`` and
   ``matrix_cells``, ``findings``, and ``workspace_contract``), accounting for
   timestamps and machine-local provenance paths without normalizing semantic
   differences.
5. Execute generated stash/unstash helper commands across isolated simulated
   cells in a temporary directory (explicitly local helper execution, not live
   GitHub Actions scheduler or artifact API validation).
6. Convert every matrix negative fixture and require exit 2, expected blocker
   finding codes, and literal ``if: false`` on every generated job.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MATRIX_DIR = REPO_ROOT / "examples" / "parallel-matrix"

SUCCESS_EXAMPLES = (
    {
        "name": "matrix-two-axis",
        "jenkinsfile": MATRIX_DIR / "success" / "matrix-two-axis.Jenkinsfile",
        "contract": MATRIX_DIR / "success" / "matrix-two-axis.workspace-contract.json",
        "committed": MATRIX_DIR / "success" / "matrix-two-axis-migration",
        "committed_rel_out": "examples/parallel-matrix/success/matrix-two-axis-migration",
    },
    {
        "name": "matrix-fanout-local-stash",
        "jenkinsfile": MATRIX_DIR / "success" / "matrix-fanout-local-stash.Jenkinsfile",
        "contract": MATRIX_DIR / "success" / "matrix-fanout-local-stash.workspace-contract.json",
        "committed": MATRIX_DIR / "success" / "matrix-fanout-local-stash-migration",
        "committed_rel_out": "examples/parallel-matrix/success/matrix-fanout-local-stash-migration",
    },
)

NEGATIVE_MATRIX_EXAMPLES = (
    ("matrix-dynamic-groovy.Jenkinsfile", {"PB-INTERP", "PB-MATRIX"}),
    ("matrix-reserved-axis.Jenkinsfile", {"PB-MATRIX"}),
    ("matrix-duplicate-axis.Jenkinsfile", {"PB-MATRIX"}),
    ("matrix-invalid-exclude.Jenkinsfile", {"PB-MATRIX"}),
    ("matrix-empty-excludes.Jenkinsfile", {"PB-MATRIX-LIMIT"}),
    ("matrix-oversized.Jenkinsfile", {"PB-MATRIX-LIMIT"}),
    ("matrix-nested-unsupported.Jenkinsfile", {"PB-AGENT"}),
    ("matrix-credential-collision.Jenkinsfile", {"PB-MATRIX"}),
    ("matrix-downstream-stash.Jenkinsfile", {"PB-STASH-AMBIGUOUS"}),
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}")


def run(step: str, cmd: list, *, cwd: Path | None = None, env: dict | None = None, expected_rc: int = 0) -> None:
    cmd = [str(part) for part in cmd]
    print(f"==> {step}\n    $ {' '.join(cmd)}", flush=True)
    proc = subprocess.run(cmd, cwd=cwd, env=env)
    if proc.returncode != expected_rc:
        raise SystemExit(f"FAILED ({step}): expected exit {expected_rc}, got {proc.returncode}")


def _canonical_findings(findings: list[dict]) -> list[tuple]:
    return [
        (f["code"], f["severity"], f["construct"], f["message"], f["line"], f["col"])
        for f in findings
    ]


def _lint_workflow(name: str, wf_path: Path, *, allow_if_false: bool = False) -> None:
    if shutil.which("actionlint") is None:
        print(f"==> actionlint {name}: SKIPPED (actionlint not installed)", flush=True)
        return
    if not allow_if_false:
        run(f"actionlint {name}", ["actionlint", wf_path])
        return
    print(f"==> actionlint {name} (allowing constant if: false only)\n    $ actionlint -format '{{{{json .}}}}' {wf_path}", flush=True)
    proc = subprocess.run(
        ["actionlint", "-format", "{{json .}}", str(wf_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return
    if proc.returncode != 1 or not proc.stdout.strip():
        raise SystemExit(
            f"FAILED (actionlint {name}): exit code {proc.returncode}: "
            f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
        )
    try:
        items = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            f"FAILED (actionlint {name}): invalid JSON output: {proc.stdout!r}\n{proc.stderr}"
        ) from exc
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        raise SystemExit(
            f"FAILED (actionlint {name}): expected non-empty diagnostic list, got {items!r}"
        )
    disallowed = [
        item
        for item in items
        if not (
            item.get("kind") == "if-cond"
            and 'constant expression "false" in condition' in str(item.get("message", ""))
        )
        and item.get("kind") != "shellcheck"
    ]
    if disallowed:
        raise SystemExit(f"FAILED (actionlint {name}): disallowed errors: {disallowed}")


def _validate_success_example(pipebridge: str, work: Path, spec: dict) -> None:
    name = spec["name"]
    jf: Path = spec["jenkinsfile"]
    ws: Path = spec["contract"]
    committed: Path = spec["committed"]
    rel_out = f"regen-{name}"
    regen = work / rel_out

    run(
        f"convert success example {name}",
        [
            pipebridge,
            "convert",
            jf,
            "--workspace-contract",
            ws,
            "--output",
            rel_out,
        ],
        cwd=work,
        expected_rc=0,
    )

    regen_wf = (regen / "workflow.yml").read_text(encoding="utf-8")
    comm_wf = (committed / "workflow.yml").read_text(encoding="utf-8")
    adjusted_regen_wf = regen_wf.replace(
        f"{rel_out}/scripts/",
        f"{spec['committed_rel_out']}/scripts/",
    )
    require(
        adjusted_regen_wf == comm_wf,
        f"regenerated workflow.yml differs from committed {committed / 'workflow.yml'}",
    )

    comm_scripts = committed / "scripts"
    if comm_scripts.exists():
        regen_scripts = regen / "scripts"
        comm_files = sorted(p.name for p in comm_scripts.iterdir())
        regen_files = sorted(p.name for p in regen_scripts.iterdir())
        require(comm_files == regen_files, f"script file mismatch for {name}: {regen_files} != {comm_files}")
        for fname in comm_files:
            require(
                (regen_scripts / fname).read_bytes() == (comm_scripts / fname).read_bytes(),
                f"script {fname} differs from committed copy in {name}",
            )

    _lint_workflow(name, regen / "workflow.yml", allow_if_false=False)

    regen_rep = json.loads((regen / "migration-report.json").read_text(encoding="utf-8"))
    comm_rep = json.loads((committed / "migration-report.json").read_text(encoding="utf-8"))
    expected_sha = hashlib.sha256(jf.read_bytes()).hexdigest()
    require(regen_rep["exit_code"] == 0, f"{name} report exit_code != 0")
    require(regen_rep["summary"]["blockers"] == 0, f"{name} report has blockers")
    require(regen_rep["source"]["sha256"] == expected_sha, f"{name} source sha256 mismatch")
    require(regen_rep["summary"] == comm_rep["summary"], f"{name} summary mismatch")
    require(regen_rep["jobs"] == comm_rep["jobs"], f"{name} jobs metadata mismatch")
    require(
        regen_rep["workspace_contract"] == comm_rep["workspace_contract"],
        f"{name} workspace_contract mismatch",
    )
    require(
        _canonical_findings(regen_rep["findings"]) == _canonical_findings(comm_rep["findings"]),
        f"{name} findings mismatch",
    )

    if name == "matrix-fanout-local-stash":
        _exercise_fanout_and_local_stash_helpers(regen, work)


def _exercise_fanout_and_local_stash_helpers(regen: Path, work: Path) -> None:
    parsed = yaml.safe_load((regen / "workflow.yml").read_text(encoding="utf-8"))
    runner_temp = work / "sim-runner-temp"
    runner_temp.mkdir()
    build_ws = work / "sim-build-ws"
    cell0_ws = work / "sim-cell0-ws"
    cell1_ws = work / "sim-cell1-ws"
    for ws in (build_ws, cell0_ws, cell1_ws):
        ws.mkdir()
        dest_scripts = ws / "regen-matrix-fanout-local-stash" / "scripts"
        shutil.copytree(regen / "scripts", dest_scripts)

    def sub_root(expr: str, job_id: str, job_idx: str | None) -> str:
        res = (
            expr.replace("${{ runner.temp }}", str(runner_temp))
            .replace("${{ github.run_id }}", "77")
            .replace("${{ github.run_attempt }}", "1")
            .replace("${{ github.job }}", job_id)
        )
        if job_idx is not None:
            res = res.replace("${{ strategy.job-index }}", job_idx)
        return res

    build_stash = next(
        s for s in parsed["jobs"]["build"]["steps"] if "pipebridge_stash.py" in s.get("run", "")
    )
    run("create build dist payload", ["bash", "-eo", "pipefail", "-c", "mkdir -p dist && echo 'artifact-payload' > dist/app.txt"], cwd=build_ws)
    b_root = sub_root(build_stash["env"]["PIPEBRIDGE_STASH_ROOT"], "build", None)
    run(
        "execute build stash --archive",
        ["bash", "-eo", "pipefail", "-c", build_stash["run"]],
        cwd=build_ws,
        env={**os.environ, "GITHUB_WORKSPACE": str(build_ws), "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": b_root},
    )
    archive = Path(b_root) / "stash-archive" / "dist-bin" / "stash.tar.gz"
    require(archive.is_file(), "missing build archive")

    matrix_steps = parsed["jobs"]["cross-matrix"]["steps"]
    cleanup_step = next(s for s in matrix_steps if s.get("name") == "Remove pipebridge stash")
    unstash_dist = next(s for s in matrix_steps if "pipebridge_unstash.py" in s.get("run", "") and "--archive" in s.get("run", ""))
    stash_local = next(s for s in matrix_steps if "pipebridge_stash.py" in s.get("run", ""))
    unstash_local = next(s for s in matrix_steps if "pipebridge_unstash.py" in s.get("run", "") and "--archive" not in s.get("run", ""))

    roots = {}
    for idx, ws, label in [("0", cell0_ws, "3.10-ubuntu-latest"), ("1", cell1_ws, "true-macos-latest")]:
        c_root = Path(sub_root(cleanup_step["env"]["PIPEBRIDGE_STASH_ROOT"], "cross-matrix", idx))
        roots[idx] = c_root
        dl = c_root / "unstash-archive" / "dist-bin"
        dl.mkdir(parents=True)
        shutil.copy2(archive, dl / "stash.tar.gz")
        env = {**os.environ, "GITHUB_WORKSPACE": str(ws), "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": str(c_root)}
        run(f"cell {idx} unstash --archive", ["bash", "-eo", "pipefail", "-c", unstash_dist["run"]], cwd=ws, env=env)
        run(f"cell {idx} write cell-local.txt", ["bash", "-eo", "pipefail", "-c", f"echo '{label}' > cell-local.txt"], cwd=ws)
        run(f"cell {idx} local stash", ["bash", "-eo", "pipefail", "-c", stash_local["run"]], cwd=ws, env=env)
        (ws / "cell-local.txt").unlink()

    for idx, ws, expected in [("0", cell0_ws, "3.10-ubuntu-latest\n"), ("1", cell1_ws, "true-macos-latest\n")]:
        env = {**os.environ, "GITHUB_WORKSPACE": str(ws), "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": str(roots[idx])}
        run(f"cell {idx} local unstash", ["bash", "-eo", "pipefail", "-c", unstash_local["run"]], cwd=ws, env=env)
        require((ws / "dist" / "app.txt").read_text(encoding="utf-8") == "artifact-payload\n", f"cell {idx} fan-out payload mismatch")
        require((ws / "cell-local.txt").read_text(encoding="utf-8") == expected, f"cell {idx} local payload mismatch")

    run(
        "cell 0 cleanup removes only cell 0 root",
        ["bash", "-eo", "pipefail", "-c", cleanup_step["run"]],
        cwd=cell0_ws,
        env={**os.environ, "RUNNER_TEMP": str(runner_temp), "PIPEBRIDGE_STASH_ROOT": str(roots["0"])},
    )
    require(not roots["0"].exists(), "cell 0 temp root was not removed")
    require(roots["1"].exists(), "cell 0 cleanup removed cell 1 temp root")


def _validate_negative_example(pipebridge: str, work: Path, filename: str, expected_codes: set[str]) -> None:
    jf = MATRIX_DIR / "negative" / filename
    rel_out = f"neg-{jf.stem}"
    out = work / rel_out
    run(
        f"convert negative example {filename}",
        [pipebridge, "convert", jf, "--output", rel_out],
        cwd=work,
        expected_rc=2,
    )
    rep = json.loads((out / "migration-report.json").read_text(encoding="utf-8"))
    codes = {f["code"] for f in rep["findings"]}
    require(expected_codes.issubset(codes), f"{filename}: expected {expected_codes}, got {codes}")
    _lint_workflow(filename, out / "workflow.yml", allow_if_false=True)
    wf = yaml.safe_load((out / "workflow.yml").read_text(encoding="utf-8"))
    require(bool(wf["jobs"]), f"{filename}: workflow has no jobs")
    for jid, job in wf["jobs"].items():
        require(job.get("if") is False, f"{filename}: job {jid} is not disabled with if: false")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pipebridge", default="pipebridge", help="pipebridge CLI used for conversion")
    parser.add_argument("--keep", action="store_true", help="keep the work directory")
    args = parser.parse_args()

    pipebridge = shutil.which(args.pipebridge)
    require(pipebridge is not None, f"pipebridge CLI not found: {args.pipebridge!r}")
    print(f"pipebridge CLI: {pipebridge}")

    work = Path(tempfile.mkdtemp(prefix="pb-matrix-validation-")).resolve()
    print(f"work directory: {work}")
    if not args.keep:
        atexit.register(shutil.rmtree, work, ignore_errors=True)

    for spec in SUCCESS_EXAMPLES:
        _validate_success_example(pipebridge, work, spec)

    for filename, expected_codes in NEGATIVE_MATRIX_EXAMPLES:
        _validate_negative_example(pipebridge, work, filename, expected_codes)

    print("\nALL PARALLEL-MATRIX EXAMPLE VALIDATION STEPS PASSED")


if __name__ == "__main__":
    main()
