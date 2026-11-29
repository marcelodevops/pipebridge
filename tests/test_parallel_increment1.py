"""Tests for Increment 1: execution graph, declarative parallel, and workspace-contract gating."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.credentials import load_credential_map
from pipebridge.errors import MalformedPipelineError
from pipebridge.librarymap import load_library_map
from pipebridge.model import build_job_graph, slugify_job_id
from pipebridge.parser import parse
from pipebridge.reporting import build_report, render_markdown_report
from pipebridge.workflow import generate_workflow
from pipebridge.workspace import (
    WorkspaceContractError,
    load_workspace_contract,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples" / "parallel-matrix"


def _write_contract(path: Path, jobs: dict[str, dict[str, list[str]]] | list[str], *, ack: bool = True) -> Path:
    if isinstance(jobs, list):
        jobs_obj = {
            jid: {"produces_stashes": [], "consumes_stashes": []}
            for jid in jobs
        }
    else:
        jobs_obj = jobs
    payload = {
        "schema_version": 1,
        "isolated_jobs_acknowledged": ack,
        "jobs": jobs_obj,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _execute_workflow_dag(
    workflow_yaml: str,
    base_dir: Path,
    *,
    extra_env: dict[str, str] | None = None,
) -> dict[str, dict]:
    """Execute a generated GitHub Actions workflow DAG in topological needs order.

    Each job executes in its own isolated workspace directory (copied from
    ``base_dir`` to model ``actions/checkout``) and its own ``RUNNER_TEMP``
    directory, evaluating ``PIPEBRIDGE_STASH_ROOT`` per job.
    """
    parsed = yaml.safe_load(workflow_yaml)
    jobs_spec = parsed["jobs"]
    results: dict[str, dict] = {}
    pending = list(jobs_spec.keys())

    while pending:
        progressed = False
        for job_id in list(pending):
            spec = jobs_spec[job_id]
            raw_needs = spec.get("needs", [])
            needs = [raw_needs] if isinstance(raw_needs, str) else list(raw_needs)
            if not all(n in results for n in needs):
                continue
            pending.remove(job_id)
            progressed = True

            if spec.get("if") is False:
                results[job_id] = {"status": "disabled", "stdout": "", "stderr": "", "returncode": None}
                continue

            if any(results[n]["status"] != "success" for n in needs):
                results[job_id] = {"status": "skipped", "stdout": "", "stderr": "", "returncode": None}
                continue

            job_ws = base_dir.parent / f"ws_{job_id}"
            job_rt = base_dir.parent / f"rt_{job_id}"
            if job_ws.exists():
                import shutil
                shutil.rmtree(job_ws)
            import shutil
            shutil.copytree(base_dir, job_ws)
            job_rt.mkdir(parents=True, exist_ok=True)

            job_env = os.environ.copy()
            job_env["GITHUB_WORKSPACE"] = str(job_ws)
            job_env["RUNNER_TEMP"] = str(job_rt)
            if extra_env:
                job_env.update(extra_env)
            for k, v in (spec.get("env") or {}).items():
                job_env[k] = str(v)

            job_failed = False
            out_chunks: list[str] = []
            err_chunks: list[str] = []
            last_rc = 0

            for step in spec.get("steps", []):
                step_if = step.get("if")
                if job_failed and step_if != "always()":
                    continue
                if "uses" in step:
                    # Implicit or explicit checkout step already modeled by job_ws copy
                    continue
                run_cmd = step.get("run", "")
                step_env = job_env.copy()
                for k, v in (step.get("env") or {}).items():
                    val = str(v)
                    if "${{ runner.temp }}" in val:
                        val = (
                            val.replace("${{ runner.temp }}", str(job_rt))
                            .replace("${{ github.run_id }}", "1001")
                            .replace("${{ github.run_attempt }}", "1")
                            .replace("${{ github.job }}", job_id)
                        )
                    if val.startswith("${{ secrets.") and val.endswith(" }}"):
                        sec_name = val[len("${{ secrets.") : -len(" }}")].strip()
                        val = (extra_env or {}).get(sec_name, f"secret-val-{sec_name}")
                    step_env[k] = val

                proc = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run_cmd],
                    cwd=job_ws,
                    env=step_env,
                    capture_output=True,
                    text=True,
                )
                out_chunks.append(proc.stdout)
                err_chunks.append(proc.stderr)
                if proc.returncode != 0 and not step.get("continue-on-error"):
                    job_failed = True
                    last_rc = proc.returncode

            results[job_id] = {
                "status": "failure" if job_failed else "success",
                "stdout": "".join(out_chunks),
                "stderr": "".join(err_chunks),
                "returncode": last_rc,
                "workspace": job_ws,
                "runner_temp": job_rt,
            }
        assert progressed, f"Cycle or unresolved needs in workflow jobs: {pending}"

    return results


# ---- 1. Execution graph & prefix -> parallel -> suffix ------------------


def test_prefix_parallel_suffix_lowering_and_controlled_execution(tmp_path):
    source = """pipeline {
    agent any
    environment {
        GLOBAL_TAG = 'v1'
    }
    stages {
        stage('Prep') {
            environment {
                PREP_ONLY = 'prep-val'
            }
            steps {
                sh 'printf "prep:%s:%s\\n" "$GLOBAL_TAG" "${PREP_ONLY:-none}"'
            }
        }
        stage('Build') {
            steps {
                sh 'printf "build:%s:%s\\n" "$GLOBAL_TAG" "${PREP_ONLY:-none}"'
            }
        }
        stage('Verify') {
            environment {
                PARENT_ENV = 'from-verify'
            }
            failFast false
            parallel {
                stage('Unit Tests') {
                    environment {
                        BRANCH_ENV = 'unit'
                    }
                    steps {
                        sh 'printf "unit:%s:%s:%s\\n" "$GLOBAL_TAG" "$PARENT_ENV" "$BRANCH_ENV"'
                    }
                }
                stage('Lint') {
                    environment {
                        BRANCH_ENV = 'lint'
                    }
                    steps {
                        sh 'printf "lint:%s:%s:%s\\n" "$GLOBAL_TAG" "$PARENT_ENV" "$BRANCH_ENV"'
                    }
                }
            }
        }
        stage('Deploy') {
            steps {
                sh 'printf "deploy:%s:%s\\n" "$GLOBAL_TAG" "${PARENT_ENV:-none}"'
            }
        }
    }
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")
    contract_path = _write_contract(
        tmp_path / "contract.json",
        ["prep", "verify-unit-tests", "verify-lint", "deploy"],
    )
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    out_rel = Path("migration")

    old_cwd = os.getcwd()
    try:
        os.chdir(repo_dir)
        rc = main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(contract_path),
                "--output",
                str(out_rel),
            ]
        )
    finally:
        os.chdir(old_cwd)

    assert rc == 0
    wf_text = (repo_dir / out_rel / "workflow.yml").read_text(encoding="utf-8")
    report = json.loads((repo_dir / out_rel / "migration-report.json").read_text(encoding="utf-8"))

    assert report["exit_code"] == 0
    assert report["blockers"] == []
    assert "PB-ASSUME-WORKSPACE-ISOLATION" in report["assumptions"]
    assert "PB-SINGLE-JOB" not in report["assumptions"]

    parsed_wf = yaml.safe_load(wf_text)
    jobs = parsed_wf["jobs"]
    assert list(jobs.keys()) == ["prep", "verify-unit-tests", "verify-lint", "deploy"]
    assert jobs["prep"]["name"] == "Prep .. Build"
    assert "needs" not in jobs["prep"]
    assert jobs["verify-unit-tests"]["needs"] == "prep"
    assert jobs["verify-lint"]["needs"] == "prep"
    assert jobs["deploy"]["needs"] == ["verify-unit-tests", "verify-lint"]
    assert all("if" not in job for job in jobs.values())

    exec_results = _execute_workflow_dag(wf_text, repo_dir)
    assert exec_results["prep"]["status"] == "success"
    assert exec_results["prep"]["stdout"].splitlines() == ["prep:v1:prep-val", "build:v1:none"]
    assert exec_results["verify-unit-tests"]["status"] == "success"
    assert exec_results["verify-unit-tests"]["stdout"].strip() == "unit:v1:from-verify:unit"
    assert exec_results["verify-lint"]["status"] == "success"
    assert exec_results["verify-lint"]["stdout"].strip() == "lint:v1:from-verify:lint"
    assert exec_results["deploy"]["status"] == "success"
    assert exec_results["deploy"]["stdout"].strip() == "deploy:v1:none"


# ---- 2. Branch failure: sibling completes, downstream fan-in skipped ----


def test_branch_failure_lets_sibling_complete_and_skips_downstream_fanin(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Test') {
            parallel {
                stage('Failing Branch') {
                    steps {
                        sh 'echo "failing branch ran" && exit 1'
                    }
                }
                stage('Passing Branch') {
                    steps {
                        sh 'echo "passing branch completed"'
                    }
                }
            }
        }
        stage('Fan In') {
            steps {
                sh 'echo "should never run"'
            }
        }
    }
}
"""
    contract = load_workspace_contract(
        _write_contract(
            tmp_path / "contract.json",
            ["test-failing-branch", "test-passing-branch", "fan-in"],
        )
    )
    analysis = analyze_source(source, workspace_contract=contract)
    assert analysis.conversion_ready
    wf_text = generate_workflow(analysis)

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    exec_results = _execute_workflow_dag(wf_text, repo_dir)
    assert exec_results["test-failing-branch"]["status"] == "failure"
    assert "failing branch ran" in exec_results["test-failing-branch"]["stdout"]
    assert exec_results["test-passing-branch"]["status"] == "success"
    assert "passing branch completed" in exec_results["test-passing-branch"]["stdout"]
    assert exec_results["fan-in"]["status"] == "skipped"


# ---- 3. Consecutive parallel groups without intermediate sequential stage


def test_consecutive_parallel_groups_wire_cartesian_needs(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Wave 1') {
            parallel {
                stage('A') { steps { echo 'a' } }
                stage('B') { steps { echo 'b' } }
            }
        }
        stage('Wave 2') {
            parallel {
                stage('C') { steps { echo 'c' } }
                stage('D') { steps { echo 'd' } }
            }
        }
    }
}
"""
    contract = load_workspace_contract(
        _write_contract(
            tmp_path / "contract.json",
            ["wave-1-a", "wave-1-b", "wave-2-c", "wave-2-d"],
        )
    )
    analysis = analyze_source(source, workspace_contract=contract)
    assert analysis.conversion_ready
    wf = yaml.safe_load(generate_workflow(analysis))
    jobs = wf["jobs"]
    assert list(jobs.keys()) == ["wave-1-a", "wave-1-b", "wave-2-c", "wave-2-d"]
    assert "needs" not in jobs["wave-1-a"]
    assert "needs" not in jobs["wave-1-b"]
    assert jobs["wave-2-c"]["needs"] == ["wave-1-a", "wave-1-b"]
    assert jobs["wave-2-d"]["needs"] == ["wave-1-a", "wave-1-b"]


# ---- 4. Single-branch parallel stage still selects graph path -----------


def test_single_branch_parallel_uses_graph_path_not_legacy_single_job():
    source = """pipeline {
    agent any
    stages {
        stage('Solo Parallel') {
            parallel {
                stage('Only Branch') {
                    steps {
                        echo 'hello'
                    }
                }
            }
        }
    }
}
"""
    analysis = analyze_source(source)
    assert analysis.job_graph.is_legacy_sequential is False
    assert [j.id for j in analysis.job_graph.jobs] == ["solo-parallel-only-branch"]
    assert "PB-SINGLE-JOB" not in [f.code for f in analysis.findings]
    assert "PB-WORKSPACE-TRANSFER" in [f.code for f in analysis.findings]
    assert analysis.workspace_contract_report["required"] is True
    assert analysis.workspace_contract_report["expected_contract"] == {
        "schema_version": 1,
        "isolated_jobs_acknowledged": True,
        "jobs": {
            "solo-parallel-only-branch": {
                "produces_stashes": [],
                "consumes_stashes": [],
            }
        },
    }
    wf = yaml.safe_load(generate_workflow(analysis))
    assert "migrated-pipeline" not in wf["jobs"]
    assert "solo-parallel-only-branch" in wf["jobs"]
    assert wf["jobs"]["solo-parallel-only-branch"]["if"] is False


def test_single_branch_parallel_workspace_contract_gating_api_and_cli(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Verify') {
            parallel {
                stage('Only') {
                    steps { echo 'ok' }
                }
            }
        }
    }
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")

    expected_contract = {
        "schema_version": 1,
        "isolated_jobs_acknowledged": True,
        "jobs": {
            "verify-only": {
                "produces_stashes": [],
                "consumes_stashes": [],
            }
        },
    }

    # 1. Missing contract -> exit 2, PB-WORKSPACE-TRANSFER, required=True, all jobs disabled
    res_missing = analyze_source(source)
    assert res_missing.conversion_blocked
    assert "PB-WORKSPACE-TRANSFER" in [f.code for f in res_missing.findings if f.is_blocker]
    rep_api_missing = build_report(res_missing, source_path=str(jf), validation=None)
    assert rep_api_missing["exit_code"] == 2
    assert rep_api_missing["workspace_contract"]["required"] is True
    assert rep_api_missing["workspace_contract"]["supplied"] is False
    assert rep_api_missing["workspace_contract"]["status"] == "missing"
    assert rep_api_missing["workspace_contract"]["expected_contract"] == expected_contract
    md_api_missing = render_markdown_report(rep_api_missing)
    assert "## Execution graph (jobs)" in md_api_missing
    assert "## Workspace isolation contract" in md_api_missing
    assert '"verify-only"' in md_api_missing

    out_missing = tmp_path / "out_missing"
    assert main(["convert", str(jf), "--output", str(out_missing)]) == 2
    rep_cli_missing = json.loads((out_missing / "migration-report.json").read_text(encoding="utf-8"))
    assert rep_cli_missing["exit_code"] == 2
    assert rep_cli_missing["blockers"] == ["PB-WORKSPACE-TRANSFER"]
    assert rep_cli_missing["workspace_contract"]["required"] is True
    assert rep_cli_missing["workspace_contract"]["expected_contract"] == expected_contract
    wf_cli_missing = yaml.safe_load((out_missing / "workflow.yml").read_text(encoding="utf-8"))
    assert list(wf_cli_missing["jobs"].keys()) == ["verify-only"]
    assert wf_cli_missing["jobs"]["verify-only"].get("if") is False
    md_cli_missing = (out_missing / "migration-report.md").read_text(encoding="utf-8")
    assert "## Workspace isolation contract" in md_cli_missing
    assert '"verify-only"' in md_cli_missing

    # 2. isolated_jobs_acknowledged=false -> exit 2, PB-WORKSPACE-TRANSFER, all jobs disabled
    unack_path = _write_contract(tmp_path / "unack.json", ["verify-only"], ack=False)
    res_unack = analyze_source(source, workspace_contract=load_workspace_contract(unack_path))
    assert res_unack.conversion_blocked
    assert "PB-WORKSPACE-TRANSFER" in [f.code for f in res_unack.findings if f.is_blocker]
    assert res_unack.workspace_contract_report["status"] == "unacknowledged"

    out_unack = tmp_path / "out_unack"
    assert main(["convert", str(jf), "--workspace-contract", str(unack_path), "--output", str(out_unack)]) == 2
    rep_cli_unack = json.loads((out_unack / "migration-report.json").read_text(encoding="utf-8"))
    assert rep_cli_unack["exit_code"] == 2
    assert rep_cli_unack["blockers"] == ["PB-WORKSPACE-TRANSFER"]
    assert rep_cli_unack["workspace_contract"]["status"] == "unacknowledged"
    wf_cli_unack = yaml.safe_load((out_unack / "workflow.yml").read_text(encoding="utf-8"))
    assert wf_cli_unack["jobs"]["verify-only"].get("if") is False

    # 3a. Missing job entry -> exit 2, PB-WORKSPACE-TRANSFER, all jobs disabled
    empty_jobs_path = _write_contract(tmp_path / "empty_jobs.json", {}, ack=True)
    res_empty_jobs = analyze_source(source, workspace_contract=load_workspace_contract(empty_jobs_path))
    assert res_empty_jobs.conversion_blocked
    assert "PB-WORKSPACE-TRANSFER" in [f.code for f in res_empty_jobs.findings if f.is_blocker]
    assert res_empty_jobs.workspace_contract_report["status"] == "mismatch"

    out_empty_jobs = tmp_path / "out_empty_jobs"
    assert main(["convert", str(jf), "--workspace-contract", str(empty_jobs_path), "--output", str(out_empty_jobs)]) == 2
    wf_cli_empty = yaml.safe_load((out_empty_jobs / "workflow.yml").read_text(encoding="utf-8"))
    assert wf_cli_empty["jobs"]["verify-only"].get("if") is False

    # 3b. Mismatched stash declarations -> exit 2, PB-WORKSPACE-TRANSFER, all jobs disabled
    mismatch_path = _write_contract(
        tmp_path / "mismatch.json",
        {"verify-only": {"produces_stashes": ["extra"], "consumes_stashes": []}},
        ack=True,
    )
    res_mismatch = analyze_source(source, workspace_contract=load_workspace_contract(mismatch_path))
    assert res_mismatch.conversion_blocked
    assert "PB-WORKSPACE-TRANSFER" in [f.code for f in res_mismatch.findings if f.is_blocker]
    assert res_mismatch.workspace_contract_report["status"] == "mismatch"

    out_mismatch = tmp_path / "out_mismatch"
    assert main(["convert", str(jf), "--workspace-contract", str(mismatch_path), "--output", str(out_mismatch)]) == 2
    rep_cli_mismatch = json.loads((out_mismatch / "migration-report.json").read_text(encoding="utf-8"))
    assert rep_cli_mismatch["exit_code"] == 2
    assert rep_cli_mismatch["blockers"] == ["PB-WORKSPACE-TRANSFER"]
    wf_cli_mismatch = yaml.safe_load((out_mismatch / "workflow.yml").read_text(encoding="utf-8"))
    assert wf_cli_mismatch["jobs"]["verify-only"].get("if") is False

    # 4. Matching acknowledged contract -> exit 0, enabled job, PB-ASSUME-WORKSPACE-ISOLATION
    valid_path = _write_contract(tmp_path / "valid.json", ["verify-only"], ack=True)
    res_valid = analyze_source(source, workspace_contract=load_workspace_contract(valid_path))
    assert res_valid.conversion_ready
    assert not res_valid.has_blockers
    assert "PB-ASSUME-WORKSPACE-ISOLATION" in [f.code for f in res_valid.findings]
    assert res_valid.workspace_contract_report["status"] == "satisfied"

    out_valid = tmp_path / "out_valid"
    assert main(["convert", str(jf), "--workspace-contract", str(valid_path), "--output", str(out_valid)]) == 0
    rep_cli_valid = json.loads((out_valid / "migration-report.json").read_text(encoding="utf-8"))
    assert rep_cli_valid["exit_code"] == 0
    assert rep_cli_valid["blockers"] == []
    assert "PB-ASSUME-WORKSPACE-ISOLATION" in rep_cli_valid["assumptions"]
    assert rep_cli_valid["workspace_contract"]["required"] is True
    assert rep_cli_valid["workspace_contract"]["status"] == "satisfied"
    assert rep_cli_valid["workspace_contract"]["expected_contract"] == expected_contract
    wf_cli_valid = yaml.safe_load((out_valid / "workflow.yml").read_text(encoding="utf-8"))
    assert list(wf_cli_valid["jobs"].keys()) == ["verify-only"]
    assert "if" not in wf_cli_valid["jobs"]["verify-only"]

    # 5. Malformed contract -> exit 1, no generated artifacts
    bad_path = tmp_path / "malformed.json"
    bad_path.write_text('{"schema_version": 2, "isolated_jobs_acknowledged": true, "jobs": {}}', encoding="utf-8")
    out_bad = tmp_path / "out_bad"
    assert main(["convert", str(jf), "--workspace-contract", str(bad_path), "--output", str(out_bad)]) == 1
    assert not out_bad.exists()
    assert main(["analyze", str(jf), "--workspace-contract", str(bad_path)]) == 1


# ---- 5. Job ID collision disambiguation ---------------------------------


def test_job_id_collisions_are_deterministically_disambiguated():
    # Punctuation-difference and 48-char truncation collisions
    long_prefix = "a" * 45
    source = f"""pipeline {{
    agent any
    stages {{
        stage('Build: App') {{
            steps {{ echo '1' }}
        }}
        stage('Parallel') {{
            parallel {{
                stage('Branch-1') {{ steps {{ echo 'p1' }} }}
                stage('Branch:1') {{ steps {{ echo 'p2' }} }}
                stage('{long_prefix}xyz1') {{ steps {{ echo 'p3' }} }}
                stage('{long_prefix}xyz2') {{ steps {{ echo 'p4' }} }}
            }}
        }}
        stage('Build - App') {{
            steps {{ echo '2' }}
        }}
    }}
}}
"""
    parsed = parse(source)
    graph = build_job_graph(parsed.pipeline)
    job_ids = [j.id for j in graph.jobs]
    assert len(job_ids) == len(set(job_ids))
    assert job_ids[0] == "build-app"
    assert job_ids[1] == "parallel-branch-1"
    assert job_ids[2] == "parallel-branch-1-2"
    assert len(job_ids[3]) <= 48
    assert len(job_ids[4]) <= 48
    assert job_ids[4].endswith("-2")
    assert job_ids[5] == "build-app-2"
    assert slugify_job_id("123-start") == "job-123-start"
    assert slugify_job_id("---") == "job"


# ---- 6. Workspace contract missing, false, mismatched, valid, malformed -


def test_workspace_contract_validation_states_and_cli_exit_codes(tmp_path):
    jf = EXAMPLES_DIR / "success" / "parallel-no-transfer.Jenkinsfile"
    valid_contract = EXAMPLES_DIR / "success" / "parallel-no-transfer.workspace-contract.json"

    # 1. Missing contract -> exit 2, PB-WORKSPACE-TRANSFER, all jobs disabled
    out_missing = tmp_path / "out_missing"
    assert main(["convert", str(jf), "--output", str(out_missing)]) == 2
    rep_missing = json.loads((out_missing / "migration-report.json").read_text())
    assert "PB-WORKSPACE-TRANSFER" in rep_missing["blockers"]
    assert rep_missing["workspace_contract"]["required"] is True
    assert rep_missing["workspace_contract"]["supplied"] is False
    assert rep_missing["workspace_contract"]["status"] == "missing"
    wf_missing = yaml.safe_load((out_missing / "workflow.yml").read_text())
    assert all(job.get("if") is False for job in wf_missing["jobs"].values())
    md_missing = (out_missing / "migration-report.md").read_text()
    assert "## Workspace isolation contract" in md_missing
    assert '"isolated_jobs_acknowledged": true' in md_missing

    # 2. isolated_jobs_acknowledged: false -> exit 2, PB-WORKSPACE-TRANSFER
    unack_path = _write_contract(
        tmp_path / "unack.json",
        ["prepare", "verify-unit-tests", "verify-lint", "summary"],
        ack=False,
    )
    out_unack = tmp_path / "out_unack"
    assert main(["convert", str(jf), "--workspace-contract", str(unack_path), "--output", str(out_unack)]) == 2
    rep_unack = json.loads((out_unack / "migration-report.json").read_text())
    assert "PB-WORKSPACE-TRANSFER" in rep_unack["blockers"]
    assert rep_unack["workspace_contract"]["status"] == "unacknowledged"
    wf_unack = yaml.safe_load((out_unack / "workflow.yml").read_text())
    assert all(job.get("if") is False for job in wf_unack["jobs"].values())

    # 3. Mismatched job/stash declarations + extra unused job -> exit 2, PB-WORKSPACE-TRANSFER + PB-WORKSPACE-CONTRACT-UNUSED
    mismatch_path = _write_contract(
        tmp_path / "mismatch.json",
        {
            "prepare": {"produces_stashes": ["unexpected-stash"], "consumes_stashes": []},
            "verify-unit-tests": {"produces_stashes": [], "consumes_stashes": []},
            "verify-lint": {"produces_stashes": [], "consumes_stashes": []},
            "extra-unused-job": {"produces_stashes": [], "consumes_stashes": []},
        },
        ack=True,
    )
    out_mismatch = tmp_path / "out_mismatch"
    assert main(["convert", str(jf), "--workspace-contract", str(mismatch_path), "--output", str(out_mismatch)]) == 2
    rep_mismatch = json.loads((out_mismatch / "migration-report.json").read_text())
    assert "PB-WORKSPACE-TRANSFER" in rep_mismatch["blockers"]
    assert "PB-WORKSPACE-CONTRACT-UNUSED" in rep_mismatch["assumptions"]
    assert rep_mismatch["workspace_contract"]["status"] == "mismatch"

    # 4. Valid contract -> exit 0, PB-ASSUME-WORKSPACE-ISOLATION, all jobs enabled
    out_valid = tmp_path / "out_valid"
    assert main(["convert", str(jf), "--workspace-contract", str(valid_contract), "--output", str(out_valid)]) == 0
    rep_valid = json.loads((out_valid / "migration-report.json").read_text())
    assert rep_valid["blockers"] == []
    assert "PB-ASSUME-WORKSPACE-ISOLATION" in rep_valid["assumptions"]
    assert rep_valid["workspace_contract"]["status"] == "satisfied"
    wf_valid = yaml.safe_load((out_valid / "workflow.yml").read_text())
    assert all("if" not in job for job in wf_valid["jobs"].values())

    # 5. Malformed contract JSON -> exit 1, no artifacts written
    bad_json = tmp_path / "bad.json"
    bad_json.write_text('{"schema_version": 1, "isolated_jobs_acknowledged": "yes", "jobs": {}}', encoding="utf-8")
    out_bad = tmp_path / "out_bad"
    assert main(["convert", str(jf), "--workspace-contract", str(bad_json), "--output", str(out_bad)]) == 1
    assert not out_bad.exists()

    # Duplicate JSON key in workspace contract -> exit 1
    dup_json = tmp_path / "dup.json"
    dup_json.write_text(
        '{"schema_version": 1, "schema_version": 1, "isolated_jobs_acknowledged": true, "jobs": {}}',
        encoding="utf-8",
    )
    with pytest.raises(WorkspaceContractError, match="duplicate JSON member"):
        load_workspace_contract(dup_json)


# ---- 7. Cross-job stash blocked even when workspace contract matches ----


def test_cross_job_stash_is_supported_with_matching_workspace_contract(tmp_path, monkeypatch):
    source = """pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && printf "payload" > dist/app.bin'
                stash name: 'dist-bin', includes: 'dist/**', excludes: 'dist/tmp/**'
            }
        }
        stage('Verify') {
            parallel {
                stage('Unit Tests') {
                    steps {
                        unstash 'dist-bin'
                        sh 'test -f dist/app.bin'
                    }
                }
                stage('Lint') {
                    steps {
                        sh 'echo "lint ok"'
                    }
                }
            }
        }
        stage('Package') {
            steps {
                unstash 'dist-bin'
                sh 'tar -czf dist/app.tar.gz dist/app.bin'
            }
        }
    }
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")
    contract = EXAMPLES_DIR / "success" / "build-parallel-package.workspace-contract.json"
    monkeypatch.chdir(tmp_path)
    out = Path("out_cross_stash")
    rc = main(["convert", str(jf), "--workspace-contract", str(contract), "--output", str(out)])
    assert rc == 0
    rep = json.loads((out / "migration-report.json").read_text())
    assert rep["blockers"] == []
    assert "PB-ASSUME-ARTIFACT-STASH" in rep["assumptions"]
    assert rep["workspace_contract"]["status"] == "satisfied"
    wf = yaml.safe_load((out / "workflow.yml").read_text())
    assert list(wf["jobs"].keys()) == ["build", "verify-unit-tests", "verify-lint", "package"]
    assert all("if" not in job for job in wf["jobs"].values())
    assert sum("actions/upload-artifact@" in step.get("uses", "") for job in wf["jobs"].values() for step in job["steps"]) == 1
    assert sum("actions/download-artifact@" in step.get("uses", "") for job in wf["jobs"].values() for step in job["steps"]) == 2


def test_negative_missing_and_ambiguous_stash_fixtures(tmp_path):
    missing_jf = EXAMPLES_DIR / "negative" / "missing-artifact.Jenkinsfile"
    res_missing = analyze_source(missing_jf.read_text())
    assert "PB-STASH-MISSING" in [f.code for f in res_missing.findings]
    wf_missing = yaml.safe_load(generate_workflow(res_missing))
    assert all(job.get("if") is False for job in wf_missing["jobs"].values())

    ambig_jf = EXAMPLES_DIR / "negative" / "ambiguous-stash.Jenkinsfile"
    res_ambig = analyze_source(ambig_jf.read_text())
    assert "PB-STASH-AMBIGUOUS" in [f.code for f in res_ambig.findings]
    wf_ambig = yaml.safe_load(generate_workflow(res_ambig))
    assert all(job.get("if") is False for job in wf_ambig["jobs"].values())


def test_stash_from_cleared_stage_cannot_satisfy_consumer():
    source = """pipeline {
    agent any
    stages {
        stage('Build') {
            when { branch 'main' }
            steps {
                stash name: 'app-bin', includes: 'dist/**'
            }
        }
        stage('Verify') {
            parallel {
                stage('Unit') {
                    steps {
                        unstash 'app-bin'
                    }
                }
            }
        }
    }
}
"""
    res = analyze_source(source)
    codes = [f.code for f in res.findings]
    assert "PB-WHEN" in codes
    assert "PB-STASH-MISSING" in codes


# ---- 8. Same-job local stash/unstash inside a parallel branch -----------


def test_same_job_local_stash_inside_parallel_branch_runs_with_scoped_stash_root(tmp_path):
    source = """pipeline {
    agent any
    stages {
        stage('Parallel Work') {
            parallel {
                stage('Branch With Local Stash') {
                    steps {
                        sh 'mkdir -p local && printf "local-payload" > local/item.txt'
                        stash name: 'branch-local', includes: 'local/**'
                        sh 'rm -rf local'
                        unstash 'branch-local'
                        sh 'cat local/item.txt'
                    }
                }
                stage('Sibling Branch') {
                    steps {
                        echo 'sibling ok'
                    }
                }
            }
        }
    }
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")
    contract_path = _write_contract(
        tmp_path / "contract.json",
        ["parallel-work-branch-with-local-stash", "parallel-work-sibling-branch"],
    )
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    out_rel = Path("migration")

    old_cwd = os.getcwd()
    try:
        os.chdir(repo_dir)
        rc = main(
            [
                "convert",
                str(jf),
                "--workspace-contract",
                str(contract_path),
                "--output",
                str(out_rel),
            ]
        )
    finally:
        os.chdir(old_cwd)

    assert rc == 0
    wf_text = (repo_dir / out_rel / "workflow.yml").read_text(encoding="utf-8")
    assert "PIPEBRIDGE_STASH_ROOT" in wf_text
    assert (repo_dir / out_rel / "scripts" / "pipebridge_stash.py").is_file()
    assert (repo_dir / out_rel / "scripts" / "pipebridge_unstash.py").is_file()

    exec_results = _execute_workflow_dag(wf_text, repo_dir)
    b1 = exec_results["parallel-work-branch-with-local-stash"]
    assert b1["status"] == "success"
    assert b1["stdout"].strip() == "local-payload"
    # Verify cleanup step removed the scoped PIPEBRIDGE_STASH_ROOT directory
    scoped_dir = b1["runner_temp"] / "pipebridge-1001-1-parallel-work-branch-with-local-stash"
    assert not scoped_dir.exists()


# ---- 9. Branch-level agent any and literal labels -----------------------


@pytest.mark.parametrize("label", ["linux-gpu", "true", "null", "123", "1.2", "NodeJS"])
def test_branch_agent_labels_preserve_exact_spelling_and_yaml_string_quoting(label, tmp_path):
    source = f"""pipeline {{
    agent {{ label 'default-fleet' }}
    stages {{
        stage('Matrix-Free Parallel') {{
            parallel {{
                stage('Labeled') {{
                    agent {{ label '{label}' }}
                    steps {{ sh 'true' }}
                }}
                stage('Hosted Override') {{
                    agent any
                    steps {{ sh 'true' }}
                }}
                stage('Inherited') {{
                    steps {{ sh 'true' }}
                }}
            }}
        }}
    }}
}}
"""
    contract = load_workspace_contract(
        _write_contract(
            tmp_path / "contract.json",
            [
                "matrix-free-parallel-labeled",
                "matrix-free-parallel-hosted-override",
                "matrix-free-parallel-inherited",
            ],
        )
    )
    analysis = analyze_source(source, workspace_contract=contract)
    assert analysis.conversion_ready
    codes = [f.code for f in analysis.findings]
    assert "PB-ASSUME-RUNNER-LABEL" in codes
    assert "PB-ASSUME-RUNNER" in codes

    wf_text = generate_workflow(analysis)
    parsed = yaml.safe_load(wf_text)
    jobs = parsed["jobs"]

    runs_labeled = jobs["matrix-free-parallel-labeled"]["runs-on"]
    assert runs_labeled == ["self-hosted", label]
    assert all(isinstance(x, str) for x in runs_labeled)
    assert not any(x is True or x is None or isinstance(x, (int, float)) for x in runs_labeled)

    assert jobs["matrix-free-parallel-hosted-override"]["runs-on"] == "ubuntu-latest"
    assert jobs["matrix-free-parallel-inherited"]["runs-on"] == ["self-hosted", "default-fleet"]


# ---- 10. failFast false, failFast true, parallelsAlwaysFailFast() -------


def test_failfast_true_and_parallels_always_failfast_block_all_jobs():
    ff_jf = EXAMPLES_DIR / "negative" / "parallel-failfast.Jenkinsfile"
    res_ff = analyze_source(ff_jf.read_text())
    assert "PB-PARALLEL-FAILFAST" in [f.code for f in res_ff.findings]
    wf_ff = yaml.safe_load(generate_workflow(res_ff))
    assert list(wf_ff["jobs"].keys()) == ["build", "verify-unit-tests", "verify-lint"]
    assert all(job.get("if") is False for job in wf_ff["jobs"].values())

    pff_source = """pipeline {
    agent any
    options {
        parallelsAlwaysFailFast()
    }
    stages {
        stage('Build') {
            steps { sh 'make' }
        }
        stage('Verify') {
            parallel {
                stage('A') { steps { sh 'test-a' } }
                stage('B') { steps { sh 'test-b' } }
            }
        }
    }
}
"""
    res_pff = analyze_source(pff_source)
    pff_codes = [f.code for f in res_pff.findings if f.is_blocker]
    assert "PB-PARALLEL-FAILFAST" in pff_codes
    wf_pff = yaml.safe_load(generate_workflow(res_pff))
    assert list(wf_pff["jobs"].keys()) == ["build", "verify-a", "verify-b"]
    assert all(job.get("if") is False for job in wf_pff["jobs"].values())


# ---- 11. Unsupported directives and nested constructs -------------------


def test_parent_parallel_agent_and_nested_constructs_are_blocked():
    parent_agent_src = """pipeline {
    agent any
    stages {
        stage('P') {
            agent { label 'linux' }
            parallel {
                stage('A') { steps { echo 'a' } }
            }
        }
    }
}
"""
    res_pa = analyze_source(parent_agent_src)
    assert "PB-AGENT" in [f.code for f in res_pa.findings]
    wf_pa = yaml.safe_load(generate_workflow(res_pa))
    assert all(job.get("if") is False for job in wf_pa["jobs"].values())

    nested_parallel_src = """pipeline {
    agent any
    stages {
        stage('Outer') {
            parallel {
                stage('A') {
                    parallel {
                        stage('Inner') { steps { echo 'x' } }
                    }
                }
            }
        }
    }
}
"""
    res_np = analyze_source(nested_parallel_src)
    assert "PB-PARALLEL" in [f.code for f in res_np.findings]

    nested_matrix_src = """pipeline {
    agent any
    stages {
        stage('Outer') {
            parallel {
                stage('A') {
                    matrix {
                        axes { axis { name 'OS'; values 'linux' } }
                        stages { stage('M') { steps { echo 'x' } } }
                    }
                }
            }
        }
    }
}
"""
    res_nm = analyze_source(nested_matrix_src)
    assert "PB-MATRIX" in [f.code for f in res_nm.findings]

    nested_stages_src = """pipeline {
    agent any
    stages {
        stage('Outer') {
            parallel {
                stage('A') {
                    stages {
                        stage('Inner') { steps { echo 'x' } }
                    }
                }
            }
        }
    }
}
"""
    res_ns = analyze_source(nested_stages_src)
    assert "PB-SYNTAX" in [f.code for f in res_ns.findings]


def test_empty_or_duplicate_parallel_branch_names_and_missing_steps():
    dup_branch_src = """pipeline {
    agent any
    stages {
        stage('P') {
            parallel {
                stage('Same') { steps { echo '1' } }
                stage('Same') { steps { echo '2' } }
            }
        }
    }
}
"""
    res_dup = analyze_source(dup_branch_src)
    assert "PB-PARALLEL" in [f.code for f in res_dup.findings]

    empty_branch_name_src = """pipeline {
    agent any
    stages {
        stage('P') {
            parallel {
                stage('   ') { steps { echo '1' } }
            }
        }
    }
}
"""
    res_empty_name = analyze_source(empty_branch_name_src)
    assert "PB-PARALLEL" in [f.code for f in res_empty_name.findings]

    empty_steps_src = """pipeline {
    agent any
    stages {
        stage('P') {
            parallel {
                stage('A') { steps { } }
            }
        }
    }
}
"""
    with pytest.raises(MalformedPipelineError, match="empty"):
        parse(empty_steps_src)


# ---- 12. Reserved PIPEBRIDGE_* env and credential names -----------------


def test_reserved_pipebridge_prefix_rejected_in_env_and_credentials():
    env_src = """pipeline {
    agent any
    environment {
        PIPEBRIDGE_STASH_ROOT = '/tmp/hijack'
    }
    stages {
        stage('A') { steps { echo 'hi' } }
    }
}
"""
    res_env = analyze_source(env_src)
    assert "PB-ENVVAL" in [f.code for f in res_env.findings]

    cred_src = """pipeline {
    agent any
    stages {
        stage('A') {
            steps {
                withCredentials([string(credentialsId: 'my-cred', variable: 'PIPEBRIDGE_SECRET')]) {
                    sh 'true'
                }
            }
        }
    }
}
"""
    res_cred = analyze_source(cred_src)
    assert "PB-CRED" in [f.code for f in res_cred.findings]


# ---- 13. Shared libraries, postlude helpers, and credentials in branches


def test_postlude_helpers_shared_libraries_and_credentials_in_parallel_branches(tmp_path):
    lib_dir = tmp_path / "libs" / "common-lib" / "vars"
    lib_dir.mkdir(parents=True)
    (lib_dir / "runCheck.groovy").write_text(
        """def call(String suite) {
    sh "printf 'lib-suite:%s\\\\n' ${suite}"
}
""",
        encoding="utf-8",
    )
    lib_map_path = tmp_path / "library-map.json"
    lib_map_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "libraries": {"common-lib": {"path": "libs/common-lib"}},
            }
        ),
        encoding="utf-8",
    )
    cred_map_path = tmp_path / "credential-map.json"
    cred_map_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "credentials": {"api-token": {"secret": "API_TOKEN_SECRET"}},
            }
        ),
        encoding="utf-8",
    )

    source = """@Library('common-lib') _
pipeline {
    agent any
    stages {
        stage('Parallel Checks') {
            parallel {
                stage('Branch A') {
                    steps {
                        runCheck('alpha')
                        localHelper('from-a')
                    }
                }
                stage('Branch B') {
                    steps {
                        withCredentials([string(credentialsId: 'api-token', variable: 'API_TOKEN')]) {
                            sh 'printf "cred-b:%s\\n" "$API_TOKEN"'
                        }
                        localHelper('from-b')
                    }
                }
            }
        }
    }
}

def localHelper(String msg) {
    sh "printf 'helper:%s\\\\n' ${msg}"
}
"""
    jf = tmp_path / "Jenkinsfile"
    jf.write_text(source, encoding="utf-8")
    contract_path = _write_contract(
        tmp_path / "contract.json",
        ["parallel-checks-branch-a", "parallel-checks-branch-b"],
    )

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    out_rel = Path("migration")

    old_cwd = os.getcwd()
    try:
        os.chdir(repo_dir)
        rc = main(
            [
                "convert",
                str(jf),
                "--library-map",
                str(lib_map_path),
                "--credential-map",
                str(cred_map_path),
                "--secrets-ready",
                "--workspace-contract",
                str(contract_path),
                "--output",
                str(out_rel),
            ]
        )
    finally:
        os.chdir(old_cwd)

    assert rc == 0
    wf_text = (repo_dir / out_rel / "workflow.yml").read_text(encoding="utf-8")
    assert (repo_dir / out_rel / "scripts" / "common-lib" / "runCheck" / "call-1.sh").is_file()
    assert (repo_dir / out_rel / "scripts" / "_jenkinsfile" / "localHelper-1.sh").is_file()

    exec_results = _execute_workflow_dag(
        wf_text,
        repo_dir,
        extra_env={"API_TOKEN_SECRET": "top-secret-42"},
    )
    assert exec_results["parallel-checks-branch-a"]["status"] == "success"
    assert exec_results["parallel-checks-branch-a"]["stdout"].splitlines() == [
        "lib-suite:alpha",
        "helper:from-a",
    ]
    assert exec_results["parallel-checks-branch-b"]["status"] == "success"
    assert exec_results["parallel-checks-branch-b"]["stdout"].splitlines() == [
        "cred-b:top-secret-42",
        "helper:from-b",
    ]


def test_blocked_parallel_branch_preserves_helper_reachability_and_inventories():
    source = """pipeline {
    agent any
    stages {
        stage('Parallel Stage') {
            parallel {
                stage('Blocked Branch') {
                    steps {
                        withCredentials([string(credentialsId: 'cred-1', variable: 'SECRET_VAR')]) {
                            sh 'echo $SECRET_VAR'
                        }
                        myHelper('hello')
                        script {
                            sh 'not allowed'
                        }
                    }
                }
            }
        }
    }
}

def myHelper(String msg) {
    echo "${msg}"
}
"""
    res = analyze_source(source)
    codes = [f.code for f in res.findings]
    assert "PB-SCRIPT" in codes
    # myHelper was reached before script {}, so it must not be reported as unused PB-GROOVY-POSTLUDE
    assert "PB-GROOVY-POSTLUDE" not in codes
    # Credential inventory and library call records must remain intact after branch clearing
    assert len(res.credential_inventory.entries) == 1
    assert res.credential_inventory.entries[0].credential_id == "cred-1"
    assert len(res.library_inventory.calls) == 1
    assert res.library_inventory.calls[0].name == "myHelper"


def test_credential_collision_with_parent_parallel_stage_env():
    source = """pipeline {
    agent any
    stages {
        stage('Parallel Stage') {
            environment {
                COLLIDING_VAR = 'parent'
            }
            parallel {
                stage('Branch A') {
                    steps {
                        withCredentials([string(credentialsId: 'c1', variable: 'COLLIDING_VAR')]) {
                            sh 'true'
                        }
                    }
                }
            }
        }
    }
}
"""
    res = analyze_source(source)
    assert "PB-CRED" in [f.code for f in res.findings]
    assert res.credential_inventory.entries[0].status == "unsupported"
    assert "collides" in (res.credential_inventory.entries[0].reason or "")
